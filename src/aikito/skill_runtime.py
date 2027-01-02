"""Skill inspection, verification, staging, atomic execution, and rollback.

Hides platform directory replacement differences, manages checkout-local staging,
verifies staging fingerprints against canonical secondary checks, and commits
guarded transitions under writer lock.
"""

from __future__ import annotations

import base64
import copy
import os
import shutil
import sys
import uuid

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .compat import (
    atomic_replace_directory,
    resolve_symlink_target,
    get_physical_path,
    is_reparse_point,
    normalize_file_bytes,
    require_symlink_support,
    safe_symlink,
)
from .git_ops import (
    add_git_exclude_entries,
    is_git_repository,
    is_git_tracked,
    remove_git_exclude_entries,
)
from .project_config import resolve_project_binding
from .skill_plan import (
    DesiredSkill,
    ObservedSkill,
    SkillOperation,
    SkillPlan,
    SkillTarget,
)
from .skill_state import (
    ProjectSkillStateDocument,
    SkillStateRecord,
    SkillTransactionJournal,
    calculate_directory_fingerprint,
    delete_transaction_journal,
    get_binding_hash,
    load_project_skill_state,
    run_recovery_pass,
    save_project_skill_state,
    write_transaction_journal,
)
from .skill_artifacts import SKILL_EXECUTABLE_METADATA
from .writer_lock import WorkspaceWriterLock


@dataclass(frozen=True)
class SkillExecutionResult:
    """Execution outcomes reported to caller without stdout scraping."""

    applied_ops: tuple[SkillOperation, ...]
    skipped_ops: tuple[SkillOperation, ...]
    failed_ops: tuple[SkillOperation, ...]
    rolled_back_ops: tuple[SkillOperation, ...]
    recovery_required: bool
    content_changes: int
    state_only_changes: int
    error_message: str | None = None

    @property
    def is_success(self) -> bool:
        return (
            not self.failed_ops
            and not self.recovery_required
            and self.error_message is None
        )


def validate_canonical_skill_source(
    workspace_root: Path, skill_name: str
) -> tuple[Path | None, str | None]:
    """Verify that skills/<skill_name> is a valid, non-escaping directory item.

    Returns (canonical_path, error).
    """
    skills_dir = workspace_root / "skills"
    if not skills_dir.exists():
        return None, f"Workspace skills directory missing: {skills_dir}"
    if is_reparse_point(skills_dir):
        return (
            None,
            f"Workspace skills root cannot be a symlink or reparse point: {skills_dir}",
        )

    canonical = skills_dir / skill_name
    if not canonical.exists():
        return canonical, f"Canonical skill source does not exist: {canonical}"
    if is_reparse_point(canonical):
        return (
            canonical,
            f"Canonical skill directory cannot be a symlink or reparse point: {canonical}",
        )
    if not canonical.is_dir():
        return canonical, f"Canonical skill source is not a directory: {canonical}"

    # Verify no parent directory escapes workspace boundary
    try:
        resolved_ws = workspace_root.resolve(strict=True)
        resolved_canon = canonical.resolve(strict=True)
        if not resolved_canon.is_relative_to(resolved_ws):
            return (
                canonical,
                f"Canonical skill path escapes workspace boundary: {canonical} -> {resolved_canon}",
            )
    except (ValueError, OSError) as exc:
        return canonical, f"Boundary resolution failed for {canonical}: {exc}"

    return canonical, None


def inspect_skill_target(
    target: SkillTarget,
    desired_mode: str,
    home: Path,
) -> tuple[ObservedSkill, DesiredSkill]:
    """Inspect live filesystem entry and state record for a skill target."""
    canonical_path, canonical_err = validate_canonical_skill_source(
        target.workspace_root, target.skill_name
    )
    canonical_fp: str | None = None
    canonical_valid = canonical_err is None

    if canonical_valid and canonical_path and canonical_path.is_dir():
        c_fp, c_fp_err = calculate_directory_fingerprint(canonical_path)
        if c_fp_err:
            canonical_valid = False
            canonical_err = c_fp_err
        else:
            canonical_fp = c_fp

    runtime_path = target.target_path
    entry_type = "missing"
    raw_link_target: Path | None = None
    resolved_link_target: Path | None = None
    link_points_to_canonical = False
    link_points_within_canonical = False
    runtime_fp: str | None = None
    target_lstat: Any = None

    if runtime_path.is_symlink():
        entry_type = "symlink"
        try:
            target_lstat = runtime_path.lstat()
            resolved_link_target = resolve_symlink_target(runtime_path)
            raw_val = os.readlink(runtime_path)
            raw_link_target = (
                runtime_path.parent / raw_val
                if not os.path.isabs(raw_val)
                else Path(raw_val)
            )
        except OSError:
            pass

        canonical_skills_root = (target.workspace_root / "skills").resolve(strict=False)
        link_points_within_canonical = False
        for cand in (resolved_link_target, raw_link_target):
            if cand:
                try:
                    if cand.resolve(strict=False).is_relative_to(canonical_skills_root):
                        link_points_within_canonical = True
                        break
                except Exception:
                    pass

        if canonical_path:
            expected_canon = canonical_path.resolve(strict=False)
            if (
                resolved_link_target
                and resolved_link_target.resolve(strict=False) == expected_canon
            ):
                link_points_to_canonical = True
            elif (
                raw_link_target
                and raw_link_target.resolve(strict=False) == expected_canon
            ):
                link_points_to_canonical = True
    elif runtime_path.exists():
        if runtime_path.is_dir():
            entry_type = "dir"
            try:
                target_lstat = runtime_path.lstat()
            except OSError:
                pass
            r_fp, _ = calculate_directory_fingerprint(runtime_path)
            runtime_fp = r_fp
        else:
            entry_type = "unsupported"
            try:
                target_lstat = runtime_path.lstat()
            except OSError:
                pass

    # Load host state record
    state_doc, state_err = load_project_skill_state(
        home, target.workspace_root, target.project_name, target.physical_checkout
    )
    state_record: SkillStateRecord | None = None
    state_revision: int = 0
    if state_doc:
        state_revision = state_doc.revision
        if target.skill_name in state_doc.records:
            state_record = state_doc.records[target.skill_name]

    is_tracked = False
    if entry_type == "dir":
        is_tracked = is_git_tracked(runtime_path, target.physical_checkout)

    observed = ObservedSkill(
        target=target,
        entry_type=entry_type,
        raw_link_target=raw_link_target,
        resolved_link_target=resolved_link_target,
        link_points_to_canonical=link_points_to_canonical,
        link_points_within_canonical=link_points_within_canonical,
        canonical_valid=canonical_valid,
        canonical_error=canonical_err,
        runtime_fingerprint=runtime_fp,
        canonical_fingerprint=canonical_fp,
        state_record=state_record,
        state_error=state_err,
        target_lstat=target_lstat,
        state_revision=state_revision,
        is_git_tracked=is_tracked,
    )

    desired = DesiredSkill(
        skill_name=target.skill_name,
        mode=desired_mode,
        canonical_path=canonical_path
        or (target.workspace_root / "skills" / target.skill_name),
        canonical_fingerprint=canonical_fp,
    )

    return observed, desired


