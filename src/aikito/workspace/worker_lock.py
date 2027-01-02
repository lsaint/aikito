"""Non-blocking lifecycle lock and process liveness probe for auto-sync workers.

Isolated from auto_sync.py so OS service managers can probe worker liveness
without importing the scheduler or creating a cycle with service.py.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    import fcntl

    msvcrt: Any = None
else:
    import msvcrt

    fcntl: Any = None

from ..compat import is_reparse_point, is_windows, secure_file_permissions
from .resource_state import WORKER_LOCK_STATE, WORKER_PID_STATE, state_path
from .tx_state import WorkspaceCoreError


class AutoSyncWorkerRunning(WorkspaceCoreError):
    """Another auto-sync worker process is currently running for this workspace."""


class AutoSyncLifecycleLock:
    """Non-blocking cross-process lifecycle lock for an auto-sync worker."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.lock_path = state_path(self.workspace, WORKER_LOCK_STATE, create=True)
        self.pid_path = state_path(self.workspace, WORKER_PID_STATE, create=True)
        self._file: Any = None

    def acquire(self) -> None:
        if self._file is not None:
            return

        if is_reparse_point(self.lock_path):
            raise WorkspaceCoreError(
                f"Worker lock file is a reparse point or symlink: {self.lock_path}"
            )

        # Lock file handle stays open for the lifetime of the lock until release().
        f = open(self.lock_path, "a+", encoding="utf-8")  # noqa: SIM115
        try:
            secure_file_permissions(self.lock_path)
            if not is_windows():
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except (BlockingIOError, OSError) as exc:
            f.close()
            raise AutoSyncWorkerRunning(
                f"Another auto-sync worker is already running for workspace '{self.workspace}'"
            ) from exc
        except Exception:
            f.close()
            raise

        try:
            f.seek(0)
            f.truncate()
            f.write(f"{os.getpid()}\n")
            f.flush()
        except OSError:
            pass

        try:
            self.pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
            secure_file_permissions(self.pid_path)
        except OSError:
            pass

        self._file = f

    def release(self) -> None:
        if self._file is None:
            return
        f = self._file
        self._file = None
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
            try:
                if self.pid_path.exists():
                    self.pid_path.unlink()
            except OSError:
                pass
            f.close()

    def __enter__(self) -> AutoSyncLifecycleLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


def _is_pid_alive(pid: int) -> bool:
    """Check if a process with the given PID is currently alive."""
    if pid <= 0:
        return False
    if not is_windows():
        try:
            os.kill(pid, 0)
            return True
        except OSError as err:
            return err.errno == errno.EPERM
    else:
        try:
            import ctypes

            windll = getattr(ctypes, "windll", None)
            if windll is None:
                return False
            kernel32 = windll.kernel32
            handle = kernel32.OpenProcess(
                0x1000, False, pid
            )  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                still_active = 259  # STILL_ACTIVE
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == still_active
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False


def is_worker_running(workspace: Path) -> tuple[bool, int | None]:
    """Check if an auto-sync worker process is currently running for this workspace.

    Returns (True, pid) if a worker holds the lifecycle lock, or (False, None).
    """
    workspace = workspace.expanduser().resolve()
    lock_path = state_path(workspace, WORKER_LOCK_STATE, create=False)
    if not lock_path.exists():
        return False, None

    pid: int | None = None
    pid_path = state_path(workspace, WORKER_PID_STATE, create=False)
    if pid_path.exists():
        try:
            content = pid_path.read_text(encoding="utf-8").strip()
            if content.isdigit():
                pid = int(content)
        except OSError:
            pass

    if pid is None:
        try:
            content = lock_path.read_text(encoding="utf-8").strip()
            if content.isdigit():
                pid = int(content)
        except OSError:
            pass

    try:
        with open(lock_path, "a+", encoding="utf-8") as f:
            try:
                if not is_windows():
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                    try:
                        if pid_path.exists():
                            pid_path.unlink()
                    except OSError:
                        pass
                    return False, None
                else:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    try:
                        if pid_path.exists():
                            pid_path.unlink()
                    except OSError:
                        pass
                    return False, None
            except (BlockingIOError, OSError):
                return True, pid
    except OSError:
        if pid is not None and _is_pid_alive(pid):
            return True, pid
        return False, None
