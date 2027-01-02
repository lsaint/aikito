"""Command line interface argument parsing and grammar definitions for Aikito."""

import argparse
import os
import sys
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

from . import __version__

TOP_LEVEL_COMMAND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Setup & Sync", ("init", "adopt", "sync", "auth")),
    ("Inspect & Diagnose", ("status", "diff", "doctor", "web")),
    ("Manage Resources", ("show", "add", "edit", "rename", "rm", "maintain")),
    ("Remote & Workspace", ("remote", "git", "import", "migrate")),
    ("Utilities", ("path", "completion", "version")),
)

REMOTE_COMMAND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Connection & Binding", ("bind", "unbind", "claim")),
    (
        "Sync & Background Service",
        ("sync", "watch", "start", "restart", "stop", "status"),
    ),
    ("Keys & Credentials", ("key", "credential")),
)

COMPLETION_CANDIDATE_CATEGORIES: tuple[str, ...] = (
    "projects",
    "skills",
    "subagents",
    "mcps",
    "mcp",
    "memories",
    "memory-completions",
    "inbox",
    "inbox-completions",
    "paths",
)


def add_color_args(p: argparse.ArgumentParser) -> None:
    """Add --color and --no-color flags to a subcommand parser."""
    p.add_argument(
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Controls color and table formatting mode (default: auto)",
    )
    p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable colorized output (equivalent to NO_COLOR=1)",
    )


def resolve_color_flags(args: argparse.Namespace) -> tuple[bool, bool]:
    """Resolve (use_unicode, use_color) flags from CLI arguments and environment."""
    color_opt = getattr(args, "color", "auto")
    is_tty = sys.stdout.isatty() if color_opt == "auto" else (color_opt == "always")
    no_color = getattr(args, "no_color", False) or (
        os.environ.get("NO_COLOR") is not None and os.environ.get("NO_COLOR") != ""
    )
    use_unicode = is_tty
    use_color = is_tty and not no_color
    return use_unicode, use_color


def _non_negative_int(value: str) -> int:
    """Validate that integer argument is non-negative (>= 0)."""
    try:
        val = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: '{value}'") from None
    if val < 0:
        raise argparse.ArgumentTypeError(f"line count must be >= 0, got {val}")
    return val


class AikitoSubParsersAction(argparse._SubParsersAction):
    """Subparsers action that falls back to 'help' for subparser description."""

    def add_parser(self, name: str, **kwargs: Any) -> argparse.ArgumentParser:
        if (
            "description" not in kwargs
            and "help" in kwargs
            and kwargs["help"] != argparse.SUPPRESS
        ):
            kwargs["description"] = kwargs["help"]
        return super().add_parser(name, **kwargs)


class AikitoArgumentParser(argparse.ArgumentParser):
    """ArgumentParser registering AikitoSubParsersAction by default and formatting description first."""

    def __init__(
        self,
        *args: Any,
        command_groups: Sequence[tuple[str, Sequence[str]]] | None = None,
        **kwargs: Any,
    ) -> None:
        self._command_groups = (
            tuple((title, tuple(names)) for title, names in command_groups)
            if command_groups is not None
            else None
        )
        super().__init__(*args, **kwargs)
        self.register("action", "parsers", AikitoSubParsersAction)

    def _find_subparsers_action(self) -> argparse._SubParsersAction | None:
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction):
                return action
        return None

    def _add_grouped_commands(
        self,
        formatter: argparse.HelpFormatter,
        sub_action: argparse._SubParsersAction,
    ) -> None:
        assert self._command_groups is not None
        by_name: dict[str, argparse.Action] = {}
        ordered_visible: list[argparse.Action] = []
        for choice_action in sub_action._get_subactions():
            if choice_action.help == argparse.SUPPRESS:
                continue
            by_name[choice_action.dest] = choice_action
            ordered_visible.append(choice_action)

        seen: set[str] = set()
        for group_title, command_names in self._command_groups:
            group_actions: list[argparse.Action] = []
            for name in command_names:
                action = by_name.get(name)
                if action is not None and name not in seen:
                    group_actions.append(action)
                    seen.add(name)
            if group_actions:
                formatter.start_section(group_title)
                formatter.add_arguments(group_actions)
                formatter.end_section()

        ungrouped = [action for action in ordered_visible if action.dest not in seen]
        if ungrouped:
            formatter.start_section("Other Commands")
            formatter.add_arguments(ungrouped)
            formatter.end_section()

    def format_help(self) -> str:
        formatter = self._get_formatter()
        if self.description:
            formatter.add_text(self.description)
        formatter.add_usage(self.usage, self._actions, self._mutually_exclusive_groups)

        sub_action = self._find_subparsers_action() if self._command_groups else None
        grouped_rendered = False

        for action_group in self._action_groups:
            actions = action_group._group_actions
            if sub_action is not None and sub_action in actions:
                other_actions = [a for a in actions if a is not sub_action]
                if other_actions:
                    formatter.start_section(action_group.title)
                    formatter.add_text(action_group.description)
                    formatter.add_arguments(other_actions)
                    formatter.end_section()
                self._add_grouped_commands(formatter, sub_action)
                grouped_rendered = True
                continue
            formatter.start_section(action_group.title)
            formatter.add_text(action_group.description)
            formatter.add_arguments(actions)
            formatter.end_section()

        if sub_action is not None and not grouped_rendered:
            self._add_grouped_commands(formatter, sub_action)

        formatter.add_text(self.epilog)
        return formatter.format_help()


class _LazyHandler:
    """Deferred CLI command handler that imports its target only on call or comparison."""

    __slots__ = ("module_name", "attr_name")

    def __init__(self, module_name: str, attr_name: str) -> None:
        self.module_name = module_name
        self.attr_name = attr_name

    @property
    def __name__(self) -> str:
        return self.attr_name

    def resolve(self) -> Any:
        return getattr(import_module(self.module_name, __package__), self.attr_name)

    def __call__(self, args: argparse.Namespace) -> Any:
        return self.resolve()(args)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _LazyHandler):
            return (
                self.module_name == other.module_name
                and self.attr_name == other.attr_name
            )
        if callable(other):
            return self.resolve() == other
        return NotImplemented

    def __repr__(self) -> str:
        return f"<LazyHandler {self.module_name}:{self.attr_name}>"