def get_live_representation(path: Path) -> str:
    """Return the current filesystem entry representation: 'missing', 'link', 'copy', or 'unsupported'."""
    if path.is_symlink():
        return "link"
    if not path.exists():
        return "missing"
    if path.is_dir():
        return "copy"
    return "unsupported"


def _execution_error(
    error_message: str,
    *,
    failed_ops: tuple[SkillOperation, ...] = (),
    recovery_required: bool = False,
) -> SkillExecutionResult:
    return SkillExecutionResult(
        applied_ops=(),
        skipped_ops=(),
        failed_ops=failed_ops,
        rolled_back_ops=(),
        recovery_required=recovery_required,
        content_changes=0,
        state_only_changes=0,
        error_message=error_message,
    )


def _load_checkout_state_docs(
    plan: SkillPlan,
    home: Path,
    ops_by_checkout: dict[Path, list[SkillOperation]],
) -> tuple[
    dict[Path, ProjectSkillStateDocument | None],
    dict[Path, ProjectSkillStateDocument],
    SkillExecutionResult | None,
]:
    initial_raw_docs: dict[Path, ProjectSkillStateDocument | None] = {}
    initial_docs: dict[Path, ProjectSkillStateDocument] = {}
    for checkout_path in ops_by_checkout:
        doc, load_err = load_project_skill_state(
            home, plan.workspace_root, plan.project_name, checkout_path
        )
        if load_err:
            return (
                initial_raw_docs,
                initial_docs,
                _execution_error(
                    f"State loading error: {load_err}",
                    failed_ops=plan.operations,
                ),
            )
        initial_raw_docs[checkout_path] = doc
        if doc is None:
            doc = ProjectSkillStateDocument(
                version=1,
                revision=0,
                workspace_root=plan.workspace_root.as_posix(),
                project_name=plan.project_name,
                physical_checkout=checkout_path.as_posix(),
                records={},
            )
        initial_docs[checkout_path] = doc
    return initial_raw_docs, initial_docs, None


def _verify_config_cas(plan: SkillPlan) -> SkillExecutionResult | None:
    if plan.config_cas is None or plan.config_cas.is_noop:
        return None
    cas = plan.config_cas
    try:
        live_bytes = cas.config_path.read_bytes()
    except OSError as exc:
        return _execution_error(
            f"Failed to read project configuration for CAS verification: {exc}",
            failed_ops=plan.operations,
        )

    if normalize_file_bytes(live_bytes) != normalize_file_bytes(cas.pre_image_bytes):
        return _execution_error(
            f"Concurrent configuration modification detected in {cas.config_path}. "
            "Plan invalidated; please re-run.",
            failed_ops=plan.operations,
        )
    return None


def _representation_matches(expected_rep: str | None, live_rep: str) -> bool:
    if expected_rep == "missing" and live_rep == "missing":
        return True
    if expected_rep in ("link", "symlink") and live_rep in ("link", "symlink"):
        return True
    if expected_rep in ("copy", "dir") and live_rep in ("copy", "dir"):
        return True
    return expected_rep in ("unsupported", "file") and live_rep == "unsupported"


def _prevalidate_skill_operations(
    plan: SkillPlan,
    ops_by_checkout: dict[Path, list[SkillOperation]],
    initial_docs: dict[Path, ProjectSkillStateDocument],
) -> SkillExecutionResult | None:
    """Verify every planned operation's expected state and filesystem preconditions before writing."""
    for checkout_path, ops in ops_by_checkout.items():
        initial_checkout_revision = initial_docs[checkout_path].revision
        for op in ops:
            if op.action == "NOOP":
                continue

            if (
                op.expected_revision is not None
                and initial_checkout_revision != op.expected_revision
            ):
                return _execution_error(
                    f"State document changed since plan for skill '{op.target.skill_name}': "
                    f"expected revision {op.expected_revision}, "
                    f"found {initial_checkout_revision}. Plan invalidated; please re-run.",
                    failed_ops=(op,),
                )

            target = op.target
            canonical_source = plan.workspace_root / "skills" / target.skill_name
            live_rep = get_live_representation(target.target_path)
            expected_rep = op.expected_representation

            if not _representation_matches(expected_rep, live_rep):
                return _execution_error(
                    f"Target representation changed since plan for skill '{target.skill_name}': "
                    f"expected {expected_rep!r}, found {live_rep!r} at {target.target_path}. "
                    "Plan invalidated; please re-run to regenerate plan.",
                    failed_ops=(op,),
                )

            if expected_rep in ("link", "symlink"):
                canon_dest = get_physical_path(canonical_source)
                canon_root = get_physical_path(plan.workspace_root / "skills")
                link_dest_valid = False
                try:
                    resolved_target = get_physical_path(
                        resolve_symlink_target(target.target_path)
                    )
                    if resolved_target == canon_dest or resolved_target.is_relative_to(
                        canon_root
                    ):
                        link_dest_valid = True
                except Exception:
                    pass
                if not link_dest_valid:
                    return _execution_error(
                        f"Symbolic link destination changed since plan for skill '{target.skill_name}': "
                        f"{target.target_path} no longer points to canonical source. "
                        "Plan invalidated; please re-run to regenerate plan.",
                        failed_ops=(op,),
                    )

            if op.expected_fingerprint is not None:
                if live_rep != "copy":
                    return _execution_error(
                        f"Target entry for skill '{target.skill_name}' is no longer a directory. "
                        "Plan invalidated; please re-run.",
                        failed_ops=(op,),
                    )
                live_r_fp, live_r_err = calculate_directory_fingerprint(
                    target.target_path
                )
                if live_r_err or live_r_fp != op.expected_fingerprint:
                    return _execution_error(
                        f"Runtime content changed since plan for skill '{target.skill_name}': "
                        f"expected fingerprint {op.expected_fingerprint!r}, "
                        f"found {live_r_fp!r}. Plan invalidated; please re-run.",
                        failed_ops=(op,),
                    )

            if op.action == "CREATE" and op.desired_representation == "link":
                _, canon_err = validate_canonical_skill_source(
                    plan.workspace_root, target.skill_name
                )
                if canon_err is not None:
                    return _execution_error(
                        f"Canonical skill source invalid for '{target.skill_name}': {canon_err}",
                        failed_ops=(op,),
                    )
    return None


