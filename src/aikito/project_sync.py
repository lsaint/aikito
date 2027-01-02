"""Project synchronization orchestration, preflight validation, and batch execution.

Coordinates target resolution, granular SkillPlan evaluation, explicit path CAS binding,
and backward-compatible project instructions/memory synchronization.
"""

from __future__ import annotations

import hashlib
import sys
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agents import is_outdated_claude_code_config
from .compat import (
    _atomic_write_text,
    check_case_collision,
    is_reparse_point,
    safe_relative_path,
)
from .conflict import collect_resource_conflicts
from .diagnostics import Finding
from .diff import filter_drift_diffs, render_drift_diffs
from .init import project_sync_validation_error
from .instructions import (
    InstructionExecutionResult,
    InstructionPlan,
    build_project_instruction_batch,
    ensure_global_overlay_guidance,
    execute_instruction_plan,
    plan_instructions,
)
from .memory_runtime import (
    MemoryExecutionResult,
    MemoryPlan,
    build_project_memory_batch,
    execute_memory_plan,
    plan_project_memory,
)
from .plan_observation import (
    PlanObservation,
    combine_observations,
    safe_observe_plan,
)
from .project import collect_project_skill_diffs
from .project_approval import approve_checkouts
from .project_config import (
    add_candidate_path,
    project_sync_trigger,
    resolve_project_binding,
)
from .skill_plan import (
    CandidatePathCAS,
    DesiredSkill,
    ObservedSkill,
    SkillOperation,
    SkillPlan,
    SkillTarget,
    build_skill_plan,
    plan_single_skill,
)
from .skill_runtime import (
    SkillExecutionResult,
    execute_skill_plan,
    inspect_skill_target,
    replace_canonical_skill_from_project,
)
from .skill_state import load_project_skill_state
from .toml_edit import update_skills_in_toml
from .writer_lock import WorkspaceWriterLock

ON_DRIFT_POLICIES: tuple[str, ...] = ("fail", "ask", "workspace", "project", "detach")
COPIED_SKILL_DRIFT_RULES: frozenset[str] = frozenset(
    {"INV-TR-09", "INV-TR-12", "INV-TR-19"}
)


@dataclass(frozen=True)
class ProjectSyncBatch:
    """Complete preflight batch result for one project synchronization request."""

    workspace_root: Path
    project_name: str
    active_checkouts: tuple[Path, ...]
    offline_checkouts: tuple[Path, ...]
    skill_plan: SkillPlan
    preflight_findings: tuple[str, ...]
    can_apply: bool
    config_cas: CandidatePathCAS | None = None
    instruction_plan: InstructionPlan | None = None
    memory_plan: MemoryPlan | None = None

    def observe(self) -> PlanObservation:
        """Project batch and child plans into a PlanObservation with single-source diagnostic ownership."""
        children: list[PlanObservation] = []
        s_obs = safe_observe_plan(self.skill_plan)
        if s_obs is not None:
            children.append(s_obs)
        if self.instruction_plan is not None:
            i_obs = safe_observe_plan(self.instruction_plan)
            if i_obs is not None:
                children.append(i_obs)
        if self.memory_plan is not None:
            m_obs = safe_observe_plan(self.memory_plan)
            if m_obs is not None:
                children.append(m_obs)

        project_findings: list[Finding] = []
        for text in self.preflight_findings:
            if text:
                project_findings.append(
                    Finding(
                        status="ERROR",
                        code="PREFLIGHT_ERROR",
                        message=text,
                        resource=self.project_name,
                    )
                )

        return combine_observations(
            children,
            additional_findings=tuple(project_findings),
            can_apply=self.can_apply,
        )


@dataclass(frozen=True)
class ProjectSyncExecutionResult:
    """Segmented execution outcome for a project sync batch."""

    skill_result: SkillExecutionResult
    instruction_result: InstructionExecutionResult | None = None
    memory_result: MemoryExecutionResult | None = None
    error_message: str | None = None

    @property
    def is_success(self) -> bool:
        return (
            self.skill_result.is_success
            and (self.instruction_result is None or self.instruction_result.success)
            and (self.memory_result is None or self.memory_result.success)
            and self.error_message is None
        )

    @property
    def applied_ops(self) -> tuple[SkillOperation, ...]:
        return self.skill_result.applied_ops

    @property
    def skipped_ops(self) -> tuple[SkillOperation, ...]:
        return self.skill_result.skipped_ops

    @property
    def failed_ops(self) -> tuple[SkillOperation, ...]:
        return self.skill_result.failed_ops

    @property
    def rolled_back_ops(self) -> tuple[SkillOperation, ...]:
        return self.skill_result.rolled_back_ops

    @property
    def recovery_required(self) -> bool:
        return self.skill_result.recovery_required

    @property
    def content_changes(self) -> int:
        return self.skill_result.content_changes

    @property
    def state_only_changes(self) -> int:
        return self.skill_result.state_only_changes


