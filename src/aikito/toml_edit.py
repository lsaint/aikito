"""Surgical TOML text editing and local file value rendering.

This module hides bracket scanning, comment-preserving rewrites, and value
serialization for workspace-owned configuration files. Callers provide text
plus the field or table to change and receive updated text; unrelated lines,
comments, and formatting are preserved.

The byte-frozen canonical encoding used by the remote protocol lives in
workspace/canonical_toml.py and deliberately shares no helpers with this
module: file rendering may evolve, protocol bytes may not.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, time
from typing import Any


def format_toml_key(key: str) -> str:
    is_bare = all(c.isalnum() or c in ("_", "-") for c in key) if key else False
    if is_bare:
        return key
    return json.dumps(key, ensure_ascii=False)


def format_toml_value(val: Any) -> str:
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    elif isinstance(val, bool):
        return "true" if val else "false"
    elif isinstance(val, (int, float)):
        return str(val)
    elif isinstance(val, list):
        items = [format_toml_value(x) for x in val]
        return f"[{', '.join(items)}]"
    elif isinstance(val, dict):
        pairs = []
        for k in sorted(val.keys()):
            k_repr = format_toml_key(str(k))
            v_repr = format_toml_value(val[k])
            pairs.append(f"{k_repr} = {v_repr}")
        return f"{{ {', '.join(pairs)} }}"
    else:
        return json.dumps(str(val), ensure_ascii=False)


def render_value(value: object) -> str:
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(render_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(
                f"{format_toml_key(key)} = {render_value(item)}"
                for key, item in value.items()
            )
            + " }"
        )
    return format_toml_value(value)


@dataclass(frozen=True)
class _Line:
    start: int
    end: int
    kind: str  # "header" | "array-header" | "assign" | "other"
    path: tuple[str, ...]
    eq: int | None = None


@dataclass(frozen=True)
class TableSpan:
    """Char offsets of one table: header line, content region, and kind."""

    path: tuple[str, ...]
    header_start: int
    content_start: int
    end: int
    is_array: bool


@dataclass(frozen=True)
class KeySpan:
    """Char offsets of one assignment line and its value/comment parts."""

    line_start: int
    line_end: int
    value_start: int
    value_end: int
    comment_start: int | None


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r":
        i += 1
    return i


def _find_multiline_close(text: str, start: int, delim: str) -> int:
    """Locate the closing triple delimiter; -1 when the string stays open.

    TOML allows 1-2 extra quotes immediately before the closing delimiter as
    content (a closing run of 4-5 quotes); consume the whole run so the extra
    quotes are not mistaken for a new string.
    """
    if delim == "'''":
        return text.find("'''", start)
    i = start
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text.startswith('"""', i):
            run = i
            while run < n and text[run] == '"':
                run += 1
            return run - 3 if run - i in (4, 5) else i
        i += 1
    return -1


def _find_string_end(text: str, start: int, quote: str) -> int | None:
    """Closing quote of a single-line string starting at start; None if open."""
    i = start + 1
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and quote == '"':
            i += 2
            continue
        if c == quote:
            return i
        if c == "\n":
            return None
        i += 1
    return None


_BASIC_ESCAPES = {
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "f": "\f",
    "r": "\r",
    '"': '"',
    "\\": "\\",
}