_HANDLER_SPECS: dict[str, tuple[str, str]] = {
    **{
        name: (".cli", name)
        for name in (
            "cmd_add_mcp",
            "cmd_add_skill",
            "cmd_add_subagent",
            "cmd_adopt",
            "cmd_completion",
            "cmd_diff",
            "cmd_doctor",
            "cmd_edit_inbox",
            "cmd_edit_instructions",
            "cmd_edit_mcp",
            "cmd_edit_memory",
            "cmd_edit_skill",
            "cmd_edit_subagent",
            "cmd_git",
            "cmd_global_sync",
            "cmd_import_workspace",
            "cmd_init",
            "cmd_init_project",
            "cmd_maintain_memory",
            "cmd_migrate_workspace_resources",
            "cmd_mcp_auth",
            "cmd_mcp_sync",
            "cmd_path_workspace",
            "cmd_project_sync",
            "cmd_rename_memory",
            "cmd_rm_inbox",
            "cmd_rm_mcp",
            "cmd_rm_memory",
            "cmd_rm_skill",
            "cmd_rm_subagent",
            "cmd_status",
            "cmd_subagent_sync",
            "cmd_sync_all",
            "cmd_web",
        )
    },
    **{
        name: (".cli_show", name)
        for name in (
            "cmd_show_global",
            "cmd_show_inbox",
            "cmd_show_instructions",
            "cmd_show_mcp",
            "cmd_show_memory",
            "cmd_show_project",
            "cmd_show_skill",
            "cmd_show_subagents",
        )
    },
    "cmd_version": (".update_notifier", "cmd_version"),
    "cmd_remote_claim": (".remote_claim_cli", "cmd_remote_claim"),
    "cmd_remote_key": (".remote_key_cli", "cmd_remote_key"),
    **{
        name: (".remote_cli", name)
        for name in (
            "cmd_remote_bind",
            "cmd_remote_credential",
            "cmd_remote_restart",
            "cmd_remote_start",
            "cmd_remote_status",
            "cmd_remote_stop",
            "cmd_remote_sync",
            "cmd_remote_unbind",
            "cmd_remote_watch",
        )
    },
}


def _get_handlers(handlers: dict[str, Any] | None = None) -> dict[str, Any]:
    if handlers is not None:
        return handlers
    return {
        name: _LazyHandler(module_name, attr_name)
        for name, (module_name, attr_name) in _HANDLER_SPECS.items()
    }


def _register_workspace_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # version
    p_version = subparsers.add_parser(
        "version",
        help="Print Aikito CLI version and check for updates",
    )
    p_version.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Check remote repository for latest available release",
    )
    p_version.add_argument(
        "--force",
        action="store_true",
        help="Bypass cache and force check remote release",
    )
    p_version.add_argument(
        "--json",
        action="store_true",
        help="Output version and update status in JSON format",
    )
    p_version.set_defaults(func=h["cmd_version"])

    # path
    p_path = subparsers.add_parser(
        "path", help="Print resolved paths for scripts and Agent workflows"
    )
    path_subparsers = p_path.add_subparsers(dest="path_target", required=True)
    p_path_workspace = path_subparsers.add_parser(
        "workspace", help="Print the active workspace directory"
    )
    p_path_workspace.set_defaults(func=h["cmd_path_workspace"])

    # git
    p_git = subparsers.add_parser(
        "git",
        help="Run git commands directly in the active Aikito workspace",
        description="Forward git commands and arguments directly to the active Aikito workspace.",
    )
    p_git.add_argument(
        "git_args",
        nargs=argparse.REMAINDER,
        metavar="[args...]",
        help="Arguments forwarded directly to git",
    )
    p_git.set_defaults(func=h["cmd_git"])

    p_migrate = subparsers.add_parser("migrate", help="Migrate workspace resources")
    migrate_subparsers = p_migrate.add_subparsers(dest="migrate_target", required=True)
    p_migrate_resources = migrate_subparsers.add_parser(
        "workspace-resources",
        help="Move Agent and subagent definitions to per-resource files",
    )
    p_migrate_resources.add_argument(
        "--dry-run", action="store_true", help="Preview migration without writing"
    )
    p_migrate_resources.set_defaults(func=h["cmd_migrate_workspace_resources"])

    p_import = subparsers.add_parser("import", help="Import workspace resources")
    import_subparsers = p_import.add_subparsers(dest="import_target", required=True)
    p_import_workspace = import_subparsers.add_parser(
        "workspace", help="Import resources from another Aikito workspace"
    )
    p_import_workspace.add_argument("source", type=Path, help="Source workspace path")
    p_import_workspace.add_argument(
        "--dry-run", action="store_true", help="Preview actions without writing"
    )
    p_import_workspace.add_argument(
        "--verbose",
        action="store_true",
        help="Show resource IDs, no-op, and skipped items",
    )
    p_import_workspace.add_argument(
        "--keep-target",
        action="append",
        default=[],
        metavar="RESOURCE_ID",
        help="Skip importing this resource and keep the target unchanged; repeat for multiple IDs",
    )
    p_import_workspace.add_argument(
        "--take-source",
        action="append",
        default=[],
        metavar="RESOURCE_ID",
        help="Resolve a conflict by importing the source resource; repeat for multiple IDs",
    )
    p_import_workspace.set_defaults(func=h["cmd_import_workspace"])

    # init
    p_init = subparsers.add_parser("init", help="Initialize a workspace or project")
    init_subparsers = p_init.add_subparsers(dest="init_target", required=True)

    p_init_workspace = init_subparsers.add_parser(
        "workspace",
        help="Create an Aikito workspace skeleton and initialize Git",
    )
    p_init_workspace.add_argument(
        "workspace_path",
        nargs="?",
        default=None,
        help="Target directory (default: resolved active workspace)",
    )
    p_init_workspace.add_argument(
        "--force",
        action="store_true",
        help="Overwrite template files if they already exist",
    )
    p_init_workspace.set_defaults(func=h["cmd_init"])

    p_init_project = init_subparsers.add_parser(
        "project",
        help="Register a code project and synchronize its .agents runtime",
    )
    p_init_project.add_argument(
        "project_name",
        nargs="?",
        default=None,
        help="Project name (default: project directory name)",
    )
    p_init_project.add_argument(
        "project_path",
        nargs="?",
        default=None,
        help="Code project directory (default: current directory)",
    )
    p_init_project.add_argument(
        "--description",
        help="Initial human-readable project description",
    )
    p_init_project.set_defaults(func=h["cmd_init_project"])


