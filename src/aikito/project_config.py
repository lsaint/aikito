"""Project configuration parsing, path resolution, and pure configuration transforms."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .compat import _atomic_write_text, safe_relative_path
from .toml_edit import find_key_span, find_table_span, table_headers

DEFAULT_PROJECT_SYNC_MODE = "link"


def project_sync_trigger(config: Mapping[str, Any]) -> str:
    """Validate the automatic application policy without silently enabling writes."""
    value = config.get("sync_trigger", "auto")
    if value not in ("auto", "manual"):
        raise ValueError('Project sync_trigger must be "auto" or "manual"')
    return value


def is_empty_project_leftover(project_dir: Path) -> bool:
    """Return whether a project directory holds only empty subdirectories.

    Workspace synchronization transfers files, not directories, so removing a
    project on one host can leave local scaffolding such as ``memory/notes``
    behind on others. Such a directory has no ``agent.toml`` and is not a
    project; any file or symbolic link keeps it a real (possibly broken) one.
    """
    if project_dir.is_symlink() or not project_dir.is_dir():
        return False
    try:
        return all(
            path.is_dir() and not path.is_symlink() for path in project_dir.rglob("*")
        )
    except OSError:
        return False


@dataclass(frozen=True)
class ProjectPathEntry:
    label: str
    raw_path: str
    resolved_path: Path
    exists: bool


@dataclass(frozen=True)
class ProjectBinding:
    entries: tuple[ProjectPathEntry, ...]

    @property
    def active_entries(self) -> tuple[ProjectPathEntry, ...]:
        return tuple(e for e in self.entries if e.exists)

    @property
    def offline_entries(self) -> tuple[ProjectPathEntry, ...]:
        return tuple(e for e in self.entries if not e.exists)


def resolve_project_path(raw_path: object, home: Path) -> Path | None:
    """Resolve a raw project path string relative to home."""
    if not isinstance(raw_path, str) or not raw_path:
        return None
    raw = raw_path.strip()
    if raw == "~":
        return home.resolve()
    normalized = raw.replace("\\", "/")
    if normalized.startswith("~/"):
        return (home / normalized[2:]).resolve()
    return Path(raw).expanduser().resolve()


def get_project_candidate_paths(
    config: Mapping[str, Any],
) -> tuple[tuple[str, str], ...]:
    """Extract candidate path definitions from a project's parsed agent.toml data."""
    candidates: list[tuple[str, str]] = []

    raw_paths_sec = config.get("paths")
    if isinstance(raw_paths_sec, dict):
        for key, val in raw_paths_sec.items():
            if isinstance(val, str) and val.strip():
                candidates.append((str(key), val.strip()))
    elif isinstance(raw_paths_sec, list):
        for idx, item in enumerate(raw_paths_sec, start=1):
            if isinstance(item, str) and item.strip():
                candidates.append((str(idx), item.strip()))

    if not candidates:
        raw_path = config.get("path")
        if isinstance(raw_path, list):
            for idx, item in enumerate(raw_path, start=1):
                if isinstance(item, str) and item.strip():
                    candidates.append((str(idx), item.strip()))
        elif isinstance(raw_path, str) and raw_path.strip():
            candidates.append(("default", raw_path.strip()))

    return tuple(candidates)


def resolve_project_binding(config: Mapping[str, Any], home: Path) -> ProjectBinding:
    """Resolve all configured project candidate paths and categorize them."""
    candidates = get_project_candidate_paths(config)
    entries: list[ProjectPathEntry] = []
    seen_paths: set[Path] = set()
    for label, raw in candidates:
        resolved = resolve_project_path(raw, home)
        if resolved is not None:
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            entries.append(
                ProjectPathEntry(
                    label=label,
                    raw_path=raw,
                    resolved_path=resolved,
                    exists=resolved.is_dir(),
                )
            )
    return ProjectBinding(tuple(entries))