def _unescape_basic(raw: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(raw):
        c = raw[i]
        if c != "\\" or i + 1 >= len(raw):
            out.append(c)
            i += 1
            continue
        e = raw[i + 1]
        if e in _BASIC_ESCAPES:
            out.append(_BASIC_ESCAPES[e])
            i += 2
        elif e in ("u", "U"):
            width = 4 if e == "u" else 8
            hexpart = raw[i + 2 : i + 2 + width]
            try:
                out.append(chr(int(hexpart, 16)))
                i += 2 + width
            except ValueError:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _parse_segments(
    line: str, j: int, end_char: str
) -> tuple[tuple[str, ...], int] | None:
    """Parse a dotted key path (bare or quoted segments) up to end_char."""
    segments: list[str] = []
    ln = len(line)
    while True:
        j = _skip_ws(line, j)
        if j >= ln:
            return None
        c = line[j]
        if c in "\"'":
            end = _find_string_end(line, j, c)
            if end is None:
                return None
            raw = line[j + 1 : end]
            segments.append(_unescape_basic(raw) if c == '"' else raw)
            j = end + 1
        else:
            start = j
            while (
                j < ln
                and line[j] not in ". \t\r\n"
                and line[j] != end_char
                and line[j] not in "\"'"
            ):
                j += 1
            if j == start:
                return None
            segments.append(line[start:j])
        j = _skip_ws(line, j)
        if j < ln and line[j] == ".":
            j += 1
            continue
        if j < ln and line[j] == end_char:
            return tuple(segments), j
        return None


def _parse_header(line: str, k: int) -> tuple[tuple[str, ...], bool, int] | None:
    is_array = line.startswith("[[", k)
    j = k + 2 if is_array else k + 1
    parsed = _parse_segments(line, j, "]")
    if parsed is None:
        return None
    path, j = parsed
    j += 1
    if is_array:
        if j >= len(line) or line[j] != "]":
            return None
        j += 1
    return path, is_array, j


def _scan(text: str) -> list[_Line]:
    """Classify physical lines with string and value-continuation awareness.

    A line is a header/assignment only when it starts outside any multiline
    string and outside an unfinished bracketed value. This is what keeps
    array continuation lines and bracket-like string content from being
    mistaken for table headers.
    """
    lines: list[_Line] = []
    pos = 0
    n = len(text)
    multiline: str | None = None
    depth = 0
    while pos < n:
        nl = text.find("\n", pos)
        line_end = n if nl == -1 else nl + 1
        line = text[pos:line_end]
        ln = len(line)
        kind = "other"
        path: tuple[str, ...] = ()
        eq: int | None = None
        started_in_multiline = multiline is not None
        j = 0
        if multiline is not None:
            close = _find_multiline_close(line, 0, multiline)
            if close == -1:
                lines.append(_Line(pos, line_end, "other", ()))
                pos = line_end
                continue
            j = close + 3
            multiline = None
        if not started_in_multiline and depth == 0:
            k = _skip_ws(line, 0)
            if k < ln and line[k] == "[":
                parsed = _parse_header(line, k)
                if parsed is not None:
                    path, is_array, after = parsed
                    rest = line[after:]
                    if not rest.strip() or rest.lstrip().startswith("#"):
                        kind = "array-header" if is_array else "header"
            elif k < ln and line[k] != "#":
                parsed_assign = _parse_segments(line, k, "=")
                if parsed_assign is not None:
                    path, eq_at = parsed_assign
                    kind = "assign"
                    eq = pos + eq_at
        in_str: str | None = None
        escape = False
        while j < ln:
            c = line[j]
            if escape:
                escape = False
                j += 1
                continue
            if in_str is not None:
                if c == "\\" and in_str == '"':
                    escape = True
                elif c == in_str:
                    in_str = None
                j += 1
                continue
            if c in "\"'":
                if line.startswith(c * 3, j):
                    delim = c * 3
                    close = _find_multiline_close(line, j + 3, delim)
                    if close == -1:
                        multiline = delim
                        break
                    j = close + 3
                    continue
                in_str = c
                j += 1
                continue
            if c == "#":
                break
            if c in "[{":
                depth += 1
            elif c in "]}":
                depth = max(0, depth - 1)
            j += 1
        lines.append(_Line(pos, line_end, kind, path, eq))
        pos = line_end
    return lines


def _value_end(text: str, start: int, bracketed: bool) -> int:
    """End offset of a value: after the closer for arrays/inline tables, or
    before the trailing comment/newline for scalars (multiline strings are
    consumed whole)."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            if text.startswith(c * 3, i):
                close = _find_multiline_close(text, i + 3, c * 3)
                i = n if close == -1 else close + 3
                continue
            end = _find_string_end(text, i, c)
            i = n if end is None else end + 1
            continue
        if not bracketed and depth == 0 and c in "#\n":
            break
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if bracketed and depth == 0:
                return i + 1
        i += 1
    if not bracketed:
        while i > start and text[i - 1] in " \t\r":
            i -= 1
    return i


def table_headers(text: str) -> tuple[TableSpan, ...]:
    """All real table headers in document order, with content regions."""
    lines = _scan(text)
    spans: list[TableSpan] = []
    for idx, ln in enumerate(lines):
        if ln.kind not in ("header", "array-header"):
            continue
        end = len(text)
        for nxt in lines[idx + 1 :]:
            if nxt.kind in ("header", "array-header"):
                end = nxt.start
                break
        spans.append(
            TableSpan(ln.path, ln.start, ln.end, end, ln.kind == "array-header")
        )
    return tuple(spans)


def find_table_span(text: str, path: tuple[str, ...]) -> TableSpan | None:
    """Locate a table by parsed key path; () addresses the root region.

    Array-table headers ([[x]]) are returned with is_array=True so callers
    can fail closed instead of editing an ambiguous target.
    """
    path = tuple(path)
    headers = table_headers(text)
    if not path:
        end = headers[0].header_start if headers else len(text)
        return TableSpan((), 0, 0, end, False)
    for span in headers:
        if span.path == path:
            return span
    return None


def find_key_span(text: str, table_path: tuple[str, ...], key: str) -> KeySpan | None:
    """Locate a single-key assignment inside a table region, bare or quoted."""
    span = find_table_span(text, table_path)
    if span is None or span.is_array:
        return None
    for ln in _scan(text):
        if ln.start < span.content_start or ln.start >= span.end:
            continue
        if ln.kind == "assign" and ln.path == (key,) and ln.eq is not None:
            value_start = _skip_ws(text, ln.eq + 1)
            bracketed = value_start < len(text) and text[value_start] in "[{"
            value_end = _value_end(text, value_start, bracketed)
            comment_at = _skip_ws(text, value_end)
            comment_start = (
                comment_at
                if comment_at < len(text) and text[comment_at] == "#"
                else None
            )
            return KeySpan(ln.start, ln.end, value_start, value_end, comment_start)
    return None


def table_subtree_span(text: str, path: tuple[str, ...]) -> TableSpan | None:
    """Span of a table plus its contiguous subtables ([path.*] headers).

    Array-table matches are returned flagged without subtree consumption so
    callers can fail closed instead of editing an ambiguous target.
    """
    path = tuple(path)
    headers = table_headers(text)
    for idx, span in enumerate(headers):
        if span.path != path:
            continue
        if span.is_array:
            return span
        end = span.end
        for nxt in headers[idx + 1 :]:
            if nxt.path[: len(path)] == path:
                end = nxt.end
            else:
                break
        return TableSpan(path, span.header_start, span.content_start, end, False)
    return None


def remove_table(text: str, path: tuple[str, ...]) -> str | None:
    """Remove a table and its contiguous subtables; None when absent or array.

    Only blank lines at the removal seam are normalized; content elsewhere
    (including blank lines inside multiline strings) is preserved byte-for-byte.
    Callers own round-trip validation and any domain-specific placeholders.
    """
    span = table_subtree_span(text, path)
    if span is None or span.is_array:
        return None
    prefix = text[: span.header_start].rstrip("\r\n")
    suffix = text[span.end :].lstrip("\r\n")
    nl = "\r\n" if "\r\n" in prefix + suffix else "\n"
    if prefix and suffix:
        return prefix + nl + nl + suffix
    if prefix:
        return prefix + nl
    return suffix


def _format_skills_array(skills: list[str]) -> str:
    """Format skills array in standard clean multi-line TOML format."""
    if not skills:
        return "skills = []"
    items_str = ",\n".join(f'    "{s}"' for s in skills)
    return f"skills = [\n{items_str}\n]"


def update_skills_in_toml(original_text: str, new_skills: list[str]) -> str:
    """
    Update the top-level 'skills' array in TOML content while preserving all other keys,
    nested tables ([table]), comments, whitespace, and formatting intact.
    """
    formatted_skills = _format_skills_array(new_skills)

    span = find_key_span(original_text, (), "skills")
    if span is not None:
        return (
            original_text[: span.line_start]
            + formatted_skills
            + original_text[span.value_end :]
        )

    # Insert before the first real table header, or append at end.
    headers = table_headers(original_text)
    if headers:
        prefix = original_text[: headers[0].header_start].rstrip()
        suffix = original_text[headers[0].header_start :]
        if prefix:
            return f"{prefix}\n\n{formatted_skills}\n\n{suffix}"
        return f"{formatted_skills}\n\n{suffix}"

    trimmed = original_text.rstrip()
    if trimmed:
        return f"{trimmed}\n\n{formatted_skills}\n"
    return f"{formatted_skills}\n"