def _register_add_and_adopt_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # add
    p_add = subparsers.add_parser(
        "add",
        help="Add a new managed canonical resource to Aikito",
    )
    add_subparsers = p_add.add_subparsers(dest="add_target", required=True)

    # add skill
    p_add_skill = add_subparsers.add_parser(
        "skill",
        help="Add a new canonical skill skeleton or import from external source, and register it",
    )
    p_add_skill.add_argument(
        "name",
        nargs="?",
        default=None,
        help="Name of the skill in kebab-case (inferred from --from if omitted)",
    )
    p_add_skill.add_argument(
        "--from",
        dest="from_source",
        default=None,
        help="Path to an external skill directory or markdown file to import",
    )
    p_add_skill.add_argument(
        "--description",
        default=None,
        help="Initial description for the skill",
    )
    p_add_skill.add_argument(
        "--project",
        default=None,
        help="Register skill under specific project(s) instead of globally (comma-separated for multiple projects)",
    )
    p_add_skill.add_argument(
        "--global",
        dest="is_global",
        action="store_true",
        default=False,
        help="Register skill globally even if invoked from inside a project directory",
    )
    p_add_skill.add_argument(
        "--sync",
        action="store_true",
        help="Automatically synchronize affected project(s) or global runtime after adding",
    )
    p_add_skill.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing canonical skill with the complete --from snapshot",
    )
    p_add_skill.set_defaults(func=h["cmd_add_skill"])

    # add subagent
    p_add_subagent = add_subparsers.add_parser(
        "subagent",
        aliases=["subagents"],
        help="Add a new canonical subagent skeleton or import from external source, and register it",
    )
    p_add_subagent.add_argument(
        "name",
        nargs="?",
        default=None,
        help="Name of the subagent in kebab-case (inferred from --from if omitted)",
    )
    p_add_subagent.add_argument(
        "--from",
        dest="from_source",
        default=None,
        help="Path to an external markdown prompt file or directory to import",
    )
    p_add_subagent.add_argument(
        "--description",
        default=None,
        help="Description for the subagent (inferred from --from if omitted)",
    )
    p_add_subagent.add_argument(
        "--agents",
        default=None,
        help="Comma-separated list of target agent platforms (default: all configured)",
    )
    p_add_subagent.add_argument(
        "--sync",
        action="store_true",
        help="Immediately synchronize the subagent to configured agent runtimes",
    )
    p_add_subagent.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing subagent definition with the --from source",
    )
    p_add_subagent.set_defaults(func=h["cmd_add_subagent"])

    # add mcp
    p_add_mcp = add_subparsers.add_parser(
        "mcp",
        help="Add a new canonical MCP server configuration or import from external source",
    )
    p_add_mcp.add_argument(
        "name",
        nargs="?",
        default=None,
        help="Name of the MCP server in kebab-case (inferred from --from if omitted)",
    )
    p_add_mcp.add_argument(
        "--from",
        dest="from_source",
        default=None,
        help="Path to an external configuration file (.json, .toml) or remote URL to import",
    )
    p_add_mcp.add_argument(
        "--transport",
        choices=["stdio", "remote"],
        default=None,
        help="MCP transport type (stdio or remote)",
    )
    p_add_mcp.add_argument(
        "--command",
        default=None,
        help="Command for stdio transport (default: npx)",
    )
    p_add_mcp.add_argument(
        "--url",
        default=None,
        help="URL for remote transport",
    )
    p_add_mcp.add_argument(
        "--agents",
        default=None,
        help="Comma-separated list of target agent platforms (default: all configured)",
    )
    p_add_mcp.add_argument(
        "--sync",
        action="store_true",
        help="Immediately synchronize the MCP server to configured agent runtimes",
    )
    p_add_mcp.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing canonical MCP server configuration (does not bypass agent conflict protections)",
    )
    p_add_mcp.set_defaults(func=h["cmd_add_mcp"])

    # adopt
    p_adopt = subparsers.add_parser(
        "adopt",
        help="Adopt existing local agent configurations into the Aikito workspace",
    )
    p_adopt.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Target directory (default: resolved active workspace)",
    )
    p_adopt.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview adoption changes without modifying workspace files",
    )
    p_adopt.add_argument(
        "--verbose",
        action="store_true",
        help="Show every source and target in the adoption plan",
    )
    p_adopt.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="RESOURCE",
        help="Skip one explicit resource (instructions, agent/<name>, mcp/<name>, or subagent/<name>); repeatable",
    )
    p_adopt.set_defaults(func=h["cmd_adopt"])


def _register_inspection_commands(subparsers: Any, h: dict[str, Any]) -> None:
    cmd_diff = h["cmd_diff"]

    # status
    p_status = subparsers.add_parser(
        "status",
        help="Show top-level synchronization status dashboard",
    )
    add_color_args(p_status)
    p_status.set_defaults(func=h["cmd_status"])

    p_web = subparsers.add_parser(
        "web",
        help="Start the local Web Console",
    )
    p_web.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Local port (default: 8765; use 0 to pick a free port)",
    )
    p_web.add_argument(
        "--no-open",
        action="store_true",
        help="Do not open the default browser",
    )
    p_web.set_defaults(func=h["cmd_web"])

    # diff
    p_diff = subparsers.add_parser(
        "diff",
        help="Show drift index or unified diffs for drifted managed resources",
    )
    p_diff.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Show full unified diffs for all drifted resources across the entire workspace",
    )
    p_diff.set_defaults(func=cmd_diff)
    diff_subparsers = p_diff.add_subparsers(dest="diff_target", required=False)

    # diff project [project] [skill] [file]
    p_diff_project = diff_subparsers.add_parser(
        "project",
        help="Show drift index or unified diffs for project skills",
    )
    p_diff_project.add_argument(
        "project_name",
        nargs="?",
        default=None,
        help="Name of the project under <workspace>/projects/ (detected from cwd if omitted)",
    )
    p_diff_project.add_argument(
        "skill_name",
        nargs="?",
        default=None,
        help="Specific skill name to diff",
    )
    p_diff_project.add_argument(
        "file_path",
        nargs="?",
        default=None,
        help="Relative file path within the skill to diff",
    )
    p_diff_project.set_defaults(func=cmd_diff)

    # diff mcp [agent] [server]
    p_diff_mcp = diff_subparsers.add_parser(
        "mcp",
        help="Show unified diff for drifted MCP servers",
        description=(
            "Show unified diff for drifted MCP servers. Accepts [agent] [server], slash notation "
            "[agent/server], [agent], or [server]. When a single argument is given, it is matched "
            "first as an Agent if drift exists for that agent, otherwise as a server name. Drift "
            "search operates only over currently detected drifts."
        ),
    )
    p_diff_mcp.add_argument(
        "agent",
        nargs="?",
        default=None,
        help="Agent identifier (e.g. claude, codex, agy), agent/server specifier, or server name",
    )
    p_diff_mcp.add_argument(
        "server",
        nargs="?",
        default=None,
        help="Server name in mcps/<server>.toml",
    )
    p_diff_mcp.set_defaults(func=cmd_diff)

    # diff subagent [agent] [name]
    p_diff_subagent = diff_subparsers.add_parser(
        "subagent",
        help="Show unified diff for drifted subagents",
        description=(
            "Show unified diff for drifted subagents. Accepts [agent] [name], slash notation "
            "[agent/name], [agent], or [name]. When a single argument is given, it is matched "
            "first as an Agent if drift exists for that agent, otherwise as a subagent name. Drift "
            "search operates only over currently detected drifts."
        ),
    )
    p_diff_subagent.add_argument(
        "agent",
        nargs="?",
        default=None,
        help="Agent identifier (e.g. claude, codex), agent/name specifier, or subagent name",
    )
    p_diff_subagent.add_argument(
        "name",
        nargs="?",
        default=None,
        help="Subagent name in subagents/<name>.md",
    )
    p_diff_subagent.set_defaults(func=cmd_diff)


