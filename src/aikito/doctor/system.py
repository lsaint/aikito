"""Security permissions and host runtime environment checks."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from ..agents import BUILTIN_AGENTS, AgentRegistryError, bundled_agent
from ..compat import (
    can_symlink,
    check_credential_permissions,
    get_permission_fix_cmd,
    is_windows,
)
from ..diagnostics import Finding
from ..mcp import MCPConfigError
from ..report_models import DoctorSection
from ..workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)
from .common import _fail, _home_rel, _ok, _warn


def check_security(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
    is_windows_fn: Callable[[], bool] = is_windows,
    can_symlink_fn: Callable[[], bool] = can_symlink,
) -> DoctorSection:
    """Check file permissions and security-sensitive configurations."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    # 5a. Platform synchronization capability
    if is_windows_fn():
        if can_symlink_fn():
            findings.append(_ok("Windows Developer Mode / symlink support: enabled"))
        else:
            findings.append(
                _fail(
                    "Windows Developer Mode is disabled: symbolic links cannot be created",
                    "Enable Developer Mode in Windows Settings: Settings -> System -> For developers -> Developer Mode (On)",
                )
            )

    # 5b. Credential config files must have secure permissions
    try:
        specs = inspection.mcp_specs
        cred_issues = 0
        cred_checked = 0
        seen_paths: set[Path] = set()
        for spec in specs:
            if not spec.contains_secret or spec.config_path in seen_paths:
                continue
            seen_paths.add(spec.config_path)
            if not spec.config_path.exists():
                continue
            cred_checked += 1
            is_secure, desc = check_credential_permissions(spec.config_path)
            if not is_secure:
                cred_issues += 1
                display = _home_rel(spec.config_path, home)
                fix_cmd = get_permission_fix_cmd(spec.config_path)

                if desc.startswith("ACL unchecked"):
                    findings.append(
                        _warn(
                            f"Credential file ACL could not be verified ({desc}): {display}",
                            fix_cmd,
                        )
                    )
                else:
                    findings.append(
                        _fail(
                            f"Credential file has insecure permissions ({desc}): {display}",
                            fix_cmd,
                        )
                    )
        if cred_checked > 0 and cred_issues == 0:
            findings.append(
                _ok(f"Credential file permissions OK ({cred_checked} files)")
            )
        elif cred_checked == 0:
            findings.append(_ok("No secret-bearing credential config files detected"))
    except MCPConfigError:
        pass

    # 5c. .gitignore covers .local/state/
    gitignore = aikito_dir / ".gitignore"
    if gitignore.is_file():
        content = gitignore.read_text(encoding="utf-8")
        if ".local/state" not in content and ".local/" not in content:
            findings.append(
                _warn(
                    "Workspace .gitignore may not cover .local/state/ (MCP state & backups)",
                    "Add '/.local/' to .gitignore",
                )
            )
        else:
            findings.append(_ok(".gitignore covers .local/state/"))

    return DoctorSection(name="Security", findings=findings)


def _check_claude_version() -> Finding | None:
    try:
        res = subprocess.run(
            ["claude", "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode != 0:
            return None
        text = res.stdout.strip()
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
        if match:
            major, minor, patch = map(int, match.groups())
            version_tuple = (major, minor, patch)
            if version_tuple < (2, 1, 277):
                return _fail(
                    f"Claude Code {major}.{minor}.{patch} is below minimum required 2.1.277 "
                    "for AGENTS.md support. Please upgrade claude."
                )
            return _ok(f"Claude Code version {major}.{minor}.{patch} (>= 2.1.277)")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def check_environment(
    aikito_dir: Path,
    home: Path,
    *,
    inspection: WorkspaceInspectionContext | None = None,
    is_windows_fn: Callable[[], bool] = is_windows,
) -> DoctorSection:
    """Check runtime environment: AIKITO_DIR, interpreter consistency, agent CLIs."""
    inspection = inspection or create_inspection_context(aikito_dir, home)
    findings: list[Finding] = []

    # 6a. AIKITO_DIR resolves to a valid workspace
    env_dir = os.environ.get("AIKITO_DIR")
    if env_dir:
        env_path = Path(env_dir).expanduser().resolve()
        if env_path != aikito_dir:
            findings.append(
                _warn(
                    f"$AIKITO_DIR ({env_dir}) resolved to {env_path}, but aikito_dir={aikito_dir}",
                )
            )
        elif not env_path.exists():
            findings.append(
                _fail(
                    f"$AIKITO_DIR points to non-existent path: {env_dir}",
                )
            )
        else:
            findings.append(_ok(f"$AIKITO_DIR → {_home_rel(env_path, home)}"))
    else:
        findings.append(
            _ok(
                "AIKITO_DIR not set; using configured workspace: "
                f"{_home_rel(aikito_dir, home)}"
            )
        )

    # 6b. Interpreter consistency: $PATH python/python3 vs sys.executable.
    in_venv = sys.prefix != sys.base_prefix or bool(os.environ.get("VIRTUAL_ENV"))
    if in_venv:
        findings.append(
            _ok("Interpreter: running inside a virtual environment (pip/uv install)")
        )
    elif is_windows_fn():
        path_python = (
            shutil.which("python") or shutil.which("py") or shutil.which("python3")
        )
    else:
        path_python = shutil.which("python3") or shutil.which("python")

    if not in_venv:
        running = sys.executable
        if path_python:
            try:
                path_resolved = Path(path_python).resolve()
                running_resolved = Path(running).resolve()
                if os.path.normcase(str(path_resolved)) != os.path.normcase(
                    str(running_resolved)
                ):
                    fix_hint = (
                        "Adjust PATH so the intended Python environment is first"
                        if is_windows_fn()
                        else "Adjust $PATH or the aikito shebang to use the same interpreter"
                    )
                    findings.append(
                        _warn(
                            f"$PATH interpreter ({path_python}) differs from running interpreter ({running})",
                            fix_hint,
                        )
                    )
                else:
                    findings.append(_ok(f"Interpreter consistent: {path_python}"))
            except Exception:  # noqa: BLE001
                findings.append(_warn("Cannot compare interpreter paths"))
        else:
            name = "python or py" if is_windows_fn() else "python3"
            findings.append(_warn(f"{name} not found in $PATH"))

    # 6c. Agent CLI availability
    try:
        definitions = inspection.agents.values()
    except AgentRegistryError:
        definitions = (bundled_agent(name, home) for name in BUILTIN_AGENTS)
    commands = dict.fromkeys(
        command
        for definition in definitions
        if definition.detect
        for command in definition.detect.commands
    )
    found_clis: list[str] = []
    for binary in commands:
        label = binary
        if shutil.which(binary):
            findings.append(_ok(f"{label} CLI found ({binary})"))
            found_clis.append(label)
            if binary == "claude":
                v_finding = _check_claude_version()
                if v_finding:
                    findings.append(v_finding)

    if not found_clis:
        findings.append(
            _warn(
                "No supported agent CLI found in $PATH (install at least one: "
                f"{', '.join(sorted(commands))})"
            )
        )

    return DoctorSection(name="Environment", findings=findings)
