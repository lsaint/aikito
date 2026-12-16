"""Aikito - Durable workspace for governing context across AI agents."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .project_runtime import (
        AmbiguousProjectPathError,
        InvalidProjectConfigError,
        NoAvailableProjectPathError,
        PreparedProject,
        Project,
        ProjectError,
        ProjectNotFoundError,
        ProjectPrepareConflictError,
        UnsupportedProjectAgentError,
    )
    from .workspace import (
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

# Kept as a literal string so Hatchling reads the package version directly.
__version__ = "1.68.1"

_EXPORTS: dict[str, tuple[str, str]] = {
    "AmbiguousProjectPathError": (".project_runtime", "AmbiguousProjectPathError"),
    "InvalidProjectConfigError": (".project_runtime", "InvalidProjectConfigError"),
    "NoAvailableProjectPathError": (".project_runtime", "NoAvailableProjectPathError"),
    "PreparedProject": (".project_runtime", "PreparedProject"),
    "Project": (".project_runtime", "Project"),
    "ProjectError": (".project_runtime", "ProjectError"),
    "ProjectNotFoundError": (".project_runtime", "ProjectNotFoundError"),
    "ProjectPrepareConflictError": (".project_runtime", "ProjectPrepareConflictError"),
    "UnsupportedProjectAgentError": (
        ".project_runtime",
        "UnsupportedProjectAgentError",
    ),
    "InvalidWorkspaceError": (".workspace.api", "InvalidWorkspaceError"),
    "Workspace": (".workspace.api", "Workspace"),
    "WorkspaceError": (".workspace.api", "WorkspaceError"),
    "WorkspaceFinding": (".workspace.api", "WorkspaceFinding"),
    "WorkspaceInspectionResult": (".workspace.api", "WorkspaceInspectionResult"),
    "WorkspaceNotFoundError": (".workspace.api", "WorkspaceNotFoundError"),
    "WorkspaceOperationView": (".workspace.api", "WorkspaceOperationView"),
    "WorkspaceProjectView": (".workspace.api", "WorkspaceProjectView"),
    "WorkspaceSyncPreview": (".workspace.api", "WorkspaceSyncPreview"),
}

__all__ = [
    "AmbiguousProjectPathError",
    "InvalidProjectConfigError",
    "InvalidWorkspaceError",
    "NoAvailableProjectPathError",
    "PreparedProject",
    "Project",
    "ProjectError",
    "ProjectNotFoundError",
    "ProjectPrepareConflictError",
    "UnsupportedProjectAgentError",
    "Workspace",
    "WorkspaceError",
    "WorkspaceFinding",
    "WorkspaceInspectionResult",
    "WorkspaceNotFoundError",
    "WorkspaceOperationView",
    "WorkspaceProjectView",
    "WorkspaceSyncPreview",
    "__version__",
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