def _build_runtime_transaction_journal(
    plan: SkillPlan,
    plan_tx_id: str,
    ops_by_checkout: dict[Path, list[SkillOperation]],
    initial_raw_docs: dict[Path, ProjectSkillStateDocument | None],
) -> tuple[
    SkillTransactionJournal,
    dict[tuple[Path, str], tuple[Path, Path]],
    set[Path],
]:
    """Construct the pre-execution journal and staging path map for a SkillPlan."""
    journal_files: list[dict[str, Any]] = []
    if plan.config_cas is not None and not plan.config_cas.is_noop:
        cas = plan.config_cas
        journal_files.append(
            {
                "path": str(cas.config_path),
                "pre_image_base64": base64.b64encode(cas.pre_image_bytes).decode(
                    "ascii"
                ),
                "post_image_base64": base64.b64encode(cas.post_image_bytes).decode(
                    "ascii"
                ),
            }
        )

    journal_symlinks: list[dict[str, Any]] = []
    journal_recovery_dirs: list[dict[str, Any]] = []
    op_staging_dirs: dict[tuple[Path, str], tuple[Path, Path]] = {}
    active_tx_roots: set[Path] = set()

    for checkout_path, ops in ops_by_checkout.items():
        tx_checkout_root = checkout_path / ".agents" / ".aikito-tx" / plan_tx_id
        for op in ops:
            target = op.target
            canon_source = plan.workspace_root / "skills" / target.skill_name

            if op.action == "UNLINK":
                orig_link = (
                    str(resolve_symlink_target(target.target_path))
                    if target.target_path.is_symlink()
                    else None
                )
                journal_symlinks.append(
                    {
                        "target_path": str(target.target_path),
                        "pre_link": orig_link,
                        "post_link": None,
                    }
                )
            elif op.action == "CREATE" and op.desired_representation == "link":
                orig_link = (
                    str(resolve_symlink_target(target.target_path))
                    if target.target_path.is_symlink()
                    else None
                )
                journal_symlinks.append(
                    {
                        "target_path": str(target.target_path),
                        "pre_link": orig_link,
                        "post_link": str(canon_source),
                    }
                )
            elif (
                op.action in ("CREATE", "UPDATE")
                and op.desired_representation == "copy"
            ):
                staging_dir = tx_checkout_root / f"stage-{target.skill_name}"
                recovery_dir = tx_checkout_root / f"prev-{target.skill_name}"
                op_staging_dirs[(checkout_path, target.skill_name)] = (
                    staging_dir,
                    recovery_dir,
                )
                active_tx_roots.add(tx_checkout_root)
                target_had_entry = (
                    target.target_path.is_symlink() or target.target_path.exists()
                )
                journal_recovery_dirs.append(
                    {
                        "target_path": str(target.target_path),
                        "recovery_dir": str(recovery_dir) if target_had_entry else "",
                        "staging_dir": str(staging_dir),
                        "created": not target_had_entry,
                        "pre_fingerprint": op.expected_fingerprint,
                        "post_fingerprint": op.desired_fingerprint,
                    }
                )
            elif op.action == "UPDATE" and op.desired_representation == "link":
                recovery_dir = tx_checkout_root / f"prev-{target.skill_name}"
                op_staging_dirs[(checkout_path, target.skill_name)] = (
                    tx_checkout_root,
                    recovery_dir,
                )
                active_tx_roots.add(tx_checkout_root)
                target_had_entry = (
                    target.target_path.is_symlink() or target.target_path.exists()
                )
                journal_recovery_dirs.append(
                    {
                        "target_path": str(target.target_path),
                        "recovery_dir": str(recovery_dir) if target_had_entry else "",
                        "staging_dir": "",
                        "created": False,
                        "pre_fingerprint": op.expected_fingerprint,
                        "post_fingerprint": None,
                        "expected_symlink_target": str(canon_source),
                    }
                )

    journal_state_transitions: list[dict[str, Any]] = []
    for checkout_path in ops_by_checkout:
        raw_orig = initial_raw_docs[checkout_path]
        pre_revision = raw_orig.revision if raw_orig is not None else 0
        journal_state_transitions.append(
            {
                "binding_hash": get_binding_hash(
                    plan.workspace_root, plan.project_name, checkout_path
                ),
                "workspace_root": plan.workspace_root.as_posix(),
                "project_name": plan.project_name,
                "physical_checkout": checkout_path.as_posix(),
                "pre_doc": raw_orig.to_dict() if raw_orig is not None else None,
                "pre_revision": pre_revision,
                "post_docs": [],
            }
        )

    journal = SkillTransactionJournal(
        tx_id=plan_tx_id,
        kind="runtime_apply",
        phase="pending",
        workspace_root=plan.workspace_root.as_posix(),
        project_names=[plan.project_name],
        checkout_paths=[cp.as_posix() for cp in ops_by_checkout.keys()],
        affected_skills=list(
            {op.target.skill_name for op in plan.operations if op.target.skill_name}
        ),
        files=journal_files,
        recovery_dirs=journal_recovery_dirs,
        state_transitions=journal_state_transitions,
        symlinks=journal_symlinks,
    )
    return journal, op_staging_dirs, active_tx_roots


