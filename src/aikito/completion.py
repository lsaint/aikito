"""
Shell completion support for the Aikito CLI.

Provides:
- Reflection-based completion script generators for Zsh, Bash, and Fish shells.
- Lightweight dynamic candidate listing (projects, skills, memories).

Design principle: stdlib-only, no third-party dependencies.
"""

from __future__ import annotations

import argparse
import os
import tomllib
from pathlib import Path

from .completion_powershell import generate_powershell as generate_powershell
from .completion_schema import (
    COMPLETION_CANDIDATE_CATEGORIES as COMPLETION_CANDIDATE_CATEGORIES,
)
from .completion_schema import extract_cli_schema as extract_cli_schema
from .completion_schema import flatten_cli_schema
from .completion_schema import get_cli_schema as _get_schema
from .config import get_inbox_path
from .inbox import find_inbox_files
from .memory import find_memory_files
from .project_config import resolve_project_binding

# ---------------------------------------------------------------------------
# Dynamic candidate helpers
# ---------------------------------------------------------------------------


def list_projects(aikito_dir: Path) -> list[str]:
    """Return sorted list of project names found in <aikito_dir>/projects/."""
    projects_dir = aikito_dir / "projects"
    if not projects_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in projects_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )


def list_skills(aikito_dir: Path) -> list[str]:
    """Return sorted list of skill names collected from workspace and project configs."""
    from .status import collect_skills_rows

    rows = collect_skills_rows(aikito_dir)
    return sorted(set(r.skill_name for r in rows))


def list_subagents(aikito_dir: Path) -> list[str]:
    """Return sorted names of canonical subagent Markdown files."""
    names: set[str] = set()
    subagents_dir = aikito_dir / "subagents"
    if subagents_dir.is_dir():
        for p in subagents_dir.glob("*.md"):
            if p.is_file() and not p.name.startswith("."):
                names.add(p.stem)
    return sorted(names)


def list_mcps(aikito_dir: Path) -> list[str]:
    """Return sorted list of MCP server names defined in mcps/*.toml."""
    mcps_dir = aikito_dir / "mcps"
    names: set[str] = set()
    if mcps_dir.is_dir():
        for p in mcps_dir.glob("*.toml"):
            if p.is_file() and not p.name.startswith("."):
                names.add(p.stem)
    return sorted(names)


def list_memories(aikito_dir: Path) -> list[str]:
    """Return sorted list of memory identifiers (stem, short_identifier, full_identifier)."""
    items = find_memory_files(aikito_dir)
    cands: set[str] = set()
    for item in items:
        cands.add(item.stem)
        cands.add(item.short_identifier)
        cands.add(item.full_identifier)
    return sorted(cands)


def list_memory_completions(aikito_dir: Path) -> list[str]:
    """Return one scoped identifier per memory note for shell completion.

    Always keep the project or ``global`` prefix so Tab can filter by scope.
    Prefer ``scope/stem``; use the full path identifier only when that short
    form is ambiguous inside the same scope.
    """
    items = find_memory_files(aikito_dir)
    short_counts: dict[str, int] = {}
    for item in items:
        short_counts[item.short_identifier] = (
            short_counts.get(item.short_identifier, 0) + 1
        )

    completions = []
    for item in items:
        if short_counts[item.short_identifier] == 1:
            candidate = item.short_identifier
        else:
            candidate = item.full_identifier
        completions.append(candidate)
    return sorted(set(completions))


def list_inbox_completions(aikito_dir: Path) -> list[str]:
    """Return candidates for inbox notes."""
    inbox_dir = get_inbox_path(aikito_dir)
    files = find_inbox_files(inbox_dir)
    completions = []
    for f in files:
        try:
            rel = f.relative_to(inbox_dir)
            ident = rel.with_suffix("").as_posix()
        except ValueError:
            ident = f.stem
        completions.append(ident)
    return sorted(set(completions))


def _registered_search_roots(aikito_dir: Path) -> list[Path]:
    """Return existing workspace and registered project roots without duplicates."""
    roots = [aikito_dir.resolve()]
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for config_path in sorted(projects_dir.glob("*/agent.toml")):
            try:
                config = tomllib.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            binding = resolve_project_binding(config, Path.home())
            for entry in binding.active_entries:
                if entry.resolved_path not in roots:
                    roots.append(entry.resolved_path)
    return roots


