import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aikito import cli as AIKITO_CLI
from aikito import cli_show as AIKITO_SHOW
from aikito.diff_model import DriftDiff

ROOT = Path(__file__).resolve().parents[1]


class CwdInteractionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.home = self.root / "home"
        self.aikito_dir.mkdir(parents=True)
        self.home.mkdir(parents=True)
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)
        (self.aikito_dir / "global").mkdir(parents=True)
        (self.aikito_dir / "global" / "AGENTS.md").write_text(
            "# Global\n", encoding="utf-8"
        )

        self.project_path = self.root / "code" / "myproject"
        self.project_path.mkdir(parents=True)
        self.proj_dir = self.aikito_dir / "projects" / "myproject"
        self.proj_dir.mkdir(parents=True)
        (self.proj_dir / "agent.toml").write_text(
            f'name = "myproject"\npath = "{self.project_path.as_posix()}"\n',
            encoding="utf-8",
        )
        (self.proj_dir / "AGENTS.md").write_text("# My Project\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sync_project_cwd_detection(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["sync", "project"])

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_CLI, "sync_project_by_name", return_value=True
            ) as mock_sync,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args.func(args)

        mock_sync.assert_called_once_with(
            self.aikito_dir,
            self.home,
            "myproject",
            project_path=None,
            dry_run=False,
            force=False,
        )
        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )

    def test_sync_project_outside_project_fails(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["sync", "project"])
        unrelated = self.root / "unrelated"
        unrelated.mkdir(parents=True)

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=unrelated),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as ctx,
        ):
            args.func(args)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn(
            "Current directory is not inside a registered project",
            mock_stderr.getvalue(),
        )
        self.assertIn("Please specify a project name", mock_stderr.getvalue())

    def test_edit_instructions_cwd_detection(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["edit", "instructions"])

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(AIKITO_CLI, "open_in_editor") as mock_open,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args.func(args)

        mock_open.assert_called_once_with(self.proj_dir / "AGENTS.md")
        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )

    def test_edit_instructions_outside_project_falls_back_to_global(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["edit", "instructions"])
        unrelated = self.root / "unrelated"
        unrelated.mkdir(parents=True)

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=unrelated),
            patch.object(AIKITO_CLI, "open_in_editor") as mock_open,
        ):
            args.func(args)

        mock_open.assert_called_once_with(self.aikito_dir / "global" / "AGENTS.md")

    def test_show_project_cwd_detection(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # In project, 'show project' -> detail
        args_single = parser.parse_args(["show", "project"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_SHOW, "render_project_detail", return_value="DETAIL"
            ) as mock_detail,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_single.func(args_single)

        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )
        mock_detail.assert_called_once()

        # In project, 'show projects' -> table
        args_plural = parser.parse_args(["show", "projects"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_SHOW, "render_projects_table", return_value="TABLE"
            ) as mock_table,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_plural.func(args_plural)

        mock_table.assert_called_once()

    def test_diff_cwd_scoping(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # Naked diff inside project does NOT scope to project (shows global index)
        args = parser.parse_args(["diff"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=[]
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args.func(args)

        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter=None
        )
        self.assertNotIn("[aikito] Target project:", mock_stdout.getvalue())
        self.assertIn("No drift detected.", mock_stdout.getvalue())

        # diff project inside project without project name scopes from cwd
        args_proj = parser.parse_args(["diff", "project"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=[]
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_proj.func(args_proj)

        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter="myproject", kind="project_skill"
        )
        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )

        # diff project with explicit project name
        args_explicit = parser.parse_args(["diff", "project", "myproject"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.root),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=[]
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_explicit.func(args_explicit)

        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter="myproject", kind="project_skill"
        )

        # With --all inside project
        args_all = parser.parse_args(["diff", "--all"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=[]
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_all.func(args_all)

        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter=None
        )

    def test_diff_drilldown_options(self) -> None:
        parser = AIKITO_CLI.build_parser()

        dummy_diffs = [
            DriftDiff(
                kind="project_skill",
                name="formatter",
                project="demo",
                file="SKILL.md",
                diff="-old\n+new",
            ),
            DriftDiff(
                kind="mcp",
                name="github",
                agent="codex",
                diff="-old_mcp\n+new_mcp",
            ),
            DriftDiff(
                kind="subagent",
                name="reviewer",
                agent="claude",
                diff="-old_sub\n+new_sub",
            ),
        ]

        # 1. diff project demo formatter
        args_skill = parser.parse_args(["diff", "project", "demo", "formatter"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_skill.func(args_skill)

        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter="demo", kind="project_skill"
        )
        self.assertIn(
            "[Project demo/skill formatter — SKILL.md]", mock_stdout.getvalue()
        )

        # 2. diff project demo formatter SKILL.md
        args_file = parser.parse_args(
            ["diff", "project", "demo", "formatter", "SKILL.md"]
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_file.func(args_file)

        self.assertIn(
            "[Project demo/skill formatter — SKILL.md]", mock_stdout.getvalue()
        )

        # 3. diff mcp codex github (and flexible slash / single-arg variations)
        for mcp_cmd in (
            ["diff", "mcp", "codex", "github"],
            ["diff", "mcp", "codex/github"],
            ["diff", "mcp", "codex"],
            ["diff", "mcp", "github"],
            ["diff", "mcp"],
        ):
            with self.subTest(mcp_cmd=mcp_cmd):
                args_mcp = parser.parse_args(mcp_cmd)
                with (
                    patch.object(
                        AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir
                    ),
                    patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
                    patch.object(
                        AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs
                    ),
                    patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
                ):
                    args_mcp.func(args_mcp)
                self.assertIn("[MCP codex/github]", mock_stdout.getvalue())

        # 4. diff subagent claude reviewer (and flexible slash / single-arg variations)
        for sub_cmd in (
            ["diff", "subagent", "claude", "reviewer"],
            ["diff", "subagent", "claude/reviewer"],
            ["diff", "subagent", "claude"],
            ["diff", "subagent", "reviewer"],
            ["diff", "subagent"],
        ):
            with self.subTest(sub_cmd=sub_cmd):
                args_sub = parser.parse_args(sub_cmd)
                with (
                    patch.object(
                        AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir
                    ),
                    patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
                    patch.object(
                        AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs
                    ),
                    patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
                ):
                    args_sub.func(args_sub)
                self.assertIn("[Subagent claude/reviewer]", mock_stdout.getvalue())

        # 4b. diff project demo/formatter (slash notation)
        args_proj_slash = parser.parse_args(["diff", "project", "demo/formatter"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_proj_slash.func(args_proj_slash)
        self.assertIn(
            "[Project demo/skill formatter — SKILL.md]", mock_stdout.getvalue()
        )

        # 4c. diff project demo/ (trailing slash stripped)
        args_proj_trailing = parser.parse_args(["diff", "project", "demo/"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs
            ) as mock_diffs,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_proj_trailing.func(args_proj_trailing)
        mock_diffs.assert_called_once_with(
            self.aikito_dir, self.home, project_filter="demo", kind="project_skill"
        )

        # 4d. conflicting arguments: slash notation with extra positional arg
        args_proj_conf = parser.parse_args(
            ["diff", "project", "demo/formatter", "other"]
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            with self.assertRaises(SystemExit) as cm:
                args_proj_conf.func(args_proj_conf)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("Conflicting arguments", mock_stderr.getvalue())

        args_mcp_conf = parser.parse_args(["diff", "mcp", "codex/github", "other"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI, "collect_drift_diffs", return_value=dummy_diffs),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            with self.assertRaises(SystemExit) as cm:
                args_mcp_conf.func(args_mcp_conf)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("Conflicting arguments", mock_stderr.getvalue())

        # 5. diff project without project name outside of project directory exits 1
        args_proj_no_cwd = parser.parse_args(["diff", "project"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.root),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            with self.assertRaises(SystemExit) as cm:
                args_proj_no_cwd.func(args_proj_no_cwd)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("No project specified", mock_stderr.getvalue())

    def test_show_memory_cwd_scoping(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # In project without --all
        args = parser.parse_args(["show", "memory"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_SHOW, "collect_memory_notes_rows", return_value=[]
            ) as mock_collect,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args.func(args)

        mock_collect.assert_called_once_with(
            aikito_dir=self.aikito_dir,
            home=self.home,
            project="myproject",
            include_global=True,
        )
        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )

        # In project with --all
        args_all = parser.parse_args(["show", "memory", "--all"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(
                AIKITO_SHOW, "collect_memory_notes_rows", return_value=[]
            ) as mock_collect,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_all.func(args_all)

        mock_collect.assert_called_once_with(
            aikito_dir=self.aikito_dir,
            home=self.home,
            project=None,
            include_global=False,
        )

    def test_add_skill_cwd_and_flags(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # In project without --project or --global -> defaults to current project
        args = parser.parse_args(["add", "skill", "test-skill"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(AIKITO_CLI, "add_skill", return_value=True) as mock_add,
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args.func(args)

        mock_add.assert_called_once_with(
            aikito_dir=self.aikito_dir,
            home=self.home,
            name="test-skill",
            description=None,
            projects=["myproject"],
            from_source=None,
            sync=False,
            force=False,
        )
        self.assertIn(
            "[aikito] Target project: 'myproject' (detected from cwd)",
            mock_stdout.getvalue(),
        )

        # In project with --global -> projects is None
        args_global = parser.parse_args(["add", "skill", "test-skill", "--global"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch.object(AIKITO_CLI, "add_skill", return_value=True) as mock_add,
        ):
            args_global.func(args_global)

        mock_add.assert_called_once_with(
            aikito_dir=self.aikito_dir,
            home=self.home,
            name="test-skill",
            description=None,
            projects=None,
            from_source=None,
            sync=False,
            force=False,
        )

        # Both --project and --global -> exits 1
        args_conflict = parser.parse_args(
            ["add", "skill", "test-skill", "--project", "foo", "--global"]
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as ctx,
        ):
            args_conflict.func(args_conflict)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn(
            "Cannot specify both --project and --global", mock_stderr.getvalue()
        )

    def test_memory_target_resolution_and_conflict(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # Create global note and project note with same name
        global_note = self.aikito_dir / "memory" / "notes" / "deploy-guide.md"
        global_note.write_text("# Global Deploy\n", encoding="utf-8")

        proj_mem = self.proj_dir / "memory" / "notes"
        proj_mem.mkdir(parents=True)
        proj_note = proj_mem / "deploy-guide.md"
        proj_note.write_text("# Proj Deploy\n", encoding="utf-8")

        # Create unique project note
        unique_note = proj_mem / "architecture-rules.md"
        unique_note.write_text("# Arch Rules\n", encoding="utf-8")

        # 1. Ambiguous target without scope inside project directory -> conflict reported, exits 1
        args_conflict = parser.parse_args(["show", "memory", "deploy-guide"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as ctx,
        ):
            args_conflict.func(args_conflict)

        self.assertEqual(ctx.exception.code, 1)
        self.assertIn(
            "[CONFLICT] Multiple memory notes match 'deploy-guide'",
            mock_stderr.getvalue(),
        )

        # 2. Unique target in project directory -> successfully shows project note
        args_unique = parser.parse_args(["show", "memory", "architecture-rules"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_unique.func(args_unique)

        self.assertIn("# Arch Rules", mock_stdout.getvalue())

        # 3. Explicit scope overrides ambiguity
        args_explicit = parser.parse_args(["show", "memory", "global/deploy-guide"])
        with (
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
            patch.object(AIKITO_CLI.Path, "home", return_value=self.home),
            patch.object(AIKITO_CLI.Path, "cwd", return_value=self.project_path),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args_explicit.func(args_explicit)

        self.assertIn("# Global Deploy", mock_stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
