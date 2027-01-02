"""Configuration syntax, adoption, conflict-marker, and static-validation checks."""

from __future__ import annotations

import json
import tomllib
from dataclasses import replace
from pathlib import Path

from ..adopt import build_adopt_plan, collect_adopt_findings, summarize_adopt_plan
from ..agents import (
    AgentRegistryError,
    check_agent_availability,
    is_outdated_claude_code_config,
)
from ..config import get_workspace_config_path
from ..conflict import CONFLICT_FIX_HINT as _CONFLICT_FIX
from ..conflict import find_conflict_marker_lines
from ..conflict import has_any_conflict_markers as _has_conflict_markers
from ..diagnostics import Finding, FindingAction
from ..mcp import MCPConfigError
from ..mcp.adapters import get_mcp_adapter
from ..registry import missing_agent_fields
from ..report_models import DoctorSection
from ..static_validation import collect_static_validation_findings
from ..subagent import SubagentConfigError, validate_platform_opts
from ..templating import (
    detect_existing_agents,
    detected_agent_names,
    load_agents_template,
)
from ..workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)
from ..workspace.layout import WorkspaceLayoutError, load_agent_document
from .common import _fail, _home_rel, _memory_scope_dirs, _ok, _warn


def check_adoption(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Report pending or blocked adoption without applying or skipping resources."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    registered_agents = None
    if (aikito_dir / "agents").is_dir():
        try:
            registered_agents = inspection.agents
        except AgentRegistryError:
            registered_agents = None
    plan = build_adopt_plan(aikito_dir, home, registered_agents=registered_agents)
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


def _check_agents_syntax(
    aikito_dir: Path,
    home: Path,
    inspection: WorkspaceInspectionContext,
    findings: list[Finding],
) -> None:
    agents_dir = aikito_dir / "agents"
    if not agents_dir.is_dir():
        findings.append(_fail("agents: directory not found"))
        return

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
        definitions = inspection.agents
        for agent_name in sorted(registered_agents):
            if check_agent_availability(definitions[agent_name], home).is_not_installed:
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


def _check_native_agent_configs(
    home: Path,
    inspection: WorkspaceInspectionContext,
    findings: list[Finding],
) -> None:
    try:
        agents = inspection.agents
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


def _check_subagent_schema(
    inspection: WorkspaceInspectionContext,
    findings: list[Finding],
) -> None:
    try:
        agents = inspection.agents
        defs = inspection.subagent_definitions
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


def check_config_syntax(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Validate syntax of all TOML/JSON workspace config files."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    # Optional workspace config (config.toml)
    cfg_path = get_workspace_config_path(aikito_dir)
    if cfg_path:
        try:
            cfg_text = cfg_path.read_text(encoding="utf-8", errors="replace")
            if not _has_conflict_markers(cfg_text):
                tomllib.loads(cfg_text)
                findings.append(_ok(f"{cfg_path.name}: valid TOML"))
        except tomllib.TOMLDecodeError as exc:
            findings.append(_fail(f"{cfg_path.name}: TOML parse error — {exc}"))

    # 3a. Canonical workspace configuration and Agent files
    layout_path = aikito_dir / "layout.toml"
    if not layout_path.is_file():
        findings.append(_fail("layout.toml: file not found"))
    else:
        layout_text = layout_path.read_text(encoding="utf-8", errors="replace")
        if not _has_conflict_markers(layout_text):
            try:
                tomllib.loads(layout_text)
                findings.append(_ok("layout.toml: valid TOML"))
            except tomllib.TOMLDecodeError as exc:
                findings.append(_fail(f"layout.toml: TOML parse error — {exc}"))

    skills_snap = inspection.skills_config
    if not skills_snap.exists:
        findings.append(_fail("skills.toml: file not found"))
    elif skills_snap.has_conflict_markers:
        pass  # already reported by check_conflict_markers
    elif isinstance(skills_snap.error, tomllib.TOMLDecodeError):
        findings.append(_fail(f"skills.toml: TOML parse error — {skills_snap.error}"))
    elif skills_snap.error is not None:
        findings.append(_fail(f"skills.toml: read error — {skills_snap.error}"))
    else:
        findings.append(_ok("skills.toml: valid TOML"))

    _check_agents_syntax(aikito_dir, home, inspection, findings)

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
    for proj_cfg in inspection.project_configs:
        if not proj_cfg.exists or proj_cfg.has_conflict_markers:
            continue
        if isinstance(proj_cfg.error, tomllib.TOMLDecodeError):
            findings.append(
                _fail(
                    f"projects/{proj_cfg.name}/agent.toml: TOML parse error — {proj_cfg.error}"
                )
            )
            continue
        if proj_cfg.error is not None or proj_cfg.binding is None:
            continue
        findings.append(_ok(f"projects/{proj_cfg.name}/agent.toml: valid TOML"))
        binding = proj_cfg.binding
        if not binding.entries:
            findings.append(
                _warn(
                    f"projects/{proj_cfg.name}/agent.toml: missing 'path' or 'paths' field",
                )
            )
        elif not binding.active_entries:
            candidates_str = ", ".join(
                f"[{e.label}] {e.raw_path}" if e.label != "default" else e.raw_path
                for e in binding.offline_entries
            )
            findings.append(
                _ok(
                    f"projects/{proj_cfg.name}/agent.toml: "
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
            findings.append(_ok(f"projects/{proj_cfg.name}/agent.toml: {status_text}"))

    # 3c. Agent native config files
    _check_native_agent_configs(home, inspection, findings)

    # 3d. Subagent platform option schema
    _check_subagent_schema(inspection, findings)

    return DoctorSection(name="Configuration", findings=findings)


def check_conflict_markers(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Detect Git conflict markers in memory notes and workspace config files."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []
    checked = 0

    # 1. Memory notes: global memory/notes/*.md and projects/*/memory/notes/*.md
    md_files: list[Path] = []
    for scope_dir, _label, _proj in _memory_scope_dirs(
        aikito_dir, inspection.project_configs
    ):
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

    # 3. agents/*.toml, subagents/*.md, mcps/*.toml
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
    for proj_cfg in inspection.project_configs:
        if proj_cfg.config_path.is_file():
            toml_files.append(proj_cfg.config_path)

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

    if not findings:
        findings.append(_ok(f"No conflict markers detected ({checked} files checked)"))

    return DoctorSection(name="ConflictMarkers", findings=findings)


def check_validation(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Run Level 1 static validation: compatibility, scope integrity, and duplication."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings = collect_static_validation_findings(
        aikito_dir,
        home,
        inspection=inspection,
    )
    if not findings:
        findings.append(
            _ok("Agent capabilities, scope integrity, and instruction deduplication OK")
        )
    return DoctorSection(name="Validation", findings=findings)