def _register_sync_and_maintenance_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # maintain memory
    p_maintain = subparsers.add_parser(
        "maintain",
        help="Run proactive Agent-assisted maintenance workflows",
    )
    maintain_subparsers = p_maintain.add_subparsers(
        dest="maintain_target", required=True
    )
    p_maintain_memory = maintain_subparsers.add_parser(
        "memory",
        help="Review one complete memory scope and propose curated changes",
    )
    p_maintain_memory.add_argument(
        "target",
        nargs="?",
        default=".",
        help="global, a project name, or . for the current project (default: .)",
    )
    p_maintain_memory.add_argument(
        "--agent",
        default="codex",
        help="Configured Agent runner to launch (default: codex)",
    )
    p_maintain_memory.set_defaults(func=h["cmd_maintain_memory"])

    # auth & drill-down subparsers
    p_auth = subparsers.add_parser(
        "auth",
        help="Authenticate with external services or platforms",
    )
    auth_subparsers = p_auth.add_subparsers(dest="auth_target", required=True)

    # auth mcp <agent> <server>
    p_auth_mcp = auth_subparsers.add_parser(
        "mcp",
        help="Authenticate an MCP server and always print its authorization URL",
    )
    p_auth_mcp.add_argument("agent", help="Agent name, for example codex or opencode")
    p_auth_mcp.add_argument("server", help="Canonical server name")
    p_auth_mcp.set_defaults(func=h["cmd_mcp_auth"])

    # sync & drill-down subparsers
    p_sync = subparsers.add_parser(
        "sync",
        help="Synchronize global resources, project, MCP servers, or subagents",
    )
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Report changes without modifying files or configurations",
    )
    p_sync.add_argument(
        "--verbose",
        action="store_true",
        help="Show every item and path in the workspace synchronization plan",
    )
    p_sync.set_defaults(func=h["cmd_sync_all"])
    sync_subparsers = p_sync.add_subparsers(dest="sync_target", required=False)

    # sync global
    p_sync_global = sync_subparsers.add_parser(
        "global",
        help="Sync global skills and agent instruction links",
    )
    p_sync_global.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report changes without modifying global runtime links",
    )
    p_sync_global.set_defaults(func=h["cmd_global_sync"])

    # sync project <project_name> [project_path]
    p_sync_project = sync_subparsers.add_parser(
        "project",
        help="Sync project resources and approve this checkout for auto apply (sync_trigger = auto|manual in agent.toml)",
    )
    p_sync_project.add_argument(
        "project_name",
        nargs="?",
        default=None,
        help="Name of the project under <workspace>/projects/ (detected from cwd if omitted)",
    )
    p_sync_project.add_argument(
        "project_path",
        nargs="?",
        default=None,
        help="Path to the actual codebase directory (optional if already configured for the project)",
    )
    p_sync_project.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report changes without modifying project runtime or workspace config",
    )
    p_sync_project.add_argument(
        "--force",
        action="store_true",
        help="Alias for --on-drift=workspace (and claim/reactivate unmanaged/inactive copies)",
    )
    p_sync_project.add_argument(
        "--on-drift",
        choices=("fail", "ask", "workspace", "project", "detach"),
        default=None,
        help=(
            "Policy when copied project skills drifted from workspace: "
            "fail (default), ask (interactive), workspace (overwrite project), "
            "project (pull project changes into workspace), detach (remove from project selection)"
        ),
    )
    p_sync_project.set_defaults(func=h["cmd_project_sync"])

    # sync mcp
    p_sync_mcp = sync_subparsers.add_parser(
        "mcp",
        help="Safely synchronize managed MCP entries into agent configs",
    )
    p_sync_mcp.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report changes without writing config or state files",
    )
    p_sync_mcp.add_argument(
        "--force",
        action="store_true",
        help="Replace conflicting managed entries after manual review",
    )
    p_sync_mcp.set_defaults(func=h["cmd_mcp_sync"])

    # sync subagents (and alias subagent)
    p_sync_subagent = sync_subparsers.add_parser(
        "subagents",
        aliases=["subagent"],
        help="Synchronize canonical subagent definitions into target agent configs",
    )
    p_sync_subagent.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report changes without modifying files",
    )
    p_sync_subagent.add_argument(
        "--force",
        nargs="*",
        help="Force overwrite of specific conflict target(s), e.g. --force claude-code/verifier",
    )
    p_sync_subagent.add_argument(
        "--prune",
        action="store_true",
        help="Remove managed subagent files that are no longer defined",
    )
    p_sync_subagent.set_defaults(func=h["cmd_subagent_sync"])


