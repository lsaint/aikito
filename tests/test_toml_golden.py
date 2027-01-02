"""Golden freeze for TOML canonical encoding, file rendering, and editing.

The canonical section guards a versioned remote protocol surface: those bytes
must never change without an encoding version bump (see project memory
"toml-canonical-encoding-protocol"). The render/edit sections freeze current
local behavior so refactors stay byte-identical; intentional behavior changes
update the fixture in a dedicated commit.

Locator-defect regressions guard the span-scanner contract: multiline array
continuation, quoted keys, bracket lines inside strings, and [[array]] targets.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import generate_toml_golden as gen
import pytest

from aikito.mcp.model import MCPConfigError
from aikito.registry import add_missing_agent_fields
from aikito.workspace.canonical_toml import TomlValue
from aikito.workspace.payload import PayloadError, TomlPayload, payload_hash
from aikito.workspace.toml_render import _adopt_field

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN_CANONICAL = json.loads(
    (FIXTURES / "toml_canonical_golden.json").read_text(encoding="utf-8")
)
GOLDEN = json.loads(
    (FIXTURES / "toml_edit_characterization.json").read_text(encoding="utf-8")
)

RENDERERS = {
    "add": gen.format_toml_value,
    "adopt": gen.adopt_format_toml_value,
    "toml_render": gen.render_value,
    "registry": gen.registry_toml_value,
    "mcp": gen.mcp_toml_value,
}

RENDER_VALUES = [*gen.VALUES, *gen.LOCAL_EXTRA]


def _call(renderer, value):
    try:
        return {"ok": renderer(value)}
    except MCPConfigError as exc:
        return {"error": "MCPConfigError", "message": str(exc)}


# --- Canonical encoding: versioned protocol surface, byte-frozen ---


@pytest.mark.parametrize(
    "label,value", gen.VALUES, ids=[label for label, _ in gen.VALUES]
)
def test_canonical_bytes_frozen(label, value):
    expected = GOLDEN_CANONICAL[label]
    field = TomlValue(("k",), value)
    payload = TomlPayload.from_value(field)
    assert payload.text == expected["payload_text"]
    assert payload_hash(payload) == expected["payload_hash"]
    assert field.encode()["toml"] == expected["encode_toml"]


@pytest.mark.parametrize(
    "label,value", gen.VALUES, ids=[label for label, _ in gen.VALUES]
)
def test_canonical_normalization_is_fixed_point(label, value):
    field = TomlValue(("k",), value)
    text = TomlPayload.from_value(field).text
    assert TomlPayload(("k",), text).text == text
    assert TomlValue.decode(field.encode()) == field


def test_two_frozen_surfaces_differ_in_key_order():
    # TomlValue.encode (remote state values) keeps insertion order;
    # TomlPayload (transport content) sorts keys via _canonical_value.
    value = {"b": 1, "a": 2}
    assert TomlValue(("k",), value).encode()["toml"] == "value = { b = 1, a = 2 }\n"
    assert (
        TomlPayload.from_value(TomlValue(("k",), value)).text
        == "value = { a = 2, b = 1 }\n"
    )


@pytest.mark.parametrize(
    "value",
    [None, gen.StableStr(), {1: "x"}, {"中文": 1}],
    ids=["none", "unknown-type", "non-str-key", "unicode-key-fail-closed"],
)
def test_canonical_rejects_unsupported_values(value):
    # Unicode dict keys currently render as bare keys (invalid TOML 1.0) and
    # fail closed at payload parse. Frozen behavior; a fix is a protocol change.
    with pytest.raises(PayloadError):
        TomlPayload.from_value(TomlValue(("k",), value))


def test_payload_rejects_non_value_document():
    with pytest.raises(PayloadError):
        TomlPayload(("k",), "value = 1\nextra = 2\n")
    with pytest.raises(PayloadError):
        TomlPayload("k", "value = 1\n")


# --- Local file rendering: characterization freeze ---


@pytest.mark.parametrize(
    "label,value", RENDER_VALUES, ids=[label for label, _ in RENDER_VALUES]
)
def test_render_bytes_frozen(label, value):
    expected = GOLDEN["render"][label]
    for name, renderer in RENDERERS.items():
        assert _call(renderer, value) == expected[name], f"{name} diverged on {label}"


@pytest.mark.parametrize("key", gen.KEYS)
def test_key_rendering_frozen(key):
    assert gen.format_toml_key(key) == GOLDEN["keys"][key]


# --- Surgical editing: characterization freeze ---


def test_edit_bytes_frozen():
    edit = GOLDEN["edit"]
    for label, text, skills in gen.SKILLS_CASES:
        assert {"ok": gen.update_skills_in_toml(text, skills)} == edit[
            f"skills/{label}"
        ]
    for label, text, sections, key, value in gen.ADOPT_CASES:
        assert {"ok": _adopt_field(text, sections, key, value)} == edit[
            f"adopt-field/{label}"
        ]
    for label, text, name, desired in gen.MCP_UPDATE_CASES:
        assert (
            _call(lambda d, t=text, n=name: gen.update_toml_server(t, n, d), desired)
            == edit[f"mcp-update/{label}"]
        )
    assert (
        _call(lambda _: gen.update_toml_server("", "srv", {"args": ["a"]}), None)
        == edit["mcp-update/fail-closed-list"]
    )
    for label, text, name in gen.MCP_REMOVE_CASES:
        assert {"ok": gen.remove_toml_server(text, name)} == edit[f"mcp-remove/{label}"]
    for label, text, name in gen.SUBAGENT_REMOVE_CASES:
        assert {"ok": gen._remove_subagent_from_toml(text, name)} == edit[
            f"subagent-remove/{label}"
        ]
    for label, content, raw in gen.PATH_CASES:
        try:
            result = {"ok": gen.add_candidate_path_to_content(content, raw, gen.HOME)}
        except ValueError:
            result = {"error": "ValueError"}
        assert result == edit[f"candidate-path/{label}"]


def test_golden_matches_regeneration():
    assert gen.generate() == {"canonical": GOLDEN_CANONICAL, **GOLDEN}


# --- Registry additive migration: insert-only semantics ---


def test_add_missing_agent_fields_insert_only(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    original = '# my comment\n[agents.demo]\nname = "custom"\n'
    (agents / "demo.toml").write_text(original, encoding="utf-8")
    template = (
        '[agents.demo]\nname = "demo"\nversion = 2\n\n[agents.fresh]\nname = "fresh"\n'
    )

    fixes = add_missing_agent_fields(agents, template)
    assert fixes == ["Added agents.demo.version to agents/demo.toml"]
    assert (agents / "demo.toml").read_text(
        encoding="utf-8"
    ) == original + "version = 2\n"

    fixes = add_missing_agent_fields(agents, template, include_agents=("fresh",))
    assert fixes == ["Added agents/fresh.toml"]
    assert (agents / "fresh.toml").read_text(
        encoding="utf-8"
    ) == '[agents.fresh]\nname = "fresh"\n'

    assert add_missing_agent_fields(agents, template, include_agents=("fresh",)) == []


# --- Locator defects: target contract for the scanner convergence ---


def test_adopt_field_multiline_array_continuation():
    text = '[t]\narr = [\n    ["a"],\n]\nkey = 1\n'
    assert (
        _adopt_field(text, ["t"], "key", 2) == '[t]\narr = [\n    ["a"],\n]\nkey = 2\n'
    )


def test_adopt_field_quoted_key():
    text = '[t]\n"my key" = 1\n'
    assert _adopt_field(text, ["t"], "my key", 2) == '[t]\n"my key" = 2\n'


def test_adopt_field_multiline_string_bracket_line():
    text = '[t]\ns = """\n[not a table]\n"""\nkey = 1\n'
    assert (
        _adopt_field(text, ["t"], "key", 2)
        == '[t]\ns = """\n[not a table]\n"""\nkey = 2\n'
    )


def test_adopt_field_array_table_fails_closed():
    text = '[[items]]\nname = "a"\n'
    with pytest.raises(ValueError):
        _adopt_field(text, ["items"], "name", "b")


def test_mcp_update_string_aware_boundary():
    text = '[mcp_servers.srv]\nurl = "old"\ns = """\n[fake]\n"""\n\n[t]\nx = 1\n'
    result = gen.update_toml_server(text, "srv", {"url": "new"})
    document = tomllib.loads(result)
    assert document["mcp_servers"]["srv"] == {"url": "new"}
    assert document["t"] == {"x": 1}


def test_mcp_update_roundtrip_rejects_invalid_result():
    # Pre-existing duplicate key elsewhere: upsert must fail closed instead
    # of emitting invalid TOML.
    text = '[mcp_servers.srv]\nurl = "old"\n\n[bad]\nx = 1\nx = 2\n'
    with pytest.raises(MCPConfigError):
        gen.update_toml_server(text, "srv", {"url": "new"})


def test_mcp_remove_preserves_other_multiline_string_values():
    # ~/.codex/config.toml may carry multiline developer_instructions; removing
    # a managed server must not collapse blank lines inside unrelated values.
    text = (
        '[agents.dev]\ndeveloper_instructions = """a\n\n\n\nb"""\n\n'
        '[mcp_servers.srv]\nurl = "u"\n'
    )
    result = gen.remove_toml_server(text, "srv")
    assert (
        tomllib.loads(result)["agents"]["dev"]["developer_instructions"] == "a\n\n\n\nb"
    )
