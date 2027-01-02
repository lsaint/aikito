"""Project runtime health, overlay hygiene, and memory integrity diagnostics."""

from __future__ import annotations

import shlex
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path

from ..config import extract_project_memory_stale_days
from ..diagnostics import Finding, FindingAction
from ..git_ops import (
    check_git_exclude_entries,
    is_git_repository,
    is_git_tracked,
    is_git_typechange,
)
from ..instructions import (
    check_global_overlay_guidance_status,
    get_global_instruction_path,
)
from ..naming import validate_memory_name
from ..project import ProjectSummary
from ..project_auto_apply import CheckoutResult, reconcile_local_projects
from ..report_models import DoctorSection
from ..static_validation import (
    extract_wikilink_targets,
    find_duplicate_paragraphs,
    resolve_wikilink_target,
)
from ..workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)
from .common import (
    _fail,
    _managed_git_exclude_entries,
    _memory_scope_dirs,
    _ok,
    _warn,
)


def _git_last_commit_epoch(repo_dir: Path, file_path: Path) -> int | None:
    """Return the Unix epoch of the last commit touching file_path, or None
    if the file has no commit history (e.g. untracked, or git is unavailable).
    """
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(repo_dir),
                "log",
                "-1",
                "--format=%ct",
                "--",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = result.stdout.strip()
    if result.returncode != 0 or not output:
        return None
    try:
        return int(output)
    except ValueError:
        return None


