"""Shared helpers for manipulating YAML list items in Cordis patch files."""

from __future__ import annotations

import re
from collections.abc import Callable


def split_cordis_patch_items(text: str) -> list[tuple[int, int, str]]:
    """Split a YAML list into (start_idx, end_idx, item_text) top-level item spans."""
    item_starts = [match.start() for match in re.finditer(r"(?m)^-[ \t]+", text)]
    if not item_starts:
        if text.lstrip().startswith("-"):
            item_starts.append(text.find("-"))
        else:
            return []

    items: list[tuple[int, int, str]] = []
    for i, start in enumerate(item_starts):
        end = item_starts[i + 1] if i + 1 < len(item_starts) else len(text)
        items.append((start, end, text[start:end]))
    return items


def update_cordis_patch_item(
    text: str,
    formatted_block: str,
    matches: Callable[[str], bool],
) -> str:
    """Replace the first matching YAML item in text or append formatted_block."""
    if not text.strip():
        return formatted_block + "\n"

    for start, end, item_text in split_cordis_patch_items(text):
        if matches(item_text):
            # item_text includes trailing blank lines / spacing captured by split_cordis_patch_items.
            # We want to replace just the item content itself, keeping trailing spacing.
            stripped_item = item_text.rstrip("\r\n")
            trailing_space = item_text[len(stripped_item) :]
            return text[:start] + formatted_block + trailing_space + text[end:]

    separator = "\n" if text.endswith("\n\n") else "\n\n"
    return text.rstrip() + separator + formatted_block + "\n"


def remove_cordis_patch_item(
    text: str,
    matches: Callable[[str], bool],
) -> str:
    """Remove the first matching YAML item from text if present."""
    if not text.strip():
        return ""

    for start, end, item_text in split_cordis_patch_items(text):
        if matches(item_text):
            new_text = (text[:start] + text[end:]).strip()
            return (new_text + "\n") if new_text else ""
    return text
