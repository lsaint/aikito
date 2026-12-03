"""
Deep workspace diagnostics for aikito.

Run all health checks and return a structured DoctorReport. This module is a
peer of status — neither imports the other. Shared symlink logic lives
in link.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from .adopt import build_adopt_plan, collect_adopt_findings, summarize_adopt_plan
from .agents import (
    BUILTIN_AGENTS,
    AgentRegistry,
    AgentRegistryError,
    bundled_agent,
    check_agent_availability,
    check_target_availability,
    is_outdated_claude_code_config,
    load_agent_definitions,
)
from .compat import (
    can_symlink,
    check_credential_permissions,
    get_permission_fix_cmd,
    is_windows,
    safe_relative_path,
)
from .config import (
    get_project_memory_stale_days,
    get_workspace_config_path,
    load_workspace_config,
)
from .conflict import (
    CONFLICT_FIX_HINT as _CONFLICT_FIX,
)
from .conflict import (
    find_conflict_marker_lines,
)
from .conflict import (
    has_any_conflict_markers as _has_conflict_markers,
)
from .diagnostics import Finding, FindingAction
from .git_ops import (
    add_git_exclude_entries,
    check_git_exclude_entries,
    is_git_repository,
    is_git_tracked,
    is_git_typechange,
)
from .inspection import InspectionStatus
from .instructions import (
    check_global_overlay_guidance_status,
    ensure_global_overlay_guidance,
    get_global_instruction_path,
)
from .link import classify_symlink, inspect_link_target  # noqa: F401
from .local_state import clean_local_state, inspect_local_state
from .mcp import (
    MCPConfigError,
    load_agent_specs,
)
from .mcp.adapters import get_mcp_adapter, read_all_entries
from .memory import validate_memory_name
from .project import (
    ProjectSummary,
    collect_project_summaries,
    resolve_project_binding,
)
from .project_auto_apply import CheckoutResult, reconcile_local_projects
from .registry import (
    add_missing_agent_fields,
    missing_agent_fields,
)
from .render import DoctorReport, DoctorSection
from .status import collect_subagents_matrix
from .subagent import (
    SubagentConfigError,
    load_subagent_definitions,
    validate_platform_opts,
)
from .templating import (
    detect_existing_agents,
    detected_agent_names,
    load_agents_template,
)
from .workspace.inspection import WorkspaceInspectionContext, create_inspection_context


def _has_user_files(directory: Path) -> bool:
    """
    Returns True if directory contains any regular files, symlinks, or unreadable entries.
    Prevents misidentifying directories containing symlinks or unreadable items as empty.
    """
    try:
        for p in directory.rglob("*"):
            if p.is_symlink() or p.is_file():
                return True
    except OSError:
        return True
    return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok(message: str) -> Finding:
    return Finding(status="OK", message=message)


def _fail(message: str, fix_hint: str = "") -> Finding:
    return Finding(status="FAIL", message=message, fix_hint=fix_hint)


def _warn(message: str, fix_hint: str = "") -> Finding:
    return Finding(status="WARN", message=message, fix_hint=fix_hint)


def check_adoption(aikito_dir: Path, home: Path) -> DoctorSection:
    """Report pending or blocked adoption without applying or skipping resources."""
    plan = build_adopt_plan(aikito_dir, home)
    summary = summarize_adopt_plan(plan)
    findings: list[Finding] = [
        replace(finding, status="WARN") for finding in collect_adopt_findings(plan)
    ]
    if summary.total_changes:
        findings.append(
            Finding(
                status="WARN",
                code="adopt.pending",
                resource="adoption",
                message=(
                    f"{summary.total_changes} local Agent resource(s) are available "
                    "to adopt"
                ),
                actions=(
                    FindingAction("Review", "aikito adopt --dry-run --verbose"),
                    FindingAction("Apply", "aikito adopt"),
                ),
            )
        )
    if not findings:
        findings.append(_ok("No external Agent configuration needs adoption"))
    return DoctorSection(name="Adoption", findings=findings)


def _home_rel(path: Path, home: Path) -> str:
    return safe_relative_path(path, home)


# ---------------------------------------------------------------------------
# §1 Symlinks
# ---------------------------------------------------------------------------


def check_symlinks(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check all managed symlinks for dangling, wrong-target, or missing."""
    findings: list[Finding] = []

    inspection = inspection or create_inspection_context(aikito_dir, home)
    try:
        inspection.agents
    except AgentRegistryError as exc:
        findings.append(_fail(f"Cannot load Agent definitions: {exc}"))
        return DoctorSection(name="Symlinks", findings=findings)

    # 1a. Per-target instruction symlinks
    inst_fail_count = 0
    instr_total = 0
    instr_target_total = 0

    formal_target_paths = {
        t.path.resolve(strict=False): t for t in inspection.instruction_targets
    }

    for target in inspection.instruction_targets:
        avail = check_target_availability(target, home)
        if not avail.is_installed:
            continue
        instr_total += len(target.consumers)
        instr_target_total += 1

    for view in inspection.instruction_views:
        if view.target_path is None:
            continue
        resolved_op_path = view.target_path.resolve(strict=False)
        if resolved_op_path not in formal_target_paths:
            continue
        target = formal_target_paths[resolved_op_path]
        avail = check_target_availability(target, home)
        if not avail.is_installed:
            continue
        if view.status in (InspectionStatus.OK, InspectionStatus.SKIP):
            continue

        display = _home_rel(view.target_path, home)
        display_name = view.resource_name
        inst_fail_count += 1

        if view.status == InspectionStatus.MISSING:
            findings.append(
                _fail(
                    f"{display_name}: missing ({display})",
                    "aikito sync global",
                )
            )
        elif view.status == InspectionStatus.CONFLICT:
            if view.details.get("expected_representation") == "symlink":
                if view.target_path.is_symlink() and not view.target_path.exists():
                    findings.append(
                        _fail(
                            f"{display_name}: dangling symlink ({display})",
                            "aikito sync global",
                        )
                    )
                else:
                    findings.append(
                        _fail(
                            f"{display_name}: points elsewhere ({display})",
                            "aikito sync global",
                        )
                    )
            else:
                findings.append(
                    _fail(
                        f"{display_name}: not a symlink ({display})",
                        "aikito sync global",
                    )
                )

    if instr_total > 0 and inst_fail_count == 0:
        findings.append(
            _ok(
                f"Global instructions OK ({instr_target_total} targets across "
                f"{instr_total} agents)"
            )
        )

    # 1b. Check skills directories and entries
    skills_checked_count = 0
    skills_fail_count = 0
    skills_toml_path = aikito_dir / "skills.toml"
    global_skills: list[str] = []
    if skills_toml_path.exists():
        try:
            with open(skills_toml_path, "rb") as f:
                data = tomllib.load(f)
            global_skills = data.get("skills", [])
        except tomllib.TOMLDecodeError:
            pass

    skill_views = inspection.skill_views(global_skills)

    # 1. Managed container
    container_view = next(
        (v for v in skill_views if v.resource_type == "global_skill_container"),
        None,
    )
    if container_view and container_view.target_path:
        display_container = _home_rel(container_view.target_path, home)
        if container_view.status == InspectionStatus.CONFLICT:
            skills_fail_count += 1
            findings.append(
                _fail(
                    f"Global skills container: {container_view.reason} ({display_container})",
                    "aikito sync global",
                )
            )
        elif container_view.status == InspectionStatus.MISSING:
            skills_fail_count += 1
            findings.append(
                _fail(
                    f"Global skills container: missing directory ({display_container})",
                    "aikito sync global",
                )
            )
        elif container_view.status == InspectionStatus.UPDATE:
            findings.append(
                _warn(
                    f"Global skills container: legacy symlink ({display_container})",
                    "aikito sync global",
                )
            )

    # 2. Managed entries
    for view in skill_views:
        if view.resource_type != "global_skill_entry":
            continue
        if view.details.get("desired_representation") == "link":
            skills_checked_count += 1
            display = _home_rel(view.target_path, home) if view.target_path else ""
            if view.status == InspectionStatus.OK:
                pass
            elif view.status == InspectionStatus.MISSING:
                skills_fail_count += 1
                findings.append(
                    _fail(
                        f"Global skill '{view.resource_name}': missing symlink ({display})",
                        "aikito sync global",
                    )
                )
            elif view.status == InspectionStatus.CONFLICT:
                skills_fail_count += 1
                findings.append(
                    _fail(
                        f"Global skill '{view.resource_name}': {view.reason} ({display})",
                        "aikito sync global",
                    )
                )

    # 3. Consumer links
    for view in skill_views:
        if view.resource_type != "global_skill_consumer":
            continue
        if view.details.get("shared_target") or view.status == InspectionStatus.SKIP:
            continue
        display = _home_rel(view.target_path, home) if view.target_path else ""
        skills_checked_count += 1
        if view.status == InspectionStatus.OK:
            pass
        elif view.status == InspectionStatus.MISSING:
            skills_fail_count += 1
            findings.append(
                _fail(
                    f"{view.resource_name} skills: missing symlink ({display})",
                    "aikito sync global",
                )
            )
        elif view.status == InspectionStatus.CONFLICT:
            skills_fail_count += 1
            findings.append(
                _fail(
                    f"{view.resource_name} skills: {view.reason} ({display})",
                    "aikito sync global",
                )
            )

    if global_skills and skills_fail_count == 0 and skills_checked_count > 0:
        installed_targets = [
            t
            for t in inspection.skill_consumers(global_skills)
            if check_target_availability(t, home).is_installed
        ]
        total_installed_consumers = sum(len(t.consumers) for t in installed_targets)
        findings.append(
            _ok(
                f"Global skills OK ({len(global_skills)} skills, "
                f"{total_installed_consumers} agents)"
            )
        )

    # 1d. Project .agents/memory and .agents/skills symlinks
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj_folder in sorted(projects_dir.iterdir()):
            if not proj_folder.is_dir():
                continue
            agent_toml = proj_folder / "agent.toml"
            if not agent_toml.is_file():
                continue
            try:
                with open(agent_toml, "rb") as f:
                    toml_data = tomllib.load(f)
                binding = resolve_project_binding(toml_data, home)
            except (tomllib.TOMLDecodeError, OSError):
                continue
            for entry in binding.active_entries:
                actual_proj = entry.resolved_path
                for subdir in ("memory", "skills"):
                    link_path = actual_proj / ".agents" / subdir
                    if link_path.is_symlink():
                        try:
                            link_path.resolve(strict=True)
                        except OSError:
                            tag_str = (
                                f" [{entry.label}]"
                                if len(binding.active_entries) > 1
                                else ""
                            )
                            findings.append(
                                _fail(
                                    f"Project {proj_folder.name}/.agents/{subdir}{tag_str}: dangling symlink",
                                    f"aikito sync project {proj_folder.name}",
                                )
                            )

    return DoctorSection(name="Symlinks", findings=findings)