def build_project_sync_batch(
    workspace_root: Path,
    home: Path,
    project_name: str,
    data: Mapping[str, Any],
    *,
    explicit_path: Path | None = None,
    force: bool = False,
    force_skills: set[str] | frozenset[str] | None = None,
    register_explicit_path: bool = True,
) -> ProjectSyncBatch:
    """Evaluate preflight checks and construct a deterministic ProjectSyncBatch.

    *register_explicit_path* controls whether a CandidatePathCAS entry is built to
    write the explicit path into agent.toml.  Set to False when the caller must not
    persistently register the path (e.g. Project.prepare() which honors INV-API-05).
    """
    binding = resolve_project_binding(dict(data), home)
    active_checkouts: list[Path] = []
    offline_checkouts: list[Path] = [e.resolved_path for e in binding.offline_entries]

    if explicit_path is not None:
        active_checkouts = [explicit_path]
    else:
        active_checkouts = [e.resolved_path for e in binding.active_entries]

    errors: list[str] = []
    try:
        project_sync_trigger(data)
    except ValueError as exc:
        errors.append(str(exc))
    for checkout in active_checkouts:
        v_err = project_sync_validation_error(
            workspace_root, project_name, checkout, home
        )
        if v_err and v_err not in errors:
            errors.append(v_err)

    skills = [str(s) for s in data.get("skills", [])]
    memory_files = [str(m) for m in data.get("memory", [])]
    sync_mode = str(data.get("sync_mode", "link")).lower()

    # Preflight memory sources and git conflict markers
    proj_mem_source = workspace_root / "projects" / project_name / "memory"
    if not proj_mem_source.exists():
        proj_mem_source = workspace_root / "memory" / project_name

    for skill_name in skills:
        skill_source = workspace_root / "skills" / skill_name
        if not skill_source.is_dir():
            errors.append(f"Project skill source does not exist: {skill_source}")

    resource_paths: list[Path] = []
    agent_toml = workspace_root / "projects" / project_name / "agent.toml"
    if agent_toml.is_file():
        resource_paths.append(agent_toml)
    project_instructions = workspace_root / "projects" / project_name / "AGENTS.md"
    if project_instructions.is_file():
        resource_paths.append(project_instructions)
    for skill_name in skills:
        skill_dir = workspace_root / "skills" / skill_name
        if skill_dir.is_dir():
            resource_paths.append(skill_dir)
    if proj_mem_source.is_dir():
        notes_dir = proj_mem_source / "notes"
        if notes_dir.is_dir():
            resource_paths.append(notes_dir)
    for mem_file in memory_files:
        mem_p = workspace_root / "memory" / mem_file
        if mem_p.exists():
            resource_paths.append(mem_p)

    errors.extend(collect_resource_conflicts(resource_paths, home))

    # CAS registration planning for explicit path (only when persistence is permitted)
    config_cas: CandidatePathCAS | None = None
    if explicit_path is not None and register_explicit_path and agent_toml.is_file():
        try:
            pre_bytes = agent_toml.read_bytes()
            pre_hash = hashlib.sha256(pre_bytes).hexdigest()
            raw_to_append = safe_relative_path(explicit_path, home)
            # Check if explicit path is already covered in config
            already_configured = False
            for entry in binding.entries:
                if entry.resolved_path.resolve(strict=False) == explicit_path.resolve(
                    strict=False
                ):
                    already_configured = True
                    break

            if already_configured:
                config_cas = CandidatePathCAS(
                    config_path=agent_toml,
                    pre_image_bytes=pre_bytes,
                    pre_image_hash=pre_hash,
                    post_image_bytes=pre_bytes,
                    post_image_hash=pre_hash,
                    is_noop=True,
                )
            else:
                post_bytes = add_candidate_path(pre_bytes, raw_to_append, home)

                if post_bytes is None:
                    config_cas = CandidatePathCAS(
                        config_path=agent_toml,
                        pre_image_bytes=pre_bytes,
                        pre_image_hash=pre_hash,
                        post_image_bytes=pre_bytes,
                        post_image_hash=pre_hash,
                        is_noop=True,
                    )
                else:
                    post_hash = hashlib.sha256(post_bytes).hexdigest()
                    config_cas = CandidatePathCAS(
                        config_path=agent_toml,
                        pre_image_bytes=pre_bytes,
                        pre_image_hash=pre_hash,
                        post_image_bytes=post_bytes,
                        post_image_hash=post_hash,
                        is_noop=False,
                    )
        except Exception as exc:
            errors.append(
                f"Failed to save codebase path for project '{project_name}': {exc}\n"
                f"Please configure the codebase path for project '{project_name}'."
            )

    # Inspect skills and build operations across all checkouts
    all_operations: list[SkillOperation] = []
    preflight_findings: list[str] = list(errors)

    selected_skill_set = set(skills)

    for checkout in active_checkouts:
        agents_skills_dir = checkout / ".agents" / "skills"

        # Case collision detection
        colliding = check_case_collision(skills, agents_skills_dir)
        if colliding:
            name1, name2 = colliding
            collision_msg = (
                f"Case collision detected between skills '{name1}' and '{name2}' "
                f"on case-insensitive filesystem at {agents_skills_dir}"
            )
            preflight_findings.append(collision_msg)

        # Enumerate union of selected skills and existing runtime entries/state
        state_doc, _ = load_project_skill_state(
            home, workspace_root, project_name, checkout
        )
        known_skill_names = set(skills)
        if state_doc:
            known_skill_names.update(state_doc.records.keys())
        if agents_skills_dir.is_dir():
            for child in agents_skills_dir.iterdir():
                known_skill_names.add(child.name)

        for s_name in sorted(known_skill_names):
            target = SkillTarget(
                workspace_root=workspace_root,
                workspace_id=workspace_root.name,
                project_name=project_name,
                physical_checkout=checkout,
                skill_name=s_name,
                target_path=agents_skills_dir / s_name,
            )
            desired_mode = sync_mode if s_name in selected_skill_set else "absent"
            observed, desired = inspect_skill_target(target, desired_mode, home)
            op = plan_single_skill(
                target,
                desired,
                observed,
                force=force or (force_skills is not None and s_name in force_skills),
                is_offline=False,
            )
            all_operations.append(op)

    # Add offline checkout operations
    for offline_co in offline_checkouts:
        agents_skills_dir = offline_co / ".agents" / "skills"
        for s_name in sorted(skills):
            target = SkillTarget(
                workspace_root=workspace_root,
                workspace_id=workspace_root.name,
                project_name=project_name,
                physical_checkout=offline_co,
                skill_name=s_name,
                target_path=agents_skills_dir / s_name,
            )
            desired = DesiredSkill(
                skill_name=s_name,
                mode=sync_mode,
                canonical_path=workspace_root / "skills" / s_name,
            )
            observed = ObservedSkill(target=target, entry_type="missing")
            op = plan_single_skill(
                target, desired, observed, force=False, is_offline=True
            )
            all_operations.append(op)

    plan = build_skill_plan(
        workspace_root,
        project_name,
        all_operations,
        config_cas=config_cas,
    )

    instruction_plan: InstructionPlan | None = None
    if project_instructions.is_file():
        inst_batch = build_project_instruction_batch(
            workspace_root,
            project_name,
            checkout=active_checkouts,
            home=home,
            offline_checkouts=offline_checkouts,
        )
        instruction_plan = plan_instructions(inst_batch, home)

    mem_batch = build_project_memory_batch(
        workspace_root,
        project_name,
        data,
        active_checkouts=active_checkouts,
        offline_checkouts=offline_checkouts,
    )
    memory_plan = plan_project_memory(mem_batch)
    can_apply = (
        plan.can_apply
        and (instruction_plan is None or instruction_plan.can_apply)
        and memory_plan.can_apply
        and not preflight_findings
    )

    return ProjectSyncBatch(
        workspace_root=workspace_root,
        project_name=project_name,
        active_checkouts=tuple(active_checkouts),
        offline_checkouts=tuple(offline_checkouts),
        skill_plan=plan,
        preflight_findings=tuple(preflight_findings),
        can_apply=can_apply,
        config_cas=config_cas,
        instruction_plan=instruction_plan,
        memory_plan=memory_plan,
    )


