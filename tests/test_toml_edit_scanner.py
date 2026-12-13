"""Direct contract tests for the toml_edit span scanner."""

from __future__ import annotations

import tomllib

import pytest

from aikito.toml_edit import (
    find_key_span,
    find_table_span,
    remove_table,
    table_headers,
    table_subtree_span,
)


def test_root_region_ends_at_first_header():
    text = "a = 1\n\n[t]\nb = 2\n"
    span = find_table_span(text, ())
    assert (span.header_start, span.content_start, span.end) == (0, 0, 7)
    assert not span.is_array


def test_quoted_header_path():
    text = '[t."x y"]\nk = 1\n'
    span = find_table_span(text, ("t", "x y"))
    assert span is not None
    assert span.content_start == len('[t."x y"]\n')


def test_array_header_flagged():
    text = '[[items]]\nname = "a"\n'
    span = find_table_span(text, ("items",))
    assert span is not None and span.is_array


def test_continuation_lines_are_not_headers():
    text = 'arr = [\n    ["a"],\n    ["b"]\n]\n[t]\nx = 1\n'
    headers = table_headers(text)
    assert [h.path for h in headers] == [("t",)]


def test_multiline_string_content_is_not_header():
    text = '[t]\ns = """\n[fake]\n"""\nx = 1\n\n[u]\ny = 2\n'
    headers = table_headers(text)
    assert [h.path for h in headers] == [("t",), ("u",)]
    assert headers[0].end == text.index("[u]")


def test_literal_multiline_string_content_is_not_header():
    text = "[t]\ns = '''\n[fake]\n'''\nx = 1\n"
    assert find_key_span(text, ("t",), "x") is not None


def test_header_with_trailing_comment():
    text = "[t] # note\nx = 1\n"
    span = find_table_span(text, ("t",))
    assert span is not None and span.content_start == len("[t] # note\n")


def test_quoted_key_span_and_comment():
    text = '[t]\n"my key" = 1 # keep\n'
    span = find_key_span(text, ("t",), "my key")
    assert span is not None
    assert text[span.line_start : span.line_end] == '"my key" = 1 # keep\n'
    assert span.comment_start == text.index("# keep")
    assert text[span.value_start : span.value_end] == "1"


def test_multiline_array_value_span_with_comment():
    text = 'skills = [\n    "a",\n] # note\n[t]\nx = 1\n'
    span = find_key_span(text, (), "skills")
    assert span is not None
    assert text[span.value_start : span.value_end] == '[\n    "a",\n]'
    assert span.comment_start == text.index("# note")


def test_indented_root_assignment_found():
    text = '  skills = ["a"]\n'
    assert find_key_span(text, (), "skills") is not None


def test_dotted_assignment_not_single_key():
    text = "[t]\nsub.key = 1\n"
    assert find_key_span(text, ("t",), "key") is None
    assert find_key_span(text, ("t",), "sub") is None


def test_table_local_key_not_matched_at_root():
    text = '[t]\nskills = ["a"]\n'
    assert find_key_span(text, (), "skills") is None
    assert find_key_span(text, ("t",), "skills") is not None


def test_crlf_text():
    text = "[t]\r\nx = 1 # note\r\n\r\n[u]\r\ny = 2\r\n"
    span = find_table_span(text, ("t",))
    assert span is not None and span.end == text.index("[u]")
    key = find_key_span(text, ("t",), "x")
    assert key is not None and key.comment_start == text.index("# note")


def test_escaped_quote_in_string_does_not_open_header():
    text = '[t]\ns = "a \\" [fake] b"\nx = 1\n'
    assert find_key_span(text, ("t",), "x") is not None


def test_missing_table_returns_none():
    assert find_table_span("[t]\nx = 1\n", ("absent",)) is None
    assert find_key_span("[t]\nx = 1\n", ("absent",), "x") is None


@pytest.mark.parametrize("text", ["", "# only comment\n", "\n\n"])
def test_degenerate_texts(text):
    assert table_headers(text) == ()
    span = find_table_span(text, ())
    assert span.end == len(text)


def test_subtree_span_consumes_contiguous_subtables():
    text = (
        '[mcp_servers.srv]\nurl = "u"\n\n'
        '[mcp_servers.srv.env]\nT = "t"\n\n'
        '[mcp_servers.srv.headers]\nH = "h"\n\n'
        "[other]\nx = 1\n"
    )
    span = table_subtree_span(text, ("mcp_servers", "srv"))
    assert span is not None
    assert span.end == text.index("[other]")


