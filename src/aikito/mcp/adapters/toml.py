"""TOML MCP config adapter (Codex, Zed)."""

import json
import tomllib
from typing import Any

from ..model import MCPConfigError
from ...toml_edit import remove_table, table_subtree_span


def _load_toml_document(text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MCPConfigError(f"Invalid Codex TOML config: {exc}") from exc
    if not isinstance(document, dict):
        raise MCPConfigError("Codex TOML config root must be an object")
    return document


def get_toml_server(text: str, server_name: str) -> dict[str, Any] | None:
    document = _load_toml_document(text)
    server = document.get("mcp_servers", {}).get(server_name)
    if server is None:
        return None
    if not isinstance(server, dict):
        raise MCPConfigError(f"Codex MCP server '{server_name}' must be a table")
    return server


def render_managed_value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        items = ", ".join(render_managed_value(item) for item in value)
        return f"[{items}]"
    if isinstance(value, dict):
        entries = ", ".join(
            f"{json.dumps(str(key))} = {render_managed_value(item)}"
            for key, item in value.items()
        )
        return f"{{ {entries} }}"
    raise MCPConfigError(f"Unsupported managed TOML value: {value!r}")


def update_toml_server(text: str, server_name: str, desired: dict[str, Any]) -> str:
    header = f"[mcp_servers.{server_name}]"
    body = "\n".join(
        f"{key} = {render_managed_value(value)}" for key, value in desired.items()
    )
    section = f"{header}\n{body}\n"
    span = table_subtree_span(text, ("mcp_servers", server_name))
    if span is None or span.is_array:
        separator = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
        if text and not text.endswith("\n\n"):
            separator += "\n"
        result = text + separator + section
    else:
        # Replace the whole subtree so stale [mcp_servers.x.*] subtables
        # cannot collide with fields rendered into the managed block.
        result = text[: span.header_start] + section + text[span.end :]
    try:
        tomllib.loads(result)
    except Exception as exc:
        raise MCPConfigError(
            f"Failed to verify Codex TOML after updating server '{server_name}': {exc}"
        ) from exc
    return result


def remove_toml_server(text: str, server_name: str) -> str:
    cleaned = remove_table(text, ("mcp_servers", server_name))
    if cleaned is None:
        return text
    try:
        tomllib.loads(cleaned)
    except Exception as exc:
        raise MCPConfigError(
            f"Failed to verify Codex TOML after removing server '{server_name}': {exc}"
        ) from exc
    return cleaned