def apply_project_sync_batch(
    batch: ProjectSyncBatch,
    data: Mapping[str, Any],
    home: Path,
    *,
    dry_run: bool = False,
    quiet_unchanged: bool = False,
) -> ProjectSyncExecutionResult:
    """Serialize all resource phases; each phase retains its own rollback boundary."""
    if dry_run:
        return _apply_project_sync_batch(
            batch, data, home, dry_run=True, quiet_unchanged=quiet_unchanged
        )
    with WorkspaceWriterLock(home):
        return _apply_project_sync_batch(
            batch, data, home, quiet_unchanged=quiet_unchanged
        )


def _apply_project_sync_batch(
    batch: ProjectSyncBatch,
    data: Mapping[str, Any],
    home: Path,
    *,
    dry_run: bool = False,
    quiet_unchanged: bool = False,
) -> ProjectSyncExecutionResult:
    """Execute skill plan and compatible instruction/memory synchronizations."""
    if not batch.can_apply and not dry_run:
        blocking_findings = tuple(
            finding
            for finding in batch.observe().findings
            if finding.status.upper() in {"ERROR", "FAIL", "CONFLICT"}
        )
        err_msg = (
            blocking_findings[0].message
            if blocking_findings
            else "Project sync batch contains unresolved conflicts; cannot apply."
        )
        skill_failed_ops = (
            tuple(op for op in batch.skill_plan.operations if op.finding)
            if not batch.skill_plan.can_apply
            else ()
        )
        skill_err = err_msg if not batch.skill_plan.can_apply else None
        skill_res = SkillExecutionResult(
            applied_ops=(),
            skipped_ops=(),
            failed_ops=skill_failed_ops,
            rolled_back_ops=(),
            recovery_required=False,
            content_changes=0,
            state_only_changes=0,
            error_message=skill_err,
        )
        instruction_res = None
        if batch.instruction_plan is not None:
            instruction_res = InstructionExecutionResult(
                operations=batch.instruction_plan.operations,
                success=batch.instruction_plan.can_apply,
                conflict_count=len(batch.instruction_plan.conflicts),
                error_message=err_msg if not batch.instruction_plan.can_apply else None,
            )
        memory_res = None
        if batch.memory_plan is not None:
            memory_res = MemoryExecutionResult(
                operations=batch.memory_plan.operations,
                success=batch.memory_plan.can_apply,
                conflict_count=len(batch.memory_plan.conflicts),
                error_message=err_msg if not batch.memory_plan.can_apply else None,
            )
        return ProjectSyncExecutionResult(
            skill_result=skill_res,
            instruction_result=instruction_res,
            memory_result=memory_res,
            error_message=err_msg,
        )

    # 1. Apply SkillPlan
    skill_result = execute_skill_plan(batch.skill_plan, home, dry_run=dry_run)
    if not skill_result.is_success:
        return ProjectSyncExecutionResult(
            skill_result=skill_result,
            instruction_result=None,
            memory_result=None,
            error_message=skill_result.error_message,
        )

    # 2. Apply InstructionPlan
    instruction_result: InstructionExecutionResult | None = None
    if batch.instruction_plan is not None:
        instruction_result = execute_instruction_plan(
            batch.instruction_plan,
            home,
            dry_run=dry_run,
            quiet_unchanged=quiet_unchanged,
        )
        if not instruction_result.success:
            return ProjectSyncExecutionResult(
                skill_result=skill_result,
                instruction_result=instruction_result,
                memory_result=None,
                error_message=instruction_result.error_message
                or "Failed to synchronize project instructions",
            )

        has_overlay = any(
            op.target_path.name == "AGENTS.md"
            and op.target_path.parent.name == ".agents"
            for op in batch.instruction_plan.operations
            if op.action in ("CREATE", "NOOP")
        )
        if has_overlay:
            global_agents = batch.workspace_root / "global" / "AGENTS.md"
            ok, overlay_msg = ensure_global_overlay_guidance(
                global_agents, dry_run=dry_run
            )
            if overlay_msg:
                if not ok:
                    print(f"[WARN] {overlay_msg}", file=sys.stderr)
                else:
                    print(overlay_msg)

    # 3. Apply MemoryPlan
    memory_result: MemoryExecutionResult | None = None
    if batch.memory_plan is not None:
        memory_result = execute_memory_plan(
            batch.memory_plan, dry_run=dry_run, quiet_unchanged=quiet_unchanged
        )
        if not memory_result.success:
            return ProjectSyncExecutionResult(
                skill_result=skill_result,
                instruction_result=instruction_result,
                memory_result=memory_result,
                error_message=memory_result.error_message
                or "Failed to synchronize project memory",
            )

    return ProjectSyncExecutionResult(
        skill_result=skill_result,
        instruction_result=instruction_result,
        memory_result=memory_result,
    )