def test_subtree_span_stops_at_unrelated_header():
    text = "[a]\nx = 1\n\n[a.child]\ny = 2\n\n[b]\nz = 3\n"
    span = table_subtree_span(text, ("a",))
    assert span.end == text.index("[b]")


def test_subtree_span_flags_array_target():
    span = table_subtree_span('[[items]]\nname = "a"\n', ("items",))
    assert span is not None and span.is_array


def test_remove_table_removes_subtree_and_collapses_blank_lines():
    text = '[a]\nx = 1\n\n[srv]\nu = "u"\n\n[srv.env]\nT = "t"\n\n[b]\ny = 2\n'
    assert remove_table(text, ("srv",)) == "[a]\nx = 1\n\n[b]\ny = 2\n"
    assert remove_table(text, ("absent",)) is None
    assert remove_table("[[srv]]\nx = 1\n", ("srv",)) is None


def test_remove_table_preserves_blank_lines_in_other_multiline_strings():
    text = '[keep]\ns = """a\n\n\n\nb"""\n\n[mcp_servers.x]\nurl = "u"\n'
    result = remove_table(text, ("mcp_servers", "x"))
    assert result == '[keep]\ns = """a\n\n\n\nb"""\n'
    assert tomllib.loads(result)["keep"]["s"] == "a\n\n\n\nb"


def test_remove_table_seam_keeps_crlf_style():
    text = '[a]\r\nx = 1\r\n\r\n[srv]\r\nu = "u"\r\n\r\n[b]\r\ny = 2\r\n'
    assert remove_table(text, ("srv",)) == "[a]\r\nx = 1\r\n\r\n[b]\r\ny = 2\r\n"


@pytest.mark.parametrize("quotes", ['""""', '"""""'])
def test_multiline_close_with_extra_content_quotes(quotes):
    text = '[t]\ns = """a' + quotes + "\nx = 1\n"
    assert find_key_span(text, ("t"), "x") is not None
    assert [h.path for h in table_headers(text)] == [("t",)]


def test_adopt_field_quotes_non_bare_section_headers():
    from aikito.workspace.toml_render import _adopt_field

    rendered = _adopt_field('name = "x"\n', ["my section", "sub.key"], "flag", True)
    parsed = tomllib.loads(rendered)
    assert parsed["my section"]["sub.key"]["flag"] is True


def test_add_candidate_path_handles_trailing_comments_and_multiline_path(tmp_path):
    from aikito.project_config import add_candidate_path_to_content

    inline_dict = 'paths = { path_1 = "/a" } # comment with }\n'
    updated_dict = add_candidate_path_to_content(inline_dict, "/b", tmp_path)
    assert updated_dict is not None
    assert "# comment with }" in updated_dict
    assert tomllib.loads(updated_dict)["paths"] == {"path_1": "/a", "path_2": "/b"}

    inline_list = 'paths = ["/a"] # comment with ]\n'
    updated_list = add_candidate_path_to_content(inline_list, "/b", tmp_path)
    assert updated_list is not None
    assert "# comment with ]" in updated_list
    assert tomllib.loads(updated_list)["paths"] == ["/a", "/b"]

    multiline_path = 'path = [\n    "/a",\n] # legacy\n'
    updated_legacy = add_candidate_path_to_content(multiline_path, "/b", tmp_path)
    assert updated_legacy is not None
    assert "# legacy" in updated_legacy
    assert tomllib.loads(updated_legacy)["paths"] == ["/a", "/b"]


def test_init_project_escapes_windows_backslash_path(tmp_path, monkeypatch):
    from aikito.init import init_project, init_workspace

    workspace = tmp_path / "ws"
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    proj.mkdir()
    assert init_workspace(workspace, home)
    monkeypatch.setattr(
        "aikito.init._display_path", lambda _p, _h: r"C:\Users\dev\my proj"
    )
    name = init_project(workspace, proj, project_name="winproj", home=home)
    assert name == "winproj"
    parsed = tomllib.loads(
        (workspace / "projects" / "winproj" / "agent.toml").read_text(encoding="utf-8")
    )
    assert parsed["path"] == r"C:\Users\dev\my proj"
