"""MCP adapters distinguish payload semantics without Agent identity branches."""

import pytest
from layout_helpers import write_agents

from aikito.agents import load_agent_definitions
from aikito.mcp.adapters import get_mcp_adapter, read_all_entries
from aikito.mcp.auth import describe_mcp_auth
from aikito.mcp.loader import load_agent_specs
from aikito.mcp.model import BasicTokenAuth, MCPConfigError
from aikito.mcp.redact import redact_mcp_entry


@pytest.mark.parametrize(
    "format",
    [
        "toml",
        "grok_toml",
        "jsonc",
        "claude_json",
        "agy_json",
        "copilot_json",
        "dsh_cordis",
        "pi_json",
    ],
)
def test_adapter_round_trip(format):
    adapter = get_mcp_adapter(format)
    desired, _, missing = adapter.build_desired(
        "https://example.com/mcp", {}, None, None, "docs"
    )
    assert not missing
    text = adapter.update_entry("", "docs", desired)
    assert adapter.read_entry(text, "docs") == desired
    assert read_all_entries(format, text) == {"docs": desired}
    assert read_all_entries(format, adapter.remove_entry(text, "docs")) == {}


def test_toml_header_semantics_are_adapter_bound():
    auth = BasicTokenAuth("user@example.com", "TOKEN", "AUTH")
    codex, *_ = get_mcp_adapter("toml").build_desired(
        "https://example.com", {}, auth, None, "docs"
    )
    grok, *_ = get_mcp_adapter("grok_toml").build_desired(
        "https://example.com", {}, auth, None, "docs"
    )
    assert codex["env_http_headers"] == {"Authorization": "AUTH"}
    assert grok["headers"] == {"Authorization": "${AUTH}"}
    headers = {"Authorization": "${TOKEN}", "X-Static": "plain"}
    codex, *_ = get_mcp_adapter("toml").build_desired(
        "https://example.com", {}, None, headers, "docs"
    )
    grok, *_ = get_mcp_adapter("grok_toml").build_desired(
        "https://example.com", {}, None, headers, "docs"
    )
    assert codex["headers"] == {"X-Static": "plain"}
    assert codex["env_http_headers"] == {"Authorization": "TOKEN"}
    assert grok["headers"] == headers


def test_legacy_grok_normalization_and_custom_reuse(tmp_path):
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    write_agents(
        ws,
        """[agents.grok]
[agents.grok.mcp]
config_path = ".grok/config.toml"
config_format = "toml"
[agents.example]
[agents.example.detect]
commands = ["example"]
paths = [".example"]
[agents.example.mcp]
config_path = ".example/mcp.jsonc"
config_format = "jsonc"
""",
    )
    (ws / "mcps").mkdir()
    (ws / "mcps/docs.toml").write_text(
        'transport = "remote"\nurl = "https://example.com/mcp"\nagents = ["grok", "example"]\n'
    )
    definitions = load_agent_definitions(ws, home)
    # Legacy portable Grok definitions inherit the bundled semantic adapter.
    assert definitions["grok"].mcp.config_format == "toml"
    assert definitions["grok"].mcp.adapter == "grok_toml"
    assert definitions["example"].mcp.config_format == "jsonc"
    specs = {s.agent: s for s in load_agent_specs(ws, home)}
    assert specs["example"].desired["type"] == "remote"
    assert specs["example"].definition.detect.commands == ("example",)
    assert 'config_format = "toml"' in (ws / "agents/grok.toml").read_text()


def test_unknown_adapter_fails_closed():
    with pytest.raises(MCPConfigError, match="Unsupported"):
        get_mcp_adapter("unknown")


def _mcp_capability(tmp_path, body):
    ws = tmp_path / "ws"
    write_agents(ws, body)
    return load_agent_definitions(ws, tmp_path / "home")


def test_explicit_adapter_overrides_bundled_default(tmp_path):
    definitions = _mcp_capability(
        tmp_path,
        """[agents.grok]
[agents.grok.mcp]
config_path = ".grok/config.toml"
config_format = "toml"
adapter = "toml"
[agents.example]
[agents.example.mcp]
config_path = ".example/config.toml"
config_format = "toml"
adapter = "grok_toml"
""",
    )
    assert definitions["grok"].mcp.adapter == "toml"
    # Custom Agents reuse a semantic adapter without any identity branch.
    assert definitions["example"].mcp.adapter == "grok_toml"


def test_changed_format_does_not_inherit_bundled_adapter(tmp_path):
    definitions = _mcp_capability(
        tmp_path,
        """[agents.grok]
[agents.grok.mcp]
config_path = ".grok/mcp.jsonc"
config_format = "jsonc"
""",
    )
    assert definitions["grok"].mcp.adapter == "jsonc"


def test_invalid_adapter_value_is_rejected(tmp_path):
    from aikito.agents import AgentRegistryError

    with pytest.raises(AgentRegistryError, match="mcp.adapter"):
        _mcp_capability(
            tmp_path,
            """[agents.example]
[agents.example.mcp]
config_path = ".example/config.toml"
config_format = "toml"
adapter = ""
""",
        )