def _resolve_on_drift_policy(
    *, force: bool, on_drift: str | None, dry_run: bool
) -> tuple[str | None, str | None]:
    """Resolve effective drift policy and validate option combinations."""
    if on_drift is not None and on_drift not in ON_DRIFT_POLICIES:
        allowed = ", ".join(ON_DRIFT_POLICIES)
        return None, f"Invalid --on-drift policy '{on_drift}'. Choose from: {allowed}."
    if force and on_drift is not None and on_drift != "workspace":
        return (
            None,
            f"Cannot combine --force with --on-drift={on_drift}. "
            "Use either --on-drift=<policy> or --force (equivalent to --on-drift=workspace).",
        )
    effective = on_drift if on_drift is not None else ("workspace" if force else "fail")
    if dry_run and effective == "ask":
        return (
            None,
            "Cannot combine --dry-run with --on-drift=ask. "
            "Specify --on-drift=workspace, --on-drift=project, or --on-drift=detach to preview.",
        )
    return effective, None


def _collect_drifted_skill_ops(batch: ProjectSyncBatch) -> list[SkillOperation]:
    """Return copied-skill drift operations in deterministic order."""
    return [
        op
        for op in batch.skill_plan.operations
        if op.action in ("CONFLICT", "SKIP") and op.rule_id in COPIED_SKILL_DRIFT_RULES
    ]


def _has_non_drift_blockers(batch: ProjectSyncBatch) -> bool:
    """Return True if the batch has any blocker other than copied-skill drift."""
    if batch.preflight_findings:
        return True
    if batch.instruction_plan is not None and not batch.instruction_plan.can_apply:
        return True
    if batch.memory_plan is not None and not batch.memory_plan.can_apply:
        return True
    for op in batch.skill_plan.operations:
        if op.action == "CONFLICT" and op.rule_id not in COPIED_SKILL_DRIFT_RULES:
            return True
        if op.finding and op.action not in ("CONFLICT", "SKIP"):
            return True
    return False