def check_memory_integrity(
    aikito_dir: Path,
    home: Path,
    stale_days_override: int | None = None,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Validate durable memory note names, links, and staleness.

    This is separate from Configuration because it inspects memory *content*
    rather than config file syntax. Memory is curated knowledge, so a dangling
    [[wikilink]] or an old note is a curation gap, not a parse error.
    """
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []
    scope_dirs = _memory_scope_dirs(aikito_dir, inspection.project_configs)
    ws_config = inspection.workspace_config

    global_stale_days = (
        stale_days_override
        if (stale_days_override is not None and stale_days_override > 0)
        else ws_config.memory.stale_days
    )

    for scope_dir, scope_label, _proj_entry in scope_dirs:
        notes_dir = scope_dir / "notes"
        if notes_dir.is_dir():
            for child in sorted(notes_dir.iterdir()):
                if child.is_dir():
                    findings.append(
                        _warn(
                            f"{scope_label} memory notes subdirectory "
                            f"'{child.name}/' is not scanned",
                            "Move its Markdown files directly into the scope's "
                            "notes/ directory or remove the subdirectory",
                        )
                    )
            for note_file in sorted(notes_dir.glob("*.md")):
                stem = note_file.stem
                name_err = validate_memory_name(stem)
                if name_err:
                    findings.append(
                        _fail(
                            f"{scope_label} note '{stem}' has invalid filename: {name_err}",
                            f"Rename note using 'aikito rename memory {stem} <valid-name>'",
                        )
                    )

    # Cross-note wikilinks can rot silently when a target is renamed or removed.
    stems_by_scope = inspection.memory_note_stems

    for scope_dir, scope_label, proj_entry in scope_dirs:
        notes_dir = scope_dir / "notes"
        if not notes_dir.is_dir():
            continue
        own_key = "global" if proj_entry is None else proj_entry.name
        for note_file in sorted(notes_dir.glob("*.md")):
            body = note_file.read_text(encoding="utf-8", errors="ignore")
            referenced = extract_wikilink_targets(body)
            for target in sorted(referenced):
                base_target = target.split("#", 1)[0].strip()
                if not base_target:
                    continue
                found, hint_scope, name = resolve_wikilink_target(
                    base_target, own_key, stems_by_scope
                )
                if not found:
                    findings.append(
                        _fail(
                            f"{scope_label} note '{note_file.stem}' links to "
                            f"[[{target}]] but that note does not exist",
                            f"Write the '{hint_scope}' note '{name}' if the topic is "
                            f"still worth keeping, or edit {note_file.stem}.md to "
                            f"drop the [[{target}]] link",
                        )
                    )

    # Freshness: age is read from Git history rather than filesystem mtime,
    # since mtime changes on checkout/clone/sync.
    now = int(time.time())
    checked_any = False
    stale_found = False
    stale_days_used = set()

    for scope_dir, scope_label, proj_entry in scope_dirs:
        notes_dir = scope_dir / "notes"
        if not notes_dir.is_dir():
            continue

        if stale_days_override is not None and stale_days_override > 0:
            scope_stale_days = stale_days_override
        elif proj_entry is not None:
            scope_stale_days = extract_project_memory_stale_days(
                proj_entry.data, default_stale_days=global_stale_days
            )
        else:
            scope_stale_days = global_stale_days

        stale_days_used.add(scope_stale_days)
        threshold = scope_stale_days * 86400

        for note_file in sorted(notes_dir.glob("*.md")):
            checked_any = True
            last_commit = _git_last_commit_epoch(aikito_dir, note_file)
            if last_commit is None:
                continue
            age_days = (now - last_commit) // 86400
            if now - last_commit > threshold:
                stale_found = True
                findings.append(
                    _warn(
                        f"{scope_label} note '{note_file.stem}' has not been updated "
                        f"in {age_days} days (threshold: {scope_stale_days}d) — worth a re-read to confirm it still holds",
                        f"Re-read notes/{note_file.stem}.md; rewrite if it drifted, "
                        "or leave it if it's still accurate",
                    )
                )

    if checked_any and not stale_found:
        if len(stale_days_used) == 1:
            stale_desc = f"{next(iter(stale_days_used))} days"
        else:
            stale_desc = f"configured thresholds ({', '.join(str(d) for d in sorted(stale_days_used))} days)"
        findings.append(_ok(f"No memory notes older than {stale_desc}"))
    elif not checked_any:
        findings.append(_ok("No memory notes found"))

    return DoctorSection(name="Memory", findings=findings)


def _project_apply_context(
    items: list[CheckoutResult],
) -> tuple[str, tuple[FindingAction, ...]]:
    lines = []
    actions = []
    for item in items:
        if item.status not in ("blocked", "failed", "unapproved", "offline"):
            continue
        lines.append(f"{item.checkout or item.project}: {item.status}; {item.reason}")
        if item.status == "offline" or not item.checkout:
            continue
        if item.status == "blocked":
            command = shlex.join(["aikito", "diff", "project", item.project])
            actions.append(FindingAction("Review conflicts before syncing", command))
        else:
            command = shlex.join(
                ["aikito", "sync", "project", item.project, item.checkout]
            )
            label = (
                "Approve this checkout"
                if item.status == "unapproved"
                else "Retry after resolving the error"
            )
            actions.append(FindingAction(label, command))
    return "\n".join(lines), tuple(actions)


def _check_duplicate_team_instructions(
    team_path: Path, canonical_path: Path
) -> tuple[int, str | None]:
    if not team_path.is_file() or not canonical_path.is_file():
        return 0, None
    try:
        team_text = team_path.read_text(encoding="utf-8", errors="replace")
        canon_text = canonical_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0, None
    return find_duplicate_paragraphs(team_text, canon_text)


def _check_project_overlay_and_excludes(
    project: ProjectSummary,
    aikito_dir: Path,
) -> list[Finding]:
    findings: list[Finding] = []
    project_dir = project.config_path.parent
    canonical_agents = project_dir / "AGENTS.md"

    for _, p_str in project.active_paths:
        co = Path(p_str)
        if not co.is_dir() or not is_git_repository(co):
            continue

        team_agents = co / "AGENTS.md"
        if team_agents.is_symlink() and is_git_typechange(team_agents, co):
            findings.append(
                _warn(
                    f"Project '{project.name}': AGENTS.md was replaced by a symlink (git typechange). "
                    "Run 'git checkout -- AGENTS.md' to restore team file and switch to overlay mode."
                )
            )

        if (
            team_agents.is_file()
            and not team_agents.is_symlink()
            and is_git_tracked(team_agents, co)
            and canonical_agents.is_file()
        ):
            dup_count, dup_sample = _check_duplicate_team_instructions(
                team_agents, canonical_agents
            )
            if dup_count > 0:
                findings.append(
                    _warn(
                        f"Project '{project.name}': canonical AGENTS.md appears to contain "
                        f"{dup_count} duplicated paragraph(s) from team AGENTS.md "
                        f"(e.g. '{dup_sample}...'). Consider removing duplicated content."
                    )
                )

        to_check = _managed_git_exclude_entries(co, project_dir, aikito_dir)
        if to_check:
            status = check_git_exclude_entries(co, to_check)
            for item, is_excluded in status.items():
                if not is_excluded:
                    findings.append(
                        _warn(
                            f"Project '{project.name}': missing git exclude entry for '{item}'",
                            "aikito doctor --fix",
                        )
                    )
    return findings


def _has_overlay_projects(projects: Sequence[ProjectSummary]) -> bool:
    """Check if any project has or uses overlay instructions (.agents/AGENTS.md)."""
    for project in projects:
        project_dir = project.config_path.parent
        canonical_agents = project_dir / "AGENTS.md"
        for _, p_str in project.active_paths:
            co = Path(p_str)
            if not co.is_dir():
                continue
            overlay_link = co / ".agents" / "AGENTS.md"
            if overlay_link.exists() or overlay_link.is_symlink():
                return True
            team_agents = co / "AGENTS.md"
            if (
                team_agents.is_file()
                and not team_agents.is_symlink()
                and canonical_agents.is_file()
            ):
                return True
    return False


def _check_overlay_guidance(
    aikito_dir: Path,
    projects: Sequence[ProjectSummary],
) -> list[Finding]:
    """Check health of the Overlay Guidance block in global AGENTS.md."""
    findings: list[Finding] = []
    has_overlay = _has_overlay_projects(projects)
    global_agents = get_global_instruction_path(aikito_dir)
    status, detail = check_global_overlay_guidance_status(global_agents)

    if has_overlay:
        if status == "OK":
            findings.append(
                _ok("Global AGENTS.md: overlay instruction guidance block is active")
            )
        elif status == "MISSING":
            findings.append(
                _warn(
                    "Global AGENTS.md: missing overlay instruction guidance block",
                    "aikito doctor --fix",
                )
            )
        elif status == "CORRUPTED":
            findings.append(
                _warn(
                    f"Global AGENTS.md: {detail or 'corrupted overlay instruction block detected'}",
                    "aikito doctor --fix",
                )
            )
    elif status == "CORRUPTED":
        findings.append(
            _warn(
                f"Global AGENTS.md: {detail or 'corrupted overlay instruction block detected'}",
                "aikito doctor --fix",
            )
        )

    return findings


def check_projects(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Report project runtime health using the same model as `show project`."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []
    projects = list(inspection.project_summaries)
    application: dict[str, list[CheckoutResult]] = {}
    for item in reconcile_local_projects(aikito_dir, home, dry_run=True).checkouts:
        application.setdefault(item.project, []).append(item)
    active_ok_count = 0
    failing_projects: list[ProjectSummary] = []

    for project in projects:
        items = application.get(project.name, [])
        context, actions = _project_apply_context(items)
        if project.runtime_status == "OK":
            if context:
                failed = any(item.status in ("blocked", "failed") for item in items)
                findings.append(
                    Finding(
                        status="FAIL" if failed else "OK",
                        message=f"Project '{project.name}': automatic application",
                        reason=context,
                        code="project.apply",
                        actions=actions,
                    )
                )
            else:
                active_ok_count += 1
            continue
        if project.runtime_status == "OFFLINE":
            candidates_str = ", ".join(
                f"[{label}] {p}" if label != "default" else p
                for label, p in project.offline_paths
            ) or str(project.path)
            findings.append(
                _ok(
                    f"Project '{project.name}': offline on this host ({candidates_str})"
                )
            )
            continue
        failing_projects.append(project)

    sync_fixable_projects = [
        project for project in failing_projects if project.is_sync_fixable
    ]
    multiple_sync_fixable = len(sync_fixable_projects) > 1
    last_sync_fixable = sync_fixable_projects[-1] if sync_fixable_projects else None

    for project in failing_projects:
        if project.details:
            counts: dict[str, int] = {}
            for detail in project.details:
                if detail.status not in ("OK", "UNAPPROVED"):
                    counts[detail.status] = counts.get(detail.status, 0) + 1
            summary = ", ".join(
                f"{count} {status.lower()}"
                for status in ("MISSING", "DRIFT", "CONFLICT")
                if (count := counts.get(status, 0))
            )
            message = f"Project '{project.name}': {project.runtime_status}"
            if summary:
                message += f" — {summary}"
        else:
            message = f"Project '{project.name}': {project.runtime_status}"
            if project.error:
                message += f" — {project.error}"

        if project.is_sync_fixable and multiple_sync_fixable:
            action = "aikito sync" if project is last_sync_fixable else ""
        else:
            action = project.fix_action

        context, actions = _project_apply_context(application.get(project.name, []))
        resource_details = [
            f"{detail.runtime_path or detail.canonical_path}: {detail.status}; {detail.detail}"
            for detail in project.details
            if detail.status not in ("OK", "UNAPPROVED", "SKIP")
        ]
        reason = "\n".join([*resource_details, *([context] if context else [])])
        findings.append(
            Finding(
                status="FAIL",
                message=message,
                fix_hint=action,
                reason=reason,
                code="project.runtime",
                actions=actions,
            )
        )

    for project in projects:
        findings.extend(_check_project_overlay_and_excludes(project, aikito_dir))

    findings.extend(_check_overlay_guidance(aikito_dir, projects))

    if not findings:
        findings.append(_ok(f"Project runtimes OK ({len(projects)} projects)"))
    elif active_ok_count > 0 and not any(f.status == "FAIL" for f in findings):
        findings.append(
            _ok(f"Project runtimes OK ({active_ok_count} active project(s))")
        )
    return DoctorSection(name="Projects", findings=findings)
