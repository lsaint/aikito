"""Shared helpers for Aikito workspace diagnostic checks."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from ..compat import safe_relative_path
from ..diagnostics import Finding
from ..link import inspect_link_target
from ..project_config import is_empty_project_leftover
from ..workspace.inspection import ProjectConfigEntry


def _ok(message: str) -> Finding:
    return Finding(status="OK", message=message)


def _fail(message: str, fix_hint: str = "") -> Finding:
    return Finding(status="FAIL", message=message, fix_hint=fix_hint)


def _warn(message: str, fix_hint: str = "") -> Finding:
    return Finding(status="WARN", message=message, fix_hint=fix_hint)


def _home_rel(path: Path, home: Path) -> str:
    return safe_relative_path(path, home)


def _has_user_files(directory: Path) -> bool:
    """Return True if directory contains regular files, symlinks, or unreadable entries.

    Prevents misidentifying directories containing symlinks or unreadable items as empty.
    """
    try:
        for path in directory.rglob("*"):
            if path.is_symlink() or path.is_file():
                return True
    except OSError:
        return True
    return False


def _empty_project_leftovers(aikito_dir: Path) -> list[Path]:
    projects_dir = aikito_dir / "projects"
    if not projects_dir.is_dir():
        return []
    return [
        path
        for path in sorted(projects_dir.iterdir())
        if not path.name.startswith(".") and is_empty_project_leftover(path)
    ]


def _remove_empty_tree(root: Path) -> None:
    # rmdir refuses non-empty directories, so a file created concurrently survives.
    for directory, _, _ in os.walk(root, topdown=False):
        os.rmdir(directory)


def _memory_scope_dirs(
    aikito_dir: Path,
    project_configs: Sequence[ProjectConfigEntry] | None = None,
) -> list[tuple[Path, str, ProjectConfigEntry | None]]:
    """Return [(scope_dir, scope_label, proj_entry)] for global and project memory."""
    scope_dirs: list[tuple[Path, str, ProjectConfigEntry | None]] = [
        (aikito_dir / "memory", "Global", None)
    ]
    if project_configs is not None:
        for entry in project_configs:
            scope_dirs.append(
                (entry.project_dir / "memory", f"Project:{entry.name}", entry)
            )
        return scope_dirs

    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for project_dir in sorted(projects_dir.iterdir()):
            if project_dir.is_dir() and not project_dir.name.startswith("."):
                scope_dirs.append(
                    (project_dir / "memory", f"Project:{project_dir.name}", None)
                )
    return scope_dirs


def _managed_git_exclude_entries(
    checkout: Path,
    project_dir: Path,
    aikito_dir: Path,
) -> list[str]:
    """Collect Aikito-managed runtime symlinks in a checkout that belong in git exclude."""
    entries: list[str] = []
    canonical_agents = project_dir / "AGENTS.md"
    canonical_memory = project_dir / "memory"

    overlay_link = checkout / ".agents" / "AGENTS.md"
    if (
        overlay_link.is_symlink()
        and inspect_link_target(overlay_link, canonical_agents).link_points_to_canonical
    ):
        entries.append(".agents/AGENTS.md")

    mem_path = checkout / ".agents" / "memory"
    if (
        mem_path.is_symlink()
        and inspect_link_target(mem_path, canonical_memory).link_points_to_canonical
    ):
        entries.append(".agents/memory")
    elif mem_path.is_dir():
        for child in sorted(mem_path.iterdir()):
            expected_canon = canonical_memory / child.name
            if (
                child.is_symlink()
                and inspect_link_target(child, expected_canon).link_points_to_canonical
            ):
                entries.append(".agents/memory")
                break

    skills_dir = checkout / ".agents" / "skills"
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            canonical_skill = aikito_dir / "skills" / child.name
            if (
                child.is_symlink()
                and inspect_link_target(child, canonical_skill).link_points_to_canonical
            ):
                entries.append(f".agents/skills/{child.name}")

    return entries