def list_paths(aikito_dir: Path, prefix: str) -> list[str]:
    """Find basename-prefix matches below registered projects and the workspace."""
    prefix = prefix.strip()
    if not prefix or "/" in prefix:
        return []

    ignored_dirs = {
        ".git",
        ".hg",
        ".svn",
        ".tox",
        ".venv",
        "__pycache__",
        "node_modules",
        "target",
        "vendor",
    }
    matches: set[str] = set()
    for root in _registered_search_roots(aikito_dir):
        for current, dirnames, filenames in os.walk(root):
            dirnames[:] = [
                name
                for name in dirnames
                if name not in ignored_dirs and not name.startswith(".")
            ]
            for name in (*dirnames, *filenames):
                if name.startswith(prefix):
                    matches.add(str((Path(current) / name).resolve()))
                    if len(matches) >= 100:
                        return sorted(matches)
    return sorted(matches)


def get_candidates(
    category: str, aikito_dir: Path, query: str | None = None
) -> list[str]:
    """Dispatch to the correct candidate lister by category name."""
    dispatch = {
        "projects": list_projects,
        "skills": list_skills,
        "subagents": list_subagents,
        "mcps": list_mcps,
        "mcp": list_mcps,
        "memories": list_memories,
        "memory-completions": list_memory_completions,
        "inbox": list_inbox_completions,
        "inbox-completions": list_inbox_completions,
    }
    if category == "paths":
        return list_paths(aikito_dir, query or "")
    fn = dispatch.get(category)
    if fn is None:
        raise ValueError(
            f"Unknown candidate category: {category!r}. "
            f"Valid categories: {', '.join(sorted(COMPLETION_CANDIDATE_CATEGORIES))}"
        )
    return fn(aikito_dir)


# ---------------------------------------------------------------------------
# Shell completion script generators (reflection-based from ArgumentParser)
# ---------------------------------------------------------------------------


def _fish_flag_line(condition: str, flag: str) -> str:
    """Format one Fish complete rule for a short or long flag."""
    name = flag.lstrip("-")
    flag_opt = f"-s {name}" if len(flag) == 2 else f"-l {name}"
    return f"complete -c aikito -f -n '{condition}' {flag_opt}"