def test_pi_json_adapter_semantics():
    auth = BasicTokenAuth("user@example.com", "TOKEN", "AUTH")
    adapter = get_mcp_adapter("pi_json")
    desired, _, _ = adapter.build_desired(
        "https://example.com/mcp", {}, auth, None, "docs"
    )
    assert desired == {
        "url": "https://example.com/mcp",
        "headers": {"Authorization": "${AUTH}"},
    }

    headers = {"Authorization": "${TOKEN}", "X-Custom": "custom-value"}
    override = {
        "transport": "streamable-http",
        "exposure": "codemode",
        "timeout": 60,
        "oauth": {
            "clientId": "client-123",
            "clientSecret": "${PI_SECRET}",
            "callbackPort": 8080,
        },
    }
    desired, _, _ = adapter.build_desired(
        "https://example.com/mcp", override, None, headers, "docs"
    )
    assert desired == {
        "url": "https://example.com/mcp",
        "transport": "streamable-http",
        "exposure": "codemode",
        "timeout": 60,
        "headers": {"Authorization": "${TOKEN}", "X-Custom": "custom-value"},
        "oauth": {
            "clientId": "client-123",
            "clientSecret": "${PI_SECRET}",
            "callbackPort": 8080,
        },
    }


def test_pi_json_import_semantics():
    adapter = get_mcp_adapter("pi_json")
    # stdio server has no url and must be skipped
    stdio_entry = {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem"],
    }
    assert adapter.import_entry(stdio_entry) is None

    # remote server with oauth
    remote_entry = {
        "url": "https://mcp.sentry.dev/mcp",
        "oauth": {
            "clientId": "sentry-client-id",
            "callbackPort": 8080,
        },
        "exposure": "codemode",
    }
    imported = adapter.import_entry(remote_entry)
    assert imported == {
        "transport": "remote",
        "url": "https://mcp.sentry.dev/mcp",
        "overrides": {
            "pi": {
                "oauth": {
                    "clientId": "sentry-client-id",
                    "callbackPort": 8080,
                },
                "exposure": "codemode",
            }
        },
    }

    # plaintext clientSecret is converted to env var reference
    plain_secret_entry = {
        "url": "https://mcp.sentry.dev/mcp",
        "oauth": {
            "clientId": "sentry-client-id",
            "clientSecret": "raw_plaintext_secret_123",
        },
    }
    imported_secret = adapter.import_entry(plain_secret_entry)
    assert (
        imported_secret["overrides"]["pi"]["oauth"]["clientSecret"]
        == "${AIKITO_PI_OAUTH_CLIENT_SECRET}"
    )


@pytest.mark.parametrize("key", ["clientSecret", "client_secret"])
@pytest.mark.parametrize(
    "secret",
    ["$dummy-plain-secret", "prefix${MISSING_TOKEN}suffix", "${UNTERMINATED"],
)
def test_pi_import_sanitizes_literal_oauth_secrets(key, secret):
    imported = get_mcp_adapter("pi_json").import_entry(
        {"url": "https://example.com/mcp", "oauth": {key: secret}}
    )
    assert imported["overrides"]["pi"]["oauth"][key] == (
        "${AIKITO_PI_OAUTH_CLIENT_SECRET}"
    )


def test_bearer_env_reference_across_adapters(monkeypatch):
    headers = {"Authorization": "Bearer ${ZEUS_TOKEN}", "X-Static": "plain"}
    monkeypatch.setenv("ZEUS_TOKEN", "secret-val")

    agy_desired, agy_secret, agy_missing = get_mcp_adapter("agy_json").build_desired(
        "https://example.com/mcp", {}, None, headers, "zeus"
    )
    assert agy_desired["headers"] == {
        "Authorization": "Bearer secret-val",
        "X-Static": "plain",
    }
    assert agy_secret is True
    assert agy_missing == ""

    codex_desired, codex_secret, codex_missing = get_mcp_adapter("toml").build_desired(
        "https://example.com/mcp", {}, None, headers, "zeus"
    )
    assert codex_desired["bearer_token_env_var"] == "ZEUS_TOKEN"
    assert codex_desired["headers"] == {"X-Static": "plain"}
    assert "env_http_headers" not in codex_desired
    assert codex_secret is False
    assert codex_missing == ""

    for fmt in ("pi_json", "claude_json", "copilot_json"):
        desired, _, missing = get_mcp_adapter(fmt).build_desired(
            "https://example.com/mcp", {}, None, headers, "zeus"
        )
        assert desired["headers"] == headers
        assert missing == ""

    opencode_desired, _, opencode_missing = get_mcp_adapter("jsonc").build_desired(
        "https://example.com/mcp", {}, None, headers, "zeus"
    )
    assert opencode_desired["headers"] == {
        "Authorization": "Bearer {env:ZEUS_TOKEN}",
        "X-Static": "plain",
    }
    assert opencode_missing == ""

    monkeypatch.delenv("ZEUS_TOKEN", raising=False)
    _, agy_secret_missing, agy_missing_var = get_mcp_adapter("agy_json").build_desired(
        "https://example.com/mcp", {}, None, headers, "zeus"
    )
    assert agy_secret_missing is True
    assert agy_missing_var == "ZEUS_TOKEN"


