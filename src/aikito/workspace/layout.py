"""Required workspace layout gate and canonical Agent/subagent file parsing."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path
from typing import Any

from ..naming import validate_resource_name
from .tx_state import WorkspaceCoreError, pending_kinds

LAYOUT_FILE = "layout.toml"
LAYOUT_CONTENT = "version = 2\n"
_LEGACY_FILES = ("agents.toml", "subagents.toml")


def content_digest(content: bytes) -> str:
    """Hash file bytes, ignoring CRLF/LF differences for text content."""
    if b"\0" not in content:
        content = content.replace(b"\r\n", b"\n")
    return hashlib.sha256(content).hexdigest()


class WorkspaceLayoutError(ValueError):
    """The workspace needs migration or has an invalid resource layout."""


def _marker_version(root: Path) -> int | None:
    path = root / LAYOUT_FILE
    if not path.exists() and not path.is_symlink():
        return None
    if not path.is_file() or path.is_symlink():
        raise WorkspaceLayoutError(f"Unsafe workspace layout marker: {path}")
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise WorkspaceLayoutError(f"Invalid workspace layout marker: {path}") from exc
    if set(document) != {"version"} or type(document["version"]) is not int:
        raise WorkspaceLayoutError(f"Invalid workspace layout marker: {path}")
    return document["version"]


def require_current_layout(root: Path) -> None:
    """Reject legacy or incomplete workspaces before normal operations."""
    try:
        if "layout" in pending_kinds((root,)):
            raise WorkspaceLayoutError(
                f"Workspace migration is incomplete: {root}\n"
                "Run: aikito migrate workspace-resources"
            )
    except WorkspaceCoreError as exc:
        raise WorkspaceLayoutError(
            f"Unsafe workspace transaction state: {exc}"
        ) from exc
    version = _marker_version(root)
    legacy = [
        name
        for name in _LEGACY_FILES
        if (root / name).exists() or (root / name).is_symlink()
    ]
    if version == 2 and not legacy:
        for name in ("agents", "subagents"):
            directory = root / name
            if not directory.is_dir() or directory.is_symlink():
                raise WorkspaceLayoutError(
                    f"Workspace resource directory missing or unsafe: {directory}"
                )
        return
    command = "aikito migrate workspace-resources"
    if version is None or legacy:
        raise WorkspaceLayoutError(
            f"Workspace needs migration: {root}\n"
            f"Run: {command} --dry-run\nThen: {command}"
        )
    raise WorkspaceLayoutError(
        f"Unsupported workspace layout version {version}: {root}"
    )


def load_agent_document(root: Path) -> dict[str, Any]:
    """Load only per-Agent TOML files in a migrated workspace."""
    require_current_layout(root)
    return _read_agent_files(root)


def _read_agent_files(root: Path) -> dict[str, Any]:
    directory = root / "agents"
    if not directory.is_dir() or directory.is_symlink():
        raise WorkspaceLayoutError(f"Agents directory missing or unsafe: {directory}")
    agents: dict[str, Any] = {}
    for path in sorted(directory.iterdir()):
        if path.name in (".DS_Store", "Thumbs.db", "desktop.ini"):
            continue
        if path.suffix != ".toml" or validate_resource_name(path.stem, "agent"):
            raise WorkspaceLayoutError(f"Unsupported Agent entry: {path}")
        if not path.is_file() or path.is_symlink():
            raise WorkspaceLayoutError(f"Unsafe Agent entry: {path}")
        try:
            document = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise WorkspaceLayoutError(f"Invalid Agent file: {path}") from exc
        table = document.get("agents")
        if (
            set(document) != {"agents"}
            or not isinstance(table, dict)
            or set(table) != {path.stem}
            or not isinstance(table[path.stem], dict)
        ):
            raise WorkspaceLayoutError(
                f"Agent file must contain only [agents.{path.stem}]: {path}"
            )
        agents[path.stem] = table[path.stem]
    return {"agents": agents}


def _parse_subagent_text(path: Path | str, content: str) -> tuple[dict[str, Any], str]:
    def reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise WorkspaceLayoutError(f"Duplicate subagent object key: {path}")
            value[key] = item
        return value

    def reject_constant(value: str) -> None:
        raise WorkspaceLayoutError(f"Unsupported subagent value {value}: {path}")

    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise WorkspaceLayoutError(f"Subagent frontmatter missing: {path}")
    closing = next(
        (index for index, line in enumerate(lines[1:], 1) if line.strip() == "---"),
        None,
    )
    if closing is None:
        raise WorkspaceLayoutError(f"Subagent frontmatter is incomplete: {path}")
    metadata: dict[str, Any] = {}
    for line in lines[1:closing]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise WorkspaceLayoutError(f"Invalid subagent metadata: {path}")
        key, raw = line.split(":", 1)
        key = key.strip()
        if not re.fullmatch(r"[a-z][a-z0-9-]*", key) or key in metadata:
            raise WorkspaceLayoutError(f"Invalid or duplicate subagent key: {path}")
        try:
            metadata[key] = json.loads(
                raw.strip(),
                object_pairs_hook=reject_duplicate_pairs,
                parse_constant=reject_constant,
            )
        except json.JSONDecodeError as exc:
            raise WorkspaceLayoutError(
                f"Invalid subagent value for {key}: {path}"
            ) from exc
    if (
        not isinstance(metadata.get("description"), str)
        or not metadata["description"].strip()
    ):
        raise WorkspaceLayoutError(f"Subagent description missing: {path}")
    agents = metadata.get("agents")
    if (
        not isinstance(agents, list)
        or not agents
        or any(
            not isinstance(name, str) or validate_resource_name(name, "agent")
            for name in agents
        )
        or len(set(agents)) != len(agents)
    ):
        raise WorkspaceLayoutError(f"Subagent agents list invalid: {path}")
    if any(
        key not in ("description", "agents")
        and (validate_resource_name(key, "agent") or not isinstance(value, dict))
        for key, value in metadata.items()
    ):
        raise WorkspaceLayoutError(f"Subagent platform config invalid: {path}")
    body = "".join(lines[closing + 1 :])
    if not body.strip():
        raise WorkspaceLayoutError(f"Subagent instructions missing: {path}")
    return metadata, body


def parse_subagent_text(content: str) -> tuple[dict[str, Any], str]:
    """Validate canonical subagent content without accessing the filesystem."""
    return _parse_subagent_text("<subagent payload>", content)


def parse_subagent_file(path: Path) -> tuple[dict[str, Any], str]:
    """Parse the strict JSON-valued frontmatter used by canonical subagents."""
    if not path.is_file() or path.is_symlink():
        raise WorkspaceLayoutError(f"Unsafe subagent file: {path}")
    with path.open("r", encoding="utf-8", newline="") as stream:
        return _parse_subagent_text(path, stream.read())


def render_subagent_text(
    metadata: dict[str, Any], body: str, comments: str = ""
) -> str:
    lines = ["---\n", comments]
    for key in (
        "description",
        "agents",
        *sorted(set(metadata) - {"description", "agents"}),
    ):
        lines.append(
            f"{key}: {json.dumps(metadata[key], ensure_ascii=False, sort_keys=True)}\n"
        )
    lines.append("---\n")
    lines.append(body)
    return "".join(lines)
