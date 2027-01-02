"""ArgumentParser schema reflection for shell completion generators.

Isolated from completion.py so shell-specific generators (such as PowerShell)
can reflect cli_parser without creating a cycle through completion.py or cli.py.
"""

from __future__ import annotations

import argparse
from typing import Any

from .cli_parser import (
    COMPLETION_CANDIDATE_CATEGORIES as COMPLETION_CANDIDATE_CATEGORIES,
)
from .cli_parser import build_parser


def _get_visible_flags(parser: argparse.ArgumentParser) -> list[str]:
    flags: set[str] = set()
    for action in parser._actions:
        if action.help == argparse.SUPPRESS:
            continue
        for opt in action.option_strings:
            flags.add(opt)
    return sorted(flags)


def _get_subparser_action(
    parser: argparse.ArgumentParser,
) -> argparse._SubParsersAction | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _suppressed_subparsers(
    sub_action: argparse._SubParsersAction,
) -> set[argparse.ArgumentParser]:
    return {
        sub_action.choices[action.dest]
        for action in sub_action._choices_actions
        if action.help == argparse.SUPPRESS and action.dest in sub_action.choices
    }


def _extract_node(parser: argparse.ArgumentParser) -> dict[str, Any]:
    subcommands: dict[str, dict[str, Any]] = {}
    sub_action = _get_subparser_action(parser)
    if sub_action is not None:
        suppressed = _suppressed_subparsers(sub_action)
        for name, sub_parser in sub_action.choices.items():
            if sub_parser in suppressed:
                continue
            subcommands[name] = _extract_node(sub_parser)
    return {
        "flags": _get_visible_flags(parser),
        "subcommands": subcommands,
    }


def extract_cli_schema(parser: argparse.ArgumentParser) -> dict[str, Any]:
    """Recursively reflect visible command structure, aliases, and flags from ArgumentParser."""
    root = _extract_node(parser)
    return {
        "flags": root["flags"],
        "commands": root["subcommands"],
    }


def flatten_cli_schema(
    schema: dict[str, Any],
) -> tuple[dict[tuple[str, ...], list[str]], dict[tuple[str, ...], list[str]]]:
    """Flatten a recursive CLI schema into command-path maps for subcommands and flags."""
    subcommands_by_path: dict[tuple[str, ...], list[str]] = {}
    flags_by_path: dict[tuple[str, ...], list[str]] = {}

    def walk(nodes: dict[str, dict[str, Any]], prefix: tuple[str, ...]) -> None:
        for name, data in sorted(nodes.items()):
            path = prefix + (name,)
            flags = sorted(data.get("flags", ()))
            if flags:
                flags_by_path[path] = flags
            children = data.get("subcommands") or {}
            if children:
                subcommands_by_path[path] = sorted(children.keys())
                walk(children, path)

    walk(schema.get("commands", {}), ())
    return subcommands_by_path, flags_by_path


def get_cli_schema(parser: argparse.ArgumentParser | None = None) -> dict[str, Any]:
    """Retrieve CLI schema from provided parser or by reflecting build_parser()."""
    if parser is not None:
        return extract_cli_schema(parser)

    try:
        return extract_cli_schema(build_parser())
    except Exception as exc:
        raise RuntimeError(
            "Failed to load ArgumentParser for shell completion generation."
        ) from exc