class _SkillPlanTxContext:
    """Mutable transaction state shared across single-operation handlers in execute_skill_plan."""

    def __init__(
        self,
        plan: SkillPlan,
        home: Path,
        journal: SkillTransactionJournal,
        ops_by_checkout: dict[Path, list[SkillOperation]],
        op_staging_dirs: dict[tuple[Path, str], tuple[Path, Path]],
        config_applied: bool,
    ) -> None:
        self.plan = plan
        self.home = home
        self.journal = journal
        self.ops_by_checkout = ops_by_checkout
        self.op_staging_dirs = op_staging_dirs
        self.config_applied = config_applied
        self.applied_ops: list[SkillOperation] = []
        self.skipped_ops: list[SkillOperation] = []
        self.content_changes = 0
        self.state_only_changes = 0

    def persist_state_post_image(
        self, checkout_path: Path, doc: ProjectSkillStateDocument
    ) -> str | None:
        anticipated = doc.to_dict()
        anticipated["revision"] = doc.revision + 1
        binding_hash = get_binding_hash(
            self.plan.workspace_root, self.plan.project_name, checkout_path
        )
        for transition in self.journal.state_transitions:
            if transition.get("binding_hash") == binding_hash:
                transition["post_docs"].append(anticipated)
                break
        _, error = write_transaction_journal(self.home, self.journal)
        return error

    def checkpoint_operation(
        self,
        op: SkillOperation,
        checkout_path: Path,
        doc: ProjectSkillStateDocument,
    ) -> str | None:
        target_path = str(op.target.target_path)
        self.journal.recovery_dirs = [
            entry
            for entry in self.journal.recovery_dirs
            if entry.get("target_path") != target_path
        ]
        self.journal.symlinks = [
            entry
            for entry in self.journal.symlinks
            if entry.get("target_path") != target_path
        ]
        binding_hash = get_binding_hash(
            self.plan.workspace_root, self.plan.project_name, checkout_path
        )
        for transition in self.journal.state_transitions:
            if transition.get("binding_hash") == binding_hash:
                transition["pre_doc"] = doc.to_dict() if doc.records else None
                transition["pre_revision"] = doc.revision
                transition["post_docs"] = []
                break
        if self.config_applied:
            for file_entry in self.journal.files:
                file_entry["pre_image_base64"] = file_entry.get("post_image_base64")
        _, error = write_transaction_journal(self.home, self.journal)
        return error

    def commit_state_record(
        self,
        op: SkillOperation,
        checkout_path: Path,
        doc: ProjectSkillStateDocument,
        prev_revision: int,
        journal_label: str,
        commit_label: str,
    ) -> SkillExecutionResult | None:
        journal_error = self.persist_state_post_image(checkout_path, doc)
        if journal_error:
            return self.rollback_current(op, f"{journal_label}: {journal_error}")
        state_ok, state_err = save_project_skill_state(
            self.home, doc, expected_revision=prev_revision
        )
        if not state_ok:
            return self.rollback_current(op, f"{commit_label}: {state_err}")
        return None

    def rollback_current(
        self, failed_op: SkillOperation, err_msg: str
    ) -> SkillExecutionResult:
        recovered, recovery_error = run_recovery_pass(
            self.home,
            affected_workspace=self.plan.workspace_root,
            affected_projects=[self.plan.project_name],
            affected_skills=[failed_op.target.skill_name],
            authorized_checkouts=list(self.ops_by_checkout),
        )
        recovery_required = not recovered
        if recovery_error:
            recovery_required = True
            err_msg = f"{err_msg}; recovery failed: {recovery_error}"
        return SkillExecutionResult(
            applied_ops=tuple(self.applied_ops),
            skipped_ops=tuple(self.skipped_ops),
            failed_ops=() if failed_op in self.applied_ops else (failed_op,),
            rolled_back_ops=(),
            recovery_required=recovery_required,
            content_changes=self.content_changes,
            state_only_changes=self.state_only_changes,
            error_message=err_msg,
        )


def _apply_noop_or_skip_op(
    ctx: _SkillPlanTxContext, checkout_path: Path, op: SkillOperation
) -> None:
    target = op.target
    if (
        op.action == "NOOP"
        and target.target_path.is_symlink()
        and is_git_repository(checkout_path)
    ):
        if not add_git_exclude_entries(
            checkout_path, [f".agents/skills/{target.skill_name}"]
        ):
            print(
                f"[WARN] Failed to update git info/exclude in {checkout_path}",
                file=sys.stderr,
            )
    elif (
        op.action == "NOOP"
        and target.target_path.is_dir()
        and not target.target_path.is_symlink()
        and is_git_repository(checkout_path)
    ):
        remove_git_exclude_entries(
            checkout_path, [f".agents/skills/{target.skill_name}"]
        )
    ctx.skipped_ops.append(op)


def _apply_unlink_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
) -> SkillExecutionResult | None:
    target = op.target
    try:
        if target.target_path.is_symlink():
            target.target_path.unlink()
    except OSError as exc:
        return ctx.rollback_current(op, f"Failed to unlink {target.target_path}: {exc}")
    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op, f"Failed to checkpoint unlink: {checkpoint_error}"
        )
    ctx.content_changes += 1
    ctx.applied_ops.append(op)
    return None


def _apply_create_link_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
    canonical_source: Path,
) -> SkillExecutionResult | None:
    target = op.target
    require_symlink_support()
    _, canon_err = validate_canonical_skill_source(
        ctx.plan.workspace_root, target.skill_name
    )
    if canon_err is not None:
        return ctx.rollback_current(
            op,
            f"Canonical skill source invalid for '{target.skill_name}': {canon_err}",
        )
    target.target_path.parent.mkdir(parents=True, exist_ok=True)
    if not safe_symlink(canonical_source, target.target_path):
        return ctx.rollback_current(
            op, f"Failed to create symlink for {target.skill_name}"
        )
    if is_git_repository(checkout_path) and not add_git_exclude_entries(
        checkout_path, [f".agents/skills/{target.skill_name}"]
    ):
        print(
            f"[WARN] Failed to update git info/exclude in {checkout_path}",
            file=sys.stderr,
        )
    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op, f"Failed to checkpoint symlink creation: {checkpoint_error}"
        )
    ctx.content_changes += 1
    ctx.applied_ops.append(op)
    return None