def _validate_project_skill_for_pull(source_dir: Path) -> str | None:
    """Verify a drifted project skill directory is safe to copy into workspace."""
    if not source_dir.exists():
        return f"Project skill directory does not exist: {source_dir}"
    if is_reparse_point(source_dir):
        return f"Project skill directory cannot be a symlink or reparse point: {source_dir}"
    if not source_dir.is_dir():
        return f"Project skill path is not a directory: {source_dir}"
    for item in sorted(source_dir.rglob("*")):
        if is_reparse_point(item):
            return f"Symbolic links are not supported inside copied skills: {item}"
    return None


def _detach_skills_from_project_toml(
    agent_toml_path: Path, skill_names: set[str]
) -> dict[str, Any]:
    """Remove detached skills from projects/<name>/agent.toml atomically."""
    original_text = agent_toml_path.read_text(encoding="utf-8")
    data = tomllib.loads(original_text)
    existing_skills = [str(s) for s in data.get("skills", [])]
    new_skills = [s for s in existing_skills if s not in skill_names]
    new_content = update_skills_in_toml(original_text, new_skills)

    # Verify semantic integrity of unrelated keys before writing
    new_data = tomllib.loads(new_content)
    for k, v in data.items():
        if k != "skills" and new_data.get(k) != v:
            raise ValueError(f"Semantic integrity check failed for key '{k}'")
    if new_data.get("skills") != new_skills:
        raise ValueError("Semantic integrity check failed for skills list")

    _atomic_write_text(agent_toml_path, new_content, encoding="utf-8")
    return new_data


def _print_drift_resolution_hint(project_name: str) -> None:
    """Print clear bidirectional resolution hints when copied skills drifted."""
    print(
        f"[HINT] Review changes with 'aikito diff project {project_name}', then resolve with:\n"
        f"  - interactive:    aikito sync project {project_name} --on-drift=ask\n"
        f"  - keep project:   aikito sync project {project_name} --on-drift=project\n"
        f"  - keep workspace: aikito sync project {project_name} --on-drift=workspace\n"
        f"  - detach skill:   aikito sync project {project_name} --on-drift=detach",
        file=sys.stderr,
    )


def _print_batch_blockers(batch: ProjectSyncBatch, project_name: str) -> None:
    """Render blocking findings and drift resolution hints for a failed batch."""
    for err in batch.preflight_findings:
        print(f"[ERROR] {err}", file=sys.stderr)
    has_copied_drift = False
    for op in batch.skill_plan.operations:
        if op.action == "CONFLICT":
            print(f"[CONFLICT] {op.reason}", file=sys.stderr)
            if op.rule_id in COPIED_SKILL_DRIFT_RULES:
                has_copied_drift = True
        elif op.finding and op.finding not in batch.preflight_findings:
            print(f"[ERROR] {op.finding}", file=sys.stderr)
    if batch.instruction_plan is not None:
        for instr_op in batch.instruction_plan.operations:
            if instr_op.action == "CONFLICT":
                prefix = (
                    f"[CONFLICT] {instr_op.resource_name} instructions:"
                    if instr_op.resource_name
                    else "[CONFLICT]"
                )
                print(f"{prefix} {instr_op.reason}", file=sys.stderr)
            elif instr_op.finding and instr_op.finding not in batch.preflight_findings:
                print(f"[ERROR] {instr_op.finding}", file=sys.stderr)
    if batch.memory_plan is not None:
        for mem_op in batch.memory_plan.operations:
            if mem_op.action == "CONFLICT":
                prefix = (
                    f"[CONFLICT] {mem_op.resource_name} memory:"
                    if mem_op.resource_name
                    else "[CONFLICT]"
                )
                print(f"{prefix} {mem_op.reason}", file=sys.stderr)
            elif mem_op.finding and mem_op.finding not in batch.preflight_findings:
                print(f"[ERROR] {mem_op.finding}", file=sys.stderr)
    if has_copied_drift:
        _print_drift_resolution_hint(project_name)
    print("[ERROR] Project synchronization aborted.", file=sys.stderr)


def _group_drift_ops_by_skill(
    drift_ops: list[SkillOperation],
) -> dict[str, list[SkillOperation]]:
    grouped: dict[str, list[SkillOperation]] = {}
    for op in drift_ops:
        grouped.setdefault(op.target.skill_name, []).append(op)
    return grouped