def _register_remote_key_commands(remote_subparsers: Any, cmd_remote_key: Any) -> None:
    # Remote keys initialize or unlock the single encrypted synchronization path.
    p_remote_key = remote_subparsers.add_parser(
        "key", help="Manage encrypted keys, recovery and synchronization"
    )
    key_subparsers = p_remote_key.add_subparsers(dest="key_action", required=True)

    p_key_fetch = key_subparsers.add_parser(
        "fetch", help="Fetch and pin a recipient public key from a fixed HTTPS origin"
    )
    p_key_fetch.add_argument(
        "--workspace", required=True, help="Initialized workspace boundary"
    )
    p_key_fetch.add_argument(
        "--origin", required=True, help="Fixed HTTPS recipient origin"
    )
    p_key_fetch.add_argument(
        "--output", required=True, help="New recipient public key JSON file"
    )
    p_key_fetch.add_argument(
        "--accept-key-change",
        action="store_true",
        help="Explicitly replace a changed recipient pin",
    )
    p_key_fetch.set_defaults(func=cmd_remote_key)

    p_key_submit = key_subparsers.add_parser(
        "submit",
        help="Submit one scoped package to a pinned HTTPS recipient for verification",
    )
    p_key_submit.add_argument("--workspace", required=True)
    p_key_submit.add_argument("--origin", required=True)
    p_key_submit.add_argument("--package", required=True)
    p_key_submit.add_argument("--authorization", required=True)
    p_key_submit.add_argument(
        "--account", required=True, help="Independently selected account ID"
    )
    p_key_submit.add_argument(
        "--collection",
        required=True,
        help="Explicit supported collection; private configuration is excluded",
    )
    p_key_submit.add_argument(
        "--permission",
        choices=("read", "write"),
        default="read",
        help="Explicit permission; defaults to read",
    )
    p_key_submit.set_defaults(func=cmd_remote_key)

    p_key_path = key_subparsers.add_parser(
        "path", help="Display the device key storage path without reading keys"
    )
    p_key_path.add_argument(
        "--vault-id", help="Display the path for a public vault identity"
    )
    p_key_path.add_argument(
        "--workspace", help="Workspace whose boundary must be preserved"
    )
    p_key_path.set_defaults(func=cmd_remote_key)

    p_key_inspect = key_subparsers.add_parser(
        "inspect", help="Discover encrypted resources in one bounded read-only round"
    )
    p_key_inspect.add_argument(
        "--workspace",
        required=True,
        help="Initialized workspace with an existing remote binding",
    )
    p_key_inspect.set_defaults(func=cmd_remote_key)

    p_key_initialize = key_subparsers.add_parser(
        "initialize", help="Initialize encryption on an empty bound Store using CAS"
    )
    p_key_initialize.add_argument(
        "--workspace",
        required=True,
        help="Initialized workspace with an existing binding",
    )
    p_key_initialize.add_argument(
        "--recovery-output-fd",
        type=int,
        help="Write the one-time recovery code to this explicit descriptor",
    )
    p_key_initialize.set_defaults(func=cmd_remote_key)

    p_key_export = key_subparsers.add_parser(
        "export",
        help="Seal explicitly selected resource collection keys to a recipient",
    )
    p_key_export.add_argument(
        "--workspace", required=True, help="Unlocked bound workspace"
    )
    p_key_export.add_argument(
        "--collection",
        required=True,
        help="Explicit supported collection; authorization fixes the protocol version",
    )
    p_key_export.add_argument(
        "--recipient", required=True, help="Trusted recipient public key JSON file"
    )
    p_key_export.add_argument(
        "--authorization",
        required=True,
        help="Canonical single-use authorization request JSON file",
    )
    p_key_export.add_argument(
        "--output", required=True, help="New encrypted export file; never overwrites"
    )
    p_key_export.add_argument(
        "--permission",
        choices=("read", "write"),
        default="read",
        help="Explicit permission; write includes reading and requires matching authorization",
    )
    p_key_export.set_defaults(func=cmd_remote_key)

    p_key_storage = key_subparsers.add_parser(
        "storage",
        help="Explicitly select file or native protection for an unlocked Vault",
    )
    p_key_storage.add_argument(
        "--workspace", required=True, help="Unlocked bound workspace"
    )
    p_key_storage.add_argument("--backend", choices=("file", "native"), required=True)
    p_key_storage.set_defaults(func=cmd_remote_key)

    p_key_recover = key_subparsers.add_parser(
        "recover", help="Recover a device key from a canonical recovery header"
    )
    recovery_source = p_key_recover.add_mutually_exclusive_group(required=True)
    recovery_source.add_argument(
        "--header", help="File containing the public canonical recovery header"
    )
    recovery_source.add_argument(
        "--endpoint", help="Recover and bind directly to an encrypted Store endpoint"
    )
    p_key_recover.add_argument(
        "--sync-id", help="Expected Store identity; required with --header"
    )
    p_key_recover.add_argument(
        "--token-env",
        default="AIKITO_REMOTE_TOKEN",
        help="Environment variable containing the Store Bearer Token",
    )
    p_key_recover.add_argument(
        "--workspace",
        required=True,
        help="Initialized local workspace; keys are stored outside it",
    )
    p_key_recover.add_argument(
        "--recovery-fd",
        type=int,
        help="Read the recovery code from this descriptor instead of a secure terminal",
    )
    p_key_recover.add_argument(
        "--file-storage",
        action="store_true",
        help="Explicitly restore a verified native record to owner-only file storage",
    )
    p_key_recover.set_defaults(func=cmd_remote_key)


def _register_remote_credential_commands(
    remote_subparsers: Any, cmd_remote_credential: Any
) -> None:
    # remote credential {set,list,path}
    p_remote_cred = remote_subparsers.add_parser(
        "credential",
        help="Manage credentials in secure configuration storage",
    )
    cred_subparsers = p_remote_cred.add_subparsers(dest="cred_action", required=True)

    p_cred_set = cred_subparsers.add_parser(
        "set",
        help="Store a credential in secure credentials storage",
    )
    p_cred_set.add_argument(
        "key", help="Credential variable name (e.g. AIKITO_REMOTE_TOKEN)"
    )
    p_cred_set.add_argument(
        "--stdin",
        action="store_true",
        help="Read credential value from standard input",
    )
    p_cred_set.add_argument(
        "--keychain",
        action="store_true",
        help="Store credential in operating system keychain instead of configuration file",
    )
    p_cred_set.set_defaults(func=cmd_remote_credential)

    p_cred_list = cred_subparsers.add_parser(
        "list",
        help="List configured credential names",
    )
    p_cred_list.set_defaults(func=cmd_remote_credential)

    p_cred_path = cred_subparsers.add_parser(
        "path",
        help="Display path to secure credentials storage file",
    )
    p_cred_path.set_defaults(func=cmd_remote_credential)