def generate_zsh(parser: argparse.ArgumentParser | None = None) -> str:
    """Generate a Zsh completion script for aikito using reflected parser schema."""
    schema = _get_schema(parser)
    subcommands_by_path, flags_by_path = flatten_cli_schema(schema)
    cmds = " ".join(sorted(schema["commands"].keys()))
    top_flags = " ".join(sorted(schema["flags"]))
    candidate_categories = " ".join(COMPLETION_CANDIDATE_CATEGORIES)

    sub_cases = [
        f'            ("{" ".join(path)}") compadd {" ".join(subs)}; return ;;'
        for path, subs in sorted(subcommands_by_path.items())
    ]
    flag_cases = [
        f'                ("{" ".join(path)}") compadd {" ".join(flags)}; return ;;'
        for path, flags in sorted(flags_by_path.items())
    ]

    sub_cases_str = "\n".join(sub_cases)
    flag_cases_str = "\n".join(flag_cases)

    return f"""#compdef aikito
# Aikito shell completion for Zsh.
#
# Installation:
#   - Via fpath (recommended): Save as _aikito in a directory on $fpath (e.g. ~/.zsh/completion/_aikito)
#   - Via eval:                Add to ~/.zshrc:  eval "$(aikito completion zsh)"

_aikito() {{
    local -a commands top_flags
    commands=({cmds})
    top_flags=({top_flags})

    local cur="${{words[CURRENT]}}"

    if (( CURRENT == 2 )); then
        if [[ $cur == -* ]]; then
            compadd -a top_flags
        else
            compadd -a commands
        fi
        return
    fi

    if [[ "${{words[CURRENT-1]}}" == "--project" ]]; then
        local -a cands
        cands=(${{(f)"$(aikito completion candidates projects 2>/dev/null)"}})
        compadd -a cands
        return
    fi

    local -a path_prefixes
    local acc=""
    local i w
    for (( i = 2; i < CURRENT; i++ )); do
        w="${{words[i]}}"
        [[ $w == -* ]] && break
        if [[ -z $acc ]]; then
            acc="$w"
        else
            acc="$acc $w"
        fi
        path_prefixes+=("$acc")
    done

    if [[ $cur == -* ]]; then
        for (( i = ${{#path_prefixes}}; i >= 1; i-- )); do
            case "${{path_prefixes[i]}}" in
{flag_cases_str}
            esac
        done
        return
    fi

    if (( ${{#path_prefixes}} == CURRENT - 2 )) && [[ -n $acc ]]; then
        case "$acc" in
{sub_cases_str}
        esac
    fi

    case $CURRENT in
        3)
            local cmd="${{words[2]}}"
            case $cmd in
                (adopt)
                    _files -/
                    if [[ -n $cur && $cur != */* ]]; then
                        local -a cands
                        cands=(${{(f)"$(aikito completion candidates paths "$cur" 2>/dev/null)"}})
                        (( ${{#cands}} )) && compadd -U -a cands
                    fi
                    ;;
            esac
            ;;
        4)
            local cmd="${{words[2]}}"
            local sub="${{words[3]}}"
            case "$cmd $sub" in
                (show\\ memory|edit\\ memory|rename\\ memory|rm\\ memory|remove\\ memory)
                    local -a cands
                    cands=(${{(f)"$(aikito completion candidates memory-completions 2>/dev/null)"}})
                    (( ${{#cands}} )) && _multi_parts / cands
                    ;;
                (show\\ inbox|edit\\ inbox|rm\\ inbox|remove\\ inbox)
                    local cands
                    cands=(${{(f)"$(aikito completion candidates inbox-completions 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (show\\ skill|show\\ skills|edit\\ skill|edit\\ skills|rm\\ skill|rm\\ skills|remove\\ skill|remove\\ skills|add\\ skill)
                    local cands
                    cands=(${{(f)"$(aikito completion candidates skills 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (show\\ subagent|show\\ subagents|edit\\ subagent|edit\\ subagents|rm\\ subagent|rm\\ subagents|remove\\ subagent|remove\\ subagents|add\\ subagent|add\\ subagents)
                    local cands
                    cands=(${{(f)"$(aikito completion candidates subagents 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (show\\ mcp|show\\ mcps|edit\\ mcp|edit\\ mcps|rm\\ mcp|rm\\ mcps|remove\\ mcp|remove\\ mcps|add\\ mcp)
                    local cands
                    cands=(${{(f)"$(aikito completion candidates mcps 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (show\\ instructions|edit\\ instructions|maintain\\ memory)
                    local cands
                    cands=(global . ${{(f)"$(aikito completion candidates projects 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (show\\ project|show\\ projects|sync\\ project)
                    local cands
                    cands=(. ${{(f)"$(aikito completion candidates projects 2>/dev/null)"}})
                    compadd -a cands
                    ;;
                (init\\ workspace)
                    _files -/
                    if [[ -n $cur && $cur != */* ]]; then
                        local -a cands
                        cands=(${{(f)"$(aikito completion candidates paths "$cur" 2>/dev/null)"}})
                        (( ${{#cands}} )) && compadd -U -a cands
                    fi
                    ;;
                (completion\\ candidates)
                    compadd {candidate_categories}
                    ;;
            esac
            ;;
        5)
            local cmd="${{words[2]}}"
            local sub="${{words[3]}}"
            case "$cmd $sub" in
                (sync\\ project|init\\ project)
                    _files -/
                    if [[ -n $cur && $cur != */* ]]; then
                        local -a cands
                        cands=(${{(f)"$(aikito completion candidates paths "$cur" 2>/dev/null)"}})
                        (( ${{#cands}} )) && compadd -U -a cands
                    fi
                    ;;
            esac
            ;;
    esac
}}

if [[ "$funcstack[1]" == *"_aikito"* ]]; then
    _aikito "$@"
else
    _aikito_register() {{
        # 1. compdef — standard registration
        (( $+functions[compdef] )) && compdef _aikito aikito
        # 2. Direct _comps assignment — survives compdef unavailability
        (( ${{+_comps}} ))         && _comps[aikito]=_aikito
    }}

    # Register now (handles the case where compinit already ran)
    _aikito_register

    # Also register on first prompt — handles deferred compinit
    autoload -Uz add-zsh-hook
    _aikito_register_hook() {{
        _aikito_register
        add-zsh-hook -d precmd _aikito_register_hook
        unfunction _aikito_register_hook 2>/dev/null
        unfunction _aikito_register    2>/dev/null
    }}
    add-zsh-hook precmd _aikito_register_hook
fi
"""


