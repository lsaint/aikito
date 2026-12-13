"""ArgumentParser schema reflection for shell completion generators.

Isolated from completion.py so shell-specific generators (such as PowerShell)
can reflect cli_parser without creating a cycle through completion.py or cli.py.
"""

from __future__ import annotations

import argparse
from typing import List

from .cli_parser import build_parser


def extract_cli_schema(parser: argparse.ArgumentParser) -> dict:
    """Reflect command structure, aliases, and flags from ArgumentParser."""

    def get_flags(p: argparse.ArgumentParser) -> List[str]:
        flags = []
        for action in p._actions:
            for opt in action.option_strings:
                flags.append(opt)
        return sorted(flags)

    def get_subparser_action(p: argparse.ArgumentParser):
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action
        return None

    top_flags = get_flags(parser)
    commands: dict[str, dict] = {}

    sub_action = get_subparser_action(parser)
    if sub_action:
        for cmd_name, subp in sub_action.choices.items():
            cmd_flags = get_flags(subp)
            sub_commands: dict[str, dict] = {}
            child_sub_action = get_subparser_action(subp)
            if child_sub_action:
                for sub_name, child_p in child_sub_action.choices.items():
                    sub_commands[sub_name] = {
                        "flags": get_flags(child_p),
                    }
            commands[cmd_name] = {
                "flags": cmd_flags,
                "subcommands": sub_commands,
            }

    return {
        "flags": top_flags,
        "commands": commands,
    }


def get_cli_schema(parser: argparse.ArgumentParser | None = None) -> dict:
    """Retrieve CLI schema from provided parser or by reflecting build_parser()."""
    if parser is not None:
        return extract_cli_schema(parser)

    try:
        return extract_cli_schema(build_parser())
    except Exception as exc:
        raise RuntimeError(
            "Failed to load ArgumentParser for shell completion generation."
        ) from exc