def _resolve_pull_source(
    project_name: str, skill_name: str, ops: list[SkillOperation]
) -> tuple[Path | None, str | None]:
    """Verify multi-checkout consistency and return the source path to pull."""
    fingerprints = {op.expected_fingerprint for op in ops}
    if len(ops) > 1 and len(fingerprints) > 1:
        paths = ", ".join(str(op.target.physical_checkout) for op in ops)
        return (
            None,
            f"Skill '{skill_name}' drifted differently across multiple active checkouts ({paths}). "
            f"Specify one checkout explicitly: aikito sync project {project_name} <project_path> --on-drift=project",
        )
    source_dir = ops[0].target.target_path
    err = _validate_project_skill_for_pull(source_dir)
    if err:
        return None, err
    return source_dir, None


def _prompt_drift_resolutions(
    aikito_dir: Path,
    home: Path,
    project_name: str,
    grouped_ops: dict[str, list[SkillOperation]],
    *,
    input_fn: Callable[[str], str] | None = None,
) -> tuple[dict[str, str] | None, bool]:
    """Interactively ask user how to resolve each drifted skill.

    Returns (decisions_by_skill, aborted).
    """
    prompt_reader = input_fn if input_fn is not None else input
    all_diffs = collect_project_skill_diffs(
        aikito_dir, home, project_filter=project_name
    )
    decisions: dict[str, str] = {}
    choice_map = {
        "w": "workspace",
        "workspace": "workspace",
        "p": "project",
        "project": "project",
        "d": "detach",
        "detach": "detach",
        "s": "skip",
        "skip": "skip",
        "q": "quit",
        "quit": "quit",
    }

    for skill_name, ops in grouped_ops.items():
        skill_diffs = filter_drift_diffs(
            all_diffs, kind="project_skill", project=project_name, name=skill_name
        )
        print(f"\n[DRIFT] Project '{project_name}' skill '{skill_name}':")
        if skill_diffs:
            print(render_drift_diffs(skill_diffs))
        else:
            print(f"  {ops[0].reason} ({ops[0].target.target_path})")

        while True:
            try:
                raw = prompt_reader(
                    f"Resolve '{skill_name}': "
                    "[w] workspace->project / [p] project->workspace / [d] detach / [s] skip / [q] quit: "
                )
            except (EOFError, KeyboardInterrupt):
                print("\n[INFO] Aborted without making changes.", file=sys.stderr)
                return None, True
            action = choice_map.get(raw.strip().lower())
            if action == "quit":
                print("[INFO] Aborted without making changes.")
                return None, True
            if action is not None:
                decisions[skill_name] = action
                break
            print("Please enter w, p, d, s, or q.")

    return decisions, False


def sync_project(
    aikito_dir: Path,
    home: Path,
    project_name: str,
    *,
    project_path: Path | str | None = None,
    dry_run: bool = False,
    force: bool = False,
    on_drift: str | None = None,
    input_fn: Callable[[str], str] | None = None,
) -> bool:
    """Keep manual planning, execution and approval under one writer lock."""
    if dry_run:
        return _sync_project(
            aikito_dir,
            home,
            project_name,
            project_path=project_path,
            dry_run=True,
            force=force,
            on_drift=on_drift,
            input_fn=input_fn,
        )
    with WorkspaceWriterLock(home):
        return _sync_project(
            aikito_dir,
            home,
            project_name,
            project_path=project_path,
            force=force,
            on_drift=on_drift,
            input_fn=input_fn,
        )


