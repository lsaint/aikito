"""
Aikito Update Notifier

Provides non-blocking, cached version checks and upgrade notifications
for the Aikito CLI across different distribution channels (Homebrew, uv, pipx).
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from . import __version__

PYPI_URL = "https://pypi.org/pypi/aikito/json"
GITHUB_LATEST_URL = "https://github.com/lsaint/aikito/releases/latest"
DEFAULT_CHECK_INTERVAL = 86400  # 24 hours


def parse_semver(version_str: str) -> tuple[int, ...] | None:
    """Parse a SemVer string like '1.39.0' or 'v1.39.0' into a tuple of ints."""
    if not version_str or not isinstance(version_str, str):
        return None
    cleaned = version_str.strip().lstrip("v")
    main_part = cleaned.split("-")[0].split("+")[0]
    parts = main_part.split(".")
    if not parts:
        return None
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if latest version is strictly greater than current version."""
    v_latest = parse_semver(latest)
    v_current = parse_semver(current)
    if v_latest is None or v_current is None:
        return False
    return v_latest > v_current


def fetch_latest_version_pypi(timeout: float = 2.0) -> str | None:
    """Fetch latest published version from PyPI JSON API."""
    try:
        req = urllib.request.Request(
            PYPI_URL,
            headers={"User-Agent": f"aikito/{__version__}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                version = data.get("info", {}).get("version")
                if isinstance(version, str) and parse_semver(version) is not None:
                    return version.strip()
    except Exception:
        pass
    return None


def fetch_latest_version_github(timeout: float = 2.0) -> str | None:
    """Fetch latest release version via GitHub latest release redirect."""
    try:
        req = urllib.request.Request(
            GITHUB_LATEST_URL,
            headers={"User-Agent": f"aikito/{__version__}"},
            method="HEAD",
        )
        opener = urllib.request.build_opener(urllib.request.HTTPRedirectHandler)
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            if "/releases/tag/" in final_url:
                tag = final_url.split("/releases/tag/")[-1].strip()
                version = tag.lstrip("v")
                if parse_semver(version) is not None:
                    return version
    except Exception:
        pass
    return None


def fetch_latest_version(timeout: float = 2.0) -> str | None:
    """Attempt to fetch latest version from PyPI, falling back to GitHub."""
    ver = fetch_latest_version_pypi(timeout=timeout)
    if ver:
        return ver
    return fetch_latest_version_github(timeout=timeout)


def get_cache_path() -> Path:
    """Return the path to the update check cache file."""
    override = os.environ.get("AIKITO_UPDATE_CACHE_FILE")
    if override:
        return Path(override)

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "aikito" / "cache" / "version_check.json"

    xdg_cache = os.environ.get("XDG_CACHE_HOME")
    if xdg_cache:
        base = Path(xdg_cache)
    else:
        base = Path.home() / ".cache"
    return base / "aikito" / "version_check.json"


def read_cache(cache_path: Path | None = None) -> dict[str, Any] | None:
    """Read cached update check data."""
    path = cache_path or get_cache_path()
    if not path.is_file():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def write_cache(data: dict[str, Any], cache_path: Path | None = None) -> None:
    """Write update check data to cache."""
    path = cache_path or get_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_suffix(".tmp")
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        temp_path.replace(path)
    except Exception:
        pass


def is_cache_fresh(
    cache: dict[str, Any] | None,
    check_interval: float = DEFAULT_CHECK_INTERVAL,
    now: float | None = None,
) -> bool:
    """Return True if cache exists, has latest_version, and was checked within interval."""
    if not cache or "latest_version" not in cache:
        return False
    last_checked = cache.get("last_checked")
    if not isinstance(last_checked, (int, float)):
        return False
    current_time = time.time() if now is None else now
    return (current_time - last_checked) <= check_interval


def get_check_interval() -> float:
    """Return the configured update-check interval or the default."""
    try:
        return float(
            os.environ.get("AIKITO_UPDATE_CHECK_INTERVAL", str(DEFAULT_CHECK_INTERVAL))
        )
    except ValueError:
        return float(DEFAULT_CHECK_INTERVAL)


@dataclass(frozen=True)
class InstallInfo:
    """Detected installation source and metadata for Aikito."""

    install_source: str  # pypi | local-dir | git | homebrew | pipx | windows-installer
    extras: tuple[str, ...] = ()
    source_path: str | None = None
    editable: bool = False
    installer: str | None = None  # uv | pipx | homebrew | windows-installer | None


def _normalize_path_str(value: str | Path) -> str:
    """Normalize a path string to lowercase POSIX slashes across all platforms."""
    return Path(value).as_posix().replace("\\", "/").lower()


def _normalize_dist_name(name: str) -> str:
    """Normalize a Python distribution name per PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _quote_arg(value: str) -> str:
    """Double-quote a CLI argument when it contains whitespace or shell metacharacters."""
    if not value:
        return '""'
    if re.search(r"[\s\[\]@&;()'\"$]", value):
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _format_pkg_spec(name: str, extras: tuple[str, ...]) -> str:
    """Format a package requirement name with optional extras."""
    if extras:
        return f"{name}[{','.join(extras)}]"
    return name


def _file_url_to_path(url: str) -> str:
    """Convert a file:// URL to a local filesystem path."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "file":
        return url
    raw_path = urllib.parse.unquote(parsed.path)
    # Handle Windows drive URLs (e.g. file:///C:/Users/...) cleanly on any platform.
    if re.match(r"^/[a-zA-Z]:[\\/]", raw_path):
        return raw_path[1:].replace("/", "\\")
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return f"//{parsed.netloc}{raw_path}"
    return urllib.request.url2pathname(parsed.path)


def _format_git_spec(
    url: str,
    *,
    rev: str | None = None,
    tag: str | None = None,
    branch: str | None = None,
) -> str:
    """Normalize a git URL and optional revision into a PEP 508 git+ URL."""
    raw = url.strip()
    if raw.lower().startswith("git+"):
        raw = raw[4:]
    parsed = urllib.parse.urlparse(raw)
    ref = rev or tag or branch
    if parsed.query:
        params = urllib.parse.parse_qs(parsed.query)
        for key in ("rev", "tag", "branch"):
            vals = params.get(key)
            if vals and vals[0] and not ref:
                ref = vals[0]
        raw = urllib.parse.urlunparse(parsed._replace(query=""))
    if ref and "@" not in urllib.parse.urlparse(raw).path:
        return f"git+{raw}@{ref}"
    return f"git+{raw}"


def _read_uv_receipt(prefix: Path | None = None) -> dict[str, Any] | None:
    """Read uv-receipt.toml from the active tool environment if present."""
    base = Path(sys.prefix) if prefix is None else prefix
    receipt_path = base / "uv-receipt.toml"
    if not receipt_path.is_file():
        return None
    try:
        with open(receipt_path, "rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _parse_uv_receipt_requirement(
    receipt: dict[str, Any],
) -> tuple[str | None, tuple[str, ...], str | None, bool]:
    """Extract (source_kind, extras, source_path, editable) from uv-receipt.toml."""
    tool = receipt.get("tool")
    if not isinstance(tool, dict):
        return None, (), None, False
    reqs = tool.get("requirements")
    if not isinstance(reqs, list):
        return None, (), None, False

    for entry in reqs:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or _normalize_dist_name(name) != "aikito":
            continue

        raw_extras = entry.get("extras")
        extras = (
            tuple(e.strip() for e in raw_extras if isinstance(e, str) and e.strip())
            if isinstance(raw_extras, list)
            else ()
        )

        editable_path = entry.get("editable")
        if isinstance(editable_path, str) and editable_path.strip():
            return "local-dir", extras, editable_path.strip(), True

        directory_path = entry.get("directory")
        if isinstance(directory_path, str) and directory_path.strip():
            return "local-dir", extras, directory_path.strip(), False

        git_url = entry.get("git")
        if isinstance(git_url, str) and git_url.strip():
            rev = entry.get("rev") if isinstance(entry.get("rev"), str) else None
            tag = entry.get("tag") if isinstance(entry.get("tag"), str) else None
            branch = (
                entry.get("branch") if isinstance(entry.get("branch"), str) else None
            )
            return (
                "git",
                extras,
                _format_git_spec(git_url, rev=rev, tag=tag, branch=branch),
                False,
            )

        url = entry.get("url")
        if isinstance(url, str) and url.strip():
            raw_url = url.strip()
            if raw_url.lower().startswith("file://"):
                return "local-dir", extras, _file_url_to_path(raw_url), False
            if raw_url.lower().startswith("git+"):
                return "git", extras, _format_git_spec(raw_url), False

        return "pypi", extras, None, False

    return None, (), None, False


def _read_direct_url() -> dict[str, Any] | None:
    """Read PEP 610 direct_url.json from installed aikito distribution metadata."""
    try:
        dist = importlib.metadata.distribution("aikito")
        raw = dist.read_text("direct_url.json")
        if not raw:
            return None
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _parse_direct_url(
    direct_url: dict[str, Any],
) -> tuple[str | None, str | None, bool]:
    """Extract (source_kind, source_path, editable) from direct_url.json."""
    url = direct_url.get("url")
    if not isinstance(url, str) or not url.strip():
        return None, None, False
    raw_url = url.strip()

    vcs_info = direct_url.get("vcs_info")
    if isinstance(vcs_info, dict) and str(vcs_info.get("vcs", "")).lower() == "git":
        req_rev = vcs_info.get("requested_revision")
        rev = req_rev.strip() if isinstance(req_rev, str) and req_rev.strip() else None
        return "git", _format_git_spec(raw_url, rev=rev), False

    dir_info = direct_url.get("dir_info")
    if raw_url.lower().startswith("file://") or isinstance(dir_info, dict):
        editable = bool(isinstance(dir_info, dict) and dir_info.get("editable"))
        return "local-dir", _file_url_to_path(raw_url), editable

    return None, None, False


def detect_install_info() -> InstallInfo:
    """Detect how Aikito was installed using stdlib metadata and environment paths."""
    exe_norm = _normalize_path_str(sys.executable)
    module_norm = _normalize_path_str(Path(__file__).resolve())

    # Homebrew detection
    if (
        "/cellar/" in exe_norm
        or "/homebrew/" in exe_norm
        or "/cellar/" in module_norm
        or "/homebrew/" in module_norm
    ):
        return InstallInfo(install_source="homebrew", installer="homebrew")

    receipt = _read_uv_receipt()
    direct_url = _read_direct_url()

    # Determine installer from receipt and normalized paths (avoid bare "uv" match).
    if receipt is not None or "uv/tools/" in exe_norm or "uv/tools/" in module_norm:
        installer: str | None = "uv"
    elif "/pipx/" in exe_norm or "/pipx/" in module_norm:
        installer = "pipx"
    elif sys.platform == "win32" and (
        "/programs/aikito/" in exe_norm or "/programs/aikito/" in module_norm
    ):
        installer = "windows-installer"
    else:
        installer = None

    source_kind: str | None = None
    extras: tuple[str, ...] = ()
    source_path: str | None = None
    editable = False

    if receipt is not None:
        source_kind, extras, source_path, editable = _parse_uv_receipt_requirement(
            receipt
        )

    if direct_url is not None and source_kind in (None, "pypi"):
        du_kind, du_path, du_editable = _parse_direct_url(direct_url)
        if du_kind is not None:
            source_kind = du_kind
            source_path = du_path
            editable = du_editable

    if source_kind in ("local-dir", "git"):
        return InstallInfo(
            install_source=source_kind,
            extras=extras,
            source_path=source_path,
            editable=editable,
            installer=installer,
        )

    if installer == "pipx":
        return InstallInfo(
            install_source="pipx",
            extras=extras,
            installer="pipx",
        )

    if installer == "windows-installer":
        return InstallInfo(
            install_source="windows-installer",
            extras=extras,
            installer="windows-installer",
        )

    return InstallInfo(
        install_source="pypi",
        extras=extras,
        installer=installer,
    )


def get_upgrade_command(info: InstallInfo | None = None) -> str:
    """Determine the recommended upgrade command based on detected install source."""
    resolved = info if info is not None else detect_install_info()

    if resolved.install_source == "homebrew":
        return "brew upgrade lsaint/tap/aikito"

    if resolved.install_source == "windows-installer":
        return (
            "irm https://raw.githubusercontent.com/lsaint/aikito/main/install.ps1 | iex"
        )

    if resolved.install_source == "local-dir":
        if resolved.installer == "pipx":
            if resolved.source_path:
                return f"git -C {_quote_arg(resolved.source_path)} pull && pipx reinstall aikito"
            return "pipx reinstall aikito"
        if resolved.source_path:
            return f"git -C {_quote_arg(resolved.source_path)} pull && uv tool upgrade aikito --reinstall"
        return "uv tool upgrade aikito --reinstall"

    if resolved.install_source == "git":
        if resolved.source_path:
            if resolved.extras:
                spec = f"{_format_pkg_spec('aikito', resolved.extras)} @ {resolved.source_path}"
            else:
                spec = resolved.source_path
            prefix = (
                "pipx install --force"
                if resolved.installer == "pipx"
                else "uv tool install --force"
            )
            return f"{prefix} {_quote_arg(spec)}"
        return (
            "pipx reinstall aikito"
            if resolved.installer == "pipx"
            else "uv tool upgrade aikito --reinstall"
        )

    if resolved.install_source == "pipx":
        return "pipx upgrade aikito"

    # Default (PyPI / uv tool)
    return "uv tool upgrade aikito"


def get_active_remote_watch(
    aikito_dir: Path | None = None,
) -> tuple[bool, int | None]:
    """Check whether a background remote watch worker is running on Windows."""
    if sys.platform != "win32":
        return False, None
    try:
        ws = aikito_dir
        if ws is None:
            from .workspace.paths import resolve_workspace

            ws = resolve_workspace(Path.home())
        from .workspace.worker_lock import is_worker_running

        return is_worker_running(ws)
    except Exception:
        return False, None


def get_upgrade_notes(
    info: InstallInfo | None = None,
    *,
    aikito_dir: Path | None = None,
) -> list[str]:
    """Return supplementary upgrade notes for non-PyPI sources and Windows watchers."""
    resolved = info if info is not None else detect_install_info()
    notes: list[str] = []

    if resolved.install_source in ("local-dir", "git"):
        pypi_spec = _format_pkg_spec("aikito", resolved.extras)
        prefix = (
            "pipx install --force"
            if resolved.installer == "pipx"
            else "uv tool install --force"
        )
        notes.append(f"To switch back to PyPI, run: {prefix} {_quote_arg(pypi_spec)}")

    if resolved.install_source == "local-dir" and resolved.extras:
        extras_str = ",".join(resolved.extras)
        notes.append(
            f"Note: installed extras [{extras_str}] are preserved by --reinstall."
        )

    running, pid = get_active_remote_watch(aikito_dir=aikito_dir)
    if running:
        pid_label = f" (PID: {pid})" if pid is not None else ""
        notes.append(
            f"[WARNING] Background remote watch is running{pid_label}. "
            "Stop it first (`aikito remote stop`) and wait for it to exit before upgrading, "
            "then restart it afterward (`aikito remote start`)."
        )

    return notes


def format_upgrade_notice(
    current: str,
    latest: str,
    *,
    upgrade_cmd: str | None = None,
    info: InstallInfo | None = None,
    aikito_dir: Path | None = None,
) -> str:
    """Format the full upgrade notice including source notes and Windows watcher warning."""
    resolved = info if info is not None else detect_install_info()
    cmd = upgrade_cmd if upgrade_cmd is not None else get_upgrade_command(resolved)
    lines = [
        f"[NOTICE] A new version of Aikito is available: {current} -> {latest}",
        f"To upgrade, run: {cmd}",
    ]
    lines.extend(get_upgrade_notes(resolved, aikito_dir=aikito_dir))
    return "\n".join(lines)


def is_development_mode() -> bool:
    """Check if Aikito is running directly from a source git checkout."""
    if os.environ.get("AIKITO_FORCE_UPDATE_CHECK") == "1":
        return False
    try:
        root = Path(__file__).resolve().parent.parent.parent
        if (root / ".git").is_dir() and (root / "pyproject.toml").is_file():
            return True
    except Exception:
        pass
    return False


def should_check_update(
    *,
    aikito_dir: Path | None = None,
    command: str | None = None,
) -> bool:
    """Check whether update check and notification should proceed."""
    # Explicit bypass for testing
    if os.environ.get("AIKITO_FORCE_UPDATE_CHECK") == "1":
        return True

    # Disable if not attached to interactive terminal
    if not sys.stderr.isatty():
        return False

    # Explicit opt-out via environment variable
    if (
        os.environ.get("AIKITO_NO_UPDATE_NOTIFIER") == "1"
        or os.environ.get("NO_UPDATE_NOTIFIER") == "1"
    ):
        return False

    # Disable in CI/CD pipelines
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        return False

    # Skip on machine-readable or exempt commands
    exempt_commands = {
        "completion",
        "path",
        "git",
    }
    if command in exempt_commands:
        return False

    # Disable when running from development checkout
    if is_development_mode():
        return False

    # Check workspace config if available
    if aikito_dir:
        try:
            from .config import load_workspace_config

            cfg = load_workspace_config(aikito_dir)
            if not cfg.update.check:
                return False
        except Exception:
            pass

    return True


def spawn_background_check() -> None:
    """Spawn a detached background process to refresh the update cache."""
    try:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            flags = 0
            if hasattr(subprocess, "DETACHED_PROCESS"):
                flags |= subprocess.DETACHED_PROCESS
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                flags |= subprocess.CREATE_NO_WINDOW
            if flags:
                kwargs["creationflags"] = flags
        else:
            kwargs["start_new_session"] = True

        cmd = [sys.executable, "-m", "aikito.update_notifier", "--worker"]
        subprocess.Popen(cmd, **kwargs)
    except Exception:
        pass


def run_worker() -> None:
    """Worker process logic: fetch latest version and persist to cache."""
    version = fetch_latest_version(timeout=2.0)
    now = time.time()
    cache = read_cache() or {}
    cache["last_checked"] = now
    if version:
        cache["latest_version"] = version
    write_cache(cache)


def check_and_notify_update(
    current_version: str = __version__,
    aikito_dir: Path | None = None,
    command: str | None = None,
    args: Any = None,
    output: TextIO | None = None,
) -> None:
    """Check cache and notify user if an update is available; trigger background refresh if needed."""
    if command == "version" and (
        getattr(args, "check", False) or getattr(args, "json", False)
    ):
        return

    if not should_check_update(aikito_dir=aikito_dir, command=command):
        return

    out = output or sys.stderr
    cache = read_cache()
    now = time.time()
    check_interval = get_check_interval()

    # 1. Print notice only if cache is fresh and a newer version is cached
    fresh = is_cache_fresh(cache, check_interval, now=now)
    if fresh and cache and "latest_version" in cache:
        latest = str(cache["latest_version"])
        if is_newer_version(latest, current_version):
            info = detect_install_info()
            upgrade_cmd = get_upgrade_command()
            notice = format_upgrade_notice(
                current_version,
                latest,
                upgrade_cmd=upgrade_cmd,
                info=info,
                aikito_dir=aikito_dir,
            )
            print(f"\n{notice}\n", file=out)

    # 2. Check if cache is stale or missing; spawn background refresh if so
    if not fresh:
        cached_data = cache or {}
        cached_data["last_checked"] = now
        write_cache(cached_data)
        spawn_background_check()


def cmd_version(args: Any) -> None:
    """Handler for 'aikito version [-c|--check] [--force] [--json]'."""
    check = getattr(args, "check", False)
    force = getattr(args, "force", False)
    json_output = getattr(args, "json", False)
    current = __version__
    latest: str | None = None
    now = time.time()
    cache = read_cache()
    fresh = is_cache_fresh(cache, get_check_interval(), now=now)

    if force:
        latest = fetch_latest_version(timeout=3.0)
        if latest:
            write_cache({"last_checked": now, "latest_version": latest})
    elif check or json_output:
        if fresh and cache:
            latest = str(cache["latest_version"])
        else:
            latest = fetch_latest_version(timeout=3.0)
            if latest:
                write_cache({"last_checked": now, "latest_version": latest})
            elif cache and "latest_version" in cache:
                latest = str(cache["latest_version"])
    else:
        if fresh and cache:
            latest = str(cache["latest_version"])

    has_update = is_newer_version(latest, current) if latest else False
    info = detect_install_info()
    upgrade_cmd = get_upgrade_command() if has_update else None

    if json_output:
        data = {
            "version": current,
            "latest_version": latest,
            "update_available": has_update,
            "upgrade_command": upgrade_cmd,
            "install_source": info.install_source,
            "extras": list(info.extras),
            "source_path": info.source_path,
        }
        print(json.dumps(data, indent=2))
        return

    print(f"aikito {current}")
    if check or force:
        if latest is None:
            print(
                "[WARNING] Could not check for updates (network request failed).",
                file=sys.stderr,
            )
        elif has_update and latest is not None:
            notice = format_upgrade_notice(
                current,
                latest,
                upgrade_cmd=upgrade_cmd,
                info=info,
            )
            print(f"\n{notice}", file=sys.stderr)
        else:
            print(f"Aikito is up to date (version {current}).", file=sys.stderr)


if __name__ == "__main__":
    if "--worker" in sys.argv:
        run_worker()
    else:

        class _Args:
            check = "-c" in sys.argv or "--check" in sys.argv
            force = "--force" in sys.argv
            json = "--json" in sys.argv

        cmd_version(_Args())