def _register_remote_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # remote & drill-down subparsers
    p_remote = subparsers.add_parser(
        "remote",
        help="Manage external remote store synchronization and bindings",
        command_groups=REMOTE_COMMAND_GROUPS,
        epilog="Run 'aikito remote <command> --help' for more information on a command.",
    )
    remote_subparsers = p_remote.add_subparsers(
        dest="remote_target", metavar="<command>", required=True
    )

    # remote bind [url] [--token-env <VAR>] [--workspace <PATH>]
    p_remote_bind = remote_subparsers.add_parser(
        "bind",
        help="Connect workspace synchronization through browser approval",
    )
    p_remote_bind.add_argument(
        "url",
        nargs="?",
        help="HTTPS service URL (or AIKITO_REMOTE_SERVICE_URL)",
    )
    p_remote_bind.add_argument(
        "--endpoint",
        help=argparse.SUPPRESS,
    )
    p_remote_bind.add_argument(
        "--token-env",
        default="AIKITO_REMOTE_TOKEN",
        help="Environment variable name containing the bearer token (default: AIKITO_REMOTE_TOKEN)",
    )
    p_remote_bind.add_argument(
        "--rebind",
        action="store_true",
        help="Replace existing remote store binding if one already exists",
    )
    p_remote_bind.add_argument(
        "--recovery-fd",
        type=int,
        default=None,
        help="File descriptor to read the recovery code from when joining an existing encrypted store",
    )
    p_remote_bind.add_argument(
        "--recovery-output-fd",
        type=int,
        default=None,
        help="File descriptor to write the generated recovery code when initializing an empty store",
    )
    p_remote_bind.add_argument(
        "--no-initialize",
        action="store_true",
        help="Skip automatic encryption initialization when binding an empty remote store",
    )
    p_remote_bind.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_bind.set_defaults(func=h["cmd_remote_bind"])

    # remote unbind [--force] [--workspace <PATH>]
    p_remote_unbind = remote_subparsers.add_parser(
        "unbind",
        help="Unbind workspace from external remote store and stop background synchronization",
    )
    p_remote_unbind.add_argument(
        "--force",
        action="store_true",
        help="Force unbinding even if pending commits exist",
    )
    p_remote_unbind.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_unbind.set_defaults(func=h["cmd_remote_unbind"])

    # remote sync [--dry-run | --apply] [--verbose] [--workspace <PATH>]
    p_remote_sync = remote_subparsers.add_parser(
        "sync",
        help="Synchronize workspace resources with the bound remote store",
    )
    mode_group = p_remote_sync.add_mutually_exclusive_group(required=False)
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview synchronization changes without modifying local or remote state",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Apply synchronization changes to local workspace and remote store (default)",
    )
    p_remote_sync.add_argument(
        "--verbose",
        action="store_true",
        help="Show detailed item-level reconciliation output",
    )
    p_remote_sync.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_sync.set_defaults(func=h["cmd_remote_sync"])

    # remote watch [--poll-interval <SEC>] [--debounce-ms <MS>] [--once] [--verbose] [--workspace <PATH>]
    p_remote_watch = remote_subparsers.add_parser(
        "watch",
        help="Continuously synchronize local workspace changes and remote updates",
    )
    p_remote_watch.add_argument(
        "--poll-interval",
        type=float,
        default=5.0,
        help="Remote polling interval in seconds (default: 5.0)",
    )
    p_remote_watch.add_argument(
        "--debounce-ms",
        type=int,
        default=500,
        help="Local file change debounce delay in milliseconds (default: 500)",
    )
    p_remote_watch.add_argument(
        "--once",
        action="store_true",
        help="Run a single check and synchronization round, then exit",
    )
    p_remote_watch.add_argument(
        "--verbose",
        action="store_true",
        help="Show detailed synchronization log messages",
    )
    p_remote_watch.add_argument(
        "--version-check-interval",
        type=float,
        default=60.0,
        help="Interval in seconds to check for installed package updates (0 to disable, default: 60.0)",
    )
    p_remote_watch.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_watch.set_defaults(func=h["cmd_remote_watch"])

    # remote start [--workspace <PATH>] [--mode <auto|system|process>]
    p_remote_start = remote_subparsers.add_parser(
        "start",
        help="Start background automatic synchronization service",
    )
    p_remote_start.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_start.add_argument(
        "--mode",
        choices=["auto", "system", "process"],
        default="auto",
        help="Service manager mode: auto, system, or process",
    )
    p_remote_start.set_defaults(func=h["cmd_remote_start"])

    # remote restart [--workspace <PATH>] [--mode <auto|system|process>]
    p_remote_restart = remote_subparsers.add_parser(
        "restart",
        help="Restart background automatic synchronization service",
    )
    p_remote_restart.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_restart.add_argument(
        "--mode",
        choices=["auto", "system", "process"],
        default="auto",
        help="Service manager mode: auto, system, or process",
    )
    p_remote_restart.set_defaults(func=h["cmd_remote_restart"])

    # remote stop [--workspace <PATH>] [--mode <auto|system|process>]
    p_remote_stop = remote_subparsers.add_parser(
        "stop",
        aliases=["disable"],
        help="Stop and disable background automatic synchronization service",
    )
    p_remote_stop.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_stop.add_argument(
        "--mode",
        choices=["auto", "system", "process"],
        default="auto",
        help="Service manager mode: auto, system, or process",
    )
    p_remote_stop.set_defaults(func=h["cmd_remote_stop"])

    # remote status [--workspace <PATH>] [--json] [--mode <auto|system|process>]
    p_remote_status = remote_subparsers.add_parser(
        "status",
        help="Show status of remote binding and background automatic synchronization",
    )
    p_remote_status.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="Target workspace directory (default: resolved active workspace)",
    )
    p_remote_status.add_argument(
        "--json",
        action="store_true",
        help="Output status report in JSON format (incompatible with --follow)",
    )
    p_remote_status.add_argument(
        "--mode",
        choices=["auto", "system", "process"],
        default="auto",
        help="Service manager mode: auto, system, or process",
    )
    p_remote_status.add_argument(
        "--tail",
        nargs="?",
        const=10,
        type=_non_negative_int,
        default=5,
        help="Number of recent log lines to display (default: 5, or 10 if specified without count)",
    )
    p_remote_status.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="Continuously follow live worker log lines (press Ctrl+C to exit; incompatible with --json)",
    )
    p_remote_status.set_defaults(func=h["cmd_remote_status"])

    p_remote_claim = remote_subparsers.add_parser(
        "claim", help="Prove ownership of the bound HTTPS Store to an explicit account"
    )
    p_remote_claim.add_argument("--workspace", required=True, type=Path)
    p_remote_claim.add_argument(
        "--challenge",
        required=True,
        type=Path,
        help="Short-lived ownership challenge JSON file",
    )
    p_remote_claim.add_argument(
        "--account", required=True, help="Independently selected account ID"
    )
    p_remote_claim.set_defaults(func=h["cmd_remote_claim"])

    _register_remote_key_commands(remote_subparsers, h["cmd_remote_key"])
    _register_remote_credential_commands(remote_subparsers, h["cmd_remote_credential"])


