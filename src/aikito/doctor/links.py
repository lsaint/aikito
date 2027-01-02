"""Runtime link, orphan, drift, and local-state diagnostic checks."""

from __future__ import annotations

import json
from pathlib import Path

from ..agents import AgentRegistry, AgentRegistryError, check_target_availability
from ..diagnostics import Finding
from ..inspection import InspectionStatus
from ..local_state import inspect_local_state
from ..mcp import MCPConfigError
from ..mcp.adapters import read_all_entries
from ..report_models import DoctorSection
from ..subagent import SubagentConfigError
from ..workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)
from .common import (
    _empty_project_leftovers,
    _fail,
    _has_user_files,
    _home_rel,
    _ok,
    _warn,
)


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
        _ = inspection.agents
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
    global_skills = list(inspection.global_skills)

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
    for proj_cfg in inspection.project_configs:
        binding = proj_cfg.binding
        if binding is None:
            continue
        for entry in binding.active_entries:
            actual_proj = entry.resolved_path
            tag_str = f" [{entry.label}]" if len(binding.active_entries) > 1 else ""
            for subdir in ("memory", "skills"):
                link_path = actual_proj / ".agents" / subdir
                if link_path.is_symlink():
                    try:
                        link_path.resolve(strict=True)
                    except OSError:
                        findings.append(
                            _fail(
                                f"Project {proj_cfg.name}/.agents/{subdir}{tag_str}: dangling symlink",
                                f"aikito sync project {proj_cfg.name}",
                            )
                        )

    return DoctorSection(name="Symlinks", findings=findings)


def check_orphans(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check for orphan subagent config files and unused skill directories."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    # 2a. Subagent orphans — read directly from shared inspection context
    try:
        orphan_files = inspection.orphan_subagent_files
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
    global_skills = set(inspection.global_skills)
    project_skills = {
        skill for proj_cfg in inspection.project_configs for skill in proj_cfg.skills
    }
    all_registered_skills = global_skills | project_skills

    source_skills_dir = aikito_dir / "skills"
    if source_skills_dir.is_dir():
        orphan_skills = [
            item.name
            for item in sorted(source_skills_dir.iterdir())
            if item.is_dir() and item.name not in all_registered_skills
        ]
        if orphan_skills:
            for name in orphan_skills:
                target_dir = source_skills_dir / name
                if not _has_user_files(target_dir):
                    msg = f"skills/{name}: empty directory, safe to delete"
                    fix_hint = f"Remove the empty directory manually: {target_dir}"
                else:
                    msg = (
                        f"skills/{name}: orphan skill directory "
                        "(not in skills.toml or any project agent.toml)"
                    )
                    fix_hint = ""
                findings.append(_warn(msg, fix_hint))
        else:
            findings.append(_ok("No orphan skill directories in skills/"))

    # 2c. Project directories left empty after the project was removed elsewhere
    for leftover in _empty_project_leftovers(aikito_dir):
        findings.append(
            _warn(
                f"projects/{leftover.name}: empty leftover directory, safe to delete",
                "aikito doctor --fix",
            )
        )

    agents_skills_dir = home / ".agents" / "skills"
    if agents_skills_dir.is_dir():
        try:
            agents_dict = inspection.agents
            reg = AgentRegistry(agents_dict)
        except Exception:  # noqa: BLE001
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

    # 2d. MCP residual managed entries in agent configs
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

        agents = inspection.agents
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
                if (agent_name, srv_key) in previously_managed and (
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


def check_drift(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check MCP managed-section fingerprint drift and subagent runtime drift."""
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


def check_local_state(
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    del inspection
    findings = inspect_local_state(home)
    if not findings:
        findings.append(
            _ok("No stale or unverifiable local skill state or checkout approval")
        )
    return DoctorSection(name="LocalState", findings=findings)
