"""Local resource inspection and explicit project Memory delegation."""

from __future__ import annotations

import dataclasses
import errno
import functools
import json
import mimetypes
import re
import secrets
import sys
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .compat import _package_resource_dir, launch_browser
from .config import get_inbox_path, load_workspace_config
from .console_access import ConsoleAccess
from .diff import collect_drift_diffs
from .doctor import run_doctor
from .inbox import collect_inbox_rows
from .mcp import redact_mcp_entry
from .remote_service import (
    bind_workspace_remote,
    get_workspace_remote_status,
    sync_workspace_remote,
    unbind_workspace_remote,
)
from .status import (
    collect_agent_status_rows,
    collect_mcp_details,
    collect_memory_notes_rows,
    collect_skills_rows,
    collect_subagent_details,
    get_status_report_data,
)
from .workspace.access_catalog import target as access_target
from .workspace.inspection import (
    WorkspaceInspectionContext,
    create_inspection_context,
)

_STATIC_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_JSON_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
_UTF8_CONTENT_TYPES = frozenset(
    {
        "application/javascript",
        "application/x-javascript",
        "application/json",
        "image/svg+xml",
    }
)


@functools.cache
def _resolve_web_dir() -> Path:
    """Return the path to the bundled web/ package data directory."""
    return _package_resource_dir("web")


