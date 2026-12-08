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
import re
from datetime import date, time
from typing import Any, List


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


def _find_matching_bracket(text: str, start_bracket_pos: int) -> int:
    """Find the closing bracket ']' matching the opening bracket at start_bracket_pos."""
    in_string = False
    string_char = ""
    escape = False
    depth = 0
    i = start_bracket_pos
    while i < len(text):
        char = text[i]
        if escape:
            escape = False
            i += 1
            continue
        if char == "\\":
            if in_string:
                escape = True
            i += 1
            continue
        if char in ('"', "'"):
            if not in_string:
                in_string = True
                string_char = char
            elif string_char == char:
                in_string = False
                string_char = ""
            i += 1
            continue
        if not in_string:
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def _format_skills_array(skills: List[str]) -> str:
    """Format skills array in standard clean multi-line TOML format."""
    if not skills:
        return "skills = []"
    items_str = ",\n".join(f'    "{s}"' for s in skills)
    return f"skills = [\n{items_str}\n]"


def update_skills_in_toml(original_text: str, new_skills: List[str]) -> str:
    """
    Update the top-level 'skills' array in TOML content while preserving all other keys,
    nested tables ([table]), comments, whitespace, and formatting intact.
    """
    formatted_skills = _format_skills_array(new_skills)

    # 1. Match top-level skills = [ ... ]
    match = re.search(r"(?m)^skills\s*=\s*\[", original_text)
    if match:
        start_bracket_idx = match.end() - 1
        end_bracket_idx = _find_matching_bracket(original_text, start_bracket_idx)
        if end_bracket_idx != -1:
            prefix = original_text[: match.start()]
            suffix = original_text[end_bracket_idx + 1 :]
            return prefix + formatted_skills + suffix

    # 2. Match top-level skills = ... (fallback for single-line or non-bracket forms)
    match_other = re.search(r"(?m)^skills\s*=.*$", original_text)
    if match_other:
        prefix = original_text[: match_other.start()]
        suffix = original_text[match_other.end() :]
        return prefix + formatted_skills + suffix

    # 3. If 'skills' is not present, insert before first table header (^\[[a-zA-Z0-9_.-]+\])
    table_match = re.search(r"(?m)^\[[a-zA-Z0-9_.-]+\]", original_text)
    if table_match:
        prefix = original_text[: table_match.start()].rstrip()
        suffix = original_text[table_match.start() :]
        if prefix:
            return f"{prefix}\n\n{formatted_skills}\n\n{suffix}"
        return f"{formatted_skills}\n\n{suffix}"

    # 4. If no table headers exist, append to end
    trimmed = original_text.rstrip()
    if trimmed:
        return f"{trimmed}\n\n{formatted_skills}\n"
    return f"{formatted_skills}\n"