def _apply_copy_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
    canonical_source: Path,
) -> SkillExecutionResult | None:
    target = op.target
    staging_dir, recovery_dir = ctx.op_staging_dirs[(checkout_path, target.skill_name)]
    try:
        staging_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            canonical_source,
            staging_dir,
            ignore=shutil.ignore_patterns(SKILL_EXECUTABLE_METADATA),
        )
    except Exception as exc:
        return ctx.rollback_current(
            op, f"Failed to stage copy for skill '{target.skill_name}': {exc}"
        )

    stage_fp, stage_err = calculate_directory_fingerprint(staging_dir)
    canon_fp, canon_err = calculate_directory_fingerprint(canonical_source)
    if (
        stage_err
        or canon_err
        or stage_fp != op.desired_fingerprint
        or canon_fp != op.desired_fingerprint
    ):
        return ctx.rollback_current(
            op,
            f"Secondary canonical verification failed for skill '{target.skill_name}'. "
            "Source changed during staging; apply aborted.",
        )

    prev_revision = doc.revision
    target_had_entry = target.target_path.is_symlink() or target.target_path.exists()
    try:
        if target_had_entry:
            target.target_path.replace(recovery_dir)
        target.target_path.parent.mkdir(parents=True, exist_ok=True)
        staging_dir.replace(target.target_path)
    except Exception as exc:
        return ctx.rollback_current(
            op, f"Failed to replace target for skill '{target.skill_name}': {exc}"
        )

    if is_git_repository(checkout_path):
        remove_git_exclude_entries(
            checkout_path, [f".agents/skills/{target.skill_name}"]
        )

    doc.records[target.skill_name] = SkillStateRecord(
        skill_name=target.skill_name,
        representation="copy",
        lifecycle=op.next_state_lifecycle or "active",
        baseline_fingerprint=op.desired_fingerprint or canon_fp or "",
        baseline_origin=op.next_baseline_origin or "write",
        last_observed_selected=True,
    )
    err = ctx.commit_state_record(
        op,
        checkout_path,
        doc,
        prev_revision,
        f"Failed to journal state for skill '{target.skill_name}'",
        f"Failed to commit state for skill '{target.skill_name}'",
    )
    if err is not None:
        return err

    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op, f"Failed to checkpoint skill '{target.skill_name}': {checkpoint_error}"
        )
    ctx.content_changes += 1
    ctx.applied_ops.append(op)
    return None


def _apply_state_activation_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
) -> SkillExecutionResult | None:
    target = op.target
    prev_revision = doc.revision
    doc.records[target.skill_name] = SkillStateRecord(
        skill_name=target.skill_name,
        representation="copy",
        lifecycle="active",
        baseline_fingerprint=op.desired_fingerprint or "",
        baseline_origin=op.next_baseline_origin or "reconcile",
        last_observed_selected=True,
    )
    err = ctx.commit_state_record(
        op,
        checkout_path,
        doc,
        prev_revision,
        f"Failed to journal state transition for '{target.skill_name}'",
        f"Failed to commit state transition for '{target.skill_name}'",
    )
    if err is not None:
        return err
    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op,
            f"Failed to checkpoint state transition for '{target.skill_name}': {checkpoint_error}",
        )
    ctx.state_only_changes += 1
    ctx.applied_ops.append(op)
    return None


def _apply_state_deactivation_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
) -> SkillExecutionResult | None:
    target = op.target
    if target.skill_name in doc.records:
        old = doc.records[target.skill_name]
        prev_revision = doc.revision
        doc.records[target.skill_name] = SkillStateRecord(
            skill_name=target.skill_name,
            representation=old.representation,
            lifecycle="inactive",
            baseline_fingerprint=old.baseline_fingerprint,
            baseline_origin=old.baseline_origin,
            last_observed_selected=False,
        )
        err = ctx.commit_state_record(
            op,
            checkout_path,
            doc,
            prev_revision,
            f"Failed to journal state deactivation for '{target.skill_name}'",
            f"Failed to commit state deactivation for '{target.skill_name}'",
        )
        if err is not None:
            return err
        ctx.state_only_changes += 1
    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op,
            f"Failed to checkpoint state deactivation for '{target.skill_name}': {checkpoint_error}",
        )
    ctx.applied_ops.append(op)
    return None


def _apply_copy_to_link_op(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
    canonical_source: Path,
) -> SkillExecutionResult | None:
    target = op.target
    _, recovery_dir = ctx.op_staging_dirs[(checkout_path, target.skill_name)]
    try:
        recovery_dir.parent.mkdir(parents=True, exist_ok=True)
        if target.target_path.exists() or target.target_path.is_symlink():
            target.target_path.replace(recovery_dir)
        target.target_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return ctx.rollback_current(
            op, f"Failed to stage copy for mode switch '{target.skill_name}': {exc}"
        )

    require_symlink_support()
    if not safe_symlink(canonical_source, target.target_path):
        return ctx.rollback_current(
            op,
            f"Failed to create symlink during copy→link switch for '{target.skill_name}'",
        )
    if is_git_repository(checkout_path) and not add_git_exclude_entries(
        checkout_path, [f".agents/skills/{target.skill_name}"]
    ):
        print(
            f"[WARN] Failed to update git info/exclude in {checkout_path}",
            file=sys.stderr,
        )

    if target.skill_name in doc.records:
        old = doc.records[target.skill_name]
        prev_revision = doc.revision
        doc.records[target.skill_name] = SkillStateRecord(
            skill_name=target.skill_name,
            representation="copy",
            lifecycle="inactive",
            baseline_fingerprint=old.baseline_fingerprint,
            baseline_origin=old.baseline_origin,
            last_observed_selected=False,
        )
        err = ctx.commit_state_record(
            op,
            checkout_path,
            doc,
            prev_revision,
            f"Failed to journal copy→link state for '{target.skill_name}'",
            f"Failed to commit state after copy→link switch for '{target.skill_name}'",
        )
        if err is not None:
            return err

    checkpoint_error = ctx.checkpoint_operation(op, checkout_path, doc)
    if checkpoint_error:
        return ctx.rollback_current(
            op,
            f"Failed to checkpoint copy→link switch for '{target.skill_name}': {checkpoint_error}",
        )
    ctx.content_changes += 1
    ctx.applied_ops.append(op)
    return None


