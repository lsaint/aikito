"""Workspace template loading and rendering for ``aikito init``.

Template files live under ``templates/`` within the package so the source
checkout root stays free of workspace-shaped files. Agent definitions are installed as one ``agents/<name>.toml`` file per
detected Agent. Doctor uses those bundled fragments to compare default fields. Other templates are loaded as individual files, and ``skills/`` holds
the bundled skills. ``render_workspace_files`` drives every file that lands in
a fresh workspace; ``render_project_files`` handles project-level templates.
"""

import functools
import shutil
from pathlib import Path

from .agents import (
    BUILTIN_AGENTS,
    bundled_agent,
    check_agent_availability,
)
from .compat import _package_resource_dir


@functools.cache
def _resolve_templates_dir() -> Path:
    """Return the path to the bundled templates/ package data directory."""
    return _package_resource_dir("templates")


BUNDLED_SKILL_NAMES = ("aikito", "durable-memory")
BUNDLED_SKILL_REFERENCE_FILES = (
    "skills/aikito/references/adoption.md",
    "skills/aikito/references/installation.md",
    "skills/aikito/references/projects.md",
)

# Workspace-level destinations and their source assets under templates/.
# Agent fragments are rendered into separate files during initialization.
TEMPLATE_FILES: list[tuple[str, str, str]] = [
    ("config.toml", "config.toml", "Workspace config template"),
    ("skills.toml", "skills.toml", "Global skills config"),
    ("global/AGENTS.md", "global/AGENTS.md", "Global agent instructions"),
    (".gitignore", "gitignore", "Workspace .gitignore with leading slashes"),
    (
        ".gitattributes",
        "gitattributes",
        "Workspace .gitattributes enforcing LF line endings",
    ),
    ("layout.toml", "layout.toml", "Workspace resource layout version"),
]

# Project-level template destinations under projects/<name>/. Destination keys
# mark each rewrite rule below for readability.
PROJECT_TEMPLATE_FILES: list[tuple[str, str]] = [
    ("AGENTS.md", "project/AGENTS.md"),
]


class TemplateError(RuntimeError):
    """Raised when a required template asset is missing from templates/."""

    pass


def _template_path(name: str) -> Path:
    path = _resolve_templates_dir() / name
    if not path.is_file() and not path.is_dir():
        raise TemplateError(
            f"Workspace template not found: {path}. "
            "The templates/ directory may be incomplete."
        )
    return path


def load_template(name: str) -> str:
    return _template_path(name).read_text(encoding="utf-8")


def load_global_agents_template() -> str:
    return load_template("global/AGENTS.md")


def load_default_memory_instruction() -> str:
    return load_global_agents_template().rstrip()


def load_agents_template() -> str:
    return _join_agent_templates(tuple(BUILTIN_AGENTS))


def filter_agents_template(agent_names: tuple[str, ...]) -> str:
    """Render the registry using only the selected per-Agent templates."""
    selected = set(agent_names)
    ordered_names = tuple(name for name in BUILTIN_AGENTS if name in selected)
    return _join_agent_templates(ordered_names)


def _join_agent_templates(agent_names: tuple[str, ...]) -> str:
    parts = [load_template("agents/_header.toml").rstrip()]
    parts.extend(load_template(f"agents/{name}.toml").strip() for name in agent_names)
    if not agent_names:
        parts.append("[agents]")
    return "\n\n".join(parts) + "\n"


def detect_existing_agents(home: Path) -> list[tuple[str, Path]]:
    """Return installed registry agents in template order."""
    detected = []
    for name in BUILTIN_AGENTS:
        agent = bundled_agent(name, home)
        if not check_agent_availability(agent, home).is_installed:
            continue
        detect = agent.detect
        executable = (
            next(
                (
                    value
                    for command in detect.commands
                    if (value := shutil.which(command))
                ),
                None,
            )
            if detect is not None
            else None
        )
        marker = (
            next((home / path for path in detect.paths if (home / path).exists()), home)
            if detect is not None
            else home
        )
        detected.append(
            (agent.display_name, Path(executable) if executable else marker)
        )
    return detected


def detected_agent_names(
    detected_agents: list[tuple[str, Path]],
) -> tuple[str, ...]:
    detected_display_names = {name for name, _ in detected_agents}
    return tuple(
        name
        for name in BUILTIN_AGENTS
        if bundled_agent(name, Path.home()).display_name in detected_display_names
    )


def bundled_skill_path(name: str) -> Path:
    return _resolve_templates_dir() / "skills" / name


def verify_templates() -> list[str]:
    """Return validation errors for every required workspace template asset."""
    templates_dir = _resolve_templates_dir()
    required_files = [
        *(template_name for _dest, template_name, _description in TEMPLATE_FILES),
        *(template_name for _dest, template_name in PROJECT_TEMPLATE_FILES),
        *(f"agents/{name}.toml" for name in BUILTIN_AGENTS),
        *(f"skills/{name}/SKILL.md" for name in BUNDLED_SKILL_NAMES),
        *BUNDLED_SKILL_REFERENCE_FILES,
    ]
    return [
        f"Workspace template not found: {templates_dir / name}"
        for name in required_files
        if not (templates_dir / name).is_file()
    ]


def render_workspace_files(
    target_dir: Path | str, installed_agent_names: tuple[str, ...]
) -> list[tuple[Path, str, str]]:
    """Return (destination, content, description) for each workspace template."""
    target_dir = Path(target_dir)
    rendered = []
    for dest_rel, template_name, description in TEMPLATE_FILES:
        if dest_rel == "layout.toml":
            for name in installed_agent_names:
                rendered.append(
                    (
                        target_dir / "agents" / f"{name}.toml",
                        load_template(f"agents/{name}.toml"),
                        f"{name} Agent definition",
                    )
                )
        rendered.append(
            (target_dir / dest_rel, load_template(template_name), description)
        )
    return rendered


def render_project_files(project_dir: Path | str) -> list[tuple[Path, str]]:
    """Return (destination, content) for project-level template files."""
    project_dir = Path(project_dir)
    return [
        (project_dir / dest_rel, load_template(template_name))
        for dest_rel, template_name in PROJECT_TEMPLATE_FILES
    ]


__all__ = [
    "BUNDLED_SKILL_NAMES",
    "TemplateError",
    "bundled_skill_path",
    "detect_existing_agents",
    "detected_agent_names",
    "filter_agents_template",
    "load_agents_template",
    "load_default_memory_instruction",
    "load_global_agents_template",
    "render_project_files",
    "render_workspace_files",
    "verify_templates",
]
