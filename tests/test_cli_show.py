import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from layout_helpers import write_agents, write_subagents

from aikito import cli as AIKITO_CLI
from aikito import cli_show as AIKITO_SHOW
from aikito.init import init_project
from aikito.status import MCPRuntimeRow

ROOT = Path(__file__).resolve().parents[1]


class ShowMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)
        doxturbo_dir = self.aikito_dir / "projects" / "doxturbo"
        (doxturbo_dir / "memory" / "notes").mkdir(parents=True)
        (doxturbo_dir / "agent.toml").write_text(
            'name = "doxturbo"\npath = "/tmp/doxturbo"\n', encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_show_memory_parser(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["show", "memory", "simplified-clean-architecture"])
        self.assertEqual(args.command, "show")
        self.assertEqual(args.show_target, "memory")
        self.assertEqual(args.target, "simplified-clean-architecture")
        self.assertEqual(args.func, AIKITO_CLI.cmd_show_memory)

    def test_show_memory_unique_match(self) -> None:
        global_note = self.aikito_dir / "memory" / "notes" / "unique-note.md"
        content = "# Unique Note Content (包含中文与特殊字符 “quote”)"
        global_note.write_text(content, encoding="utf-8")

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "unique-note"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), content)

    def test_show_memory_unique_prefix_match(self) -> None:
        note = (
            self.aikito_dir
            / "projects"
            / "doxturbo"
            / "memory"
            / "notes"
            / "long-running-tasks-retry-strategy.md"
        )
        note.write_text("# Retry Strategy")

        for target in ("long-running-tasks", "long-running-tasks-retr…"):
            with (
                self.subTest(target=target),
                patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
                patch.object(
                    AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
                ),
            ):
                args = AIKITO_CLI.build_parser().parse_args(["show", "memory", target])
                args.func(args)
                self.assertEqual(mock_stdout.getvalue(), "# Retry Strategy")

    def test_show_memory_exact_match_wins_over_prefix_matches(self) -> None:
        exact_note = self.aikito_dir / "memory" / "notes" / "release.md"
        exact_note.write_text("# Release")
        longer_note = self.aikito_dir / "memory" / "notes" / "release-checklist.md"
        longer_note.write_text("# Release Checklist")

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "release"])
            args.func(args)

        self.assertEqual(mock_stdout.getvalue(), "# Release")

    def test_show_memory_ambiguous_prefix_requires_disambiguation(self) -> None:
        (self.aikito_dir / "memory" / "notes" / "release-checklist.md").write_text(
            "# Checklist"
        )
        (self.aikito_dir / "memory" / "notes" / "release-process.md").write_text(
            "# Process"
        )

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "release-"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        error_message = mock_stderr.getvalue()
        self.assertIn("[CONFLICT]", error_message)
        self.assertIn("global/notes/release-checklist", error_message)
        self.assertIn("global/notes/release-process", error_message)

    def test_show_memory_conflict_and_disambiguation(self) -> None:
        g_note = self.aikito_dir / "memory" / "notes" / "conflict.md"
        g_note.write_text("# Global Conflict Content")
        p_note = (
            self.aikito_dir
            / "projects"
            / "doxturbo"
            / "memory"
            / "notes"
            / "conflict.md"
        )
        p_note.write_text("# Project Conflict Content")

        # 1. Stem conflict -> exits with code 1 and prints candidates & disambiguation command to stderr
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "conflict"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        error_message = mock_stderr.getvalue()
        self.assertIn("[CONFLICT]", error_message)
        self.assertIn("global/notes/conflict", error_message)
        self.assertIn("doxturbo/notes/conflict", error_message)
        self.assertIn("aikito show memory global/notes/conflict", error_message)
        self.assertIn("aikito show memory doxturbo/notes/conflict", error_message)

        # 2. Disambiguated by scope/type/stem -> prints exact content
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "global/notes/conflict"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Global Conflict Content")

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "doxturbo/notes/conflict"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Project Conflict Content")

    def test_show_memory_same_scope_conflict(self) -> None:
        (self.aikito_dir / "memory" / "notes" / "release-checklist.md").write_text(
            "# Checklist"
        )
        (self.aikito_dir / "memory" / "notes" / "release-process.md").write_text(
            "# Process"
        )

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "release"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        error_message = mock_stderr.getvalue()
        self.assertIn("[CONFLICT]", error_message)
        self.assertIn("global/notes/release-checklist", error_message)
        self.assertIn("global/notes/release-process", error_message)

    def test_show_memory_not_found(self) -> None:
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "nonexistent"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn(
            "[ERROR] Memory note 'nonexistent' not found.", mock_stderr.getvalue()
        )
        self.assertIn(
            "Run 'aikito show memory' to view available memory files.",
            mock_stderr.getvalue(),
        )

    def test_show_memory_omitted_target_renders_notes_table(self) -> None:
        global_note = self.aikito_dir / "memory" / "notes" / "global-note.md"
        global_note.write_text("# Global Note")

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("global-note", output)
            self.assertIn("Scope", output)
            self.assertIn("Note File", output)

    def test_show_memory_project_filter_table(self) -> None:
        global_note = self.aikito_dir / "memory" / "notes" / "global-note.md"
        global_note.write_text("# Global Note")
        proj_note = (
            self.aikito_dir
            / "projects"
            / "doxturbo"
            / "memory"
            / "notes"
            / "doxturbo-note.md"
        )
        proj_note.write_text("# Doxturbo Note")

        # 1. Filter to specific project
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "--project", "doxturbo"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("doxturbo-note", output)
            self.assertIn("doxturbo", output)
            self.assertNotIn("global-note", output)

        # 2. Filter to global scope
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "--project", "global"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("global-note", output)
            self.assertNotIn("doxturbo-note", output)

    def test_show_memory_disambiguates_conflict_with_project_flag(self) -> None:
        g_note = self.aikito_dir / "memory" / "notes" / "conflict.md"
        g_note.write_text("# Global Conflict Content")
        p_note = (
            self.aikito_dir
            / "projects"
            / "doxturbo"
            / "memory"
            / "notes"
            / "conflict.md"
        )
        p_note.write_text("# Project Conflict Content")

        # Directly resolves to project note when --project is passed
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "conflict", "--project", "doxturbo"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Project Conflict Content")

        # Directly resolves to global note when --project global is passed
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "conflict", "--project", "global"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Global Conflict Content")

    def test_show_memory_project_not_found(self) -> None:
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "--project", "nonexistent"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn(
            "[ERROR] Project 'nonexistent' not found.", mock_stderr.getvalue()
        )

    def test_show_memory_project_conflict(self) -> None:
        (self.aikito_dir / "projects" / "doxextra").mkdir(parents=True, exist_ok=True)
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "--project", "dox"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn(
            "[CONFLICT] Multiple projects match 'dox':", mock_stderr.getvalue()
        )

    def test_show_memory_project_from_cwd(self) -> None:
        proj_dir = self.aikito_dir / "projects" / "doxturbo"
        proj_note = proj_dir / "memory" / "notes" / "doxturbo-note.md"
        proj_note.write_text("# Doxturbo Note")

        with (
            patch("pathlib.Path.cwd", return_value=proj_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "--project"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("doxturbo-note", output)

    def test_show_memory_project_from_cwd_not_in_project(self) -> None:
        with (
            patch("pathlib.Path.cwd", return_value=Path("/unregistered/dir")),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "--project"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn(
            "[ERROR] Current directory is not inside a registered project:",
            mock_stderr.getvalue(),
        )

    def test_show_memory_rejects_both_project_and_all(self) -> None:
        parser = AIKITO_CLI.build_parser()
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as cm,
        ):
            parser.parse_args(["show", "memory", "--project", "doxturbo", "--all"])

        self.assertEqual(cm.exception.code, 2)
        self.assertIn("not allowed with argument", mock_stderr.getvalue())

        # Also test direct cmd invocation
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as cm,
        ):
            AIKITO_CLI.cmd_show_memory(
                AIKITO_CLI.argparse.Namespace(
                    project="doxturbo", all=True, target=None, color=None
                )
            )
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("Cannot specify both --project and --all", mock_stderr.getvalue())

    def test_show_memory_note_not_found_in_project(self) -> None:
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "memory", "missing-note", "--project", "doxturbo"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn(
            "[ERROR] Memory note 'missing-note' not found in project 'doxturbo'.",
            mock_stderr.getvalue(),
        )
        self.assertIn(
            "Run 'aikito show memory --project doxturbo' to view available memory files.",
            mock_stderr.getvalue(),
        )


class ShowSkillTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        (self.aikito_dir / "skills").mkdir(parents=True)

        (self.aikito_dir / "skills.toml").write_text(
            'skills = ["durable-memory", "agent-browser"]\n'
        )

        g_skill = self.aikito_dir / "skills" / "durable-memory"
        g_skill.mkdir()
        (g_skill / "SKILL.md").write_text("# Durable Memory Content")

        b_skill = self.aikito_dir / "skills" / "agent-browser"
        b_skill.mkdir()
        (b_skill / "SKILL.md").write_text("# Agent Browser Content")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_show_skill_parser(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["show", "skill", "durable-memory"])
        self.assertEqual(args.command, "show")
        self.assertEqual(args.show_target, "skill")
        self.assertEqual(args.target, "durable-memory")
        self.assertEqual(args.func, AIKITO_CLI.cmd_show_skill)

        args_alias = parser.parse_args(["show", "skills", "dur"])
        self.assertEqual(args_alias.show_target, "skills")
        self.assertEqual(args_alias.target, "dur")
        self.assertEqual(args_alias.func, AIKITO_CLI.cmd_show_skill)

    def test_show_skill_unique_match(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "skill", "durable-memory"]
            )
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Durable Memory Content")

    def test_show_skill_unique_prefix_match(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "skill", "dur"])
            args.func(args)
            self.assertEqual(mock_stdout.getvalue(), "# Durable Memory Content")

    def test_show_skill_ambiguous_prefix_conflict(self) -> None:
        s1 = self.aikito_dir / "skills" / "gino-code-review"
        s1.mkdir()
        (s1 / "SKILL.md").write_text("s1")
        s2 = self.aikito_dir / "skills" / "gino-jira"
        s2.mkdir()
        (s2 / "SKILL.md").write_text("s2")

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "skill", "gino"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        err = mock_stderr.getvalue()
        self.assertIn("[CONFLICT]", err)
        self.assertIn("gino-code-review", err)
        self.assertIn("gino-jira", err)

    def test_show_skill_not_found(self) -> None:
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "skill", "nonexistent"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        self.assertIn("[ERROR] Skill 'nonexistent' not found.", mock_stderr.getvalue())


class ShowSubcommandsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        self.home = self.aikito_dir / "home"
        (self.home / ".codex").mkdir(parents=True)
        write_agents(
            self.aikito_dir,
            """
[agents.codex]
display_name = "Codex"
instruction_path = ".codex/AGENTS.md"

[agents.codex.subagents]
config_path = ".codex/agents"
config_format = "codex_toml"

[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"
name_style = "verbatim"
""".lstrip(),
        )
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        (self.aikito_dir / "mcps/managed.toml").write_text(
            'transport = "remote"\nurl = "http://ex.com"\nagents = ["codex"]\n'
        )
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)
        (self.aikito_dir / "subagents" / "formatter.md").write_text(
            "# Formatter Instructions"
        )
        write_subagents(
            self.aikito_dir,
            '[subagents.formatter]\ndescription = "Format"\nagents = ["codex"]\n',
        )
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)
        (self.aikito_dir / "memory" / "index.md").write_text("# Global Memory Index")
        (self.home / ".codex/config.toml").write_text(
            """
[mcp_servers.managed]
url = "http://ex.com"

[mcp_servers.custom]
url = "http://custom.example.com"
""".lstrip()
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_show_mcp(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "mcp"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("MCP Server", output)
            self.assertIn("managed", output)

    def test_show_mcp_agent_view_lists_managed_and_unmanaged(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "mcp", "--agent", "codex", "--color", "never"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("Agent:", output)
        self.assertIn("Codex", output)
        self.assertIn(str(self.home / ".codex/config.toml"), output)
        self.assertIn("1 managed", output)
        self.assertIn("1 unmanaged", output)
        self.assertIn("custom", output)

    def test_show_mcp_intersection_displays_managed_entry(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "mcp", "man", "--agent", "codex"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("MCP Server:", output)
        self.assertIn("managed", output)
        self.assertEqual(output.count("MCP Server:"), 1)
        self.assertIn("| Codex", output)
        self.assertIn("Managed entry:", output)
        self.assertIn('"url": "http://ex.com"', output)

    def test_show_targeted_mcp_live_compares_agents(self) -> None:
        rows = [
            MCPRuntimeRow(
                "codex",
                "Codex",
                "OK",
                "Basic · env header",
                ("one", "two", "three"),
            ),
            MCPRuntimeRow(
                "agy",
                "Antigravity CLI",
                "OK",
                "Basic · inline header",
                ("one",),
            ),
        ]
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch.object(
                AIKITO_SHOW,
                "collect_mcp_runtime",
                return_value=("managed", rows),
            ) as collect_runtime,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "mcp", "managed", "--live", "--color", "never"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("Connect", output)
        self.assertIn("Auth method", output)
        self.assertIn("Basic · env header", output)
        self.assertIn("Antigravity CLI", output)
        self.assertIn("3", output)
        collect_runtime.assert_called_once_with(
            aikito_dir=self.aikito_dir,
            home=self.home,
            server_target="managed",
            agent_target=None,
        )

    def test_show_targeted_mcp_live_for_one_agent_lists_tool_names(self) -> None:
        rows = [
            MCPRuntimeRow(
                "codex",
                "Codex",
                "OK",
                "Basic · env header",
                ("one", "two"),
            )
        ]
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch.object(
                AIKITO_SHOW,
                "collect_mcp_runtime",
                return_value=("managed", rows),
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "show",
                    "mcp",
                    "managed",
                    "--agent",
                    "codex",
                    "--live",
                    "--color",
                    "never",
                ]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("Tools (2):", output)
        self.assertIn("- one", output)
        self.assertIn("- two", output)

    def test_show_subagents(self) -> None:
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "subagents"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Subagent", output)
            self.assertIn("formatter", output)

        # Show specific target
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagent", "formatter"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn('description: "Format"', output)
            self.assertTrue(output.endswith("# Formatter Instructions"))

        # Show target with prefix
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "subagent", "form"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn('description: "Format"', output)
            self.assertTrue(output.endswith("# Formatter Instructions"))

        # Show nonexistent target
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            self.assertRaises(SystemExit) as cm,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "subagent", "unknown"])
            args.func(args)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("Subagent 'unknown' not found", mock_stderr.getvalue())

    def test_show_subagents_with_agent_flag(self) -> None:
        # Update subagents.toml with platform config override
        write_subagents(
            self.aikito_dir,
            '[subagents.formatter]\ndescription = "Format code"\nagents = ["codex"]\n\n'
            '[subagents.formatter.codex]\nmodel = "gpt-5"\n',
        )

        # 1. show subagents --agent codex (Agent table view)
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "--agent", "codex", "--no-color"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Agent:", output)
            self.assertIn("Codex", output)
            self.assertIn("Agent key:", output)
            self.assertIn("formatter", output)
            self.assertIn("model: gpt-5", output)
            self.assertIn("Format code", output)

        # 2. show subagents formatter --agent (Detail view across agents)
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "formatter", "--agent", "--no-color"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Subagent:", output)
            self.assertIn("formatter", output)
            self.assertIn("Description:", output)
            self.assertIn("Format code", output)
            self.assertIn("| Codex", output)
            self.assertIn("Agent key:", output)
            self.assertIn("Platform options:", output)
            self.assertIn("model:  gpt-5", output)

        # 3. show subagents formatter --agent codex (Detail view single agent)
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "formatter", "--agent", "codex", "--no-color"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Subagent:", output)
            self.assertIn("formatter", output)
            self.assertIn("Agent key:", output)
            self.assertIn("model:  gpt-5", output)

        # 4. Unknown agent error handling (no traceback)
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            self.assertRaises(SystemExit) as cm,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "--agent", "nosuch"]
            )
            args.func(args)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("[ERROR] Unknown agent 'nosuch'", mock_stderr.getvalue())

        # 5. Unknown subagent with --agent error handling (no traceback)
        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            self.assertRaises(SystemExit) as cm,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "nosuchsub", "--agent"]
            )
            args.func(args)
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("[ERROR] Unknown subagent 'nosuchsub'", mock_stderr.getvalue())

        # 6. Non-targeted agent for subagent
        # Add another per-Agent definition.
        (self.aikito_dir / "agents" / "other.toml").write_text(
            "[agents.other]\ndisplay_name = 'Other Agent'\n[agents.other.subagents]\nconfig_path = '.other/agents'\nconfig_format = 'claude_markdown'\n"
        )

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "subagents", "formatter", "--agent", "other", "--no-color"]
            )
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Subagent:", output)
            self.assertIn("formatter", output)
            self.assertIn("Status:", output)
            self.assertIn("not targeted by this subagent", output)
            self.assertIn("n/a (not targeted by this subagent)", output)

    def test_edit_subagent(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI, "open_in_editor") as mock_edit,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["edit", "subagent", "formatter"]
            )
            args.func(args)
            mock_edit.assert_called_once_with(
                self.aikito_dir / "subagents" / "formatter.md"
            )

    def test_show_instructions_lists_and_reads_targets(self) -> None:
        project_path = self.aikito_dir / "project-code"
        project_dir = self.aikito_dir / "projects" / "example"
        project_dir.mkdir(parents=True)
        (self.aikito_dir / "global").mkdir()
        (self.aikito_dir / "global" / "AGENTS.md").write_text("global rules\n")
        (self.home / ".codex" / "AGENTS.md").symlink_to(
            self.aikito_dir / "global" / "AGENTS.md"
        )
        (project_dir / "AGENTS.md").write_text("project rules\n")
        (project_dir / "agent.toml").write_text(
            f'name = "example"\npath = "{project_path.as_posix()}"\n'
        )
        (project_path / ".agents").mkdir(parents=True)
        (project_path / ".agents" / "AGENTS.md").symlink_to(project_dir / "AGENTS.md")
        empty_project_dir = self.aikito_dir / "projects" / "empty"
        empty_project_dir.mkdir()
        (empty_project_dir / "AGENTS.md").write_text("\n")
        (empty_project_dir / "agent.toml").write_text(
            f'name = "empty"\npath = "{(self.aikito_dir / "empty-code").as_posix()}"\n'
        )

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "--color", "always", "--no-color"]
            )
            args.func(args)
        listing = mock_stdout.getvalue()
        self.assertNotIn("╭", listing)
        self.assertIn("Global Instructions", listing)
        self.assertIn("Agents:", listing)
        self.assertIn("Overlay prompt:", listing)
        self.assertNotIn("Connected:", listing)
        self.assertIn("Projects", listing)
        self.assertIn("Mode", listing)
        self.assertIn("Public", listing)
        self.assertIn("Private", listing)
        self.assertIn("Status", listing)
        self.assertIn("example", listing)
        self.assertIn("empty", listing)

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "global"]
            )
            args.func(args)
        self.assertEqual(mock_stdout.getvalue(), "global rules\n")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "example"]
            )
            args.func(args)
        self.assertEqual(mock_stdout.getvalue(), "project rules\n")

    def test_show_instructions_dot_resolves_current_project(self) -> None:
        project_path = self.aikito_dir / "project-code"
        nested_path = project_path / "src"
        project_dir = self.aikito_dir / "projects" / "example"
        nested_path.mkdir(parents=True)
        project_dir.mkdir(parents=True)
        (project_dir / "AGENTS.md").write_text("project rules\n")
        (project_dir / "agent.toml").write_text(
            f'name = "example"\npath = "{project_path.as_posix()}"\n'
        )

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch.object(Path, "cwd", return_value=nested_path),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "instructions", "."])
            args.func(args)

        self.assertEqual(mock_stdout.getvalue(), "project rules\n")
        self.assertIn("Also active: global instructions", mock_stderr.getvalue())

    def test_show_instructions_multi_path_display(self) -> None:
        home = self.home.resolve()
        (self.aikito_dir / "global").mkdir()
        (self.aikito_dir / "global" / "AGENTS.md").write_text("global rules\n")
        (home / ".codex" / "AGENTS.md").symlink_to(
            self.aikito_dir / "global" / "AGENTS.md"
        )

        single_proj = self.aikito_dir / "projects" / "single"
        single_proj.mkdir(parents=True)
        (single_proj / "AGENTS.md").write_text("single rules\n")
        single_path = home / "single-repo"
        single_path.mkdir(parents=True)
        (single_proj / "agent.toml").write_text(
            f'name = "single"\npaths = ["{single_path.as_posix()}"]\n'
        )
        (single_path / "AGENTS.md").symlink_to(single_proj / "AGENTS.md")

        multi_proj = self.aikito_dir / "projects" / "multi"
        multi_proj.mkdir(parents=True)
        (multi_proj / "AGENTS.md").write_text("multi rules\n")
        multi_path_a = home / "multi-a"
        multi_path_b = home / "multi-b"
        multi_path_a.mkdir(parents=True)
        multi_path_b.mkdir(parents=True)
        (multi_proj / "agent.toml").write_text(
            f'name = "multi"\npaths = ["{multi_path_a.as_posix()}", "{multi_path_b.as_posix()}"]\n'
        )
        (multi_path_a / "AGENTS.md").symlink_to(multi_proj / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "--color", "never", "--no-color"]
            )
            args.func(args)

        listing = mock_stdout.getvalue()
        self.assertIn("Projects", listing)
        self.assertIn("single", listing)
        self.assertIn("multi (~/multi-a)", listing)
        self.assertIn("multi (~/multi-b)", listing)

    def test_show_instructions_overlay_mode(self) -> None:
        home = self.home.resolve()
        repo_dir = home / "overlay-repo"
        repo_dir.mkdir(parents=True)
        (repo_dir / "AGENTS.md").write_text("team repo guidelines\n")
        (repo_dir / ".git").mkdir()

        proj_dir = self.aikito_dir / "projects" / "overlay-proj"
        proj_dir.mkdir(parents=True)
        (proj_dir / "AGENTS.md").write_text("my private guidelines\n")
        (proj_dir / "agent.toml").write_text(
            f'name = "overlay-proj"\npaths = ["{repo_dir.as_posix()}"]\n'
        )
        (repo_dir / ".agents").mkdir(parents=True)
        (repo_dir / ".agents" / "AGENTS.md").symlink_to(proj_dir / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            patch(
                "aikito.agents.is_git_tracked",
                side_effect=lambda p, *a, **k: p.name == "AGENTS.md",
            ),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "overlay-proj"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("[Mode: overlay]", output)
        self.assertIn("Status:      linked", output)
        self.assertIn("[1. Public Instructions] (AGENTS.md", output)
        self.assertIn("team repo guidelines", output)
        self.assertIn("[2. Private Instructions] (.agents/AGENTS.md", output)
        self.assertIn("my private guidelines", output)

    def test_show_instructions_direct_mode_legacy_fallback(self) -> None:
        home = self.home.resolve()
        repo_dir = home / "legacy-repo"
        repo_dir.mkdir(parents=True)
        (repo_dir / ".agents").mkdir()

        proj_dir = self.aikito_dir / "projects" / "legacy-proj"
        proj_dir.mkdir(parents=True)
        (proj_dir / "AGENTS.md").write_text("direct guidelines\n")
        (proj_dir / "agent.toml").write_text(
            f'name = "legacy-proj"\npaths = ["{repo_dir.as_posix()}"]\n'
        )
        (repo_dir / ".agents" / "AGENTS.md").symlink_to(proj_dir / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            patch("aikito.agents.is_git_tracked", return_value=False),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "--color", "never", "--no-color"]
            )
            args.func(args)

        listing = mock_stdout.getvalue()
        self.assertIn("legacy-proj", listing)
        self.assertIn("direct", listing)
        # Should be linked (v) via legacy fallback, not ! miss
        self.assertNotIn("! miss", listing)

    def test_show_instructions_overlay_prompt_not_needed_when_no_overlay(self) -> None:
        home = self.home.resolve()
        (self.aikito_dir / "global").mkdir()
        # Plain global AGENTS.md without overlay guidance block
        (self.aikito_dir / "global" / "AGENTS.md").write_text("plain global\n")

        single_proj = self.aikito_dir / "projects" / "single"
        single_proj.mkdir(parents=True)
        (single_proj / "AGENTS.md").write_text("single rules\n")
        single_path = home / "single-repo"
        single_path.mkdir(parents=True)
        (single_proj / "agent.toml").write_text(
            f'name = "single"\npaths = ["{single_path.as_posix()}"]\n'
        )
        (single_path / "AGENTS.md").symlink_to(single_proj / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            patch("aikito.agents.is_git_tracked", return_value=False),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "--color", "never", "--no-color"]
            )
            args.func(args)

        listing = mock_stdout.getvalue()
        # Because no project uses overlay, it should NOT warn "missing !"
        self.assertNotIn("missing !", listing)
        self.assertIn("- (no overlay projects)", listing)

    def test_show_instructions_overlay_deleted_tracked_file(self) -> None:
        home = self.home.resolve()
        repo_dir = home / "deleted-repo"
        repo_dir.mkdir(parents=True)
        # Note: AGENTS.md does not exist in working tree (e.g. was deleted)
        (repo_dir / ".git").mkdir()

        proj_dir = self.aikito_dir / "projects" / "deleted-proj"
        proj_dir.mkdir(parents=True)
        (proj_dir / "AGENTS.md").write_text("my private guidelines\n")
        (proj_dir / "agent.toml").write_text(
            f'name = "deleted-proj"\npaths = ["{repo_dir.as_posix()}"]\n'
        )
        (repo_dir / ".agents").mkdir(parents=True)
        (repo_dir / ".agents" / "AGENTS.md").symlink_to(proj_dir / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            # git still tracks AGENTS.md even if deleted from disk
            patch(
                "aikito.agents.is_git_tracked",
                side_effect=lambda p, *a, **k: p.name == "AGENTS.md",
            ),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "deleted-proj"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("[Mode: overlay]", output)
        self.assertIn("(missing from working tree)", output)
        self.assertIn("my private guidelines", output)

    def test_show_instructions_overlay_corrupted_prompt_warns_without_overlay_projects(
        self,
    ) -> None:
        home = self.home.resolve()
        (self.aikito_dir / "global").mkdir()
        # Corrupted guidance block: START without matching END
        (self.aikito_dir / "global" / "AGENTS.md").write_text(
            "<!-- AIKITO:MANAGED:OVERLAY_INSTRUCTION:START -->\ncorrupted without end\n"
        )

        single_proj = self.aikito_dir / "projects" / "single"
        single_proj.mkdir(parents=True)
        (single_proj / "AGENTS.md").write_text("single rules\n")
        single_path = home / "single-repo"
        single_path.mkdir(parents=True)
        (single_proj / "agent.toml").write_text(
            f'name = "single"\npaths = ["{single_path.as_posix()}"]\n'
        )
        (single_path / "AGENTS.md").symlink_to(single_proj / "AGENTS.md")

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=home),
            patch("aikito.agents.is_git_tracked", return_value=False),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "instructions", "--color", "never", "--no-color"]
            )
            args.func(args)

        listing = mock_stdout.getvalue()
        # Corrupted should warn even when no projects use overlay
        self.assertIn("corrupted !", listing)

    def test_status_has_no_subcommands(self) -> None:
        with (
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            with self.assertRaises(SystemExit) as cm:
                AIKITO_CLI.build_parser().parse_args(["status", "mcp"])
            self.assertEqual(cm.exception.code, 2)

    def test_resolve_color_flags(self) -> None:
        parser = AIKITO_CLI.build_parser()

        with patch.dict(AIKITO_CLI.os.environ, {"NO_COLOR": ""}):
            args = parser.parse_args(["show", "mcp", "--color", "always"])
            use_unicode, use_color = AIKITO_CLI.resolve_color_flags(args)
            self.assertTrue(use_unicode)
            self.assertTrue(use_color)

            args_no_color = parser.parse_args(
                ["show", "mcp", "--color", "always", "--no-color"]
            )
            use_unicode, use_color = AIKITO_CLI.resolve_color_flags(args_no_color)
            self.assertTrue(use_unicode)
            self.assertFalse(use_color)

    def test_show_mcp_raw_content(self) -> None:
        mcps_dir = self.aikito_dir / "mcps"
        mcps_dir.mkdir(parents=True, exist_ok=True)
        (mcps_dir / "atlassian-rovo.toml").write_text(
            'transport = "remote"\nurl = "https://example.com"\n',
            encoding="utf-8",
        )

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "mcp", "atlassian-rovo"]
            )
            args.func(args)

        self.assertEqual(
            mock_stdout.getvalue(),
            'transport = "remote"\nurl = "https://example.com"\n',
        )

    def test_show_mcp_prefix_raw_content(self) -> None:
        mcps_dir = self.aikito_dir / "mcps"
        mcps_dir.mkdir(parents=True, exist_ok=True)
        (mcps_dir / "atlassian-rovo.toml").write_text(
            'transport = "remote"\nurl = "https://example.com"\n',
            encoding="utf-8",
        )

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "mcp", "atl"])
            args.func(args)

        self.assertEqual(
            mock_stdout.getvalue(),
            'transport = "remote"\nurl = "https://example.com"\n',
        )

    def test_show_mcp_detail_view(self) -> None:
        mcps_dir = self.aikito_dir / "mcps"
        mcps_dir.mkdir(parents=True, exist_ok=True)
        (mcps_dir / "atlassian-rovo.toml").write_text(
            'transport = "remote"\nurl = "https://example.com"\nagents = ["codex"]\n',
            encoding="utf-8",
        )

        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "mcp", "atlassian-rovo", "--agent"]
            )
            args.func(args)

        self.assertIn("MCP Server:", mock_stdout.getvalue())
        self.assertIn("atlassian-rovo", mock_stdout.getvalue())
        self.assertIn("Canonical source:", mock_stdout.getvalue())

    def test_edit_mcp_command_opens_target_in_editor(self) -> None:
        mcps_dir = self.aikito_dir / "mcps"
        mcps_dir.mkdir(parents=True, exist_ok=True)
        mcp_file = mcps_dir / "atlassian-rovo.toml"
        mcp_file.write_text('url = "https://example.com"\n', encoding="utf-8")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI, "open_in_editor") as mock_open,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "mcp", "atl"])
            args.func(args)

        mock_open.assert_called_once_with(mcp_file)

    def test_version_matches_latest_changelog_release(self) -> None:
        changelog_path = ROOT / "CHANGELOG.md"
        if not changelog_path.is_file():
            return
        content = changelog_path.read_text(encoding="utf-8")
        match = re.search(r"(?m)^## \[(\d+\.\d+\.\d+)\]", content)
        self.assertIsNotNone(
            match, "Could not find a release version header in CHANGELOG.md"
        )
        assert match is not None
        latest_changelog_version = match.group(1)
        self.assertEqual(
            AIKITO_CLI.__version__,
            latest_changelog_version,
            f"aikito __version__ ({AIKITO_CLI.__version__}) does not match latest CHANGELOG.md release ({latest_changelog_version})",
        )

    def test_add_requires_subcommand(self) -> None:
        with patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as cm:
                AIKITO_CLI.build_parser().parse_args(["add"])
            self.assertEqual(cm.exception.code, 2)

    def test_add_skill_cli(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["add", "skill", "cli-skill", "--description", "CLI Skill description"]
            )
            args.func(args)

        self.assertTrue(
            (self.aikito_dir / "skills" / "cli-skill" / "SKILL.md").is_file()
        )
        self.assertIn(
            "[SUCCESS] Added global skill 'cli-skill'.", mock_stdout.getvalue()
        )

    def test_add_skill_cli_from_and_multi_project(self) -> None:
        proj_a = self.home / "project-a"
        proj_b = self.home / "project-b"
        proj_a.mkdir(parents=True)
        proj_b.mkdir(parents=True)
        init_project(self.aikito_dir, proj_a, "project-a")
        init_project(self.aikito_dir, proj_b, "project-b")

        ext_skill_dir = self.home / "cli-ext-skill"
        ext_skill_dir.mkdir()
        (ext_skill_dir / "SKILL.md").write_text(
            "---\nname: cli-imported-skill\ndescription: CLI imported skill.\n---\n\n# CLI Imported\n",
            encoding="utf-8",
        )

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "skill",
                    "--from",
                    str(ext_skill_dir),
                    "--project",
                    "project-a, project-b",
                ]
            )
            args.func(args)

        self.assertTrue(
            (self.aikito_dir / "skills" / "cli-imported-skill" / "SKILL.md").is_file()
        )
        self.assertIn(
            "Added skill 'cli-imported-skill' to project(s)", mock_stdout.getvalue()
        )

    def test_add_skill_cli_force_updates_imported_skill(self) -> None:
        ext_skill_dir = self.home / "cli-updated-skill"
        ext_skill_dir.mkdir()
        source_file = ext_skill_dir / "SKILL.md"
        source_file.write_text(
            "---\nname: cli-updated-skill\ndescription: Initial.\n---\n\n# Initial\n",
            encoding="utf-8",
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["add", "skill", "--from", str(ext_skill_dir)]
            )
            args.func(args)
            source_file.write_text(
                "---\nname: cli-updated-skill\ndescription: Updated.\n---\n\n# Updated\n",
                encoding="utf-8",
            )
            args = AIKITO_CLI.build_parser().parse_args(
                ["add", "skill", "--from", str(ext_skill_dir), "--force"]
            )
            args.func(args)

        canonical_file = self.aikito_dir / "skills" / "cli-updated-skill" / "SKILL.md"
        self.assertIn("# Updated", canonical_file.read_text(encoding="utf-8"))

    def test_add_subagent_cli(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "subagent",
                    "cli-subagent",
                    "--description",
                    "CLI Subagent desc",
                    "--agents",
                    "codex,claude-code",
                ]
            )
            args.func(args)

        self.assertTrue((self.aikito_dir / "subagents" / "cli-subagent.md").is_file())
        self.assertIn(
            "[SUCCESS] Added subagent 'cli-subagent'.", mock_stdout.getvalue()
        )

    def test_add_subagent_cli_with_from_sync_and_force(self) -> None:
        codex_agents_dir = self.home / ".codex" / "agents"
        codex_agents_dir.mkdir(parents=True)

        prompt_file = self.home / "cli-imported.md"
        prompt_file.write_text(
            "---\n"
            "name: cli-imported\n"
            "description: CLI imported subagent\n"
            'agents: ["codex"]\n'
            "---\n"
            "# Imported Agent\n\nPrompt instructions here.\n",
            encoding="utf-8",
        )

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "subagent",
                    "--from",
                    str(prompt_file),
                    "--sync",
                ]
            )
            args.func(args)

        self.assertTrue((self.aikito_dir / "subagents" / "cli-imported.md").is_file())
        self.assertTrue((codex_agents_dir / "cli-imported.toml").is_file())
        self.assertIn(
            "[SUCCESS] Added subagent 'cli-imported'.", mock_stdout.getvalue()
        )

        # Test overwrite with --force
        prompt_file.write_text(
            "---\n"
            "description: Updated CLI imported subagent\n"
            "---\n"
            "# Updated Imported Agent\n\nUpdated instructions.\n",
            encoding="utf-8",
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout2,
        ):
            args2 = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "subagents",
                    "cli-imported",
                    "--from",
                    str(prompt_file),
                    "--force",
                ]
            )
            args2.func(args2)

        self.assertIn(
            "[SUCCESS] Updated subagent 'cli-imported'.", mock_stdout2.getvalue()
        )
        content = (self.aikito_dir / "subagents" / "cli-imported.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Updated instructions.", content)

    def test_add_mcp_cli(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "mcp",
                    "cli-mcp",
                    "--url",
                    "https://example.com/mcp",
                    "--agents",
                    "agy,codex",
                ]
            )
            args.func(args)

        self.assertTrue((self.aikito_dir / "mcps" / "cli-mcp.toml").is_file())
        self.assertIn("[SUCCESS] Added MCP server 'cli-mcp'.", mock_stdout.getvalue())

    def test_add_mcp_cli_from_url_and_sync(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch("aikito.mcp.build_mcp_plan", return_value=None),
            patch("aikito.mcp.sync_mcp_configs", return_value=True) as mock_sync,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "mcp",
                    "cli-remote",
                    "--from",
                    "https://example.com/remote-mcp",
                    "--sync",
                ]
            )
            args.func(args)

        self.assertTrue((self.aikito_dir / "mcps" / "cli-remote.toml").is_file())
        self.assertIn(
            "[SUCCESS] Added MCP server 'cli-remote'.", mock_stdout.getvalue()
        )
        self.assertTrue(mock_sync.called)

    def test_add_mcp_cli_from_json_and_force(self) -> None:
        cfg = self.home / "cli-server.json"
        cfg.write_text('{"url": "https://init.example.com"}', encoding="utf-8")
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        (self.aikito_dir / "mcps" / "cli-server.toml").write_text(
            'transport = "remote"\nurl = "https://old.example.com"\nagents = ["codex"]\n',
            encoding="utf-8",
        )

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                [
                    "add",
                    "mcp",
                    "--from",
                    str(cfg),
                    "--force",
                ]
            )
            args.func(args)

        content = (self.aikito_dir / "mcps" / "cli-server.toml").read_text(
            encoding="utf-8"
        )
        self.assertIn("https://init.example.com", content)
        self.assertIn("[UPDATE FILE]", mock_stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
