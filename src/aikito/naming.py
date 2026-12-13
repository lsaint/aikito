"""Pure resource naming validators and workspace marker recognition.

Kept free of internal imports so low-level storage and sync modules can validate
resource names and recognize workspaces without pulling in CLI or domain layers.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

NAME_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
SUBAGENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]*$")
PROJECT_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

WORKSPACE_FILE_MARKERS = (Path("skills.toml"),)

WORKSPACE_DIRECTORY_MARKERS = (
    Path("mcps"),
    Path("memory"),
    Path("projects"),
    Path("skills"),
    Path("global"),
)


def validate_resource_name(name: str, resource_type: str) -> Optional[str]:
    """Validate resource name conforms to kebab-case alphanumeric naming."""
    if not name or not isinstance(name, str) or not name.strip():
        return f"{resource_type.capitalize()} name cannot be empty."

    name_clean = name.strip()
    if (
        "/" in name_clean
        or "\\" in name_clean
        or "\0" in name_clean
        or ".." in name_clean
    ):
        return f"Invalid {resource_type} name '{name}'. Path separators and traversals are not allowed."

    if not NAME_PATTERN.fullmatch(name_clean):
        return (
            f"Invalid {resource_type} name '{name}'. "
            f"Must be kebab-case (lowercase alphanumeric characters separated by hyphens, e.g. 'my-{resource_type}')."
        )
    return None


def validate_memory_name(name: str) -> Optional[str]:
    """Validate memory note name conforms to kebab-case alphanumeric naming and length <= 50."""
    if not name or not isinstance(name, str) or not name.strip():
        return "Memory note name cannot be empty."

    name_clean = name.strip()
    if (
        "/" in name_clean
        or "\\" in name_clean
        or "\0" in name_clean
        or ".." in name_clean
    ):
        return f"Invalid memory note name '{name}'. Path separators and traversals are not allowed."

    if len(name_clean) > 50:
        return f"Invalid memory note name '{name}'. Length must be at most 50 characters (got {len(name_clean)})."

    if not NAME_PATTERN.fullmatch(name_clean):
        return (
            f"Invalid memory note name '{name}'. "
            f"Must be kebab-case (lowercase alphanumeric characters separated by hyphens, e.g. 'payment-idempotency')."
        )
    return None


def validate_project_name(project_name: str) -> Optional[str]:
    """Validate project identifier syntax."""
    if not project_name or not PROJECT_NAME_PATTERN.fullmatch(project_name):
        return (
            "Project name must start with a letter or digit and contain only "
            "letters, digits, dots, underscores, or hyphens."
        )
    return None


def is_recognized_workspace(target_dir: Path) -> bool:
    """Return True when target_dir contains the required Aikito workspace markers."""
    return (
        all((target_dir / marker).is_file() for marker in WORKSPACE_FILE_MARKERS)
        and all(
            (target_dir / marker).is_dir() for marker in WORKSPACE_DIRECTORY_MARKERS
        )
        and (
            (target_dir / "layout.toml").is_file()
            or (
                (target_dir / "agents.toml").is_file()
                and (target_dir / "subagents.toml").is_file()
            )
        )
    )