# ---------------------------------------------------------------------------
# §2 Orphans & Unmanaged Files
# ---------------------------------------------------------------------------


def check_orphans(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check for orphan subagent config files and unused skill directories."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    # 2a. Subagent orphans — reuse collect_subagents_matrix output
    try:
        _, orphan_files, _ = collect_subagents_matrix(
            aikito_dir, home, inspection=inspection
        )
        if orphan_files:
            for orphan in orphan_files:
                findings.append(
                    _fail(
                        f"{orphan.agent_display_name}: orphan subagent file {orphan.file_path}",
                        "aikito sync subagents --prune",
                    )
                )
        else:
            findings.append(_ok("No orphan subagent files"))
    except (SubagentConfigError, MCPConfigError, AgentRegistryError) as exc:
        findings.append(_warn(f"Cannot check subagent orphans: {exc}"))

    # 2b. Skills directory — entries not in skills.toml or project agent.toml
    skills_toml_path = aikito_dir / "skills.toml"
    global_skills: set[str] = set()
    if skills_toml_path.exists():
        try:
            with open(skills_toml_path, "rb") as f:
                data = tomllib.load(f)
            global_skills = set(data.get("skills", []))
        except tomllib.TOMLDecodeError:
            pass

    project_skills: set[str] = set()
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj_folder in projects_dir.iterdir():
            if proj_folder.is_dir():
                agent_toml = proj_folder / "agent.toml"
                if agent_toml.is_file():
                    try:
                        with open(agent_toml, "rb") as f:
                            data = tomllib.load(f)
                            p_skills = data.get("skills", [])
                            if isinstance(p_skills, list):
                                project_skills.update(str(s) for s in p_skills)
                    except (tomllib.TOMLDecodeError, OSError):
                        pass

    all_registered_skills = global_skills | project_skills

    # Check for orphan skill directories in <workspace>/skills/
    source_skills_dir = aikito_dir / "skills"
    if source_skills_dir.is_dir():
        orphan_skills = []
        for item in sorted(source_skills_dir.iterdir()):
            if item.is_dir() and item.name not in all_registered_skills:
                orphan_skills.append(item.name)
        if orphan_skills:
            for name in orphan_skills:
                target_dir = source_skills_dir / name
                # Check if directory has no regular files (empty or only empty subdirectories)
                has_files = _has_user_files(target_dir)
                if not has_files:
                    msg = f"skills/{name}: empty directory, safe to delete"
                    fix_hint = f"Remove the empty directory manually: {target_dir}"
                else:
                    msg = f"skills/{name}: orphan skill directory (not in skills.toml or any project agent.toml)"
                    fix_hint = ""
                findings.append(_warn(msg, fix_hint))
        else:
            findings.append(_ok("No orphan skill directories in skills/"))

    agents_skills_dir = home / ".agents" / "skills"
    if agents_skills_dir.is_dir():
        try:
            agents_dict = inspection.agents
            reg = AgentRegistry(agents_dict)
        except Exception:
            reg = None
        stale_views = [
            v
            for v in inspection.skill_views(
                sorted(global_skills),
                registry=reg,
                use_registered_agents=reg is not None,
            )
            if v.resource_type == "global_skill_entry"
            and v.details.get("desired_representation") == "absent"
        ]
        if stale_views:
            for v in stale_views:
                if v.status == InspectionStatus.CONFLICT:
                    findings.append(
                        _fail(
                            f"~/.agents/skills/{v.resource_name}: unmanaged item: {v.reason}",
                            "aikito sync global",
                        )
                    )
                else:
                    findings.append(
                        _fail(
                            f"~/.agents/skills/{v.resource_name}: not in skills.toml",
                            "aikito sync global",
                        )
                    )
        else:
            findings.append(_ok("No stale entries in ~/.agents/skills/"))

    # 2c. MCP residual managed entries in agent configs
    try:
        specs = inspection.mcp_specs
        currently_defined = {(spec.agent, spec.target_name) for spec in specs}

        state_file = home / ".local/state/aikito/mcp-state.json"
        previously_managed: set[tuple[str, str]] = set()
        if state_file.is_file():
            try:
                state_doc = json.loads(state_file.read_text(encoding="utf-8"))
                for state_key, entry in state_doc.get("entries", {}).items():
                    if ":" in state_key and isinstance(entry, dict):
                        agent_part = state_key.split(":", 1)[0]
                        target_name = entry.get("target_name")
                        if target_name:
                            previously_managed.add((agent_part, target_name))
            except (json.JSONDecodeError, OSError):
                pass

        agents = load_agent_definitions(aikito_dir, home)
        for agent_name, definition in agents.items():
            capability = definition.mcp
            if capability is None or not capability.config_path.exists():
                continue
            cfg = capability.config_path
            try:
                text = cfg.read_text(encoding="utf-8")
            except (UnicodeDecodeError, PermissionError, OSError) as exc:
                findings.append(
                    _fail(
                        f"MCP config read error for {definition.display_name} ({_home_rel(cfg, home)}): {exc}",
                        f"Check file permissions or encoding of {_home_rel(cfg, home)}",
                    )
                )
                continue

            existing_servers: set[str] = set()
            try:
                existing_servers = set(read_all_entries(capability.adapter, text))
            except MCPConfigError:
                pass

            for srv_key in sorted(existing_servers):
                if (
                    agent_name,
                    srv_key,
                ) in previously_managed and (
                    agent_name,
                    srv_key,
                ) not in currently_defined:
                    findings.append(
                        _fail(
                            f"{definition.display_name}: residual managed MCP entry '{srv_key}' in {_home_rel(cfg, home)}",
                            "aikito sync mcp",
                        )
                    )
    except (MCPConfigError, AgentRegistryError):
        pass

    return DoctorSection(name="Orphans", findings=findings)


# ---------------------------------------------------------------------------
# §3 Memory Integrity & Freshness
# ---------------------------------------------------------------------------


def _memory_scope_dirs(aikito_dir: Path) -> list[tuple]:
    """Return [(scope_dir, scope_label, proj_folder)] for global memory plus every
    registered project's memory directory."""
    scope_dirs: list[tuple] = [(aikito_dir / "memory", "Global", None)]
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for p in sorted(projects_dir.iterdir()):
            if p.is_dir():
                scope_dirs.append((p / "memory", f"Project:{p.name}", p))
    return scope_dirs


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
    aikito_dir: Path, home: Path, stale_days_override: int | None = None
) -> DoctorSection:
    """Validate durable memory note names, links, and staleness.

    This is separate from Configuration because it inspects memory *content*
    rather than config file syntax. Memory is curated knowledge, so a dangling
    [[wikilink]] or an old note is a curation gap, not a parse error.
    """
    findings: list[Finding] = []
    scope_dirs = _memory_scope_dirs(aikito_dir)
    ws_config = load_workspace_config(aikito_dir)

    global_stale_days = (
        stale_days_override
        if (stale_days_override is not None and stale_days_override > 0)
        else ws_config.memory.stale_days
    )

    for scope_dir, scope_label, _proj_folder in scope_dirs:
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
    # Resolution: [[global/x]] and [[project/x]] are explicit; bare [[x]] checks
    # the note's own scope first, then Global.
    stems_by_scope: dict[str, set[str]] = {}
    for scope_dir, scope_label, proj_folder in scope_dirs:
        key = "global" if proj_folder is None else proj_folder.name
        notes_dir = scope_dir / "notes"
        stems_by_scope[key] = (
            {p.stem for p in notes_dir.glob("*.md")} if notes_dir.is_dir() else set()
        )

    for scope_dir, scope_label, proj_folder in scope_dirs:
        notes_dir = scope_dir / "notes"
        if not notes_dir.is_dir():
            continue
        own_key = "global" if proj_folder is None else proj_folder.name
        for note_file in sorted(notes_dir.glob("*.md")):
            body = note_file.read_text(encoding="utf-8", errors="ignore")
            referenced = {
                m.group(1).strip()
                for m in re.finditer(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", body)
            }
            for target in sorted(referenced):
                prefix, sep, name = target.partition("/")
                if sep and prefix in stems_by_scope:
                    found = name in stems_by_scope[prefix]
                    hint_scope = prefix
                else:
                    name = target
                    found = name in stems_by_scope[own_key] or (
                        name in stems_by_scope["global"]
                    )
                    hint_scope = own_key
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

    # Freshness: notes untouched in Git for a long time. Age is read from Git
    # history rather than filesystem mtime, since mtime changes on
    # checkout/clone/sync and does not reflect real edit recency. Staleness
    # is a prompt to review, not a verdict — some notes (stable architecture
    # constraints) are legitimately old and still correct.
    now = int(time.time())
    checked_any = False
    stale_found = False
    stale_days_used = set()

    for scope_dir, scope_label, proj_folder in scope_dirs:
        notes_dir = scope_dir / "notes"
        if not notes_dir.is_dir():
            continue

        if stale_days_override is not None and stale_days_override > 0:
            scope_stale_days = stale_days_override
        elif proj_folder is not None:
            scope_stale_days = get_project_memory_stale_days(
                proj_folder, default_stale_days=global_stale_days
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


# ---------------------------------------------------------------------------
# §4 Config Syntax & Schema
# ---------------------------------------------------------------------------


def check_config_syntax(aikito_dir: Path, home: Path) -> DoctorSection:
    """Validate syntax of all TOML/JSON workspace config files."""
    findings: list[Finding] = []

    # Optional workspace config (config.toml)
    cfg_path = get_workspace_config_path(aikito_dir)
    if cfg_path:
        try:
            cfg_text = cfg_path.read_text(encoding="utf-8", errors="replace")
            if _has_conflict_markers(cfg_text):
                pass  # already reported by check_conflict_markers
            else:
                tomllib.loads(cfg_text)
                findings.append(_ok(f"{cfg_path.name}: valid TOML"))
        except tomllib.TOMLDecodeError as exc:
            findings.append(_fail(f"{cfg_path.name}: TOML parse error — {exc}"))

    # 3a. Canonical workspace configuration and Agent files
    for filename in ("layout.toml", "skills.toml"):
        path = aikito_dir / filename
        if not path.is_file():
            findings.append(_fail(f"{filename}: file not found"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if _has_conflict_markers(text):
            continue
        try:
            tomllib.loads(text)
            findings.append(_ok(f"{filename}: valid TOML"))
        except tomllib.TOMLDecodeError as exc:
            findings.append(_fail(f"{filename}: TOML parse error — {exc}"))

    agents_dir = aikito_dir / "agents"
    if not agents_dir.is_dir():
        findings.append(_fail("agents: directory not found"))
    else:
        from .workspace.layout import WorkspaceLayoutError, load_agent_document

        try:
            registered_agents = set(load_agent_document(aikito_dir)["agents"])
            for path in sorted(agents_dir.glob("*.toml")):
                findings.append(_ok(f"agents/{path.name}: valid TOML"))
            installed_agents = detected_agent_names(detect_existing_agents(home))
            for agent_name in installed_agents:
                if agent_name not in registered_agents:
                    findings.append(
                        _warn(
                            f"agents/{agent_name}.toml: installed Agent is not registered",
                            "aikito doctor --fix",
                        )
                    )
            definitions = load_agent_definitions(aikito_dir, home)
            for agent_name in sorted(registered_agents):
                if check_agent_availability(
                    definitions[agent_name], home
                ).is_not_installed:
                    findings.append(
                        _ok(
                            f"agents/{agent_name}.toml: registered Agent is offline on this host"
                        )
                    )
            for agent_name, fields in missing_agent_fields(
                agents_dir, load_agents_template()
            ).items():
                field_names = ", ".join(".".join(field) for field in fields)
                findings.append(
                    _warn(
                        f"agents/{agent_name}.toml: missing bundled fields: {field_names}",
                        "aikito doctor --fix",
                    )
                )
            claude_toml = agents_dir / "claude-code.toml"
            if is_outdated_claude_code_config(claude_toml):
                findings.append(
                    _warn(
                        "agents/claude-code.toml: project_instruction_path is using outdated default '.claude/CLAUDE.md'",
                        "aikito doctor --fix",
                    )
                )
        except (
            WorkspaceLayoutError,
            ValueError,
            OSError,
            tomllib.TOMLDecodeError,
        ) as exc:
            findings.append(_fail(f"agents: {exc}"))

    mcps_dir = aikito_dir / "mcps"
    if not mcps_dir.exists():
        findings.append(_fail("mcps: directory not found"))
    elif not mcps_dir.is_dir():
        findings.append(_fail("mcps: path is not a directory"))
    else:
        toml_files = sorted(mcps_dir.glob("*.toml"))
        if not toml_files:
            findings.append(_ok("mcps: directory present (empty)"))
        for toml_path in toml_files:
            toml_text = toml_path.read_text(encoding="utf-8", errors="replace")
            if _has_conflict_markers(toml_text):
                continue  # already reported by check_conflict_markers
            try:
                tomllib.loads(toml_text)
                findings.append(_ok(f"mcps/{toml_path.name}: valid TOML"))
            except tomllib.TOMLDecodeError as exc:
                findings.append(
                    _fail(f"mcps/{toml_path.name}: TOML parse error — {exc}")
                )

    # 3b. Project agent.toml files
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj_folder in sorted(projects_dir.iterdir()):
            if not proj_folder.is_dir():
                continue
            agent_toml = proj_folder / "agent.toml"
            if not agent_toml.exists():
                continue
            agent_toml_text = agent_toml.read_text(encoding="utf-8", errors="replace")
            if _has_conflict_markers(agent_toml_text):
                continue  # already reported by check_conflict_markers
            try:
                data = tomllib.loads(agent_toml_text)
                findings.append(
                    _ok(f"projects/{proj_folder.name}/agent.toml: valid TOML")
                )
                binding = resolve_project_binding(data, home)
                if not binding.entries:
                    findings.append(
                        _warn(
                            f"projects/{proj_folder.name}/agent.toml: missing 'path' or 'paths' field",
                        )
                    )
                elif not binding.active_entries:
                    candidates_str = ", ".join(
                        f"[{e.label}] {e.raw_path}"
                        if e.label != "default"
                        else e.raw_path
                        for e in binding.offline_entries
                    )
                    findings.append(
                        _ok(
                            f"projects/{proj_folder.name}/agent.toml: "
                            f"offline on this host ({candidates_str})"
                        )
                    )
                else:
                    active_count = len(binding.active_entries)
                    offline_count = len(binding.offline_entries)
                    status_text = (
                        f"{active_count} active path(s)"
                        if offline_count == 0
                        else f"{active_count} active path(s), {offline_count} offline"
                    )
                    findings.append(
                        _ok(f"projects/{proj_folder.name}/agent.toml: {status_text}")
                    )
            except tomllib.TOMLDecodeError as exc:
                findings.append(
                    _fail(
                        f"projects/{proj_folder.name}/agent.toml: TOML parse error — {exc}"
                    )
                )

    # 3c. Agent native config files
    try:
        agents = load_agent_definitions(aikito_dir, home)
        for definition in agents.values():
            capability = definition.mcp
            if capability is None or not capability.config_path.exists():
                continue
            cfg = capability.config_path
            display = _home_rel(cfg, home)
            try:
                text = cfg.read_text(encoding="utf-8")
                if not text.strip():
                    findings.append(
                        _warn(
                            f"{definition.display_name} config: empty file ({display})",
                            "aikito sync mcp",
                        )
                    )
                else:
                    adapter = get_mcp_adapter(capability.adapter)
                    adapter.read_all_entries(text)
                    findings.append(
                        _ok(
                            f"{definition.display_name} config: valid {adapter.syntax_name} ({display})"
                        )
                    )

            except (
                json.JSONDecodeError,
                tomllib.TOMLDecodeError,
                MCPConfigError,
                UnicodeDecodeError,
                PermissionError,
                OSError,
            ) as exc:
                findings.append(
                    _fail(
                        f"{definition.display_name} config: read/parse error — {exc} ({display})"
                    )
                )
    except AgentRegistryError as exc:
        findings.append(_warn(f"Cannot load agents for config check: {exc}"))

    # 3d. Subagent platform option schema
    try:
        agents = load_agent_definitions(aikito_dir, home)
        defs = load_subagent_definitions(aikito_dir, allow_empty=True, home=home)
        subagent_schema_ok = True
        for sub_name, definition in defs.items():
            for agent_name, opts in definition.platform_configs.items():
                if agent_name not in agents:
                    findings.append(
                        _warn(
                            f"subagents/{sub_name}.md: platform '{agent_name}' has no Agent definition in this workspace; ignored"
                        )
                    )
                    continue
                try:
                    validate_platform_opts(
                        agent_name,
                        sub_name,
                        opts,
                        agents=agents,
                    )
                except SubagentConfigError as exc:
                    findings.append(_fail(f"subagents/{sub_name}.md: {exc}"))
                    subagent_schema_ok = False
        if subagent_schema_ok and defs:
            findings.append(_ok("Subagent platform options: all valid"))
    except (SubagentConfigError, AgentRegistryError) as exc:
        findings.append(_fail(f"subagents: {exc}"))

    return DoctorSection(name="Configuration", findings=findings)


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

    def _extract_valid_paragraphs(text: str) -> list[str]:
        raw_paras = re.split(r"\n\s*\n", text)
        valid = []
        for p in raw_paras:
            norm = re.sub(r"\s+", " ", p).strip().lower()
            if len(norm) < 80:
                continue
            first_line = p.strip().splitlines()[0].strip()
            if first_line.startswith("#"):
                continue
            if first_line.startswith("---") or first_line.startswith("==="):
                continue
            if first_line.startswith("```"):
                continue
            if re.match(r"^[-*+]\s", first_line) or re.match(r"^\d+\.\s", first_line):
                if len(p.strip().splitlines()) == 1:
                    continue
            valid.append(norm)
        return valid

    team_valid = _extract_valid_paragraphs(team_text)
    canon_valid = _extract_valid_paragraphs(canon_text)
    if not team_valid or not canon_valid:
        return 0, None

    canon_set = set(canon_valid)
    matched = [p for p in team_valid if p in canon_set]
    count = len(matched)
    ratio = count / len(team_valid)
    if count >= 3 or (len(team_valid) >= 2 and ratio >= 0.5):
        sample = matched[0][:60]
        return count, sample
    return 0, None


def _check_project_overlay_and_excludes(
    project: ProjectSummary,
    aikito_dir: Path,
) -> list[Finding]:
    findings: list[Finding] = []
    project_dir = project.config_path.parent
    canonical_agents = project_dir / "AGENTS.md"
    canonical_memory = project_dir / "memory"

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

        to_check = []
        overlay_link = co / ".agents" / "AGENTS.md"
        if (
            overlay_link.is_symlink()
            and inspect_link_target(
                overlay_link, canonical_agents
            ).link_points_to_canonical
        ):
            to_check.append(".agents/AGENTS.md")
        mem_path = co / ".agents" / "memory"
        if (
            mem_path.is_symlink()
            and inspect_link_target(mem_path, canonical_memory).link_points_to_canonical
        ):
            to_check.append(".agents/memory")
        elif mem_path.is_dir():
            for child in sorted(mem_path.iterdir()):
                expected_canon = canonical_memory / child.name
                if (
                    child.is_symlink()
                    and inspect_link_target(
                        child, expected_canon
                    ).link_points_to_canonical
                ):
                    to_check.append(".agents/memory")
                    break
        skills_dir = co / ".agents" / "skills"
        if skills_dir.is_dir():
            for child in sorted(skills_dir.iterdir()):
                canonical_skill = aikito_dir / "skills" / child.name
                if (
                    child.is_symlink()
                    and inspect_link_target(
                        child, canonical_skill
                    ).link_points_to_canonical
                ):
                    to_check.append(f".agents/skills/{child.name}")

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


def check_projects(aikito_dir: Path, home: Path) -> DoctorSection:
    """Report project runtime health using the same model as `show project`."""
    findings: list[Finding] = []
    projects = collect_project_summaries(aikito_dir, home)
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


# ---------------------------------------------------------------------------
# §5 Fingerprint Drift
# ---------------------------------------------------------------------------


def check_drift(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check MCP managed-section fingerprint drift via evaluate_spec_status."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    try:
        specs = inspection.mcp_specs
    except MCPConfigError as exc:
        findings.append(_fail(f"Cannot load MCP specs: {exc}"))
        return DoctorSection(name="Drift", findings=findings)

    drift_count = 0
    checked = 0
    for spec in specs:
        if not spec.enabled:
            continue
        st = inspection.mcp_status(spec)
        if st == "SKIP":
            continue
        checked += 1
        if st == "OK":
            pass
        elif st == "DRIFT":
            drift_count += 1
            if spec.missing_credential_env:
                findings.append(
                    _warn(
                        f"{spec.agent} × {spec.server}: credential-dependent MCP config differs; "
                        f"current shell may have stale or missing {spec.missing_credential_env}",
                        "open a new shell and run: aikito doctor",
                    )
                )
            else:
                findings.append(
                    _fail(
                        f"{spec.agent} × {spec.server}: managed MCP config differs (unmanaged modification)",
                        "aikito sync mcp --force",
                    )
                )
        elif st == "UPDATE":
            drift_count += 1
            findings.append(
                _fail(
                    f"{spec.agent} × {spec.server}: managed MCP config differs",
                    "aikito sync mcp",
                )
            )
        elif st == "MISSING":
            if spec.missing_credential_env:
                findings.append(
                    _warn(
                        f"{spec.agent} × {spec.server}: entry omitted due to missing {spec.missing_credential_env}",
                        f"set {spec.missing_credential_env} and run: aikito sync mcp",
                    )
                )
            else:
                findings.append(
                    _fail(
                        f"{spec.agent} × {spec.server}: managed entry missing from config",
                        "aikito sync mcp",
                    )
                )
        elif st == "ERROR":
            findings.append(
                _fail(
                    f"{spec.agent} × {spec.server}: config parse error",
                    "aikito sync mcp",
                )
            )

    if drift_count == 0 and checked > 0:
        findings.append(_ok(f"MCP fingerprints OK ({checked} entries)"))
    elif checked == 0:
        findings.append(_ok("No managed MCP entries to check"))

    try:
        subagent_views = inspection.subagent_views
    except SubagentConfigError as exc:
        findings.append(_fail(f"Cannot build subagent synchronization plan: {exc}"))
        return DoctorSection(name="Drift", findings=findings)

    subagent_checked = 0
    subagent_issues = 0
    for view in subagent_views:
        if view.status in (InspectionStatus.SKIP, InspectionStatus.ORPHAN):
            continue
        subagent_name = view.resource_name
        if subagent_name == "*":
            continue

        agent_name = view.agent
        target_path = view.target_path
        reason = view.reason
        subagent_checked += 1
        target = _home_rel(target_path, home) if target_path else ""
        target_key = f"{agent_name}/{subagent_name}"
        if view.status == InspectionStatus.MISSING:
            subagent_issues += 1
            findings.append(
                _fail(
                    f"{target_key}: managed subagent missing ({target})",
                    "aikito sync subagents",
                )
            )
        elif view.status == InspectionStatus.UPDATE:
            subagent_issues += 1
            findings.append(
                _fail(
                    f"{target_key}: managed subagent drift ({target})",
                    "aikito sync subagents",
                )
            )
        elif view.status == InspectionStatus.CONFLICT:
            subagent_issues += 1
            findings.append(
                _fail(
                    f"{target_key}: unmanaged target conflict ({target})",
                    f"aikito sync subagents --force {target_key}",
                )
            )
        elif view.status == InspectionStatus.ERROR:
            subagent_issues += 1
            findings.append(
                _fail(
                    f"{target_key}: {reason}",
                    f"Check subagents/{subagent_name}.md",
                )
            )

    if subagent_checked == 0:
        findings.append(_ok("No managed subagent entries to check"))
    elif subagent_issues == 0:
        findings.append(_ok(f"Subagent managed files OK ({subagent_checked} entries)"))

    return DoctorSection(name="Drift", findings=findings)


# ---------------------------------------------------------------------------
# §6 Security & Permissions
# ---------------------------------------------------------------------------


def check_security(aikito_dir: Path, home: Path) -> DoctorSection:
    """Check file permissions and security-sensitive configurations."""
    findings: list[Finding] = []

    # 5a. Platform synchronization capability
    if is_windows():
        if can_symlink():
            findings.append(_ok("Windows Developer Mode / symlink support: enabled"))
        else:
            findings.append(
                _fail(
                    "Windows Developer Mode is disabled: symbolic links cannot be created",
                    "Enable Developer Mode in Windows Settings: Settings -> System -> For developers -> Developer Mode (On)",
                )
            )

    # 5b. Credential config files must have secure permissions
    try:
        specs = load_agent_specs(aikito_dir, home)
        cred_issues = 0
        cred_checked = 0
        seen_paths: set[Path] = set()
        for spec in specs:
            if not spec.contains_secret or spec.config_path in seen_paths:
                continue
            seen_paths.add(spec.config_path)
            if not spec.config_path.exists():
                continue
            cred_checked += 1
            is_secure, desc = check_credential_permissions(spec.config_path)
            if not is_secure:
                cred_issues += 1
                display = _home_rel(spec.config_path, home)
                fix_cmd = get_permission_fix_cmd(spec.config_path)

                if desc.startswith("ACL unchecked"):
                    findings.append(
                        _warn(
                            f"Credential file ACL could not be verified ({desc}): {display}",
                            fix_cmd,
                        )
                    )
                else:
                    findings.append(
                        _fail(
                            f"Credential file has insecure permissions ({desc}): {display}",
                            fix_cmd,
                        )
                    )
        if cred_checked > 0 and cred_issues == 0:
            findings.append(
                _ok(f"Credential file permissions OK ({cred_checked} files)")
            )
        elif cred_checked == 0:
            findings.append(_ok("No secret-bearing credential config files detected"))
    except MCPConfigError:
        pass

    # 5c. .gitignore covers .local/state/
    gitignore = aikito_dir / ".gitignore"
    if gitignore.is_file():
        content = gitignore.read_text(encoding="utf-8")
        if ".local/state" not in content and ".local/" not in content:
            findings.append(
                _warn(
                    "Workspace .gitignore may not cover .local/state/ (MCP state & backups)",
                    "Add '/.local/' to .gitignore",
                )
            )
        else:
            findings.append(_ok(".gitignore covers .local/state/"))

    return DoctorSection(name="Security", findings=findings)


# ---------------------------------------------------------------------------
# §7 Runtime Environment
# ---------------------------------------------------------------------------


def _check_claude_version() -> Finding | None:
    try:
        res = subprocess.run(
            ["claude", "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode != 0:
            return None
        text = res.stdout.strip()
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
        if match:
            major, minor, patch = map(int, match.groups())
            version_tuple = (major, minor, patch)
            if version_tuple < (2, 1, 277):
                return _fail(
                    f"Claude Code {major}.{minor}.{patch} is below minimum required 2.1.277 "
                    "for AGENTS.md support. Please upgrade claude."
                )
            return _ok(f"Claude Code version {major}.{minor}.{patch} (>= 2.1.277)")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def check_environment(aikito_dir: Path, home: Path) -> DoctorSection:
    """Check runtime environment: AIKITO_DIR, interpreter consistency, agent CLIs."""
    findings: list[Finding] = []

    # 6a. AIKITO_DIR resolves to a valid workspace
    env_dir = os.environ.get("AIKITO_DIR")
    if env_dir:
        env_path = Path(env_dir).expanduser().resolve()
        if env_path != aikito_dir:
            findings.append(
                _warn(
                    f"$AIKITO_DIR ({env_dir}) resolved to {env_path}, but aikito_dir={aikito_dir}",
                )
            )
        elif not env_path.exists():
            findings.append(
                _fail(
                    f"$AIKITO_DIR points to non-existent path: {env_dir}",
                )
            )
        else:
            findings.append(_ok(f"$AIKITO_DIR → {_home_rel(env_path, home)}"))
    else:
        findings.append(
            _ok(
                "AIKITO_DIR not set; using configured workspace: "
                f"{_home_rel(aikito_dir, home)}"
            )
        )

    # 6b. Interpreter consistency: $PATH python/python3 vs sys.executable.
    # Skip when running inside a virtual environment (pip/pipx/uv installs):
    # the PATH interpreter will always differ from the venv interpreter, and
    # "adjust the shebang" is meaningless for a pip console_script entry point.
    in_venv = sys.prefix != sys.base_prefix or bool(os.environ.get("VIRTUAL_ENV"))
    if in_venv:
        findings.append(
            _ok("Interpreter: running inside a virtual environment (pip/uv install)")
        )
    elif is_windows():
        path_python = (
            shutil.which("python") or shutil.which("py") or shutil.which("python3")
        )
    else:
        path_python = shutil.which("python3") or shutil.which("python")

    if not in_venv:
        running = sys.executable
        if path_python:
            try:
                path_resolved = Path(path_python).resolve()
                running_resolved = Path(running).resolve()
                if os.path.normcase(str(path_resolved)) != os.path.normcase(
                    str(running_resolved)
                ):
                    fix_hint = (
                        "Adjust PATH so the intended Python environment is first"
                        if is_windows()
                        else "Adjust $PATH or the aikito shebang to use the same interpreter"
                    )
                    findings.append(
                        _warn(
                            f"$PATH interpreter ({path_python}) differs from running interpreter ({running})",
                            fix_hint,
                        )
                    )
                else:
                    findings.append(_ok(f"Interpreter consistent: {path_python}"))
            except Exception:  # noqa: BLE001
                findings.append(_warn("Cannot compare interpreter paths"))
        else:
            name = "python or py" if is_windows() else "python3"
            findings.append(_warn(f"{name} not found in $PATH"))

    # 6c. Agent CLI availability

    try:
        definitions = load_agent_definitions(aikito_dir, home).values()
    except AgentRegistryError:
        definitions = (bundled_agent(name, home) for name in BUILTIN_AGENTS)
    commands = dict.fromkeys(
        command
        for definition in definitions
        if definition.detect
        for command in definition.detect.commands
    )
    found_clis: list[str] = []
    for binary in commands:
        label = binary
        if shutil.which(binary):
            findings.append(_ok(f"{label} CLI found ({binary})"))
            found_clis.append(label)
            if binary == "claude":
                v_finding = _check_claude_version()
                if v_finding:
                    findings.append(v_finding)

    if not found_clis:
        findings.append(
            _warn(
                "No supported agent CLI found in $PATH (install at least one: "
                f"{', '.join(sorted(commands))})"
            )
        )

    return DoctorSection(name="Environment", findings=findings)


# ---------------------------------------------------------------------------
# §8 Conflict Markers
# ---------------------------------------------------------------------------


def check_conflict_markers(aikito_dir: Path, home: Path) -> DoctorSection:
    """Detect Git conflict markers in memory notes and workspace config files."""
    findings: list[Finding] = []
    checked = 0

    # --- collect files to scan ---

    # 1. Memory notes: global memory/notes/*.md and projects/*/memory/notes/*.md
    md_files: list[Path] = []
    for scope_dir, _label, _proj in _memory_scope_dirs(aikito_dir):
        notes_dir = scope_dir / "notes"
        if notes_dir.is_dir():
            md_files.extend(sorted(notes_dir.glob("*.md")))

    # 2. Top-level TOML config files
    toml_files: list[Path] = []
    cfg_path = get_workspace_config_path(aikito_dir)
    if cfg_path:
        toml_files.append(cfg_path)
    for name in ("skills.toml", "layout.toml"):
        p = aikito_dir / name
        if p.is_file():
            toml_files.append(p)

    # 3. mcps/*.toml
    agents_dir = aikito_dir / "agents"
    if agents_dir.is_dir():
        toml_files.extend(sorted(agents_dir.glob("*.toml")))
    subagents_dir = aikito_dir / "subagents"
    if subagents_dir.is_dir():
        md_files.extend(sorted(subagents_dir.glob("*.md")))
    mcps_dir = aikito_dir / "mcps"
    if mcps_dir.is_dir():
        toml_files.extend(sorted(mcps_dir.glob("*.toml")))

    # 4. projects/*/agent.toml
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj in sorted(projects_dir.iterdir()):
            agent_toml = proj / "agent.toml"
            if agent_toml.is_file():
                toml_files.append(agent_toml)

    # --- scan markdown files ---
    for path in md_files:
        if not path.is_file():
            continue
        checked += 1
        rel = _home_rel(path, home)
        blocking_lines, isolated_lines = find_conflict_marker_lines(path)
        for lineno in blocking_lines:
            findings.append(
                _fail(
                    f"{rel}:{lineno}: Git conflict marker detected",
                    _CONFLICT_FIX,
                )
            )
        for lineno in isolated_lines:
            findings.append(
                _warn(
                    f"{rel}:{lineno}: isolated Git conflict marker or heading underline",
                    "Review file to confirm if this line is an intentional heading or unresolved conflict",
                )
            )

    # --- scan TOML files ---
    for path in toml_files:
        if not path.is_file():
            continue
        checked += 1
        rel = _home_rel(path, home)
        blocking_lines, _ = find_conflict_marker_lines(path)
        for lineno in blocking_lines:
            findings.append(
                _fail(
                    f"{rel}:{lineno}: Git conflict marker detected",
                    _CONFLICT_FIX,
                )
            )

    # --- summary ---
    if not findings:
        findings.append(_ok(f"No conflict markers detected ({checked} files checked)"))

    return DoctorSection(name="ConflictMarkers", findings=findings)


def run_doctor_fixes(aikito_dir: Path, home: Path | None = None) -> list[str]:
    """Apply safe Agent registry fixes and abandoned temporary state cleanup."""
    fixes: list[str] = []
    resolved_home = home or Path.home()
    try:
        fixes.extend(clean_local_state(resolved_home))
    except (OSError, RuntimeError):
        # Leave failures visible in the diagnostic pass after fixes.
        pass
    agents_path = aikito_dir / "agents"
    if agents_path.is_dir():
        try:
            installed_agents = detected_agent_names(
                detect_existing_agents(resolved_home)
            )
            fixes.extend(
                add_missing_agent_fields(
                    agents_path, load_agents_template(), installed_agents
                )
            )
        except (OSError, tomllib.TOMLDecodeError):
            pass

    claude_toml = aikito_dir / "agents" / "claude-code.toml"
    if is_outdated_claude_code_config(claude_toml):
        try:
            content = claude_toml.read_text(encoding="utf-8")
            new_content = re.sub(
                r'(project_instruction_path\s*=\s*)".claude/CLAUDE.md"',
                r'\1"AGENTS.md"',
                content,
            )
            if new_content != content:
                claude_toml.write_text(new_content, encoding="utf-8")
                fixes.append(
                    "agents/claude-code.toml: updated project_instruction_path to 'AGENTS.md'"
                )
        except OSError:
            pass

    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj_dir in sorted(projects_dir.iterdir()):
            agent_toml = proj_dir / "agent.toml"
            if not agent_toml.is_file():
                continue
            try:
                p_doc = tomllib.loads(agent_toml.read_text(encoding="utf-8"))
                binding = resolve_project_binding(p_doc, resolved_home)
                for entry in binding.active_entries:
                    co = entry.resolved_path
                    if not co.is_dir() or not is_git_repository(co):
                        continue
                    to_add = []
                    overlay_link = co / ".agents" / "AGENTS.md"
                    canonical_agents = proj_dir / "AGENTS.md"
                    if (
                        overlay_link.is_symlink()
                        and inspect_link_target(
                            overlay_link, canonical_agents
                        ).link_points_to_canonical
                    ):
                        to_add.append(".agents/AGENTS.md")
                    mem_path = co / ".agents" / "memory"
                    canonical_memory = proj_dir / "memory"
                    if (
                        mem_path.is_symlink()
                        and inspect_link_target(
                            mem_path, canonical_memory
                        ).link_points_to_canonical
                    ):
                        to_add.append(".agents/memory")
                    elif mem_path.is_dir():
                        for child in sorted(mem_path.iterdir()):
                            expected_canon = canonical_memory / child.name
                            if (
                                child.is_symlink()
                                and inspect_link_target(
                                    child, expected_canon
                                ).link_points_to_canonical
                            ):
                                to_add.append(".agents/memory")
                                break
                    skills_dir = co / ".agents" / "skills"
                    if skills_dir.is_dir():
                        for child in sorted(skills_dir.iterdir()):
                            canonical_skill = aikito_dir / "skills" / child.name
                            if (
                                child.is_symlink()
                                and inspect_link_target(
                                    child, canonical_skill
                                ).link_points_to_canonical
                            ):
                                to_add.append(f".agents/skills/{child.name}")
                    if to_add:
                        status = check_git_exclude_entries(co, to_add)
                        missing = [
                            item for item, excluded in status.items() if not excluded
                        ]
                        if missing:
                            if add_git_exclude_entries(co, missing):
                                fixes.append(
                                    f"Project '{proj_dir.name}': added git exclude entries: {', '.join(missing)}"
                                )
            except (OSError, tomllib.TOMLDecodeError):
                pass

    global_agents = get_global_instruction_path(aikito_dir)
    try:
        projects = collect_project_summaries(aikito_dir, resolved_home)
        has_overlay = _has_overlay_projects(projects)
        status, _ = check_global_overlay_guidance_status(global_agents)
        if (has_overlay and status != "OK") or status == "CORRUPTED":
            ok, msg = ensure_global_overlay_guidance(global_agents, force_recover=True)
            if ok and msg:
                fixes.append(msg)
    except OSError:
        pass

    return fixes


def check_local_state(home: Path) -> DoctorSection:
    findings = inspect_local_state(home)
    if not findings:
        findings.append(
            _ok("No stale or unverifiable local skill state or checkout approval")
        )
    return DoctorSection(name="LocalState", findings=findings)


def _find_agent_references(aikito_dir: Path, agent_name: str) -> list[str]:
    references: list[str] = []
    subagents_dir = aikito_dir / "subagents"
    if subagents_dir.is_dir():
        from .workspace.layout import WorkspaceLayoutError, parse_subagent_file

        for path in sorted(subagents_dir.glob("*.md")):
            try:
                metadata, _ = parse_subagent_file(path)
                if agent_name in metadata["agents"]:
                    references.append(f"subagents/{path.name}:agents")
            except (OSError, WorkspaceLayoutError):
                references.append(f"subagents/{path.name} (cannot verify references)")

    mcps_dir = aikito_dir / "mcps"
    if mcps_dir.is_dir():
        for mcp_path in sorted(mcps_dir.glob("*.toml")):
            try:
                document = tomllib.loads(mcp_path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                references.append(f"mcps/{mcp_path.name} (cannot verify references)")
                continue

            pending = [document]
            found = False
            while pending and not found:
                value = pending.pop()
                if not isinstance(value, dict):
                    continue
                agents = value.get("agents")
                if isinstance(agents, list) and agent_name in agents:
                    found = True
                    break
                pending.extend(
                    child for child in value.values() if isinstance(child, dict)
                )
            if found:
                references.append(f"mcps/{mcp_path.name}:agents")
    return references


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run_doctor(
    aikito_dir: Path,
    home: Path,
    stale_days: int | None = None,
    on_progress: Callable[[str | None], None] | None = None,
) -> DoctorReport:
    """Run all diagnostic checks and return a structured DoctorReport."""
    inspection = create_inspection_context(aikito_dir, home)
    steps = [
        (
            "Symlinks",
            lambda: check_symlinks(aikito_dir, home, inspection=inspection),
        ),
        ("Orphans", lambda: check_orphans(aikito_dir, home, inspection=inspection)),
        ("LocalState", lambda: check_local_state(home)),
        (
            "Memory",
            lambda: check_memory_integrity(
                aikito_dir, home, stale_days_override=stale_days
            ),
        ),
        ("Drift", lambda: check_drift(aikito_dir, home, inspection=inspection)),
        ("Security", lambda: check_security(aikito_dir, home)),
        ("Environment", lambda: check_environment(aikito_dir, home)),
        ("Adoption", lambda: check_adoption(aikito_dir, home)),
        ("ConflictMarkers", lambda: check_conflict_markers(aikito_dir, home)),
        ("Projects", lambda: check_projects(aikito_dir, home)),
        # Keep check_config_syntax last: it's the slowest section (parses every
        # workspace config file), so cheaper checks report first.
        ("Configuration", lambda: check_config_syntax(aikito_dir, home)),
    ]
    sections = []
    try:
        for name, check_fn in steps:
            if on_progress:
                on_progress(name)
            sections.append(check_fn())
    finally:
        if on_progress:
            on_progress(None)
    return DoctorReport(sections=sections)
