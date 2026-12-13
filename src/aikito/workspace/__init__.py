"""Public workspace API; implementation modules are imported directly internally."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .api import (
        InvalidWorkspaceError,
        Workspace,
        WorkspaceError,
        WorkspaceFinding,
        WorkspaceInspectionResult,
        WorkspaceNotFoundError,
        WorkspaceOperationView,
        WorkspaceProjectView,
        WorkspaceSyncPreview,
    )
    from .paths import (
        get_workspace_pointer_path,
        persist_workspace,
        resolve_workspace,
        resolve_workspace_with_source,
    )

_EXPORTS: dict[str, tuple[str, str]] = {
    "InvalidWorkspaceError": (".api", "InvalidWorkspaceError"),
    "Workspace": (".api", "Workspace"),
    "WorkspaceError": (".api", "WorkspaceError"),
    "WorkspaceFinding": (".api", "WorkspaceFinding"),
    "WorkspaceInspectionResult": (".api", "WorkspaceInspectionResult"),
    "WorkspaceNotFoundError": (".api", "WorkspaceNotFoundError"),
    "WorkspaceOperationView": (".api", "WorkspaceOperationView"),
    "WorkspaceProjectView": (".api", "WorkspaceProjectView"),
    "WorkspaceSyncPreview": (".api", "WorkspaceSyncPreview"),
    "get_workspace_pointer_path": (".paths", "get_workspace_pointer_path"),
    "persist_workspace": (".paths", "persist_workspace"),
    "resolve_workspace": (".paths", "resolve_workspace"),
    "resolve_workspace_with_source": (".paths", "resolve_workspace_with_source"),
}

__all__ = [
    "InvalidWorkspaceError",
    "Workspace",
    "WorkspaceError",
    "WorkspaceFinding",
    "WorkspaceInspectionResult",
    "WorkspaceNotFoundError",
    "WorkspaceOperationView",
    "WorkspaceProjectView",
    "WorkspaceSyncPreview",
    "get_workspace_pointer_path",
    "persist_workspace",
    "resolve_workspace",
    "resolve_workspace_with_source",
]


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name, __name__), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