def _register_show_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # show & drill-down subparsers
    p_show = subparsers.add_parser(
        "show",
        help="Display managed resources, matrices, and note/skill content",
    )
    show_subparsers = p_show.add_subparsers(dest="show_target", required=True)

    p_show_global = show_subparsers.add_parser(
        "global", help="Inspect global runtime and automatic application"
    )
    p_show_global.set_defaults(func=h["cmd_show_global"])

    # show mcp
    p_show_mcp = show_subparsers.add_parser(
        "mcp",
        aliases=["mcps"],
        help="Inspect managed MCP server configs across agents, or print one MCP server's config",
    )
    p_show_mcp.add_argument(
        "target",
        nargs="?",
        help="MCP server name or unique prefix to view its config file",
    )
    p_show_mcp.add_argument(
        "--agent",
        nargs="?",
        const=True,
        default=None,
        help="Show MCP details across all agents, or narrow to a specific agent",
    )
    p_show_mcp.add_argument(
        "--live",
        action="store_true",
        help="Run live checks, or discover tools for a targeted MCP server",
    )
    add_color_args(p_show_mcp)
    p_show_mcp.set_defaults(func=h["cmd_show_mcp"])

    # show subagents (and alias subagent)
    p_show_subagents = show_subparsers.add_parser(
        "subagents",
        aliases=["subagent"],
        help="Inspect subagent definitions across agents, or print one subagent's instructions",
    )
    p_show_subagents.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Exact subagent name or unique prefix (e.g. verifier, jira)",
    )
    p_show_subagents.add_argument(
        "--agent",
        nargs="?",
        const=True,
        default=None,
        help="Show subagent details across all agents, or narrow to a specific agent",
    )
    add_color_args(p_show_subagents)
    p_show_subagents.set_defaults(func=h["cmd_show_subagents"])

    # show instructions [target]
    p_show_instructions = show_subparsers.add_parser(
        "instructions",
        help="List global and project instructions, or print one target",
    )
    p_show_instructions.add_argument(
        "target",
        nargs="?",
        default=None,
        help="global, a project name, or . for the current project",
    )
    add_color_args(p_show_instructions)
    p_show_instructions.set_defaults(func=h["cmd_show_instructions"])

    # show inbox [target]
    p_show_inbox = show_subparsers.add_parser(
        "inbox",
        help="Print raw markdown content of an inbox note, or list all inbox notes if target is omitted",
    )
    p_show_inbox.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Exact name or unique prefix of the inbox note",
    )
    add_color_args(p_show_inbox)
    p_show_inbox.set_defaults(func=h["cmd_show_inbox"])

    # show memory [target]
    p_show_memory = show_subparsers.add_parser(
        "memory",
        help="Print raw markdown content of a memory note, or list all memory notes if target is omitted",
    )
    p_show_memory.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Exact name, unique prefix, or path of the memory note (e.g. simplified-clean, global/example)",
    )
    g_memory_scope = p_show_memory.add_mutually_exclusive_group()
    g_memory_scope.add_argument(
        "--project",
        nargs="?",
        const=".",
        default=None,
        help="Filter memory notes to a specific project (by name, prefix, or '.' for current directory)",
    )
    g_memory_scope.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Show memory notes across all projects and global scope even inside a project directory",
    )
    add_color_args(p_show_memory)
    p_show_memory.set_defaults(func=h["cmd_show_memory"])

    # show project [target]
    p_show_project = show_subparsers.add_parser(
        "project",
        aliases=["projects"],
        help="List registered projects or inspect one project's resources",
    )
    p_show_project.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Exact project name or unique prefix",
    )
    add_color_args(p_show_project)
    p_show_project.set_defaults(func=h["cmd_show_project"])

    # show skill [target]
    p_show_skill = show_subparsers.add_parser(
        "skill",
        aliases=["skills"],
        help="Print raw SKILL.md content of a registered or project skill, or list all skills if target is omitted",
    )
    p_show_skill.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Exact name or unique prefix of the skill (e.g. durable-memory, dur)",
    )
    add_color_args(p_show_skill)
    p_show_skill.set_defaults(func=h["cmd_show_skill"])


def _register_edit_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # edit & drill-down subparsers
    p_edit = subparsers.add_parser(
        "edit",
        help="Edit managed resources with external editor",
    )
    edit_subparsers = p_edit.add_subparsers(dest="edit_target", required=True)

    # edit memory <target>
    p_edit_memory = edit_subparsers.add_parser(
        "memory",
        help="Open a global or project memory file in your configured editor",
    )
    p_edit_memory.add_argument(
        "target",
        help="Exact name, unique prefix, or path of the memory note (e.g. simplified-clean, global/example)",
    )
    p_edit_memory.set_defaults(func=h["cmd_edit_memory"])

    # edit inbox <target>
    p_edit_inbox = edit_subparsers.add_parser(
        "inbox",
        help="Open an inbox note in your configured editor",
    )
    p_edit_inbox.add_argument(
        "target",
        help="Exact name or unique prefix of the inbox note",
    )
    p_edit_inbox.set_defaults(func=h["cmd_edit_inbox"])

    # edit instructions <target>
    p_edit_instructions = edit_subparsers.add_parser(
        "instructions",
        help="Open global or project instructions in your configured editor",
    )
    p_edit_instructions.add_argument(
        "target",
        nargs="?",
        default=None,
        help="global, a project name, or . for the current project (detected from cwd if omitted)",
    )
    p_edit_instructions.set_defaults(func=h["cmd_edit_instructions"])

    # edit skill <target>
    p_edit_skill = edit_subparsers.add_parser(
        "skill",
        aliases=["skills"],
        help="Open a registered or project skill's SKILL.md file in your configured editor",
    )
    p_edit_skill.add_argument(
        "target",
        help="Exact name or unique prefix of the skill (e.g. durable-memory, dur)",
    )
    p_edit_skill.set_defaults(func=h["cmd_edit_skill"])

    # edit subagent <target>
    p_edit_subagent = edit_subparsers.add_parser(
        "subagent",
        aliases=["subagents"],
        help="Open a subagent's instruction markdown file in your configured editor",
    )
    p_edit_subagent.add_argument(
        "target",
        help="Exact name or unique prefix of the subagent (e.g. verifier, jira)",
    )
    p_edit_subagent.set_defaults(func=h["cmd_edit_subagent"])

    # edit mcp <target>
    p_edit_mcp = edit_subparsers.add_parser(
        "mcp",
        aliases=["mcps"],
        help="Open an MCP server configuration file in your configured editor",
    )
    p_edit_mcp.add_argument(
        "target",
        help="Exact name or unique prefix of the MCP server (e.g. atlassian-rovo, atl)",
    )
    p_edit_mcp.set_defaults(func=h["cmd_edit_mcp"])


