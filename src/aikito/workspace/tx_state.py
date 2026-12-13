"""Low-level filesystem entry inspection, atomic private state IO, and journal probe.

Kept independent of workspace.resources so layout validation can inspect
interrupted transactions without creating a cycle through resource scanning.
"""

from __future__ import annotations

import json
import os
import stat
import uuid
from pathlib import Path

from ..compat import (
    is_reparse_point,
    secure_directory_permissions,
    secure_file_permissions,
)


class WorkspaceCoreError(ValueError):
    """A resource or transaction cannot be handled safely."""


def entry_type(path: Path) -> str:
    """Classify a filesystem path without following symlinks or reparse points."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unsafe"
    if stat.S_ISLNK(mode) or is_reparse_point(path):
        return "unsafe"
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    return "unsafe"


def _secure_dir(path: Path) -> None:
    if entry_type(path) == "missing":
        path.mkdir(mode=0o700)
        if not secure_directory_permissions(path):
            raise WorkspaceCoreError(f"Cannot secure directory: {path}")
    elif entry_type(path) != "directory":
        raise WorkspaceCoreError(f"Unsafe directory: {path}")


def _state_dir(root: Path, create: bool) -> Path | None:
    current = root
    for part in (".local", "state", "aikito", "workspace-transactions"):
        current /= part
        if entry_type(current) == "missing" and not create:
            return None
        _secure_dir(current)
    return current


def _journal_path(root: Path, create: bool = False) -> Path | None:
    state = _state_dir(root, create)
    return state / "pending.json" if state is not None else None


def _fsync_dir(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def atomic_text(path: Path, content: str) -> None:
    """Replace a private state file after syncing its content and directory."""
    _secure_dir(path.parent)
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if not secure_file_permissions(temporary):
            raise WorkspaceCoreError(f"Cannot secure state file: {temporary}")
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_unlink(path: Path) -> None:
    """Durably clear private state; callers validate the path and hold its lock."""
    if entry_type(path) not in ("file", "missing"):
        raise WorkspaceCoreError("Unsafe state file for removal")
    path.unlink(missing_ok=True)
    _fsync_dir(path.parent)


def pending_kinds(roots: tuple[Path, ...]) -> frozenset[str]:
    """Return resource kinds in an unfinished transaction without writing."""
    kinds: set[str] = set()
    for root in roots:
        path = _journal_path(root)
        if path is None or entry_type(path) == "missing":
            continue
        if entry_type(path) != "file":
            raise WorkspaceCoreError(f"Unsafe journal: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            changes = data["changes"]
            if not isinstance(changes, list):
                raise ValueError("Invalid journal changes")
            kinds.update(item["kind"] for item in changes)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise WorkspaceCoreError(f"Invalid workspace journal: {path}") from exc
    return frozenset(kinds)