def test_redact_and_describe_bearer_env_reference():
    redacted = redact_mcp_entry(
        {
            "url": "https://example.com/mcp",
            "headers": {
                "Authorization": "Bearer ${ZEUS_TOKEN}",
                "X-Other": "Bearer literal-secret",
            },
        }
    )
    assert redacted["headers"]["Authorization"] == "Bearer ${ZEUS_TOKEN}"
    assert redacted["headers"]["X-Other"] == "<redacted>"
    assert (
        describe_mcp_auth({"headers": {"Authorization": "Bearer ${ZEUS_TOKEN}"}})
        == "Bearer · env header"
    )


def test_authentication_takes_precedence_over_headers_for_all_adapters(monkeypatch):
    from aikito.mcp.model import BasicTokenAuth

    auth = BasicTokenAuth(
        account_email="user@example.com",
        token_env="TEST_API_TOKEN",
        authorization_env="TEST_AUTH_HEADER",
    )
    monkeypatch.setenv("TEST_API_TOKEN", "secret")
    headers = {"X-Custom": "plain"}

    for fmt in ("copilot_json", "dsh_cordis"):
        desired, _, missing = get_mcp_adapter(fmt).build_desired(
            "https://example.com/mcp", {}, auth, headers, "srv"
        )
        assert missing == ""
        assert "Authorization" in desired["headers"]
        assert "X-Custom" not in desired["headers"]


@pytest.mark.parametrize(
    "fmt,expected",
    [
        (
            "agy_json",
            {
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "secret-val"},
            },
        ),
        (
            "claude_json",
            {
                "type": "stdio",
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "${TEST_STDIO_KEY}"},
            },
        ),
        (
            "copilot_json",
            {
                "type": "local",
                "tools": ["*"],
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "${TEST_STDIO_KEY}"},
            },
        ),
        (
            "toml",
            {
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "${TEST_STDIO_KEY}"},
            },
        ),
        (
            "grok_toml",
            {
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "${TEST_STDIO_KEY}"},
            },
        ),
        (
            "jsonc",
            {
                "type": "local",
                "command": ["ssh", "mini", "peekaboo"],
                "enabled": True,
                "timeout": 30000,
                "environment": {"API_KEY": "{env:TEST_STDIO_KEY}"},
            },
        ),
        (
            "pi_json",
            {
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "${TEST_STDIO_KEY}"},
            },
        ),
        (
            "dsh_cordis",
            {
                "serverName": "mini-desktop",
                "transport": "stdio",
                "command": "ssh",
                "args": ["mini", "peekaboo"],
                "env": {"API_KEY": "!!js process.env.TEST_STDIO_KEY"},
            },
        ),
    ],
)
def test_stdio_adapter_formats_and_round_trip(monkeypatch, fmt, expected):
    from aikito.mcp.adapters import _build_stdio_desired

    monkeypatch.setenv("TEST_STDIO_KEY", "secret-val")
    desired, _, missing = _build_stdio_desired(
        fmt,
        "ssh",
        ["mini", "peekaboo"],
        {"API_KEY": "${TEST_STDIO_KEY}"},
        {},
        server_name="mini-desktop",
    )
    assert missing == ""
    assert desired == expected
    adapter = get_mcp_adapter(fmt)
    text = adapter.update_entry("", "mini-desktop", desired)
    assert adapter.read_entry(text, "mini-desktop") == desired


def test_stdio_mcp_sync_and_validation(tmp_path):
    import json

    from aikito.mcp import sync_mcp_configs

    home = tmp_path / "home"
    ws = tmp_path / "ws"
    (home / ".gemini/config").mkdir(parents=True)
    write_agents(
        ws,
        """[agents.agy]
[agents.agy.detect]
commands = ["agy"]
paths = [".gemini/config"]
[agents.agy.mcp]
config_path = ".gemini/config/mcp_config.json"
config_format = "agy_json"
""",
    )
    (ws / "mcps").mkdir()
    (ws / "mcps/mini-desktop.toml").write_text(
        'command = "ssh"\nargs = ["mini", "/opt/homebrew/bin/peekaboo", "mcp", "serve"]\nagents = ["agy"]\n'
    )

    specs = load_agent_specs(ws, home)
    assert len(specs) == 1
    assert specs[0].desired == {
        "command": "ssh",
        "args": ["mini", "/opt/homebrew/bin/peekaboo", "mcp", "serve"],
    }

    sync_mcp_configs(aikito_dir=ws, home=home)
    rendered = json.loads((home / ".gemini/config/mcp_config.json").read_text())
    assert rendered["mcpServers"]["mini-desktop"] == {
        "command": "ssh",
        "args": ["mini", "/opt/homebrew/bin/peekaboo", "mcp", "serve"],
    }

    (ws / "mcps/bad.toml").write_text(
        'transport = "stdio"\ncommand = "ssh"\nurl = "https://example.com"\nagents = ["agy"]\n'
    )
    with pytest.raises(MCPConfigError, match="cannot specify 'url'"):
        load_agent_specs(ws, home)