def _json_value(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return {
            field.name: _json_value(getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_value(item) for item in value]
    return value


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _safe_child(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    resolved_root = root.resolve()
    if target != resolved_root and resolved_root not in target.parents:
        raise FileNotFoundError(relative)
    if not target.is_file():
        raise FileNotFoundError(relative)
    return target


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return redact_mcp_entry(value)
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class ConsoleData:
    """Expose the workspace as a small, stable set of JSON resources."""

    def __init__(self, aikito_dir: Path, home: Path, version: str):
        self.aikito_dir = aikito_dir.resolve()
        self.home = home.resolve()
        self.version = version
        self.access = ConsoleAccess(self.aikito_dir, self.home)

    def remote(
        self, *, inspection: WorkspaceInspectionContext | None = None
    ) -> dict[str, Any]:
        raw_status = (
            inspection.remote_status
            if inspection is not None
            else get_workspace_remote_status(self.aikito_dir, home=self.home)
        )
        status = dict(raw_status)
        binding = status.get("binding")
        store_id = None
        if binding and binding.get("endpoint"):
            match = re.search(
                r"/v1/stores/([a-z0-9][a-z0-9_-]{0,62})/remote", binding["endpoint"]
            )
            if match:
                store_id = match.group(1)
        status["store_id"] = store_id
        return _json_value(status)

    def unbind_remote(self, force: bool = False) -> dict[str, Any]:
        unbound = unbind_workspace_remote(self.aikito_dir, force=force, home=self.home)
        return {"unbound": unbound, "remote": self.remote()}

    def bind_remote(
        self,
        endpoint: str,
        token_env: str = "AIKITO_REMOTE_TOKEN",
        rebind: bool = False,
        recovery_code: str | None = None,
    ) -> dict[str, Any]:
        binding = bind_workspace_remote(
            self.aikito_dir,
            endpoint,
            token_env=token_env,
            rebind=rebind,
            recovery_code=recovery_code,
            home=self.home,
        )
        return {
            "bound": True,
            "endpoint": binding.endpoint,
            "sync_id": binding.sync_id,
            "status": binding.status,
            "remote": self.remote(),
        }

    def sync_remote(self, dry_run: bool = False) -> dict[str, Any]:
        plan = sync_workspace_remote(self.aikito_dir, dry_run=dry_run, home=self.home)
        return {
            "synced": True,
            "dry_run": dry_run,
            "revision": plan.revision,
            "applied_count": len(plan.applied_items),
            "changes_count": len(plan.changes),
            "conflicts_count": len(plan.conflicts),
            "remote": self.remote(),
        }

    def overview(self) -> dict[str, Any]:
        inspection = create_inspection_context(self.aikito_dir, self.home)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_status = pool.submit(
                get_status_report_data,
                self.aikito_dir,
                self.home,
                inspection=inspection,
            )
            f_inbox = pool.submit(collect_inbox_rows, get_inbox_path(self.aikito_dir))
            status = f_status.result()
            inbox = f_inbox.result()
        projects = status.projects
        return {
            "workspace": str(self.aikito_dir),
            "version": self.version,
            "healthy": status.issues_count == 0,
            "counts": {
                "skills": status.total_skills_count,
                "mcps": status.total_mcp_count,
                "subagents": status.total_subagents_count,
                "memory": status.total_memory_notes,
                "inbox": len(inbox),
                "projects": len(projects),
                "agents": len(status.agents),
                "issues": status.issues_count,
            },
            "agents": _json_value(status.agents),
            "memory_scopes": _json_value(status.memories),
            "projects": _json_value(projects),
            "remote": self.remote(inspection=inspection),
        }

    def _instruction_resources(self) -> dict[str, tuple[Path, str]]:
        resources: dict[str, tuple[Path, str]] = {}
        global_path = self.aikito_dir / "global" / "AGENTS.md"
        if global_path.is_file():
            resources["global"] = (global_path, "Global")

        projects = self.aikito_dir / "projects"
        if projects.is_dir():
            for project in sorted(projects.iterdir()):
                path = project / "AGENTS.md"
                if (
                    project.is_dir()
                    and not project.name.startswith(".")
                    and path.is_file()
                    and project.name != "global"
                ):
                    resources[project.name] = (path, f"Project: {project.name}")
        return resources

    def list_resources(self, kind: str) -> list[dict[str, Any]]:
        if kind == "instructions":
            return [
                {"name": name, "scope": scope, "path": str(path)}
                for name, (path, scope) in self._instruction_resources().items()
            ]
        if kind == "skills":
            inspection = create_inspection_context(self.aikito_dir, self.home)
            return _json_value(
                collect_skills_rows(self.aikito_dir, inspection=inspection)
            )
        if kind == "mcps":
            return [
                {"name": path.stem, "path": str(path)}
                for path in sorted((self.aikito_dir / "mcps").glob("*.toml"))
            ]
        if kind == "subagents":
            paths = sorted((self.aikito_dir / "subagents").glob("*.md"))
            return [{"name": path.stem, "path": str(path)} for path in paths]
        if kind == "inbox":
            return _json_value(collect_inbox_rows(get_inbox_path(self.aikito_dir)))
        if kind == "memory":
            return _json_value(collect_memory_notes_rows(self.aikito_dir, self.home))
        if kind == "projects":
            inspection = create_inspection_context(self.aikito_dir, self.home)
            return _json_value(list(inspection.project_summaries))
        if kind == "agents":
            agent_rows, _, _, _ = collect_agent_status_rows(self.aikito_dir, self.home)
            return _json_value(agent_rows)
        raise FileNotFoundError(kind)

    def resource(self, kind: str, name: str) -> dict[str, Any]:
        if kind == "instructions":
            instruction = self._instruction_resources().get(name)
            if instruction is None:
                raise FileNotFoundError(name)
            path, scope = instruction
            return self._markdown_detail(name, path, scope, "Canonical")
        if kind == "skills":
            path = _safe_child(self.aikito_dir / "skills", f"{name}/SKILL.md")
            inspection = create_inspection_context(self.aikito_dir, self.home)
            rows = [
                row
                for row in collect_skills_rows(self.aikito_dir, inspection=inspection)
                if row.skill_name == name
            ]
            scope = rows[0].scope if rows else "Unknown"
            detail = self._markdown_detail(name, path, scope, "Canonical")
            detail["consumers"] = [
                agent.display_name for agent in inspection.agents.values()
            ]
            return detail
        if kind == "subagents":
            path = _safe_child(self.aikito_dir / "subagents", f"{name}.md")
            detail = self._markdown_detail(name, path, "Global", "Canonical")
            detail["consumers"] = _json_value(
                collect_subagent_details(self.aikito_dir, self.home, name)
            )
            return detail
        if kind == "mcps":
            path = _safe_child(self.aikito_dir / "mcps", f"{name}.toml")
            with path.open("rb") as stream:
                content = _redact(tomllib.load(stream))
            return {
                "name": name,
                "kind": "toml",
                "source": str(path),
                "scope": "Global",
                "trust": "Canonical",
                "content": content,
                "consumers": _json_value(
                    collect_mcp_details(self.aikito_dir, self.home, name)
                ),
            }
        if kind == "inbox":
            root = get_inbox_path(self.aikito_dir)
            path = _safe_child(root, f"{name}.md")
            return self._markdown_detail(name, path, "Inbox", "Unreviewed")
        if kind == "memory":
            scope, separator, note = name.partition("/")
            if not separator:
                raise FileNotFoundError(name)
            root = (
                self.aikito_dir / "memory"
                if scope == "Global"
                else self.aikito_dir / "projects" / scope / "memory"
            )
            path = _safe_child(root / "notes", f"{note}.md")
            detail = self._markdown_detail(note, path, scope, "Durable")
            detail["freshness_days"] = (
                datetime.now().timestamp() - path.stat().st_mtime
            ) // 86400
            detail["stale_after_days"] = load_workspace_config(
                self.aikito_dir
            ).memory.stale_days
            return detail
        if kind == "projects":
            inspection = create_inspection_context(self.aikito_dir, self.home)
            project = next(
                (item for item in inspection.project_summaries if item.name == name),
                None,
            )
            if project is None:
                raise FileNotFoundError(name)
            return {
                "name": name,
                "kind": "properties",
                "source": str(project.config_path),
                "scope": f"Project: {name}",
                "trust": "Canonical",
                "content": _json_value(project),
                "project_summary": True,
            }
        if kind == "agents":
            agent_rows, _, _, _ = collect_agent_status_rows(self.aikito_dir, self.home)
            row = next(
                (item for item in agent_rows if item.agent_name == name),
                None,
            )
            if row is None:
                raise FileNotFoundError(name)
            return {
                "name": row.display_name,
                "kind": "properties",
                "source": str(self.aikito_dir / "agents"),
                "scope": "Target",
                "trust": "Canonical",
                "content": _json_value(row),
            }
        raise FileNotFoundError(f"{kind}/{name}")

    def doctor(self) -> dict[str, Any]:
        return run_doctor(self.aikito_dir, self.home).to_dict()

    def diff(self) -> list[dict[str, str]]:
        inspection = create_inspection_context(self.aikito_dir, self.home)
        return [
            {"resource": item.display_label, "diff": item.diff}
            for item in collect_drift_diffs(
                self.aikito_dir, self.home, inspection=inspection
            )
        ]

    def _markdown_resources(self) -> dict[Path, dict[str, str]]:
        resources: dict[Path, dict[str, str]] = {}

        def add(path: Path, kind: str, name: str) -> None:
            if path.is_file():
                resources[path.resolve()] = {"kind": kind, "name": name}

        for name, (path, _) in self._instruction_resources().items():
            add(path, "instructions", name)
        for path in (self.aikito_dir / "skills").glob("*/SKILL.md"):
            add(path, "skills", path.parent.name)
        for path in (self.aikito_dir / "subagents").glob("*.md"):
            add(path, "subagents", path.stem)

        inbox = get_inbox_path(self.aikito_dir)
        if inbox.is_dir():
            for path in inbox.rglob("*.md"):
                add(path, "inbox", path.relative_to(inbox).with_suffix("").as_posix())

        global_notes = self.aikito_dir / "memory" / "notes"
        if global_notes.is_dir():
            for path in global_notes.rglob("*.md"):
                name = path.relative_to(global_notes).with_suffix("").as_posix()
                add(path, "memory", f"Global/{name}")

        projects = self.aikito_dir / "projects"
        if projects.is_dir():
            for project in projects.iterdir():
                notes = project / "memory" / "notes"
                if not notes.is_dir():
                    continue
                for path in notes.rglob("*.md"):
                    name = path.relative_to(notes).with_suffix("").as_posix()
                    add(path, "memory", f"{project.name}/{name}")
        return resources

    def _resolve_wikilinks(
        self, source: Path, content: str
    ) -> dict[str, dict[str, str]]:
        resources = self._markdown_resources()
        resolved: dict[str, dict[str, str]] = {}
        for match in re.finditer(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", content):
            target = match.group(1).strip()
            file_target = target.split("#", 1)[0].strip()
            if not file_target:
                continue
            relative = Path(
                file_target if file_target.endswith(".md") else f"{file_target}.md"
            )
            direct = (source.parent / relative).resolve()
            destination = resources.get(direct)
            if destination is None:
                stem = relative.stem
                matches = [
                    item
                    for path, item in resources.items()
                    if path.stem == stem and path.parent == source.parent
                ]
                if len(matches) != 1:
                    matches = [
                        item for path, item in resources.items() if path.stem == stem
                    ]
                destination = matches[0] if len(matches) == 1 else None
            if destination is not None:
                resolved[target] = destination
        return resolved

    def _markdown_detail(
        self, name: str, path: Path, scope: str, trust: str
    ) -> dict[str, Any]:
        content = _read_text(path)
        return {
            "name": name,
            "kind": "markdown",
            "source": str(path),
            "scope": scope,
            "trust": trust,
            "content": content,
            "wikilinks": self._resolve_wikilinks(path, content),
            "updated": datetime.fromtimestamp(path.stat().st_mtime).isoformat(
                timespec="minutes"
            ),
        }


def make_handler(data: ConsoleData, web_dir: Path) -> type[BaseHTTPRequestHandler]:
    class ConsoleHandler(BaseHTTPRequestHandler):
        def handle_one_request(self) -> None:
            try:
                super().handle_one_request()
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True

        def do_GET(self) -> None:
            path = unquote(urlsplit(self.path).path)
            try:
                if not self._local_request():
                    self._json({"error": "Local console origin required"}, 403)
                    return
                if path.startswith("/api/"):
                    self._api(path)
                else:
                    self._static(path)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True
            except FileNotFoundError:
                try:
                    self._json({"error": "Not found"}, 404)
                except (ConnectionError, BrokenPipeError):
                    self.close_connection = True
            except Exception as exc:  # noqa: BLE001
                try:
                    self._json({"error": str(exc)}, 500)
                except (ConnectionError, BrokenPipeError):
                    self.close_connection = True

        def _local_request(self, mutation: bool = False) -> bool:
            server_port = getattr(self.server, "server_port", 0)
            authority = f"127.0.0.1:{server_port}"
            origin = f"http://{authority}"
            return (
                self.headers.get_all("Host") == [authority]
                and self.headers.get("Sec-Fetch-Site") != "cross-site"
                and (
                    self.headers.get_all("Origin") == [origin]
                    if mutation
                    else self.headers.get_all("Origin", []) in ([], [origin])
                )
                and (
                    not mutation
                    or secrets.compare_digest(
                        self.headers.get("X-Aikito-Console-Token", "").encode(),
                        data.access.token.encode(),
                    )
                )
            )

        def do_POST(self) -> None:
            if not self._local_request(mutation=True):
                self._json({"error": "Local console confirmation required"}, 403)
                return
            try:
                if self.headers.get_all("Content-Type") != [
                    "application/json"
                ] or self.headers.get_all("Transfer-Encoding"):
                    raise ValueError()
                lengths = self.headers.get_all("Content-Length", [])
                if (
                    len(lengths) != 1
                    or not lengths[0].isascii()
                    or not lengths[0].isdecimal()
                    or int(lengths[0]) > 65536
                ):
                    raise ValueError()
                body = json.loads(self.rfile.read(int(lengths[0])))
                if type(body) is not dict:
                    raise ValueError()
                parts = unquote(urlsplit(self.path).path).split("/")
                if urlsplit(self.path).query:
                    raise ValueError()
                if len(parts) == 5 and parts[1:3] == ["api", "access"]:
                    try:
                        result = data.access.perform(parts[3], parts[4], body)
                    except Exception:  # noqa: BLE001
                        # Network/provider exceptions can contain credentials or bodies.
                        self._json(
                            {
                                "error": "Access operation failed. Check login, binding and recipient availability; refresh status before retrying."
                            },
                            400,
                        )
                        return
                elif len(parts) == 4 and parts[1:3] == ["api", "remote"]:
                    try:
                        action = parts[3]
                        if action == "sync":
                            result = data.sync_remote(
                                dry_run=bool(body.get("dry_run", False))
                            )
                        elif action == "unbind":
                            result = data.unbind_remote(
                                force=bool(body.get("force", False))
                            )
                        elif action == "bind":
                            endpoint = str(body.get("endpoint", "")).strip()
                            if not endpoint:
                                raise ValueError("Endpoint is required")
                            token_env = (
                                str(
                                    body.get("token_env", "AIKITO_REMOTE_TOKEN")
                                ).strip()
                                or "AIKITO_REMOTE_TOKEN"
                            )
                            rebind = bool(body.get("rebind", False))
                            recovery_code = body.get("recovery_code")
                            if recovery_code is not None:
                                recovery_code = str(recovery_code).strip() or None
                            result = data.bind_remote(
                                endpoint,
                                token_env=token_env,
                                rebind=rebind,
                                recovery_code=recovery_code,
                            )
                        else:
                            raise ValueError(f"Unknown action: {action}")
                    except Exception as exc:  # noqa: BLE001
                        msg = (
                            str(exc)
                            if str(exc)
                            else "Remote operation failed. Check configuration and retry."
                        )
                        self._json({"error": msg}, 400)
                        return
                else:
                    raise ValueError()
                self._json(result)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True
            except Exception:  # noqa: BLE001
                try:
                    self._json({"error": "Bad request"}, 400)
                except (ConnectionError, BrokenPipeError):
                    self.close_connection = True

        def _api(self, path: str) -> None:
            parts = [part for part in path.removeprefix("/api/").split("/") if part]
            if parts == ["console-session"]:
                self._json({"token": data.access.token})
            elif parts == ["access"]:
                try:
                    pending = data.access.pending()
                except Exception:  # noqa: BLE001 - Never expose transport or credential errors.
                    payload: dict[str, Any] = {
                        "error": "Authorization service is unavailable"
                    }
                    try:
                        _, origin, _ = access_target(data.aikito_dir)
                        if origin:
                            payload["origin"] = origin
                    except Exception:  # noqa: BLE001, S110
                        pass
                    self._json(payload, 503)
                    return
                self._json(pending)
            elif parts == ["overview"]:
                self._json(data.overview())
            elif parts == ["doctor"]:
                self._json(data.doctor())
            elif parts == ["diff"]:
                self._json(data.diff())
            elif parts == ["remote"]:
                self._json(data.remote())
            elif len(parts) == 1:
                self._json(data.list_resources(parts[0]))
            elif len(parts) >= 2:
                self._json(data.resource(parts[0], "/".join(parts[1:])))
            else:
                raise FileNotFoundError(path)

        def _static(self, path: str) -> None:
            relative = "index.html" if path in ("", "/") else path.lstrip("/")
            target = _safe_child(web_dir, relative)
            content_type = (
                mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            )
            content_type_header = (
                f"{content_type}; charset=utf-8"
                if content_type.startswith("text/")
                or content_type in _UTF8_CONTENT_TYPES
                else content_type
            )
            payload = target.read_bytes()
            try:
                self.send_response(200)
                self.send_header("Content-Type", content_type_header)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Security-Policy", _STATIC_CSP)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True

        def _json(self, value: Any, status: int = 200) -> None:
            try:
                payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Content-Security-Policy", _JSON_CSP)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(payload)
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ConsoleHandler


class ConsoleServer(ThreadingHTTPServer):
    """Threading HTTP server that suppresses client disconnection tracebacks."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc_type, exc_val, _ = sys.exc_info()
        if exc_type is not None and issubclass(
            exc_type, (ConnectionError, BrokenPipeError)
        ):
            return
        if isinstance(exc_val, OSError) and exc_val.errno in (
            errno.EPIPE,
            errno.ECONNRESET,
            errno.ECONNABORTED,
        ):
            return
        super().handle_error(request, client_address)


def serve_console(
    aikito_dir: Path,
    home: Path,
    version: str,
    port: int = 8765,
    open_browser: bool = True,
) -> None:
    web_dir = _resolve_web_dir()
    server = ConsoleServer(
        ("127.0.0.1", port),
        make_handler(ConsoleData(aikito_dir, home, version), web_dir),
    )
    url = f"http://127.0.0.1:{server.server_port}"
    print("Aikito Console")
    print(url)
    if open_browser:
        threading.Timer(0.15, launch_browser, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAikito Console stopped.")
    finally:
        server.server_close()