def _register_rename_and_rm_commands(subparsers: Any, h: dict[str, Any]) -> None:
    # rename
    p_rename = subparsers.add_parser(
        "rename",
        help="Rename a managed canonical resource",
    )
    rename_subparsers = p_rename.add_subparsers(dest="rename_target", required=True)

    p_rename_memory = rename_subparsers.add_parser(
        "memory",
        help="Atomically rename a memory note and refactor inbound wikilinks",
    )
    p_rename_memory.add_argument(
        "target",
        help="Exact name, unique prefix, or path of the memory note to rename",
    )
    p_rename_memory.add_argument(
        "new_name",
        help="New kebab-case name for the note (at most 50 characters)",
    )
    p_rename_memory.set_defaults(func=h["cmd_rename_memory"])

    # rm (and alias remove)
    p_rm = subparsers.add_parser(
        "rm",
        aliases=["remove"],
        help="Remove a managed canonical resource",
    )
    rm_subparsers = p_rm.add_subparsers(dest="rm_target", required=True)
    p_rm_skill = rm_subparsers.add_parser(
        "skill",
        aliases=["skills"],
        help="Remove a skill globally or unregister it from specific project(s)",
    )
    p_rm_skill.add_argument(
        "name",
        help="Name of the skill to remove or unregister",
    )
    p_rm_skill.add_argument(
        "--project",
        default=None,
        help="Unregister skill from specific project(s) instead of globally (comma-separated)",
    )
    p_rm_skill.add_argument(
        "--sync",
        action="store_true",
        help="Automatically synchronize affected project(s) or global runtime after removing",
    )
    p_rm_skill.add_argument(
        "--force",
        action="store_true",
        help="Force global removal even if referenced by projects (unregisters from all referencing projects)",
    )
    p_rm_skill.set_defaults(func=h["cmd_rm_skill"])

    p_rm_subagent = rm_subparsers.add_parser(
        "subagent",
        aliases=["subagents"],
        help="Remove a subagent and unregister it from workspace",
    )
    p_rm_subagent.add_argument(
        "name",
        help="Name of the subagent to remove",
    )
    p_rm_subagent.add_argument(
        "--sync",
        action="store_true",
        help="Automatically synchronize and prune subagent from target agent platforms after removing",
    )
    p_rm_subagent.set_defaults(func=h["cmd_rm_subagent"])

    p_rm_mcp = rm_subparsers.add_parser(
        "mcp",
        aliases=["mcps"],
        help="Remove a canonical MCP server configuration from workspace",
    )
    p_rm_mcp.add_argument(
        "name",
        help="Name of the MCP server configuration to remove",
    )
    p_rm_mcp.add_argument(
        "--sync",
        action="store_true",
        help="Automatically synchronize and remove MCP server from target agent platforms after removing",
    )
    p_rm_mcp.add_argument(
        "--force",
        action="store_true",
        help="Force removal from target agents even if config was modified outside aikito",
    )
    p_rm_mcp.set_defaults(func=h["cmd_rm_mcp"])

    p_rm_memory = rm_subparsers.add_parser(
        "memory",
        help="Remove a memory note and check for inbound wikilinks",
    )
    p_rm_memory.add_argument(
        "target",
        help="Exact name, unique prefix, or path of the memory note to remove",
    )
    p_rm_memory.set_defaults(func=h["cmd_rm_memory"])

    p_rm_inbox = rm_subparsers.add_parser(
        "inbox",
        help="Remove an inbox note file",
    )
    p_rm_inbox.add_argument(
        "target",
        help="Exact name or unique prefix of the inbox note to remove",
    )
    p_rm_inbox.set_defaults(func=h["cmd_rm_inbox"])


def _register_doctor_and_completion_commands(
    subparsers: Any, h: dict[str, Any]
) -> None:
    cmd_completion = h["cmd_completion"]

    # doctor
    p_doctor = subparsers.add_parser(
        "doctor",
        help="Run deep workspace diagnostics (broken links, orphans, drift, permissions)",
    )
    add_color_args(p_doctor)
    p_doctor.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON report instead of human-readable text",
    )
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        help="Automatically repair fixable issues",
    )
    p_doctor.add_argument(
        "--stale-days",
        "--memory-stale-days",
        type=int,
        default=None,
        dest="stale_days",
        help="Override memory freshness stale threshold in days (default: read from config or 30)",
    )
    p_doctor.set_defaults(func=h["cmd_doctor"])

    # completion
    p_completion = subparsers.add_parser(
        "completion",
        help="Output shell completion script or list dynamic candidates",
    )
    completion_subparsers = p_completion.add_subparsers(
        dest="shell_or_sub", required=True
    )

    for _shell in ("zsh", "bash", "fish", "powershell"):
        _p = completion_subparsers.add_parser(
            _shell,
            help=f"Output {_shell.capitalize()} completion script",
        )
        _p.set_defaults(func=cmd_completion, shell_or_sub=_shell)

    p_completion_candidates = completion_subparsers.add_parser(
        "candidates",
        help="List dynamic completion candidates for a given category",
    )
    p_completion_candidates.add_argument(
        "category",
        choices=COMPLETION_CANDIDATE_CATEGORIES,
        help="Category of candidates to list",
    )
    p_completion_candidates.add_argument(
        "query",
        nargs="?",
        default=None,
        help="Optional basename prefix used by path completion",
    )
    p_completion_candidates.set_defaults(func=cmd_completion, shell_or_sub="candidates")


def build_parser(handlers: dict[str, Any] | None = None) -> argparse.ArgumentParser:
    h = _get_handlers(handlers)
    parser = AikitoArgumentParser(
        prog="aikito",
        description="Agent Workspace Resource Management & Synchronization CLI Tool",
        command_groups=TOP_LEVEL_COMMAND_GROUPS,
        epilog="Run 'aikito <command> --help' for more information on a command.",
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show program's version number and exit",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print full Python traceback on unexpected errors",
    )
    subparsers = parser.add_subparsers(
        dest="command", metavar="<command>", required=True
    )

    _register_workspace_commands(subparsers, h)
    _register_add_and_adopt_commands(subparsers, h)
    _register_inspection_commands(subparsers, h)
    _register_sync_and_maintenance_commands(subparsers, h)
    _register_remote_commands(subparsers, h)
    _register_show_commands(subparsers, h)
    _register_edit_commands(subparsers, h)
    _register_rename_and_rm_commands(subparsers, h)
    _register_doctor_and_completion_commands(subparsers, h)

    return parser
