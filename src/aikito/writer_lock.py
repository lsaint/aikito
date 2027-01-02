"""Host-local state store validation and re-entrant exclusive workspace writer lock.

Isolated from skill copy-state logic so workspace storage, sync, and CLI layers
can serialize mutations without importing runtime skill state machinery.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    import fcntl

    msvcrt: Any = None
else:
    import msvcrt

    fcntl: Any = None

from .compat import (
    check_directory_permissions,
    check_directory_permissions_batch,
    is_reparse_point,
    is_windows,
    secure_directory_permissions,
    secure_file_permissions,
)


def get_skill_state_dir(home: Path) -> Path:
    """Return canonical path to project-skills state directory."""
    return home / ".local" / "state" / "aikito" / "project-skills"


def validate_state_store_root(
    home: Path, create_if_missing: bool = False
) -> tuple[Path, str | None]:
    """Validate that state directory path components are trusted, unaliased, and secure."""
    state_dir = get_skill_state_dir(home)
    if not state_dir.exists():
        if not create_if_missing:
            return state_dir, None
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            secure_directory_permissions(state_dir)
        except OSError as exc:
            return state_dir, f"Failed to create state directory {state_dir}: {exc}"

    components = []
    curr = state_dir
    while curr != home and curr != curr.parent:
        if is_reparse_point(curr):
            return (
                state_dir,
                f"State directory component is a symbolic link or reparse point: {curr}",
            )
        components.append(curr)
        curr = curr.parent

    checks = (
        check_directory_permissions_batch(components)
        if is_windows()
        else [check_directory_permissions(path) for path in components]
    )
    for curr, (is_sec, desc) in zip(components, checks, strict=True):
        if is_reparse_point(curr):
            return (
                state_dir,
                f"State directory component is a symbolic link or reparse point: {curr}",
            )
        if not is_sec and create_if_missing:
            secure_directory_permissions(curr)
            is_sec, desc = check_directory_permissions(curr)
        if not is_sec:
            return (
                state_dir,
                f"Insecure permissions on state directory {curr}: {desc}",
            )
    return state_dir, None


class WorkspaceWriterLock:
    """Re-entrant cross-platform exclusive lock for workspace mutations."""

    _process_lock = threading.RLock()
    _lock_depth: int = 0
    _lock_file_obj: Any = None
    _active_lock_path: Path | None = None

    def __init__(self, home: Path) -> None:
        self.home = home.expanduser().resolve()
        self.state_dir = get_skill_state_dir(self.home)
        self.lock_path = self.state_dir / "writer.lock"
        self._instance_depth = 0

    def acquire(self) -> None:
        WorkspaceWriterLock._process_lock.acquire()
        try:
            if WorkspaceWriterLock._lock_depth > 0:
                if WorkspaceWriterLock._active_lock_path != self.lock_path:
                    raise RuntimeError(
                        "Cannot nest workspace writer locks for different state stores"
                    )
                WorkspaceWriterLock._lock_depth += 1
                self._instance_depth += 1
                return

            state_dir, error = validate_state_store_root(
                self.home, create_if_missing=True
            )
            if error:
                raise RuntimeError(
                    f"Failed to validate state store root {state_dir}: {error}"
                )
            if is_reparse_point(self.lock_path):
                raise RuntimeError(
                    f"Writer lock file is a reparse point or symlink: {self.lock_path}"
                )

            # Lock file handle stays open across re-entrant lock lifetime until release().
            f = open(self.lock_path, "a+", encoding="utf-8")  # noqa: SIM115
            try:
                secure_file_permissions(self.lock_path)
                if not is_windows():
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                else:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            except Exception:
                f.close()
                raise

            WorkspaceWriterLock._lock_file_obj = f
            WorkspaceWriterLock._active_lock_path = self.lock_path
            WorkspaceWriterLock._lock_depth = 1
            self._instance_depth = 1
        except Exception:
            WorkspaceWriterLock._process_lock.release()
            raise

    def release(self) -> None:
        if self._instance_depth <= 0:
            return
        try:
            self._instance_depth -= 1
            WorkspaceWriterLock._lock_depth -= 1
            if WorkspaceWriterLock._lock_depth == 0:
                f = WorkspaceWriterLock._lock_file_obj
                WorkspaceWriterLock._lock_file_obj = None
                WorkspaceWriterLock._active_lock_path = None
                if f:
                    try:
                        if not is_windows():
                            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                        else:
                            try:
                                f.seek(0)
                                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                            except OSError:
                                pass
                    finally:
                        f.close()
        finally:
            WorkspaceWriterLock._process_lock.release()

    def __enter__(self) -> WorkspaceWriterLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()