def generate_bash(parser: argparse.ArgumentParser | None = None) -> str:
    """Generate a Bash completion script for aikito using reflected parser schema."""
    schema = _get_schema(parser)
    subcommands_by_path, flags_by_path = flatten_cli_schema(schema)
    cmds = " ".join(sorted(schema["commands"].keys()))
    top_flags = " ".join(sorted(schema["flags"]))
    candidate_categories = " ".join(COMPLETION_CANDIDATE_CATEGORIES)

    sub_cases = [
        f"""\
            "{" ".join(path)}")
                COMPREPLY=( $(compgen -W "{" ".join(subs)}" -- "$cur") )
                return 0
                ;;"""
        for path, subs in sorted(subcommands_by_path.items())
    ]
    flag_cases = [
        f"""\
                "{" ".join(path)}")
                    COMPREPLY=( $(compgen -W "{" ".join(flags)}" -- "$cur") )
                    return 0
                    ;;"""
        for path, flags in sorted(flags_by_path.items())
    ]

    sub_cases_str = "\n".join(sub_cases)
    flag_cases_str = "\n".join(flag_cases)

    return f"""# Aikito shell completion for Bash.
# Add to ~/.bashrc or ~/.bash_profile:  eval "$(aikito completion bash)"

_aikito_completion() {{
    local cur prev words cword
    _init_completion 2>/dev/null || {{
        COMPREPLY=()
        cur="${{COMP_WORDS[COMP_CWORD]}}"
        prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    }}

    local commands="{cmds}"
    local top_flags="{top_flags}"

    if [[ $COMP_CWORD -eq 1 ]]; then
        if [[ $cur == -* ]]; then
            COMPREPLY=( $(compgen -W "$top_flags" -- "$cur") )
        else
            COMPREPLY=( $(compgen -W "$commands" -- "$cur") )
        fi
        return 0
    fi

    local prev_word="${{COMP_WORDS[COMP_CWORD-1]}}"
    if [[ $prev_word == "--project" ]]; then
        local projects
        projects=$(aikito completion candidates projects 2>/dev/null)
        COMPREPLY=( $(compgen -W "$projects" -- "$cur") )
        return 0
    fi

    local -a path_prefixes=()
    local acc=""
    local i w
    for (( i = 1; i < COMP_CWORD; i++ )); do
        w="${{COMP_WORDS[i]}}"
        [[ $w == -* ]] && break
        if [[ -z $acc ]]; then
            acc="$w"
        else
            acc="$acc $w"
        fi
        path_prefixes+=("$acc")
    done

    if [[ $cur == -* ]]; then
        for (( i = ${{#path_prefixes[@]}} - 1; i >= 0; i-- )); do
            case "${{path_prefixes[i]}}" in
{flag_cases_str}
            esac
        done
        return 0
    fi

    if [[ ${{#path_prefixes[@]}} -eq $((COMP_CWORD - 1)) && -n $acc ]]; then
        case "$acc" in
{sub_cases_str}
        esac
    fi

    local cmd="${{COMP_WORDS[1]}}"
    if [[ $COMP_CWORD -eq 2 ]]; then
        case $cmd in
            adopt)
                COMPREPLY=( $(compgen -d -- "$cur") )
                if [[ -n $cur && $cur != */* ]]; then
                    while IFS= read -r candidate; do
                        [[ -n $candidate ]] && COMPREPLY+=("$candidate")
                    done < <(aikito completion candidates paths "$cur" 2>/dev/null)
                fi
                return 0
                ;;
        esac
        return 0
    fi

    local sub="${{COMP_WORDS[2]}}"
    if [[ $COMP_CWORD -ge 3 ]]; then
        case "$cmd $sub" in
            show\\ memory|edit\\ memory|rename\\ memory|rm\\ memory|remove\\ memory)
                local candidate display
                while IFS=$'\\t' read -r candidate display; do
                    [[ $candidate == "$cur"* ]] && COMPREPLY+=("$candidate")
                done < <(aikito completion candidates memory-completions 2>/dev/null)
                return 0
                ;;
            show\\ inbox|edit\\ inbox|rm\\ inbox|remove\\ inbox)
                local candidates
                candidates=$(aikito completion candidates inbox-completions 2>/dev/null)
                COMPREPLY=( $(compgen -W "$candidates" -- "$cur") )
                return 0
                ;;
            show\\ skill|show\\ skills|edit\\ skill|edit\\ skills|rm\\ skill|rm\\ skills|remove\\ skill|remove\\ skills|add\\ skill)
                local candidates
                candidates=$(aikito completion candidates skills 2>/dev/null)
                COMPREPLY=( $(compgen -W "$candidates" -- "$cur") )
                return 0
                ;;
            show\\ subagent|show\\ subagents|edit\\ subagent|edit\\ subagents|rm\\ subagent|rm\\ subagents|remove\\ subagent|remove\\ subagents|add\\ subagent|add\\ subagents)
                local candidates
                candidates=$(aikito completion candidates subagents 2>/dev/null)
                COMPREPLY=( $(compgen -W "$candidates" -- "$cur") )
                return 0
                ;;
            show\\ mcp|show\\ mcps|edit\\ mcp|edit\\ mcps|rm\\ mcp|rm\\ mcps|remove\\ mcp|remove\\ mcps|add\\ mcp)
                local candidates
                candidates=$(aikito completion candidates mcps 2>/dev/null)
                COMPREPLY=( $(compgen -W "$candidates" -- "$cur") )
                return 0
                ;;
            show\\ instructions|edit\\ instructions|maintain\\ memory)
                local projects
                projects=$(aikito completion candidates projects 2>/dev/null)
                COMPREPLY=( $(compgen -W "global . $projects" -- "$cur") )
                return 0
                ;;
            show\\ project|show\\ projects)
                local projects
                projects=$(aikito completion candidates projects 2>/dev/null)
                COMPREPLY=( $(compgen -W ". $projects" -- "$cur") )
                return 0
                ;;
            sync\\ project)
                if [[ $COMP_CWORD -eq 3 ]]; then
                    local candidates
                    candidates=$(aikito completion candidates projects 2>/dev/null)
                    COMPREPLY=( $(compgen -W ". $candidates" -- "$cur") )
                elif [[ $COMP_CWORD -eq 4 ]]; then
                    COMPREPLY=( $(compgen -d -- "$cur") )
                    if [[ -n $cur && $cur != */* ]]; then
                        while IFS= read -r candidate; do
                            [[ -n $candidate ]] && COMPREPLY+=("$candidate")
                        done < <(aikito completion candidates paths "$cur" 2>/dev/null)
                    fi
                fi
                return 0
                ;;
            init\\ project)
                if [[ $COMP_CWORD -eq 4 ]]; then
                    COMPREPLY=( $(compgen -d -- "$cur") )
                    if [[ -n $cur && $cur != */* ]]; then
                        while IFS= read -r candidate; do
                            [[ -n $candidate ]] && COMPREPLY+=("$candidate")
                        done < <(aikito completion candidates paths "$cur" 2>/dev/null)
                    fi
                fi
                return 0
                ;;
            init\\ workspace)
                COMPREPLY=( $(compgen -d -- "$cur") )
                if [[ -n $cur && $cur != */* ]]; then
                    while IFS= read -r candidate; do
                        [[ -n $candidate ]] && COMPREPLY+=("$candidate")
                    done < <(aikito completion candidates paths "$cur" 2>/dev/null)
                fi
                return 0
                ;;
            completion\\ candidates)
                COMPREPLY=( $(compgen -W "{candidate_categories}" -- "$cur") )
                return 0
                ;;
        esac
    fi
}}

complete -F _aikito_completion aikito
"""