def _sync_project(
    aikito_dir: Path,
    home: Path,
    project_name: str,
    *,
    project_path: Path | str | None = None,
    dry_run: bool = False,
    force: bool = False,
    on_drift: str | None = None,
    input_fn: Callable[[str], str] | None = None,
) -> bool:
    """Coordinate preflight, display, and execution for 'aikito sync project' command."""
    policy, policy_err = _resolve_on_drift_policy(
        force=force, on_drift=on_drift, dry_run=dry_run
    )
    if policy_err or policy is None:
        print(f"[ERROR] {policy_err}", file=sys.stderr)
        return False

    proj_dir = aikito_dir / "projects" / project_name
    agent_toml_path = proj_dir / "agent.toml"
    if not agent_toml_path.is_file():
        print(
            f"[ERROR] Project '{project_name}' not found at {proj_dir}.",
            file=sys.stderr,
        )
        return False

    try:
        data = tomllib.loads(agent_toml_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(
            f"[ERROR] Failed to read configuration for project '{project_name}': {exc}",
            file=sys.stderr,
        )
        return False

    binding = resolve_project_binding(data, home)
    target_path: Path | None = None

    claude_toml = aikito_dir / "agents" / "claude-code.toml"
    if is_outdated_claude_code_config(claude_toml):
        print(
            "[WARN] agents/claude-code.toml uses outdated default '.claude/CLAUDE.md'; "
            "run 'aikito doctor --fix' to update.",
            file=sys.stderr,
        )

    if project_path:
        target_path = Path(project_path).expanduser().resolve()
        if not target_path.exists():
            print(
                f"[ERROR] Project path does not exist: {target_path}", file=sys.stderr
            )
            return False
        if not target_path.is_dir():
            print(
                f"[ERROR] Project path is not a directory: {target_path}",
                file=sys.stderr,
            )
            return False
    else:
        if not binding.entries:
            print(
                f"[ERROR] Project path not provided and no saved path found for project '{project_name}'.\n"
                f"Usage: aikito sync project {project_name} <project_path>",
                file=sys.stderr,
            )
            return False
        if not binding.active_entries:
            offline_list = "\n".join(
                f"  - [{e.label}] {e.resolved_path}" for e in binding.offline_entries
            )
            print(
                f"[ERROR] None of the configured paths for project '{project_name}' "
                f"exist on this machine:\n"
                f"{offline_list}\n\n"
                f"Please clone/create the project directory or specify the path explicitly:\n"
                f"  aikito sync project {project_name} <project_path>",
                file=sys.stderr,
            )
            return False

    use_force_all = policy == "workspace"
    batch = build_project_sync_batch(
        aikito_dir,
        home,
        project_name,
        data,
        explicit_path=target_path,
        force=use_force_all,
    )

    if policy in ("project", "detach", "ask"):
        drift_ops = _collect_drifted_skill_ops(batch)
        if drift_ops and not _has_non_drift_blockers(batch):
            grouped_ops = _group_drift_ops_by_skill(drift_ops)
            pull_targets: dict[str, Path] = {}
            detach_skills: set[str] = set()
            overwrite_skills: set[str] = set()

            if policy == "project":
                for skill_name, ops in grouped_ops.items():
                    source_dir, err = _resolve_pull_source(
                        project_name, skill_name, ops
                    )
                    if err or source_dir is None:
                        print(f"[ERROR] {err}", file=sys.stderr)
                        return False
                    pull_targets[skill_name] = source_dir
            elif policy == "detach":
                detach_skills = set(grouped_ops.keys())
            elif policy == "ask":
                if input_fn is None and not sys.stdin.isatty():
                    print(
                        "[ERROR] --on-drift=ask requires an interactive terminal. "
                        "Use --on-drift=workspace, --on-drift=project, or --on-drift=detach instead.",
                        file=sys.stderr,
                    )
                    return False
                decisions, aborted = _prompt_drift_resolutions(
                    aikito_dir,
                    home,
                    project_name,
                    grouped_ops,
                    input_fn=input_fn,
                )
                if aborted or decisions is None:
                    return False
                for skill_name, decision in decisions.items():
                    if decision == "project":
                        source_dir, err = _resolve_pull_source(
                            project_name, skill_name, grouped_ops[skill_name]
                        )
                        if err or source_dir is None:
                            print(f"[ERROR] {err}", file=sys.stderr)
                            return False
                        pull_targets[skill_name] = source_dir
                    elif decision == "workspace":
                        overwrite_skills.add(skill_name)
                    elif decision == "detach":
                        detach_skills.add(skill_name)
                    elif decision == "skip":
                        print(
                            f"[INFO] Skipped drifted skill '{skill_name}'; leaving it unresolved."
                        )

            if dry_run:
                sync_mode = str(data.get("sync_mode", "link")).lower()
                print(
                    f"[INFO] Previewing sync for project '{project_name}' (mode: {sync_mode})"
                )
                for skill_name, source_dir in pull_targets.items():
                    canonical_dir = aikito_dir / "skills" / skill_name
                    print(f"[DRY RUN PULL] {source_dir} -> {canonical_dir}")
                for skill_name in sorted(detach_skills):
                    for op in grouped_ops[skill_name]:
                        print(
                            f"[DRY RUN DETACH] Would remove '{skill_name}' from {agent_toml_path} "
                            f"and preserve {op.target.target_path}"
                        )
                for op in batch.skill_plan.operations:
                    if (
                        op.target.skill_name in pull_targets
                        or op.target.skill_name in detach_skills
                    ):
                        continue
                    if op.action in ("CREATE", "UPDATE", "UNLINK"):
                        _render_batch_ops(batch, op.target.physical_checkout, True)
                        break
                suffix = f" at {target_path}" if target_path is not None else ""
                print(
                    f"[SUCCESS] Project '{project_name}' sync preview completed{suffix}."
                )
                return True

            for skill_name, source_dir in pull_targets.items():
                canonical_dir = aikito_dir / "skills" / skill_name
                try:
                    replace_canonical_skill_from_project(source_dir, canonical_dir)
                except Exception as exc:
                    print(
                        f"[ERROR] Failed to pull skill '{skill_name}' into workspace: {exc}",
                        file=sys.stderr,
                    )
                    return False
                print(f"[PULL] {source_dir} -> {canonical_dir}")

            if detach_skills:
                try:
                    data = _detach_skills_from_project_toml(
                        agent_toml_path, detach_skills
                    )
                except Exception as exc:
                    print(
                        f"[ERROR] Failed to detach skills from {agent_toml_path}: {exc}",
                        file=sys.stderr,
                    )
                    return False
                for skill_name in sorted(detach_skills):
                    targets = ", ".join(
                        str(op.target.target_path) for op in grouped_ops[skill_name]
                    )
                    print(
                        f"[DETACH] Removed '{skill_name}' from project '{project_name}' "
                        f"(preserved {targets})"
                    )

            batch = build_project_sync_batch(
                aikito_dir,
                home,
                project_name,
                data,
                explicit_path=target_path,
                force=False,
                force_skills=overwrite_skills,
            )

    if not batch.can_apply:
        _print_batch_blockers(batch, project_name)
        return False

    operation = "Previewing sync for" if dry_run else "Syncing"
    sync_mode = str(data.get("sync_mode", "link")).lower()

    if target_path is not None:
        print(f"[INFO] {operation} project '{project_name}' (mode: {sync_mode})")
        _render_batch_ops(batch, target_path, dry_run)
        if not dry_run and batch.config_cas and not batch.config_cas.is_noop:
            print(f"[INFO] Registered codebase path for project '{project_name}'.")

        res = apply_project_sync_batch(batch, data, home, dry_run=dry_run)
        if not res.is_success:
            if res.error_message:
                print(f"[ERROR] {res.error_message}", file=sys.stderr)
            return False
        if not dry_run:
            approve_checkouts(
                aikito_dir, home, project_name, batch.active_checkouts, dict(data)
            )
        result = "sync preview completed" if dry_run else "synced successfully"
        print(f"[SUCCESS] Project '{project_name}' {result} at {target_path}.")
        return True

    # Active paths
    active_entries = binding.active_entries
    multi = len(active_entries) > 1
    if multi:
        print(
            f"[INFO] {operation} project '{project_name}' across {len(active_entries)} active paths:"
        )

    for idx, entry in enumerate(active_entries, start=1):
        if multi:
            print(
                f"\n[INFO] === [{idx}/{len(active_entries)}] Path [{entry.label}]: {entry.resolved_path} ==="
            )
        else:
            print(f"[INFO] {operation} project '{project_name}' (mode: {sync_mode})")
        _render_batch_ops(batch, entry.resolved_path, dry_run)

    res = apply_project_sync_batch(batch, data, home, dry_run=dry_run)
    if not res.is_success:
        if res.error_message:
            print(f"[ERROR] {res.error_message}", file=sys.stderr)
        return False

    if not dry_run:
        approve_checkouts(
            aikito_dir, home, project_name, batch.active_checkouts, dict(data)
        )
    result = "sync preview completed" if dry_run else "synced successfully"
    print(f"[SUCCESS] Project '{project_name}' {result}.")
    return True


def _render_batch_ops(
    batch: ProjectSyncBatch, checkout_path: Path, dry_run: bool
) -> None:
    """Print terminal lines for skill operations matching target checkout."""
    for auth in batch.skill_plan.authorizations:
        print(f"[AUTH] {auth}")

    for op in batch.skill_plan.operations:
        if op.target.physical_checkout.resolve(strict=False) != checkout_path.resolve(
            strict=False
        ):
            continue
        canonical_source = batch.workspace_root / "skills" / op.target.skill_name
        target = op.target.target_path
        if op.action == "UNLINK":
            action = (
                "Would remove stale managed item"
                if dry_run
                else "Removed stale managed item"
            )
            tag = "[DRY RUN CLEANUP]" if dry_run else "[CLEANUP]"
            print(f"{tag} {action}: {target}")
        elif op.action in ("CREATE", "UPDATE"):
            if op.desired_representation == "link":
                if dry_run:
                    print(f"[DRY RUN LINK] {canonical_source} -> {target}")
                else:
                    print(f"[LINK] {target} -> {canonical_source}")
            else:
                if dry_run:
                    print(f"[DRY RUN COPY] {canonical_source} -> {target}")
                else:
                    print(f"[COPY DIR] {canonical_source} -> {target}")
        elif op.action in ("RECONCILE_STATE", "CLAIM_STATE", "REACTIVATE_STATE"):
            if not dry_run:
                print(f"[INFO] {op.reason}")
        elif op.action == "DEACTIVATE_STATE":
            print(f"[INFO] Preserving project-owned skill: {target}")
        elif op.action == "SKIP":
            print(f"[WARN] {op.finding or op.reason}")
        elif op.action == "NOOP":
            if op.rule_id in ("INV-TR-15", "INV-TR-17"):
                print(f"[INFO] Preserving project-owned skill: {target}")
            elif op.rule_id == "INV-TR-11":
                print(
                    f"[INFO] Skill '{op.target.skill_name}' at {target} is registered but unmanaged "
                    f"(matches canonical without state). Run 'aikito sync project {op.target.project_name} {op.target.physical_checkout} --force' to claim management."
                )
            elif op.rule_id == "INV-TR-18":
                print(
                    f"[INFO] Skill '{op.target.skill_name}' at {target} is registered but inactive "
                    f"(matches canonical). Run 'aikito sync project {op.target.project_name} {op.target.physical_checkout} --force' to reactivate management."
                )
