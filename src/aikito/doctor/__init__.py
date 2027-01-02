"""Deep workspace diagnostics for Aikito.

Run all health checks and return a structured DoctorReport. This package is a
peer of status — neither imports the other. Shared symlink logic lives in link.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..compat import can_symlink, is_windows
from ..report_models import DoctorReport, DoctorSection
from ..workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)
from .config import (
    check_adoption,
    check_config_syntax,
    check_conflict_markers,
    check_validation,
)
from .fixes import run_doctor_fixes
from .links import (
    check_drift,
    check_local_state,
    check_orphans,
    check_symlinks,
)
from .projects import (
    check_memory_integrity,
    check_projects,
)
from .system import check_environment as _check_environment
from .system import check_security as _check_security

__all__ = [
    "check_adoption",
    "check_config_syntax",
    "check_conflict_markers",
    "check_drift",
    "check_environment",
    "check_local_state",
    "check_memory_integrity",
    "check_orphans",
    "check_projects",
    "check_security",
    "check_symlinks",
    "check_validation",
    "run_doctor",
    "run_doctor_fixes",
]


def check_security(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check file permissions and security-sensitive configurations."""
    return _check_security(
        aikito_dir,
        home,
        inspection=inspection,
        is_windows_fn=is_windows,
        can_symlink_fn=can_symlink,
    )


def check_environment(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorSection:
    """Check runtime environment: AIKITO_DIR, interpreter consistency, agent CLIs."""
    return _check_environment(
        aikito_dir,
        home,
        inspection=inspection,
        is_windows_fn=is_windows,
    )


def run_doctor(
    aikito_dir: Path,
    home: Path,
    stale_days: int | None = None,
    on_progress: Callable[[str | None], None] | None = None,
    *,
    inspection: WorkspaceInspectionContext | None = None,
) -> DoctorReport:
    """Run all diagnostic checks and return a structured DoctorReport."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    steps: tuple[tuple[str, Callable[[], DoctorSection]], ...] = (
        ("Symlinks", lambda: check_symlinks(aikito_dir, home, inspection=inspection)),
        ("Orphans", lambda: check_orphans(aikito_dir, home, inspection=inspection)),
        ("LocalState", lambda: check_local_state(home, inspection=inspection)),
        (
            "Memory",
            lambda: check_memory_integrity(
                aikito_dir,
                home,
                stale_days_override=stale_days,
                inspection=inspection,
            ),
        ),
        ("Drift", lambda: check_drift(aikito_dir, home, inspection=inspection)),
        ("Security", lambda: check_security(aikito_dir, home, inspection=inspection)),
        (
            "Environment",
            lambda: check_environment(aikito_dir, home, inspection=inspection),
        ),
        ("Adoption", lambda: check_adoption(aikito_dir, home, inspection=inspection)),
        (
            "ConflictMarkers",
            lambda: check_conflict_markers(aikito_dir, home, inspection=inspection),
        ),
        ("Projects", lambda: check_projects(aikito_dir, home, inspection=inspection)),
        (
            "Validation",
            lambda: check_validation(aikito_dir, home, inspection=inspection),
        ),
        # Keep check_config_syntax last: it's the slowest section (parses every
        # workspace config file), so cheaper checks report first.
        (
            "Configuration",
            lambda: check_config_syntax(aikito_dir, home, inspection=inspection),
        ),
    )
    sections: list[DoctorSection] = []
    try:
        for name, check_fn in steps:
            if on_progress:
                on_progress(name)
            sections.append(check_fn())
    finally:
        if on_progress:
            on_progress(None)
    return DoctorReport(sections=sections)