def generate_fish(parser: argparse.ArgumentParser | None = None) -> str:
    """Generate a Fish completion script for aikito using reflected parser schema."""
    schema = _get_schema(parser)
    subcommands_by_path, flags_by_path = flatten_cli_schema(schema)
    cmds = " ".join(sorted(schema["commands"].keys()))
    candidate_categories = " ".join(COMPLETION_CANDIDATE_CATEGORIES)

    cmds_lines = [f"complete -c aikito -f -n '__fish_use_subcommand' -a '{cmds}'"]
    for flag in sorted(schema["flags"]):
        cmds_lines.append(_fish_flag_line("__fish_use_subcommand", flag))

    sub_lines = []
    for path, subs in sorted(subcommands_by_path.items()):
        cond = "; and ".join(f"__fish_seen_subcommand_from {part}" for part in path)
        subs_str = " ".join(subs)
        sub_lines.append(
            f"complete -c aikito -f -n '{cond}; and not __fish_seen_subcommand_from {subs_str}' -a '{subs_str}'"
        )

    flag_lines = []
    for path, flags in sorted(flags_by_path.items()):
        cond = "; and ".join(f"__fish_seen_subcommand_from {part}" for part in path)
        for flag in flags:
            flag_lines.append(_fish_flag_line(cond, flag))

    dyn_lines = [
        "# Dynamic candidates & positionals",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit rename rm remove; and __fish_seen_subcommand_from memory' "
        "-a '(aikito completion candidates memory-completions 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show; and __fish_seen_subcommand_from memory' "
        "-l project -a '(aikito completion candidates projects 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit rm remove; and __fish_seen_subcommand_from inbox' "
        "-a '(aikito completion candidates inbox-completions 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit rm remove add; and __fish_seen_subcommand_from skill skills' "
        "-a '(aikito completion candidates skills 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit rm remove add; and __fish_seen_subcommand_from subagent subagents' "
        "-a '(aikito completion candidates subagents 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit rm remove add; and __fish_seen_subcommand_from mcp mcps' "
        "-a '(aikito completion candidates mcps 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show edit; and __fish_seen_subcommand_from instructions' "
        "-a 'global . (aikito completion candidates projects 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from maintain; and __fish_seen_subcommand_from memory' "
        "-a 'global . (aikito completion candidates projects 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from show; and __fish_seen_subcommand_from project projects' "
        "-a '. (aikito completion candidates projects 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from sync; and __fish_seen_subcommand_from project' "
        "-a '. (aikito completion candidates projects 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from completion; and __fish_seen_subcommand_from candidates' "
        f"-a '{candidate_categories}'",
        "complete -c aikito -F -n '__fish_seen_subcommand_from init; and __fish_seen_subcommand_from workspace project'",
        "complete -c aikito -F -n '__fish_seen_subcommand_from sync; and __fish_seen_subcommand_from project'",
        "complete -c aikito -F -n '__fish_seen_subcommand_from adopt'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from adopt; "
        "and test (count (commandline -opc)) -eq 2' "
        "-a '(aikito completion candidates paths (commandline -ct) 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from init; "
        "and __fish_seen_subcommand_from workspace; "
        "and test (count (commandline -opc)) -eq 3' "
        "-a '(aikito completion candidates paths (commandline -ct) 2>/dev/null)'",
        "complete -c aikito -f -n '__fish_seen_subcommand_from init sync; "
        "and __fish_seen_subcommand_from project; "
        "and test (count (commandline -opc)) -eq 4' "
        "-a '(aikito completion candidates paths (commandline -ct) 2>/dev/null)'",
    ]

    parts = (
        [
            "# Aikito shell completion for Fish.",
            "# Copy to ~/.config/fish/completions/aikito.fish",
            "# or run: aikito completion fish > ~/.config/fish/completions/aikito.fish",
            "",
        ]
        + cmds_lines
        + [""]
        + sub_lines
        + [""]
        + sorted(set(flag_lines))
        + [""]
        + dyn_lines
    )
    return "\n".join(parts) + "\n"