def add_candidate_path_to_content(
    content: str, new_raw_path: str, home: Path, *, match_resolved: bool = True
) -> str | None:
    """Pure transformation of TOML content to add a new candidate path.

    Returns the updated TOML string, or None if the candidate path is already present.
    Raises ValueError if TOML is invalid or rewritten TOML fails verification.
    ``match_resolved=False`` keeps distinct raw collection members during import.
    """
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML content: {exc}") from exc

    candidates = get_project_candidate_paths(data)
    new_resolved = resolve_project_path(new_raw_path, home)
    for _, raw in candidates:
        if raw == new_raw_path or (
            match_resolved
            and new_resolved
            and resolve_project_path(raw, home) == new_resolved
        ):
            return None

    new_path_repr = json.dumps(new_raw_path)
    nl = "\r\n" if "\r\n" in content else "\n"
    headers = table_headers(content)
    first_table_start = headers[0].header_start if headers else len(content)
    paths_table = find_table_span(content, ("paths",))
    if paths_table is not None and paths_table.is_array:
        raise ValueError("Cannot add candidate path to array table [[paths]]")

    def _insert_before(offset: int, snippet: str) -> str:
        prefix = content[:offset]
        suffix = content[offset:]
        if prefix and not prefix.endswith("\n"):
            prefix += nl
        if suffix and not snippet.endswith("\n"):
            snippet += nl
        return prefix + snippet + suffix

    if paths_table is not None:
        existing_keys = (
            set(data["paths"].keys()) if isinstance(data.get("paths"), dict) else set()
        )
        idx = 1
        while f"path_{idx}" in existing_keys:
            idx += 1
        new_key = f"path_{idx}"
        prefix = content[: paths_table.end]
        suffix = content[paths_table.end :]
        if suffix:
            trimmed_prefix = prefix.rstrip("\r\n")
            trailing_ws = prefix[len(trimmed_prefix) :]
            new_content = (
                f"{trimmed_prefix}{nl}{new_key} = {new_path_repr}{trailing_ws}{suffix}"
            )
        else:
            sep = "" if not prefix or prefix.endswith("\n") else nl
            new_content = f"{prefix}{sep}{new_key} = {new_path_repr}{nl}"

    elif isinstance(data.get("paths"), dict):
        existing_keys = set(data["paths"].keys())
        idx = 1
        while f"path_{idx}" in existing_keys:
            idx += 1
        new_key = f"path_{idx}"

        span = find_key_span(content, (), "paths")
        if span is not None and content[span.value_start : span.value_end].startswith(
            "{"
        ):
            raw_val = content[span.value_start : span.value_end]
            inner = raw_val[1:-1]
            if "\n" not in raw_val:
                inner_stripped = inner.strip()
                if inner_stripped:
                    replacement = f"{{ {inner_stripped}, {new_key} = {new_path_repr} }}"
                else:
                    replacement = f"{{ {new_key} = {new_path_repr} }}"
            else:
                close_line_start = raw_val.rfind("\n") + 1
                replacement = (
                    raw_val[:close_line_start]
                    + f"    {new_key} = {new_path_repr},{nl}"
                    + raw_val[close_line_start:]
                )
            new_content = (
                content[: span.value_start] + replacement + content[span.value_end :]
            )
        else:
            new_content = _insert_before(
                first_table_start, f"[paths]{nl}{new_key} = {new_path_repr}{nl}"
            )

    elif isinstance(data.get("paths"), list):
        span = find_key_span(content, (), "paths")
        if span is not None and content[span.value_start : span.value_end].startswith(
            "["
        ):
            raw_val = content[span.value_start : span.value_end]
            if "\n" not in raw_val:
                before = raw_val[:-1].rstrip()
                sep = ", " if before and not before.endswith("[") else " "
                replacement = f"{before}{sep}{new_path_repr}]"
            else:
                close_line_start = raw_val.rfind("\n") + 1
                body = raw_val[:close_line_start]
                tail = raw_val[close_line_start:]
                # Ensure the preceding array element has a trailing comma if needed.
                body_lines = body.splitlines(keepends=True)
                for idx in range(len(body_lines) - 1, -1, -1):
                    line_no_nl = body_lines[idx].rstrip("\r\n")
                    code_part = line_no_nl.split("#", 1)[0].rstrip()
                    if not code_part:
                        continue
                    if not code_part.endswith(("[", ",")):
                        comment_part = line_no_nl[len(code_part) :]
                        line_nl = body_lines[idx][len(line_no_nl) :]
                        body_lines[idx] = f"{code_part},{comment_part}{line_nl}"
                    break
                replacement = "".join(body_lines) + f"    {new_path_repr},{nl}" + tail
            new_content = (
                content[: span.value_start] + replacement + content[span.value_end :]
            )
        else:
            new_content = _insert_before(
                first_table_start, f"paths = [{new_path_repr}]{nl}"
            )

    elif (
        "path" in data and (path_span := find_key_span(content, (), "path")) is not None
    ):
        old_val = data["path"]
        if isinstance(old_val, list):
            items = [json.dumps(p) for p in old_val] + [new_path_repr]
        else:
            items = [json.dumps(old_val), new_path_repr]
        replacement = (
            f"paths = [{nl}" + "".join(f"    {item},{nl}" for item in items) + "]"
        )
        new_content = (
            content[: path_span.line_start]
            + replacement
            + content[path_span.value_end :]
        )

    else:
        entry = f"paths = [{nl}    {new_path_repr},{nl}]{nl}"
        new_content = _insert_before(first_table_start, entry)

    if not new_content.endswith("\n"):
        new_content += nl

    try:
        verified_data = tomllib.loads(new_content)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(
            f"Failed to generate valid TOML: {exc}\nGenerated:\n{new_content}"
        ) from exc

    verified_candidates = [raw for _, raw in get_project_candidate_paths(verified_data)]
    if new_raw_path not in verified_candidates:
        raise ValueError(f"Failed to record new candidate path '{new_raw_path}'")

    return new_content