def _execute_single_skill_operation(
    ctx: _SkillPlanTxContext,
    checkout_path: Path,
    doc: ProjectSkillStateDocument,
    op: SkillOperation,
) -> SkillExecutionResult | None:
    canonical_source = ctx.plan.workspace_root / "skills" / op.target.skill_name
    if op.action in ("NOOP", "SKIP"):
        _apply_noop_or_skip_op(ctx, checkout_path, op)
        return None
    if op.action == "UNLINK":
        return _apply_unlink_op(ctx, checkout_path, doc, op)
    if op.action == "CREATE" and op.desired_representation == "link":
        return _apply_create_link_op(ctx, checkout_path, doc, op, canonical_source)
    if op.action in ("CREATE", "UPDATE") and op.desired_representation == "copy":
        return _apply_copy_op(ctx, checkout_path, doc, op, canonical_source)
    if op.action in ("RECONCILE_STATE", "CLAIM_STATE", "REACTIVATE_STATE"):
        return _apply_state_activation_op(ctx, checkout_path, doc, op)
    if op.action == "DEACTIVATE_STATE":
        return _apply_state_deactivation_op(ctx, checkout_path, doc, op)
    if op.action == "UPDATE" and op.desired_representation == "link":
        return _apply_copy_to_link_op(ctx, checkout_path, doc, op, canonical_source)
    return None


def _finalize_skill_transaction(
    ctx: _SkillPlanTxContext,
    plan_tx_id: str,
    active_tx_roots: set[Path],
) -> SkillExecutionResult:
    """Run two-phase commit finalization and staging directory cleanup."""
    ctx.journal.phase = "committed"
    _, commit_err = write_transaction_journal(ctx.home, ctx.journal)
    if commit_err:
        fallback_op = (
            ctx.plan.operations[-1]
            if ctx.plan.operations
            else SkillOperation(
                action="NOOP",
                rule_id="INV-TR-00",
                target=SkillTarget(
                    ctx.plan.workspace_root,
                    "ws",
                    ctx.plan.project_name,
                    ctx.plan.workspace_root,
                    "",
                    Path(""),
                ),
                reason="commit failed",
            )
        )
        return ctx.rollback_current(
            fallback_op, f"Failed to mark transaction committed: {commit_err}"
        )

    cleanup_errors: list[str] = []
    for tx_root in active_tx_roots:
        if tx_root.exists():
            try:
                shutil.rmtree(tx_root)
            except Exception as exc:
                cleanup_errors.append(f"{tx_root}: {exc}")

    if cleanup_errors:
        error_msg = (
            f"Committed transaction {plan_tx_id} directory cleanup failed: "
            f"{'; '.join(cleanup_errors)}. Journal retained for recovery."
        )
        return SkillExecutionResult(
            applied_ops=tuple(ctx.applied_ops),
            skipped_ops=tuple(ctx.skipped_ops),
            failed_ops=(),
            rolled_back_ops=(),
            recovery_required=True,
            content_changes=ctx.content_changes,
            state_only_changes=ctx.state_only_changes,
            error_message=error_msg,
        )

    delete_transaction_journal(ctx.home, plan_tx_id)
    return SkillExecutionResult(
        applied_ops=tuple(ctx.applied_ops),
        skipped_ops=tuple(ctx.skipped_ops),
        failed_ops=(),
        rolled_back_ops=(),
        recovery_required=False,
        content_changes=ctx.content_changes,
        state_only_changes=ctx.state_only_changes,
    )


def execute_skill_plan(
    plan: SkillPlan,
    home: Path,
    *,
    dry_run: bool = False,
) -> SkillExecutionResult:
    """Apply a SkillPlan under the global WorkspaceWriterLock."""
    if not plan.can_apply:
        return _execution_error(
            "Plan contains authorization or preflight errors; cannot apply.",
            failed_ops=plan.operations,
        )

    # Dry-run does not acquire locks or modify state
    if dry_run:
        content_changes = sum(
            1 for op in plan.operations if op.action in ("CREATE", "UPDATE", "UNLINK")
        )
        state_only_changes = sum(
            1
            for op in plan.operations
            if op.action in ("RECONCILE_STATE", "CLAIM_STATE", "REACTIVATE_STATE")
        )
        return SkillExecutionResult(
            applied_ops=plan.operations,
            skipped_ops=(),
            failed_ops=(),
            rolled_back_ops=(),
            recovery_required=False,
            content_changes=content_changes,
            state_only_changes=state_only_changes,
        )

    with WorkspaceWriterLock(home):
        # 1. Recovery pass
        rec_needed, rec_msg = run_recovery_pass(
            home,
            plan.workspace_root,
            affected_projects=[plan.project_name],
            affected_skills=[op.target.skill_name for op in plan.operations],
        )
        if rec_needed:
            return _execution_error(
                f"Pending transaction recovered: {rec_msg}. Please re-run command.",
                recovery_required=True,
            )
        if rec_msg is not None:
            return _execution_error(
                f"Recovery failed: {rec_msg}",
                recovery_required=True,
            )

        # 2. Group operations by physical checkout and pre-load state documents
        ops_by_checkout: dict[Path, list[SkillOperation]] = {}
        for op in plan.operations:
            ops_by_checkout.setdefault(op.target.physical_checkout, []).append(op)

        initial_raw_docs, initial_docs, load_result = _load_checkout_state_docs(
            plan, home, ops_by_checkout
        )
        if load_result is not None:
            return load_result

        # 3. CAS verification of candidate path
        cas_result = _verify_config_cas(plan)
        if cas_result is not None:
            return cas_result

        # 4. Pre-validate all operations across all checkouts before mutating anything
        preval_result = _prevalidate_skill_operations(
            plan, ops_by_checkout, initial_docs
        )
        if preval_result is not None:
            return preval_result

        if all(op.action == "NOOP" for op in plan.operations) and (
            plan.config_cas is None or plan.config_cas.is_noop
        ):
            return SkillExecutionResult(
                applied_ops=(),
                skipped_ops=plan.operations,
                failed_ops=(),
                rolled_back_ops=(),
                recovery_required=False,
                content_changes=0,
                state_only_changes=0,
            )

        # 5. Persist pre-execution journal and apply config CAS
        plan_tx_id = uuid.uuid4().hex
        journal, op_staging_dirs, active_tx_roots = _build_runtime_transaction_journal(
            plan, plan_tx_id, ops_by_checkout, initial_raw_docs
        )
        _, j_err = write_transaction_journal(home, journal)
        if j_err:
            return _execution_error(
                f"Cannot persist transaction journal: {j_err}",
                failed_ops=plan.operations,
            )

        config_applied = False
        if plan.config_cas is not None and not plan.config_cas.is_noop:
            cas = plan.config_cas
            tmp_config = cas.config_path.with_name(f".{cas.config_path.name}.cas_tmp")
            try:
                tmp_config.write_bytes(cas.post_image_bytes)
                os.replace(tmp_config, cas.config_path)
                config_applied = True
            except OSError as exc:
                if tmp_config.exists():
                    tmp_config.unlink()
                delete_transaction_journal(home, plan_tx_id)
                return _execution_error(
                    f"Failed to atomically register candidate path: {exc}",
                    failed_ops=plan.operations,
                )

        # 6. Execute each operation with journal checkpointing & rollback
        ctx = _SkillPlanTxContext(
            plan=plan,
            home=home,
            journal=journal,
            ops_by_checkout=ops_by_checkout,
            op_staging_dirs=op_staging_dirs,
            config_applied=config_applied,
        )
        working_docs = {cp: copy.deepcopy(d) for cp, d in initial_docs.items()}

        for checkout_path, ops in ops_by_checkout.items():
            doc = working_docs[checkout_path]
            for op in ops:
                err_result = _execute_single_skill_operation(
                    ctx, checkout_path, doc, op
                )
                if err_result is not None:
                    return err_result

        return _finalize_skill_transaction(ctx, plan_tx_id, active_tx_roots)


