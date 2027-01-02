"""Safe automated repairs executed by `aikito doctor --fix`."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from ..agents import is_outdated_claude_code_config
from ..git_ops import (
    add_git_exclude_entries,
    check_git_exclude_entries,
    is_git_repository,
)
from ..instructions import (
    check_global_overlay_guidance_status,
    ensure_global_overlay_guidance,
    get_global_instruction_path,
)
from ..local_state import clean_local_state
from ..project import collect_project_summaries, resolve_project_binding
from ..registry import add_missing_agent_fields
from ..templating import (
    detect_existing_agents,
    detected_agent_names,
    load_agents_template,
)
from .common import (
    _empty_project_leftovers,
    _managed_git_exclude_entries,
    _remove_empty_tree,
)
from .projects import _has_overlay_projects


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
    for leftover in _empty_project_leftovers(aikito_dir):
        try:
            _remove_empty_tree(leftover)
            fixes.append(f"projects/{leftover.name}: removed empty leftover directory")
        except OSError:
            pass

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
                    to_add = _managed_git_exclude_entries(co, proj_dir, aikito_dir)
                    if to_add:
                        status = check_git_exclude_entries(co, to_add)
                        missing = [
                            item for item, excluded in status.items() if not excluded
                        ]
                        if missing and add_git_exclude_entries(co, missing):
                            fixes.append(
                                f"Project '{proj_dir.name}': added git exclude entries: {', '.join(missing)}"
                            )
            except (OSError, tomllib.TOMLDecodeError):
                pass

    global_agents = get_global_instruction_path(aikito_dir)
    try:
        projects = collect_project_summaries(aikito_dir, resolved_home)
        has_overlay = _has_overlay_projects(projects)
        overlay_status, _ = check_global_overlay_guidance_status(global_agents)
        if (has_overlay and overlay_status != "OK") or overlay_status == "CORRUPTED":
            ok, msg = ensure_global_overlay_guidance(global_agents, force_recover=True)
            if ok and msg:
                fixes.append(msg)
    except OSError:
        pass

    return fixes