def add_candidate_path(pre_bytes: bytes, new_raw_path: str, home: Path) -> bytes | None:
    """Pure transformation of TOML bytes to add a new candidate path.

    Returns the updated UTF-8 bytes, or None if the candidate path is already present.
    """
    content = pre_bytes.decode("utf-8")
    post_content = add_candidate_path_to_content(content, new_raw_path, home)
    if post_content is None:
        return None
    return post_content.encode("utf-8")


def append_candidate_path_to_config(
    config_path: Path, new_raw_path: str, home: Path
) -> bool:
    """Append a new candidate path to an existing agent.toml if not already present.

    Returns True if appended, False if candidate already exists.
    Raises FileNotFoundError if config_path does not exist.
    Raises ValueError on invalid input or if rewritten TOML is invalid.
    """
    if not config_path.is_file():
        raise FileNotFoundError(f"Project config file not found: {config_path}")
    try:
        pre_bytes = config_path.read_bytes()
    except OSError as exc:
        raise OSError(f"Failed to read {config_path}: {exc}") from exc

    post_bytes = add_candidate_path(pre_bytes, new_raw_path, home)
    if post_bytes is None:
        return False

    _atomic_write_text(config_path, post_bytes.decode("utf-8"))
    return True


def display_project_path(path: Path | None, home: Path) -> str:
    """Display a Path object relative to home or as a clean string."""
    if path is None:
        return "-"
    resolved_home = home.resolve()
    for base in (home, resolved_home):
        displayed = safe_relative_path(path, base)
        if displayed.startswith("~/"):
            return displayed
    resolved_path = path.resolve()
    if resolved_path != path:
        displayed = safe_relative_path(resolved_path, resolved_home)
        if displayed.startswith("~/"):
            return displayed
    return path.as_posix()


def display_candidate_path(entry: ProjectPathEntry, home: Path) -> str:
    """Format a candidate path entry for user presentation."""
    if entry.exists:
        return display_project_path(entry.resolved_path, home)
    raw = entry.raw_path.strip().replace("\\", "/")
    if raw == "~" or raw.startswith("~/"):
        return raw
    unresolved = Path(raw)
    if unresolved.is_absolute():
        return display_project_path(unresolved, home)
    # Keep configured other-OS paths (e.g. D:/...) instead of cwd-resolving them.
    return raw


def candidate_path_views(
    binding: ProjectBinding, home: Path
) -> tuple[tuple[str, str, bool], ...]:
    """Produce presentation tuples (label, display_path, exists) for binding entries."""
    return tuple(
        (entry.label, display_candidate_path(entry, home), entry.exists)
        for entry in binding.entries
    )


def joined_candidate_paths(
    candidate_paths: tuple[tuple[str, str, bool], ...],
) -> str:
    """Format candidate paths into a comma-separated list."""
    if not candidate_paths:
        return "-"
    return ", ".join(path for _, path, _ in candidate_paths)