def execute_selection_transaction(
    home: Path,
    workspace_root: Path,
    project_names: Sequence[str],
    file_updates: Sequence[
        tuple[Path, str, str]
    ],  # (file_path, pre_content, post_content)
    skills_toml_update: tuple[Path, str, str] | None = None,
    canonical_backup_update: tuple[Path, Path]
    | None = None,  # (canonical_dir, backup_dir)
    deactivate_skills: Sequence[str] | None = None,
    write_fn: Any = None,
) -> tuple[bool, str | None]:
    """Perform atomic selection mutation covering configs, canonical staged backup, and local states."""
    if write_fn is None:

        def default_write(path: Path, content: str, encoding: str = "utf-8") -> None:
            path.write_text(content, encoding=encoding)

        write_fn = default_write

    with WorkspaceWriterLock(home):
        # 1. Recovery pass — abort on unrecoverable corrupted journal
        rec_ok, rec_msg = run_recovery_pass(
            home,
            affected_workspace=workspace_root,
            affected_projects=project_names,
            affected_skills=deactivate_skills,
        )
        if rec_ok is False and rec_msg:
            # run_recovery_pass returns (False, error_msg) only for hard errors
            return False, f"Pre-transaction recovery failed: {rec_msg}"
        if rec_ok:
            return (
                False,
                f"Pending transaction recovered: {rec_msg}. Please re-run command.",
            )

        # CAS verification: verify all files match expected pre-image before modifying anything or writing journal
        for f_path, pre_text, _ in file_updates:
            if f_path.is_file():
                current = f_path.read_text(encoding="utf-8")
                if current.replace("\r\n", "\n") != pre_text.replace("\r\n", "\n"):
                    return (
                        False,
                        f"Concurrent modification detected in {f_path}: pre-image mismatch",
                    )
            else:
                if pre_text != "":
                    return (
                        False,
                        f"Expected existing file at {f_path} matching pre-image, but file does not exist",
                    )

        if skills_toml_update:
            s_path, s_pre, _ = skills_toml_update
            if s_path.is_file():
                current = s_path.read_text(encoding="utf-8")
                if current.replace("\r\n", "\n") != s_pre.replace("\r\n", "\n"):
                    return (
                        False,
                        f"Concurrent modification detected in {s_path}: pre-image mismatch",
                    )
            else:
                if s_pre != "":
                    return (
                        False,
                        f"Expected existing file at {s_path} matching pre-image, but file does not exist",
                    )

        tx_id = uuid.uuid4().hex
        journal_files: list[dict[str, Any]] = []

        for f_path, pre_text, post_text in file_updates:
            journal_files.append(
                {
                    "path": str(f_path),
                    "pre_image_base64": base64.b64encode(
                        pre_text.encode("utf-8")
                    ).decode("ascii"),
                    "post_image_base64": base64.b64encode(
                        post_text.encode("utf-8")
                    ).decode("ascii"),
                }
            )

        if skills_toml_update:
            s_path, s_pre, s_post = skills_toml_update
            journal_files.append(
                {
                    "path": str(s_path),
                    "pre_image_base64": base64.b64encode(s_pre.encode("utf-8")).decode(
                        "ascii"
                    ),
                    "post_image_base64": base64.b64encode(
                        s_post.encode("utf-8")
                    ).decode("ascii"),
                }
            )

        recovery_dirs: list[dict[str, str]] = []
        canon_dir: Path | None = None
        backup_dir: Path | None = None
        if canonical_backup_update:
            canon_dir, _ = canonical_backup_update
            backup_dir = workspace_root / ".aikito-tx" / tx_id / "canonical_backup"
            canonical_fingerprint, fingerprint_error = calculate_directory_fingerprint(
                canon_dir
            )
            if fingerprint_error:
                return (
                    False,
                    f"Cannot snapshot canonical skill for rollback: {fingerprint_error}",
                )
            recovery_dirs.append(
                {
                    "target_path": str(canon_dir),
                    "recovery_dir": str(backup_dir),
                    "staging_dir": "",
                    "pre_fingerprint": canonical_fingerprint or "",
                    "post_fingerprint": None,
                }
            )

        # Snapshot current state records for journal rollback entries
        tx_checkouts: set[Path] = set()
        state_transitions: list[dict[str, Any]] = []
        if deactivate_skills:
            for proj in project_names:
                proj_dir = workspace_root / "projects" / proj
                agent_toml = proj_dir / "agent.toml"
                if agent_toml.is_file():
                    try:
                        cfg = tomllib.loads(agent_toml.read_text(encoding="utf-8"))
                        binding = resolve_project_binding(cfg, home)
                        for entry in binding.entries:
                            co_path = get_physical_path(entry.resolved_path)
                            tx_checkouts.add(co_path)
                            doc, load_err = load_project_skill_state(
                                home, workspace_root, proj, co_path
                            )
                            if load_err:
                                return (
                                    False,
                                    f"Cannot load state for pre-image snapshot: {load_err}",
                                )
                            b_hash = get_binding_hash(workspace_root, proj, co_path)
                            pre_revision = doc.revision if doc else 0
                            post_docs: list[dict[str, Any]] = []
                            if doc is not None:
                                anticipated = copy.deepcopy(doc)
                                for skill_name in deactivate_skills:
                                    if skill_name in anticipated.records:
                                        old = anticipated.records[skill_name]
                                        anticipated.records[skill_name] = (
                                            SkillStateRecord(
                                                skill_name=skill_name,
                                                representation=old.representation,
                                                lifecycle="inactive",
                                                baseline_fingerprint=old.baseline_fingerprint,
                                                baseline_origin=old.baseline_origin,
                                                last_observed_selected=False,
                                            )
                                        )
                                anticipated.revision += 1
                                post_docs.append(anticipated.to_dict())
                            state_transitions.append(
                                {
                                    "binding_hash": b_hash,
                                    "workspace_root": workspace_root.as_posix(),
                                    "project_name": proj,
                                    "physical_checkout": co_path.as_posix(),
                                    "pre_doc": doc.to_dict() if doc else None,
                                    "pre_revision": pre_revision,
                                    "post_docs": post_docs,
                                }
                            )
                    except Exception as exc:
                        return False, f"Failed to snapshot state for rollback: {exc}"

        checkout_paths_list = [cp.as_posix() for cp in sorted(tx_checkouts, key=str)]

        journal = SkillTransactionJournal(
            tx_id=tx_id,
            kind="selection_mutation",
            phase="pending",
            workspace_root=workspace_root.as_posix(),
            project_names=list(project_names),
            checkout_paths=checkout_paths_list,
            affected_skills=list(deactivate_skills) if deactivate_skills else [],
            files=journal_files,
            recovery_dirs=recovery_dirs,
            state_transitions=state_transitions,
        )
        j_path, j_err = write_transaction_journal(home, journal)
        if j_err:
            return False, f"Cannot persist transaction journal: {j_err}"

        canonical_staged = False
        try:
            # 1. Stage canonical directory if requested
            if canon_dir and backup_dir and canon_dir.exists():
                backup_dir.parent.mkdir(parents=True, exist_ok=True)
                canon_dir.replace(backup_dir)
                canonical_staged = True

            # 2. Apply file updates
            for f_path, _, post_text in file_updates:
                write_fn(f_path, post_text, encoding="utf-8")

            if skills_toml_update:
                s_path, _, s_post = skills_toml_update
                write_fn(s_path, s_post, encoding="utf-8")

            # 3. Apply state deactivations — propagate failures instead of swallowing
            if deactivate_skills:
                for proj in project_names:
                    proj_dir = workspace_root / "projects" / proj
                    agent_toml = proj_dir / "agent.toml"
                    if agent_toml.is_file():
                        cfg = tomllib.loads(agent_toml.read_text(encoding="utf-8"))
                        binding = resolve_project_binding(cfg, home)
                        for entry in binding.entries:
                            co_path = get_physical_path(entry.resolved_path)
                            doc, load_err = load_project_skill_state(
                                home, workspace_root, proj, co_path
                            )
                            if load_err:
                                raise RuntimeError(
                                    f"State load failed during deactivation: {load_err}"
                                )
                            if doc:
                                for skill_name in deactivate_skills:
                                    if skill_name in doc.records:
                                        old = doc.records[skill_name]
                                        doc.records[skill_name] = SkillStateRecord(
                                            skill_name=skill_name,
                                            representation=old.representation,
                                            lifecycle="inactive",
                                            baseline_fingerprint=old.baseline_fingerprint,
                                            baseline_origin=old.baseline_origin,
                                            last_observed_selected=False,
                                        )
                                state_ok, state_save_err = save_project_skill_state(
                                    home, doc
                                )
                                if not state_ok:
                                    raise RuntimeError(
                                        f"State save failed during deactivation: {state_save_err}"
                                    )

            # 4. Mark committed before cleaning up backup
            committed_journal = SkillTransactionJournal(
                tx_id=tx_id,
                kind="selection_mutation",
                phase="committed",
                workspace_root=workspace_root.as_posix(),
                project_names=list(project_names),
                checkout_paths=checkout_paths_list,
                affected_skills=list(deactivate_skills) if deactivate_skills else [],
                files=journal_files,
                recovery_dirs=recovery_dirs,
                state_transitions=state_transitions,
            )
            _, commit_err = write_transaction_journal(home, committed_journal)
            if commit_err:
                raise RuntimeError(f"Cannot mark transaction committed: {commit_err}")

            cleanup_errors: list[str] = []
            if canonical_staged and backup_dir and backup_dir.exists():
                try:
                    shutil.rmtree(backup_dir)
                except Exception as exc:
                    cleanup_errors.append(f"backup dir {backup_dir}: {exc}")

            ws_tx_dir = workspace_root / ".aikito-tx" / tx_id
            if ws_tx_dir.is_dir():
                try:
                    shutil.rmtree(ws_tx_dir)
                except Exception as exc:
                    cleanup_errors.append(f"tx dir {ws_tx_dir}: {exc}")

            if cleanup_errors:
                return (
                    False,
                    f"Committed selection transaction cleanup failed: {'; '.join(cleanup_errors)}. Journal retained for recovery.",
                )

            delete_transaction_journal(home, tx_id)
            return True, None
        except Exception as exc:
            recovered, recovery_error = run_recovery_pass(
                home,
                affected_workspace=workspace_root,
                affected_projects=project_names,
                affected_skills=deactivate_skills,
            )
            message = str(exc)
            if not recovered:
                message += f"; rollback incomplete: {recovery_error or 'pending journal retained'}"
            return False, message


def replace_canonical_skill_from_project(source_dir: Path, canonical_dir: Path) -> None:
    """Atomically replace canonical workspace skill directory from project copy."""
    ignored = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".DS_Store")
    atomic_replace_directory(source_dir, canonical_dir, ignore=ignored)
