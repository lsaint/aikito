import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from layout_helpers import write_agents

from aikito import cli as AIKITO_CLI
from aikito import cli_show as AIKITO_SHOW
from aikito.cli_parser import (
    REMOTE_COMMAND_GROUPS,
    TOP_LEVEL_COMMAND_GROUPS,
    AikitoArgumentParser,
)
from aikito.compat import resolve_symlink_target
from aikito.completion_schema import extract_cli_schema

ROOT = Path(__file__).resolve().parents[1]


class MissingTemplatesStartupTest(unittest.TestCase):
    def test_version_does_not_require_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install_root = Path(tmp) / "install"
            shutil.copytree(ROOT / "src", install_root / "src")

            env = os.environ.copy()
            env["PYTHONPATH"] = str(install_root / "src")
            result = subprocess.run(
                [sys.executable, "-m", "aikito", "--version"],
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"aikito {AIKITO_CLI.__version__}", result.stdout)
        self.assertNotIn("Traceback", result.stderr)


class WorkspaceInitGuidanceTest(unittest.TestCase):
    def _run_init(self, root: Path, workspace: Path) -> str:
        args = AIKITO_CLI.build_parser().parse_args(
            ["init", "workspace", str(workspace)]
        )
        output = io.StringIO()
        with (
            patch.object(AIKITO_CLI.Path, "home", return_value=root),
            patch.dict(
                os.environ,
                {
                    "APPDATA": str(root / "AppData" / "Roaming"),
                    "XDG_CONFIG_HOME": str(root / ".config"),
                },
            ),
            patch("aikito.templating.shutil.which", return_value=None),
            patch("aikito.agents.shutil.which", return_value=None),
            patch("sys.stdout", output),
        ):
            args.func(args)
        return output.getvalue()

    def test_init_without_agents_has_no_sync_instruction(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            rendered = self._run_init(root, root / "workspace")

        self.assertIn("No supported Agents detected", rendered)
        self.assertNotIn("aikito sync --dry-run", rendered)
        self.assertNotIn("aikito adopt", rendered)

    def test_init_with_installed_agent_points_to_safe_sync(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / ".codex").mkdir()
            rendered = self._run_init(root, root / "workspace")

        self.assertIn("Run 'aikito sync'", rendered)
        self.assertIn("checks the complete plan", rendered)
        self.assertNotIn("aikito adopt", rendered)

    def test_init_with_adoptable_config_points_to_safe_adopt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            codex_dir = root / ".codex"
            codex_dir.mkdir()
            (codex_dir / "AGENTS.md").write_text(
                "Existing instructions\n", encoding="utf-8"
            )
            rendered = self._run_init(root, root / "workspace")

        self.assertIn("Run 'aikito adopt'", rendered)
        self.assertIn("checks the complete import plan", rendered)
        self.assertNotIn("aikito sync --dry-run", rendered)

    def test_connect_existing_workspace_points_to_doctor(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            self._run_init(root, workspace)
            rendered = self._run_init(root, workspace)

        self.assertIn("[CONNECTED]", rendered)
        self.assertIn("Run 'aikito doctor'", rendered)
        self.assertNotIn("aikito sync --dry-run", rendered)

    def test_init_reports_missing_templates_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            install_root = Path(tmp) / "install"
            workspace = Path(tmp) / "workspace"
            shutil.copytree(ROOT / "src", install_root / "src")
            shutil.rmtree(install_root / "src" / "aikito" / "templates")

            env = os.environ.copy()
            env["PYTHONPATH"] = str(install_root / "src")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "aikito",
                    "init",
                    "workspace",
                    str(workspace),
                ],
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Aikito templates directory is missing", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class SyncSubcommandParserTest(unittest.TestCase):
    def test_diff_command(self) -> None:
        parser = AIKITO_CLI.build_parser()

        args = parser.parse_args(["diff"])

        self.assertEqual(args.command, "diff")
        self.assertEqual(args.func, AIKITO_CLI.cmd_diff)

        # diff mcp variations
        args_mcp = parser.parse_args(["diff", "mcp"])
        self.assertEqual(args_mcp.diff_target, "mcp")
        self.assertIsNone(args_mcp.agent)
        self.assertIsNone(args_mcp.server)

        args_mcp = parser.parse_args(["diff", "mcp", "agy"])
        self.assertEqual(args_mcp.agent, "agy")
        self.assertIsNone(args_mcp.server)

        args_mcp = parser.parse_args(["diff", "mcp", "agy/atlassian-rovo"])
        self.assertEqual(args_mcp.agent, "agy/atlassian-rovo")
        self.assertIsNone(args_mcp.server)

        args_mcp = parser.parse_args(["diff", "mcp", "agy", "atlassian-rovo"])
        self.assertEqual(args_mcp.agent, "agy")
        self.assertEqual(args_mcp.server, "atlassian-rovo")

        # diff subagent variations
        args_sub = parser.parse_args(["diff", "subagent"])
        self.assertEqual(args_sub.diff_target, "subagent")
        self.assertIsNone(args_sub.agent)
        self.assertIsNone(args_sub.name)

        args_sub = parser.parse_args(["diff", "subagent", "claude"])
        self.assertEqual(args_sub.agent, "claude")
        self.assertIsNone(args_sub.name)

        args_sub = parser.parse_args(["diff", "subagent", "claude/reviewer"])
        self.assertEqual(args_sub.agent, "claude/reviewer")
        self.assertIsNone(args_sub.name)

        args_sub = parser.parse_args(["diff", "subagent", "claude", "reviewer"])
        self.assertEqual(args_sub.agent, "claude")
        self.assertEqual(args_sub.name, "reviewer")

    def test_sync_subcommands(self) -> None:
        parser = AIKITO_CLI.build_parser()

        # Global
        args = parser.parse_args(["sync", "global"])
        self.assertEqual(args.command, "sync")
        self.assertEqual(args.sync_target, "global")
        self.assertEqual(args.func, AIKITO_CLI.cmd_global_sync)

        # Project with path
        args = parser.parse_args(["sync", "project", "doxturbo", "~/com/doxturbo"])
        self.assertEqual(args.sync_target, "project")
        self.assertEqual(args.project_name, "doxturbo")
        self.assertEqual(args.project_path, "~/com/doxturbo")

        # Project without path
        args = parser.parse_args(["sync", "project", "doxturbo"])
        self.assertEqual(args.sync_target, "project")
        self.assertEqual(args.project_name, "doxturbo")
        self.assertIsNone(args.project_path)

        args = parser.parse_args(["sync", "project", "doxturbo", "--dry-run"])
        self.assertTrue(args.dry_run)

        # MCP
        args = parser.parse_args(["sync", "mcp", "--dry-run", "--force"])
        self.assertEqual(args.sync_target, "mcp")
        self.assertTrue(args.dry_run)
        self.assertTrue(args.force)

        # Subagents (and alias subagent)
        args = parser.parse_args(
            [
                "sync",
                "subagents",
                "--dry-run",
                "--prune",
                "--force",
                "claude-code/verifier",
            ]
        )
        self.assertEqual(args.sync_target, "subagents")
        self.assertTrue(args.dry_run)
        self.assertTrue(args.prune)
        self.assertEqual(args.force, ["claude-code/verifier"])

        # Bare sync (all-in-one)
        args_bare = parser.parse_args(["sync"])
        self.assertEqual(args_bare.command, "sync")
        self.assertIsNone(args_bare.sync_target)
        self.assertFalse(args_bare.dry_run)
        self.assertEqual(args_bare.func, AIKITO_CLI.cmd_sync_all)

        args_bare_dry = parser.parse_args(["sync", "--dry-run"])
        self.assertTrue(args_bare_dry.dry_run)
        self.assertEqual(args_bare_dry.func, AIKITO_CLI.cmd_sync_all)

        args_bare_verbose = parser.parse_args(["sync", "--dry-run", "--verbose"])
        self.assertTrue(args_bare_verbose.dry_run)
        self.assertTrue(args_bare_verbose.verbose)

        args_prefix_dry = parser.parse_args(["sync", "--dry-run", "global"])
        self.assertTrue(args_prefix_dry.dry_run)
        self.assertEqual(args_prefix_dry.func, AIKITO_CLI.cmd_global_sync)

        args_alias = parser.parse_args(["sync", "subagent"])
        self.assertEqual(args_alias.sync_target, "subagent")
        self.assertEqual(args_alias.func, AIKITO_CLI.cmd_subagent_sync)


class SyncAllExecutionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.home = self.root / "home"
        self.aikito_dir.mkdir()
        self.home.mkdir()

        write_agents(self.aikito_dir, "[agents]\n")
        (self.aikito_dir / "skills.toml").write_text("skills = []\n", encoding="utf-8")
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)
        (self.aikito_dir / "global").mkdir()
        (self.aikito_dir / "global" / "AGENTS.md").write_text(
            "# Global\n", encoding="utf-8"
        )
        (self.aikito_dir / "skills").mkdir()
        (self.aikito_dir / "projects").mkdir()
        (self.aikito_dir / "mcps").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cmd_sync_all_executes_cleanly_on_offline_workspace(self) -> None:
        proj = self.aikito_dir / "projects" / "p1"
        proj.mkdir()
        (proj / "agent.toml").write_text(
            '[paths]\nmac = "~/nonexistent_mac"\n', encoding="utf-8"
        )
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.home / ".agents"
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync", "--dry-run"])
            args.func(args)
            output = mock_stdout.getvalue()
            self.assertIn("Sync plan", output)
            self.assertIn("Offline:   1", output)
            self.assertIn("Safe to apply", output)
            self.assertNotIn("offline on this host", output)

    def test_cmd_sync_all_verbose_includes_item_details(self) -> None:
        proj = self.aikito_dir / "projects" / "p1"
        proj.mkdir()
        (proj / "agent.toml").write_text(
            '[paths]\nmac = "~/nonexistent_mac"\n', encoding="utf-8"
        )
        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.home / ".agents"
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["sync", "--dry-run", "--verbose"]
            )
            args.func(args)

        output = mock_stdout.getvalue()
        self.assertIn("Details", output)
        self.assertIn("offline on this host", output)

    def test_cmd_sync_all_does_not_apply_a_blocked_plan(self) -> None:
        from unittest.mock import Mock

        from aikito.diagnostics import Finding
        from aikito.workspace.sync import WorkspaceSyncPlan

        calls: list[bool] = []

        def run_sync(
            _aikito_dir: Path, _home: Path, *, dry_run: bool, **_kwargs: Any
        ) -> bool:
            calls.append(dry_run)
            return False

        blocked_plan = WorkspaceSyncPlan(
            workspace_root=self.aikito_dir,
            home=self.home,
            global_plan=Mock(
                can_apply=False,
                bundled_refresh_plan=None,
                skill_plan=None,
                instruction_plan=None,
                findings=(),
                error_message=None,
            ),
            subagent_plan=None,
            mcp_plan=None,
            project_entries=(),
            findings=(Finding(status="conflict", message="unmanaged target"),),
            can_apply=False,
        )

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch("sys.stderr", new_callable=io.StringIO),
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "build_workspace_sync_plan", return_value=blocked_plan
            ),
            patch.object(
                AIKITO_CLI, "execute_workspace_sync_plan", side_effect=run_sync
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync"])
            with self.assertRaises(SystemExit) as raised:
                args.func(args)

        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(calls, [])
        self.assertIn("Blocked; no changes were made", mock_stdout.getvalue())

    def test_cmd_sync_all_project_conflict_prevents_global_writes(self) -> None:
        project_path = self.root / "project-code"
        project_path.mkdir()
        (project_path / "AGENTS.md").write_text(
            "# Unmanaged instructions\n", encoding="utf-8"
        )
        project_dir = self.aikito_dir / "projects" / "p1"
        project_dir.mkdir()
        (project_dir / "AGENTS.md").write_text(
            "# Canonical instructions\n", encoding="utf-8"
        )
        (project_dir / "agent.toml").write_text(
            f'name = "p1"\npath = "{project_path.as_posix()}"\n',
            encoding="utf-8",
        )
        (self.home / ".codex").mkdir()
        write_agents(
            self.aikito_dir,
            """
[agents.codex]
display_name = "Codex"
instruction_path = ".codex/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".agents/skills"
""".lstrip(),
        )

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch("sys.stderr", new_callable=io.StringIO),
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.home / ".agents"
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync"])
            with self.assertRaises(SystemExit) as raised:
                args.func(args)

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Unmanaged project instructions", mock_stdout.getvalue())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())

    def test_cmd_sync_all_preflights_before_apply(self) -> None:
        calls: list[bool] = []

        def run_sync(
            _plan: Any,
            _aikito_dir: Path,
            home: Path | None = None,
            *,
            dry_run: bool = False,
            **_kwargs: Any,
        ) -> Any:
            calls.append(dry_run)
            from aikito.workspace.sync import WorkspaceSyncExecutionResult

            return WorkspaceSyncExecutionResult(success=True)

        with (
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "execute_workspace_sync_plan", side_effect=run_sync
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync"])
            args.func(args)

        self.assertEqual(calls, [False])
        self.assertIn(
            "Full workspace sync completed successfully", mock_stdout.getvalue()
        )

    def test_cmd_sync_all_caches_subagent_and_mcp_plans_across_preview_and_apply(
        self,
    ) -> None:
        subagent_plan_calls = []
        mcp_plan_calls = []

        real_build_sub = AIKITO_CLI.build_subagent_plan
        real_build_mcp = AIKITO_CLI.build_mcp_plan

        def track_sub_plan(*args: Any, **kwargs: Any) -> Any:
            subagent_plan_calls.append(len(subagent_plan_calls))
            return real_build_sub(*args, **kwargs)

        def track_mcp_plan(*args: Any, **kwargs: Any) -> Any:
            mcp_plan_calls.append(len(mcp_plan_calls))
            return real_build_mcp(*args, **kwargs)

        with (
            patch("sys.stdout", new_callable=io.StringIO),
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(AIKITO_CLI, "build_subagent_plan", side_effect=track_sub_plan),
            patch.object(AIKITO_CLI, "build_mcp_plan", side_effect=track_mcp_plan),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync"])
            args.func(args)

        # Verified: build_subagent_plan and build_mcp_plan were called exactly once during preview, and cached during apply!
        self.assertEqual(len(subagent_plan_calls), 1)
        self.assertEqual(len(mcp_plan_calls), 1)

    def test_cmd_sync_all_propagates_internal_type_error(self) -> None:
        def raise_type_error(*_args: Any, **_kwargs: Any) -> bool:
            raise TypeError("Real internal type mismatch")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("pathlib.Path.home", return_value=self.home),
            patch.object(
                AIKITO_CLI, "execute_workspace_sync_plan", side_effect=raise_type_error
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync"])
            with self.assertRaises(TypeError) as ctx:
                args.func(args)
            self.assertIn("Real internal type mismatch", str(ctx.exception))


class MaintainMemoryParserTest(unittest.TestCase):
    def test_maintain_memory_defaults_to_current_project_and_codex(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["maintain", "memory"])

        self.assertEqual(args.maintain_target, "memory")
        self.assertEqual(args.target, ".")
        self.assertEqual(args.agent, "codex")
        self.assertEqual(args.func, AIKITO_CLI.cmd_maintain_memory)

    def test_maintain_memory_accepts_scope_and_agent(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["maintain", "memory", "global", "--agent", "custom"])

        self.assertEqual(args.target, "global")
        self.assertEqual(args.agent, "custom")


class ShowProjectParserTest(unittest.TestCase):
    def test_show_project_and_projects_alias(self) -> None:
        parser = AIKITO_CLI.build_parser()

        args = parser.parse_args(["show", "project", "demo"])
        self.assertEqual(args.show_target, "project")
        self.assertEqual(args.target, "demo")
        self.assertEqual(args.func, AIKITO_CLI.cmd_show_project)

        alias = parser.parse_args(["show", "projects"])
        self.assertEqual(alias.show_target, "projects")
        self.assertIsNone(alias.target)
        self.assertEqual(alias.func, AIKITO_CLI.cmd_show_project)


class ProjectSyncSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.workspace = self.root / "workspace"
        self.project = self.root / "project"
        self.project.mkdir()
        AIKITO_CLI.init_workspace(self.workspace, self.root)
        self.assertEqual(
            AIKITO_CLI.init_project(
                self.workspace, self.project, "example", home=self.root
            ),
            "example",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _run_sync(self, *extra_args: str) -> None:
        args = AIKITO_CLI.build_parser().parse_args(
            ["sync", "project", "example", str(self.project), *extra_args]
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.workspace),
            patch("pathlib.Path.home", return_value=self.root),
        ):
            args.func(args)

    def test_preserves_project_owned_unselected_skills(self) -> None:
        unmanaged = self.project / ".agents" / "skills" / "keep-me"
        unmanaged.mkdir(parents=True)
        (unmanaged / "data.txt").write_text("keep\n", encoding="utf-8")

        self._run_sync()

        self.assertEqual((unmanaged / "data.txt").read_text(encoding="utf-8"), "keep\n")

    def test_rejects_project_owned_skill_selected_by_aikito(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "skills = []", 'skills = ["example-skill"]'
            ),
            encoding="utf-8",
        )
        project_owned = self.project / ".agents" / "skills" / "example-skill"
        project_owned.mkdir(parents=True)
        (project_owned / "SKILL.md").write_text("project\n", encoding="utf-8")

        with self.assertRaises(SystemExit):
            self._run_sync()

        self.assertEqual(
            (project_owned / "SKILL.md").read_text(encoding="utf-8"), "project\n"
        )

    def test_dry_run_does_not_create_runtime_or_persist_path(self) -> None:
        runtime = self.project / ".agents"
        self.assertFalse(runtime.exists())
        config = self.workspace / "projects" / "example" / "agent.toml"
        original_config = config.read_text(encoding="utf-8")

        self._run_sync("--dry-run")

        self.assertFalse(runtime.exists())
        self.assertEqual(config.read_text(encoding="utf-8"), original_config)

    def test_project_sync_ignores_legacy_memory_index(self) -> None:
        memory = self.workspace / "projects" / "example" / "memory"
        note = memory / "notes" / "legacy.md"
        note.write_text("# Legacy\n", encoding="utf-8")
        index_file = memory / "index.md"
        original_index = "## Decisions\n- [[legacy|Legacy]]\n"
        index_file.write_text(original_index, encoding="utf-8")
        runtime_index = self.project / ".agents" / "memory" / "index.md"
        runtime_index.parent.mkdir(parents=True)
        runtime_index.symlink_to(index_file)

        self._run_sync()

        self.assertNotIn("category:", note.read_text(encoding="utf-8"))
        self.assertEqual(index_file.read_text(encoding="utf-8"), original_index)
        self.assertFalse(runtime_index.exists())
        self.assertTrue((self.project / ".agents" / "memory" / "notes").is_symlink())

    def test_project_sync_accepts_note_without_category(self) -> None:
        memory = self.workspace / "projects" / "example" / "memory"
        note = memory / "notes" / "bad.md"
        note.write_text("# Bad\n", encoding="utf-8")
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self._run_sync()

        self.assertNotIn("category:", note.read_text(encoding="utf-8"))
        self.assertEqual(stderr.getvalue(), "")

    def test_copy_mode_refuses_drift_unless_forced(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8")
            .replace('sync_mode = "link"', 'sync_mode = "copy"')
            .replace("skills = []", 'skills = ["example-skill"]'),
            encoding="utf-8",
        )
        self._run_sync()
        runtime_file = (
            self.project / ".agents" / "skills" / "example-skill" / "SKILL.md"
        )
        runtime_file.write_text("collaborator change\n", encoding="utf-8")

        with self.assertRaises(SystemExit):
            self._run_sync()
        self.assertEqual(
            runtime_file.read_text(encoding="utf-8"), "collaborator change\n"
        )

        self._run_sync("--force")
        self.assertEqual(runtime_file.read_text(encoding="utf-8"), "canonical\n")

    def test_deselected_managed_link_is_cleaned_and_previewed(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "skills = []", 'skills = ["example-skill"]'
            ),
            encoding="utf-8",
        )
        self._run_sync()
        runtime = self.project / ".agents" / "skills" / "example-skill"
        self.assertTrue(runtime.is_symlink())
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                'skills = ["example-skill"]', "skills = []"
            ),
            encoding="utf-8",
        )

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync("--dry-run")
        self.assertTrue(runtime.is_symlink())
        self.assertIn("[DRY RUN CLEANUP]", stdout.getvalue())

        self._run_sync()
        self.assertFalse(runtime.exists())

    def test_deselected_unmodified_copy_is_preserved_as_project_owned(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8")
            .replace('sync_mode = "link"', 'sync_mode = "copy"')
            .replace("skills = []", 'skills = ["example-skill"]'),
            encoding="utf-8",
        )
        self._run_sync()
        runtime = self.project / ".agents" / "skills" / "example-skill"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                'skills = ["example-skill"]', "skills = []"
            ),
            encoding="utf-8",
        )

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync()
        self.assertTrue(runtime.is_dir())
        self.assertIn("[INFO] Preserving project-owned skill:", stdout.getvalue())

    def test_deselected_managed_broken_link_is_cleaned_and_previewed(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "skills = []", 'skills = ["example-skill"]'
            ),
            encoding="utf-8",
        )
        self._run_sync()
        runtime = self.project / ".agents" / "skills" / "example-skill"
        self.assertTrue(runtime.is_symlink())

        # Remove canonical skill to make it a broken symlink
        shutil.rmtree(canonical)
        self.assertTrue(runtime.is_symlink())
        self.assertFalse(runtime.exists())

        # Deselect the skill
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                'skills = ["example-skill"]', "skills = []"
            ),
            encoding="utf-8",
        )

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync("--dry-run")
        self.assertTrue(runtime.is_symlink())
        self.assertIn("[DRY RUN CLEANUP]", stdout.getvalue())

        self._run_sync()
        self.assertFalse(runtime.is_symlink())

    def test_deselected_external_symlink_is_preserved_as_project_owned(self) -> None:
        external_skill = self.root / "external-skill"
        external_skill.mkdir()
        (external_skill / "SKILL.md").write_text("external\n", encoding="utf-8")
        runtime = self.project / ".agents" / "skills" / "external-skill"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.symlink_to(external_skill)

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync()
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.resolve(), external_skill.resolve())
        self.assertIn("[INFO] Preserving project-owned skill:", stdout.getvalue())

    def test_selected_external_symlink_reports_conflict_and_blocks_sync(self) -> None:
        canonical = self.workspace / "skills" / "example-skill"
        canonical.mkdir()
        (canonical / "SKILL.md").write_text("canonical\n", encoding="utf-8")
        config = self.workspace / "projects" / "example" / "agent.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "skills = []", 'skills = ["example-skill"]'
            ),
            encoding="utf-8",
        )
        external_dir = self.root / "external-dir"
        external_dir.mkdir()
        (external_dir / "SKILL.md").write_text("external\n", encoding="utf-8")
        runtime = self.project / ".agents" / "skills" / "example-skill"
        runtime.parent.mkdir(parents=True, exist_ok=True)
        runtime.symlink_to(external_dir)

        with self.assertRaises(SystemExit):
            self._run_sync()

        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.resolve(), external_dir.resolve())
        self.assertEqual(
            (external_dir / "SKILL.md").read_text(encoding="utf-8"), "external\n"
        )

    def test_deselected_internal_mismatched_symlink_preserved_by_exact_ownership_rule(
        self,
    ) -> None:
        # Document INV-OWN-03: exact canonical pointing tightening.
        # A symlink pointing to another skill (mismatched) is unmanaged and preserved upon deselection.
        canonical_a = self.workspace / "skills" / "skill-a"
        canonical_b = self.workspace / "skills" / "skill-b"
        canonical_a.mkdir(parents=True)
        canonical_b.mkdir(parents=True)
        (canonical_a / "SKILL.md").write_text("a\n", encoding="utf-8")
        (canonical_b / "SKILL.md").write_text("b\n", encoding="utf-8")

        # Runtime skill-a wrongly links to skill-b
        runtime_a = self.project / ".agents" / "skills" / "skill-a"
        runtime_a.parent.mkdir(parents=True, exist_ok=True)
        runtime_a.symlink_to(canonical_b)

        # skill-a is deselected (skills = [])
        self.assertTrue(runtime_a.is_symlink())
        self._run_sync()

        # Under tightened ownership (INV-OWN-03), it is preserved because it does not point to canonical_a
        self.assertTrue(runtime_a.is_symlink())
        self.assertEqual(resolve_symlink_target(runtime_a), canonical_b.resolve())


class GlobalSyncSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.workspace = self.root / "workspace"
        self.runtime = self.root / ".agents" / "skills"
        (self.workspace / "skills" / "stale").mkdir(parents=True)
        (self.workspace / "skills" / "stale" / "SKILL.md").write_text(
            "managed\n", encoding="utf-8"
        )
        (self.workspace / "global").mkdir()
        (self.workspace / "global" / "AGENTS.md").write_text("", encoding="utf-8")
        (self.workspace / "skills.toml").write_text("skills = []\n", encoding="utf-8")
        self.runtime.mkdir(parents=True)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def _run_sync(self, *extra_args: str) -> None:
        args = AIKITO_CLI.build_parser().parse_args(["sync", "global", *extra_args])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.workspace),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.root / ".agents"
            ),
            patch.object(AIKITO_CLI, "load_agent_definitions", return_value={}),
            patch("pathlib.Path.home", return_value=self.root),
        ):
            args.func(args)

    def test_cleans_only_managed_stale_global_skills(self) -> None:
        stale = self.runtime / "stale"
        stale.symlink_to(self.workspace / "skills" / "stale")

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync("--dry-run")
        self.assertTrue(stale.is_symlink())
        self.assertIn("[DRY RUN CLEANUP]", stdout.getvalue())

        self._run_sync()
        self.assertFalse(stale.exists())

    def test_cleans_broken_owned_link_and_preserves_broken_external_link(self) -> None:
        owned = self.runtime / "missing-owned"
        owned.symlink_to(
            os.path.relpath(self.workspace / "skills" / owned.name, owned.parent),
            target_is_directory=True,
        )
        foreign = self.runtime / "missing-external"
        foreign.symlink_to(self.root / "other" / foreign.name, target_is_directory=True)

        self._run_sync("--dry-run")
        self.assertTrue(owned.is_symlink())
        self._run_sync()
        self.assertFalse(owned.is_symlink())
        self.assertTrue(foreign.is_symlink())

    def test_preserves_unmanaged_stale_global_skill(self) -> None:
        unmanaged = self.runtime / "unmanaged"
        unmanaged.mkdir()
        (unmanaged / "data.txt").write_text("keep\n", encoding="utf-8")

        self._run_sync("--dry-run")
        self._run_sync()
        self.assertEqual((unmanaged / "data.txt").read_text(encoding="utf-8"), "keep\n")

    def test_rejects_selected_global_skill_with_unmanaged_content(self) -> None:
        selected = self.runtime / "stale"
        selected.mkdir()
        (selected / "SKILL.md").write_text("local\n", encoding="utf-8")
        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )

        with self.assertRaises(SystemExit):
            self._run_sync()
        self.assertEqual((selected / "SKILL.md").read_text(encoding="utf-8"), "local\n")

    def test_sync_ignores_legacy_memory_index(self) -> None:
        notes = self.workspace / "memory" / "notes"
        notes.mkdir(parents=True)
        note = notes / "legacy.md"
        note.write_text("# Legacy\n", encoding="utf-8")
        (self.workspace / "memory" / "index.md").write_text(
            "## Decisions\n- [[legacy|Legacy]]\n", encoding="utf-8"
        )

        original_index = (self.workspace / "memory" / "index.md").read_text(
            encoding="utf-8"
        )
        self._run_sync()

        self.assertNotIn("category:", note.read_text(encoding="utf-8"))
        self.assertEqual(
            (self.workspace / "memory" / "index.md").read_text(encoding="utf-8"),
            original_index,
        )

    def test_sync_dry_run_ignores_legacy_memory_index(self) -> None:
        notes = self.workspace / "memory" / "notes"
        notes.mkdir(parents=True)
        note = notes / "legacy.md"
        note.write_text("# Legacy\n", encoding="utf-8")
        index_file = self.workspace / "memory" / "index.md"
        original_index = "## Decisions\n- [[legacy|Legacy]]\n"
        index_file.write_text(original_index, encoding="utf-8")

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync("--dry-run")

        self.assertNotIn("memory index", stdout.getvalue())
        self.assertNotIn("category:", note.read_text(encoding="utf-8"))
        self.assertEqual(index_file.read_text(encoding="utf-8"), original_index)

    def test_sync_accepts_note_without_category(self) -> None:
        notes = self.workspace / "memory" / "notes"
        notes.mkdir(parents=True)
        note = notes / "bad.md"
        note.write_text("# Bad\n", encoding="utf-8")

        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self._run_sync()

        self.assertNotIn("category:", note.read_text(encoding="utf-8"))
        self.assertEqual(stderr.getvalue(), "")

    def _snapshot_fs(self, root: Path) -> dict[str, tuple[str, int]]:
        snapshot: dict[str, tuple[str, int]] = {}
        for p in sorted(root.rglob("*")):
            rel = str(p.relative_to(root))
            if p.is_symlink():
                snapshot[rel] = ("link", len(os.readlink(p)))
            elif p.is_file():
                snapshot[rel] = ("file", p.stat().st_size)
            elif p.is_dir():
                snapshot[rel] = ("dir", 0)
        return snapshot

    def test_global_dry_run_zero_write_filesystem_snapshot(self) -> None:
        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )
        before = self._snapshot_fs(self.root)
        with patch("sys.stdout", new_callable=io.StringIO):
            self._run_sync("--dry-run")
        after = self._snapshot_fs(self.root)
        self.assertEqual(before, after)
        lock_file = self.root / ".aikito" / "state" / "project-skills" / "writer.lock"
        self.assertFalse(lock_file.exists())

    def test_phase4_idempotency_hard_assertions(self) -> None:
        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )
        self._run_sync()
        target_link = self.runtime / "stale"
        self.assertTrue(target_link.is_symlink())
        target_stat_before = target_link.lstat()
        readlink_before = os.readlink(target_link)

        # Under Phase 4 unified link model, repeat sync is strictly idempotent (NOOP):
        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self._run_sync()
            out = stdout.getvalue()

        self.assertTrue(target_link.is_symlink())
        target_stat_after = target_link.lstat()
        readlink_after = os.readlink(target_link)

        # Inode, mtime_ns, and raw readlink target must remain strictly identical
        self.assertEqual(readlink_before, readlink_after)
        self.assertEqual(target_stat_before.st_ino, target_stat_after.st_ino)
        self.assertEqual(target_stat_before.st_mtime_ns, target_stat_after.st_mtime_ns)
        # Ensure no recreation ([LINK] / [UNLINK]) was performed
        self.assertNotIn("[LINK]", out)
        self.assertNotIn("[UNLINK]", out)

    def test_legacy_top_level_container_migration_e2e(self) -> None:
        # Legacy container setup: .agents/skills is a symlink to workspace skills
        self.runtime.parent.mkdir(parents=True, exist_ok=True)
        if self.runtime.exists():
            shutil.rmtree(self.runtime)
        self.runtime.symlink_to(self.workspace / "skills")

        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )
        (self.workspace / "skills" / "stale").mkdir(parents=True, exist_ok=True)

        with (
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            self._run_sync()
            out = stdout.getvalue()
            err = stderr.getvalue()

        self.assertNotIn("[CONFLICT]", err)
        self.assertNotIn("aborted", err)
        self.assertIn("Replacing old top-level symlink at", out)
        self.assertIn("[LINK]", out)
        self.assertTrue(self.runtime.is_dir())
        self.assertFalse(self.runtime.is_symlink())
        stale_link = self.runtime / "stale"
        self.assertTrue(stale_link.is_symlink())
        self.assertEqual(
            stale_link.resolve(), (self.workspace / "skills" / "stale").resolve()
        )

    def test_bundled_skill_deleted_canonical_dry_run_and_real_consistency_e2e(
        self,
    ) -> None:
        # Configure a bundled skill in skills.toml and remove its canonical directory
        (self.workspace / "skills.toml").write_text(
            'skills = ["aikito"]\n', encoding="utf-8"
        )
        aikito_canonical = self.workspace / "skills" / "aikito"
        if aikito_canonical.exists():
            shutil.rmtree(aikito_canonical)
        self.assertFalse(aikito_canonical.exists())

        # Dry-run should succeed without conflict
        with (
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            self._run_sync("--dry-run")
            dry_err = stderr.getvalue()
            dry_out = stdout.getvalue()

        self.assertNotIn("[CONFLICT]", dry_err)
        self.assertNotIn("aborted", dry_err)
        self.assertIn("[DRY RUN LINK]", dry_out)

        # Real sync should refresh canonical and succeed
        with (
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            self._run_sync()
            real_err = stderr.getvalue()

        self.assertNotIn("[CONFLICT]", real_err)
        self.assertNotIn("aborted", real_err)
        self.assertTrue(aikito_canonical.is_dir())
        aikito_link = self.runtime / "aikito"
        self.assertTrue(aikito_link.is_symlink())
        self.assertEqual(aikito_link.resolve(), aikito_canonical.resolve())

    def test_result_segmentation_skills_succeed_instructions_fail(self) -> None:
        # Configure a valid skill
        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )
        (self.workspace / "skills" / "stale").mkdir(parents=True, exist_ok=True)

        # Remove global instruction source so instructions phase fails
        instr_source = self.workspace / "global" / "AGENTS.md"
        if instr_source.exists():
            instr_source.unlink()
        self.assertFalse(instr_source.exists())

        with (
            patch.object(AIKITO_CLI, "load_agent_definitions", return_value={}),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.root / ".agents"
            ),
        ):
            result = AIKITO_CLI.sync_global_resources(self.workspace, self.root)
        self.assertFalse(result.success)
        self.assertFalse(bool(result))
        self.assertFalse(result.instruction_success)
        # Skills phase must be successfully applied and not rolled back
        self.assertIsNotNone(result.skill_result)
        self.assertTrue(result.skill_result.success)
        stale_link = self.runtime / "stale"
        self.assertTrue(stale_link.is_symlink())
        self.assertEqual(
            stale_link.resolve(), (self.workspace / "skills" / "stale").resolve()
        )

    def test_cross_workspace_sync_global_conflict_cli(self) -> None:
        # WS A syncs 'stale' skill
        (self.workspace / "skills.toml").write_text(
            'skills = ["stale"]\n', encoding="utf-8"
        )
        (self.workspace / "skills" / "stale").mkdir(parents=True, exist_ok=True)
        self._run_sync()
        target_link = self.runtime / "stale"
        self.assertTrue(target_link.is_symlink())
        self.assertEqual(
            target_link.resolve(), (self.workspace / "skills" / "stale").resolve()
        )

        # Setup WS B
        ws_b = self.root / "ws_b"
        ws_b.mkdir()
        (ws_b / "skills" / "stale").mkdir(parents=True, exist_ok=True)
        (ws_b / "skills.toml").write_text('skills = ["stale"]\n', encoding="utf-8")
        (ws_b / "global").mkdir()
        (ws_b / "global" / "AGENTS.md").write_text("", encoding="utf-8")

        # WS B attempts to sync global against same runtime
        args = AIKITO_CLI.build_parser().parse_args(["sync", "global"])
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws_b),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.root / ".agents"
            ),
            patch.object(AIKITO_CLI, "load_agent_definitions", return_value={}),
            patch("pathlib.Path.home", return_value=self.root),
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as cm,
        ):
            args.func(args)

        self.assertEqual(cm.exception.code, 1)
        err = stderr.getvalue()
        self.assertIn("[CONFLICT]", err)
        self.assertIn(f"Target preserved: {target_link}", err)
        self.assertIn(
            "Other workspace or unmanaged skill symlink will not be overwritten automatically",
            err,
        )
        # Verify original target link from WS A was not touched
        self.assertEqual(
            target_link.resolve(), (self.workspace / "skills" / "stale").resolve()
        )

    def test_global_instruction_wrong_symlink_cli_output(self) -> None:
        from aikito.agents import Agent

        # Create global instructions source
        (self.workspace / "global").mkdir(parents=True, exist_ok=True)
        global_agents = self.workspace / "global" / "AGENTS.md"
        global_agents.write_text("# Global Instructions\n", encoding="utf-8")

        # Configure an agent pointing to a wrong/external symlink
        codex_dir = self.root / ".codex"
        codex_dir.mkdir(parents=True, exist_ok=True)
        wrong_symlink = codex_dir / "AGENTS.md"
        external_file = self.root / "external.md"
        external_file.write_text("external content\n", encoding="utf-8")
        wrong_symlink.symlink_to(external_file)

        fake_registry = {
            "codex": Agent(
                "codex",
                "Codex",
                instruction_path=wrong_symlink,
            )
        }

        with (
            patch.object(
                AIKITO_CLI, "load_agent_definitions", return_value=fake_registry
            ),
            patch.object(
                AIKITO_CLI, "get_agents_dir", return_value=self.root / ".agents"
            ),
            patch("pathlib.Path.home", return_value=self.root),
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
            self.assertRaises(SystemExit) as cm,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["sync", "global"])
            with patch.object(
                AIKITO_CLI, "get_aikito_dir", return_value=self.workspace
            ):
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        err = stderr.getvalue()
        # Verify CLI output renders op.reason directly and does not falsely claim "is not a symlink"
        self.assertIn("[CONFLICT] Codex instructions:", err)
        self.assertIn("Symbolic link points to unauthorized destination", err)
        self.assertNotIn("is not a symlink", err)
        # Verify the wrong symlink is preserved
        self.assertTrue(wrong_symlink.is_symlink())


class InitSubcommandParserTest(unittest.TestCase):
    def test_init_workspace_and_project_subcommands(self) -> None:
        parser = AIKITO_CLI.build_parser()

        workspace_args = parser.parse_args(["init", "workspace", "~/aikito"])
        self.assertEqual(workspace_args.init_target, "workspace")
        self.assertEqual(workspace_args.workspace_path, "~/aikito")
        self.assertEqual(workspace_args.func, AIKITO_CLI.cmd_init)

        project_args = parser.parse_args(["init", "project"])
        self.assertEqual(project_args.init_target, "project")
        self.assertIsNone(project_args.project_name)
        self.assertIsNone(project_args.project_path)
        self.assertIsNone(project_args.description)
        self.assertEqual(project_args.func, AIKITO_CLI.cmd_init_project)

        explicit_args = parser.parse_args(
            [
                "init",
                "project",
                "example",
                "~/code/example",
                "--description",
                "Example service",
            ]
        )
        self.assertEqual(explicit_args.project_name, "example")
        self.assertEqual(explicit_args.project_path, "~/code/example")
        self.assertEqual(explicit_args.description, "Example service")

    def test_legacy_init_syntax_is_rejected(self) -> None:
        parser = AIKITO_CLI.build_parser()

        with self.assertRaises(SystemExit):
            parser.parse_args(["init", "~/aikito"])

    def test_path_workspace_subcommand(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["path", "workspace"])

        self.assertEqual(args.path_target, "workspace")
        self.assertEqual(args.func, AIKITO_CLI.cmd_path_workspace)

    def test_init_project_command_creates_runtime_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = root / "example"
            project.mkdir()
            (root / ".codex").mkdir()
            (root / ".claude").mkdir()
            AIKITO_CLI.init_workspace(workspace, root)

            args = AIKITO_CLI.build_parser().parse_args(["init", "project"])
            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=workspace),
                patch.object(AIKITO_CLI.Path, "cwd", return_value=project),
                patch("pathlib.Path.home", return_value=root),
            ):
                args.func(args)
                args.func(args)

            canonical = workspace / "projects" / "example"
            runtime = project / ".agents"
            self.assertFalse((runtime / "AGENTS.md").exists())
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertFalse((project / ".claude" / "CLAUDE.md").exists())
            self.assertEqual(
                (runtime / "memory" / "notes").resolve(),
                (canonical / "memory" / "notes").resolve(),
            )

            (project / "AGENTS.md").symlink_to(canonical / "AGENTS.md")
            (project / ".claude").mkdir()
            (project / ".claude" / "CLAUDE.md").symlink_to(canonical / "AGENTS.md")
            sync_args = AIKITO_CLI.build_parser().parse_args(
                ["sync", "project", "example"]
            )
            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=workspace),
                patch("pathlib.Path.home", return_value=root),
            ):
                sync_args.func(sync_args)
            self.assertFalse((project / "AGENTS.md").exists())
            self.assertFalse((project / ".claude" / "CLAUDE.md").exists())

    def test_init_project_preserves_project_owned_instructions_when_canonical_empty(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = root / "example"
            project.mkdir()
            (project / "AGENTS.md").write_text("Keep me\n", encoding="utf-8")
            (root / ".codex").mkdir()
            AIKITO_CLI.init_workspace(workspace, root)

            args = AIKITO_CLI.build_parser().parse_args(["init", "project"])
            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=workspace),
                patch.object(AIKITO_CLI.Path, "cwd", return_value=project),
                patch("pathlib.Path.home", return_value=root),
            ):
                args.func(args)

            self.assertEqual(
                (project / "AGENTS.md").read_text(encoding="utf-8"),
                "Keep me\n",
            )

    def test_sync_project_uses_workspace_agents_not_project_agents_field(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = root / "example"
            project.mkdir()
            (root / ".claude").mkdir()
            with patch("aikito.init.shutil.which", return_value=None):
                AIKITO_CLI.init_workspace(workspace, root)
            claude_config = workspace / "agents" / "claude-code.toml"
            claude_config.write_text(
                claude_config.read_text(encoding="utf-8").replace(
                    'project_instruction_path = "AGENTS.md"',
                    'project_instruction_path = ".claude/CLAUDE.md"',
                ),
                encoding="utf-8",
            )
            AIKITO_CLI.init_project(workspace, project, "example", home=root)
            (workspace / "projects" / "example" / "AGENTS.md").write_text(
                "Project rules\n", encoding="utf-8"
            )
            config_path = workspace / "projects" / "example" / "agent.toml"
            config_path.write_text(
                config_path.read_text(encoding="utf-8") + 'agents = ["codex"]\n',
                encoding="utf-8",
            )

            args = AIKITO_CLI.build_parser().parse_args(["sync", "project", "example"])
            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=workspace),
                patch("pathlib.Path.home", return_value=root),
            ):
                args.func(args)

            self.assertFalse((project / "AGENTS.md").exists())
            self.assertTrue((project / ".claude" / "CLAUDE.md").is_symlink())


class AuthSubcommandParserTest(unittest.TestCase):
    def test_auth_mcp_subcommand(self) -> None:
        parser = AIKITO_CLI.build_parser()

        args = parser.parse_args(["auth", "mcp", "opencode", "atlassian-rovo"])
        self.assertEqual(args.command, "auth")
        self.assertEqual(args.auth_target, "mcp")
        self.assertEqual(args.agent, "opencode")
        self.assertEqual(args.server, "atlassian-rovo")
        self.assertEqual(args.func, AIKITO_CLI.cmd_mcp_auth)


class TestDoctorFixCli(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.tmp.name)
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)
        (self.aikito_dir / "memory" / "notes" / "bare.md").write_text(
            "# Bare Note Title\nBody", encoding="utf-8"
        )
        (self.aikito_dir / "memory" / "index.md").write_text(
            "- [[ghost-note|Ghost]]\n- [[bare]] — Some Description\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_doctor_fix_ignores_legacy_index(self) -> None:
        (self.aikito_dir / "memory" / "index.md").write_text(
            "- [[bare]] — Some Description\n", encoding="utf-8"
        )
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["doctor", "--fix", "--no-color"]
            )
            try:
                args.func(args)
            except SystemExit:
                pass

        self.assertNotIn("memory index", mock_stdout.getvalue())
        index_text = (self.aikito_dir / "memory" / "index.md").read_text(
            encoding="utf-8"
        )
        self.assertEqual(index_text, "- [[bare]] \u2014 Some Description\n")
        note_text = (self.aikito_dir / "memory" / "notes" / "bare.md").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("category:", note_text)

    def test_doctor_json_flag(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["doctor", "--json"])
            try:
                args.func(args)
            except SystemExit:
                pass

        data = json.loads(mock_stdout.getvalue())
        self.assertIn("sections", data)
        self.assertIn("fail_count", data)
        self.assertIn("warn_count", data)
        self.assertIn("fixes", data)
        self.assertNotIn("prune_blockers", data)
        first_finding = next(
            finding for section in data["sections"] for finding in section["findings"]
        )
        self.assertIn("code", first_finding)
        self.assertIn("resource", first_finding)
        self.assertIn("source", first_finding)
        self.assertIn("reason", first_finding)
        self.assertIn("actions", first_finding)

    def test_doctor_progress_shown_when_tty(self) -> None:
        mock_stdout = MagicMock()
        mock_stdout.isatty.return_value = True
        written_chunks = []
        mock_stdout.write.side_effect = written_chunks.append

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", mock_stdout),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["doctor", "--no-color"])
            try:
                args.func(args)
            except SystemExit:
                pass

        combined = "".join(written_chunks)
        self.assertIn("Checking Symlinks...", combined)
        self.assertIn("Checking Orphans...", combined)
        self.assertIn("Checking Configuration...", combined)

    def test_doctor_prune_flag_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            with patch("sys.stderr", new_callable=io.StringIO):
                AIKITO_CLI.build_parser().parse_args(["doctor", "--prune"])


class TestCliGlobalExceptionHandler(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace_patch = patch.object(
            AIKITO_CLI, "get_aikito_dir", return_value=Path("/test/workspace")
        )
        self.workspace_patch.start()

    def tearDown(self) -> None:
        self.workspace_patch.stop()

    def test_successful_command_passes_workspace_to_update_notifier(self) -> None:
        workspace = Path("/test/workspace")
        fake_parser = MagicMock()
        fake_args = MagicMock(command="status", debug=False)
        fake_parser.parse_args.return_value = fake_args

        with (
            patch.object(AIKITO_CLI, "build_parser", return_value=fake_parser),
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=workspace),
            patch.object(AIKITO_CLI, "check_and_notify_update") as mock_check,
        ):
            AIKITO_CLI.main()

        fake_args.func.assert_called_once_with(fake_args)
        mock_check.assert_called_once_with(
            aikito_dir=workspace,
            command="status",
            args=fake_args,
        )

    def test_status_missing_workspace_reports_clean_error_without_traceback(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_existent_workspace = Path(tmp) / "non_existent_workspace"
            env = os.environ.copy()
            env["AIKITO_DIR"] = str(non_existent_workspace)
            env["PYTHONPATH"] = str(ROOT / "src")

            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "aikito",
                    "status",
                ],
                capture_output=True,
                text=True,
                env=env,
                cwd=tmp,
            )

            self.assertEqual(result.returncode, 1)
            self.assertIn("[ERROR]", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertIn("Run 'aikito init workspace' to initialize.", result.stderr)

    def test_unexpected_error_without_debug_shows_clean_message_and_hint(self) -> None:
        with (
            patch.object(AIKITO_CLI, "build_parser") as mock_parser,
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            fake_parser = MagicMock()
            fake_args = MagicMock()
            fake_args.debug = False
            fake_args.func.side_effect = RuntimeError("Unexpected boom")
            fake_parser.parse_args.return_value = fake_args
            mock_parser.return_value = fake_parser

            with self.assertRaises(SystemExit) as ctx:
                AIKITO_CLI.main()

            self.assertEqual(ctx.exception.code, 1)
            err = mock_stderr.getvalue()
            self.assertIn("[ERROR] An unexpected error occurred: Unexpected boom", err)
            self.assertIn(
                "Hint: Run with AIKITO_DEBUG=1 to see the full traceback.", err
            )
            self.assertNotIn("Traceback", err)

    def test_unexpected_error_with_debug_raises_traceback(self) -> None:
        with patch.object(AIKITO_CLI, "build_parser") as mock_parser:
            fake_parser = MagicMock()
            fake_args = MagicMock()
            fake_args.debug = True
            fake_args.func.side_effect = RuntimeError("Unexpected boom")
            fake_parser.parse_args.return_value = fake_args
            mock_parser.return_value = fake_parser

            with self.assertRaises(RuntimeError):
                AIKITO_CLI.main()

    def test_keyboard_interrupt_exits_cleanly(self) -> None:
        with (
            patch.object(AIKITO_CLI, "build_parser") as mock_parser,
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            fake_parser = MagicMock()
            fake_args = MagicMock()
            fake_args.debug = False
            fake_args.func.side_effect = KeyboardInterrupt()
            fake_parser.parse_args.return_value = fake_args
            mock_parser.return_value = fake_parser

            with self.assertRaises(SystemExit) as ctx:
                AIKITO_CLI.main()

            self.assertEqual(ctx.exception.code, 130)
            err = mock_stderr.getvalue()
            self.assertIn("[INFO] Operation aborted by user.", err)

    def test_broken_pipe_exits_zero(self) -> None:
        with (
            patch.object(AIKITO_CLI, "build_parser") as mock_parser,
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            fake_parser = MagicMock()
            fake_args = MagicMock()
            fake_args.debug = False
            fake_args.func.side_effect = BrokenPipeError()
            fake_parser.parse_args.return_value = fake_args
            mock_parser.return_value = fake_parser

            with self.assertRaises(SystemExit) as ctx:
                AIKITO_CLI.main()

            self.assertEqual(ctx.exception.code, 0)


class ProjectSyncCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name).resolve()
        self.aikito_dir = self.root / "workspace"
        self.aikito_dir.mkdir()
        (self.aikito_dir / "skills" / "demo-skill").mkdir(parents=True)
        (self.aikito_dir / "skills" / "demo-skill" / "SKILL.md").write_text(
            "demo", encoding="utf-8"
        )
        write_agents(
            self.aikito_dir, '[agents.codex]\nproject_instruction_path = "AGENTS.md"\n'
        )
        self.proj_dir = self.aikito_dir / "projects" / "myproj"
        self.proj_dir.mkdir(parents=True)
        (self.proj_dir / "AGENTS.md").write_text("rules", encoding="utf-8")
        (self.proj_dir / "memory").mkdir(parents=True)

        self.p1 = (self.root / "repo1").resolve()
        self.p2 = (self.root / "repo2").resolve()
        self.p1.mkdir()
        self.p2.mkdir()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_sync_multi_active_paths_and_dry_run(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "myproj"\n'
            f'paths = ["{self.p1.as_posix()}", "{self.p2.as_posix()}"]\n'
            'skills = ["demo-skill"]\n',
            encoding="utf-8",
        )

        with (
            patch.dict(os.environ, {"AIKITO_DIR": str(self.aikito_dir)}),
            patch(
                "sys.argv",
                ["aikito", "sync", "project", "myproj", "--dry-run"],
            ),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            AIKITO_CLI.main()
            out = mock_stdout.getvalue()
            self.assertIn("across 2 active paths", out)
            self.assertFalse((self.p1 / ".agents").exists())
            self.assertFalse((self.p2 / ".agents").exists())

        with (
            patch.dict(os.environ, {"AIKITO_DIR": str(self.aikito_dir)}),
            patch("sys.argv", ["aikito", "sync", "project", "myproj"]),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            AIKITO_CLI.main()
            out = mock_stdout.getvalue()
            self.assertIn("across 2 active paths", out)
            skill1 = self.p1 / ".agents" / "skills" / "demo-skill"
            skill2 = self.p2 / ".agents" / "skills" / "demo-skill"
            self.assertTrue(skill1.is_symlink())
            self.assertTrue(skill2.is_symlink())

    def test_sync_all_offline_paths_fails(self) -> None:
        offline1 = self.root / "nonexistent1"
        offline2 = self.root / "nonexistent2"
        (self.proj_dir / "agent.toml").write_text(
            f'name = "myproj"\n'
            f'paths = ["{offline1.as_posix()}", "{offline2.as_posix()}"]\n',
            encoding="utf-8",
        )

        with (
            patch.dict(os.environ, {"AIKITO_DIR": str(self.aikito_dir)}),
            patch("sys.argv", ["aikito", "sync", "project", "myproj"]),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as ctx,
        ):
            AIKITO_CLI.main()

        self.assertEqual(ctx.exception.code, 1)
        err = mock_stderr.getvalue()
        self.assertIn("None of the configured paths for project 'myproj' exist", err)
        self.assertIn("nonexistent1", err)
        self.assertIn("nonexistent2", err)

    def test_sync_explicit_path_append_failure_aborts(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "myproj"\npath = "{self.p1.as_posix()}"\n',
            encoding="utf-8",
        )
        p3 = self.root / "repo3"
        p3.mkdir()

        with (
            patch.dict(os.environ, {"AIKITO_DIR": str(self.aikito_dir)}),
            patch(
                "aikito.project_sync.add_candidate_path",
                side_effect=ValueError("Corrupt TOML"),
            ),
            patch(
                "sys.argv",
                ["aikito", "sync", "project", "myproj", str(p3)],
            ),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            self.assertRaises(SystemExit) as ctx,
        ):
            AIKITO_CLI.main()

        self.assertEqual(ctx.exception.code, 1)
        err = mock_stderr.getvalue()
        self.assertIn("Failed to save codebase path", err)
        self.assertFalse((p3 / ".agents").exists())


class CliSubparserDescriptionTest(unittest.TestCase):
    def test_explicit_description_is_preserved(self) -> None:
        parser = AikitoArgumentParser(prog="test")
        subparsers = parser.add_subparsers(dest="cmd")
        sub = subparsers.add_parser(
            "foo",
            help="Short help",
            description="Custom explicit description",
        )
        with patch("sys.stdout", new_callable=io.StringIO) as mock_stdout:
            with self.assertRaises(SystemExit) as ctx:
                sub.parse_args(["--help"])
            self.assertEqual(ctx.exception.code, 0)
            output = mock_stdout.getvalue()
            self.assertIn("Custom explicit description", output)
            desc_pos = output.find("Custom explicit description")
            usage_pos = output.find("usage:")
            self.assertNotEqual(desc_pos, -1)
            self.assertNotEqual(usage_pos, -1)
            self.assertLess(desc_pos, usage_pos)


class CliGroupedHelpTest(unittest.TestCase):
    @staticmethod
    def _visible_subcommand_names(parser: argparse.ArgumentParser) -> list[str]:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                return [
                    sub.dest
                    for sub in action._get_subactions()
                    if sub.help != argparse.SUPPRESS
                ]
        return []

    def test_top_level_command_groups_cover_all_visible_commands(self) -> None:
        parser = AIKITO_CLI.build_parser()
        visible = self._visible_subcommand_names(parser)
        grouped = [name for _, names in TOP_LEVEL_COMMAND_GROUPS for name in names]

        self.assertEqual(
            len(grouped),
            len(set(grouped)),
            "Duplicate command in TOP_LEVEL_COMMAND_GROUPS",
        )
        self.assertEqual(set(grouped), set(visible))

    def test_remote_command_groups_cover_all_visible_subcommands(self) -> None:
        parser = AIKITO_CLI.build_parser()
        remote_parser = None
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                remote_parser = action.choices["remote"]
                break
        assert remote_parser is not None
        visible = self._visible_subcommand_names(remote_parser)
        grouped = [name for _, names in REMOTE_COMMAND_GROUPS for name in names]

        self.assertEqual(
            len(grouped),
            len(set(grouped)),
            "Duplicate command in REMOTE_COMMAND_GROUPS",
        )
        self.assertEqual(set(grouped), set(visible))

    def test_top_level_help_renders_scenario_groups_in_order(self) -> None:
        help_text = AIKITO_CLI.build_parser().format_help()

        self.assertIn("usage: aikito [-h] [-v] [--debug] <command> ...", help_text)
        self.assertNotIn("positional arguments:", help_text)
        self.assertNotIn("Other Commands:", help_text)
        self.assertIn("rm (remove)", help_text)
        self.assertIn(
            "Run 'aikito <command> --help' for more information on a command.",
            help_text,
        )

        positions = [
            help_text.index(f"{title}:") for title, _ in TOP_LEVEL_COMMAND_GROUPS
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(positions[-1], help_text.index("options:"))

    def test_remote_help_renders_scenario_groups_in_order(self) -> None:
        parser = AIKITO_CLI.build_parser()
        remote_parser = None
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                remote_parser = action.choices["remote"]
                break
        assert remote_parser is not None

        help_text = remote_parser.format_help()
        self.assertIn("usage: aikito remote [-h] <command> ...", help_text)
        self.assertNotIn("positional arguments:", help_text)
        self.assertNotIn("Other Commands:", help_text)
        self.assertIn("stop (disable)", help_text)
        self.assertIn(
            "Run 'aikito remote <command> --help' for more information on a command.",
            help_text,
        )

        positions = [help_text.index(f"{title}:") for title, _ in REMOTE_COMMAND_GROUPS]
        self.assertEqual(positions, sorted(positions))
        self.assertLess(positions[-1], help_text.index("options:"))

    def test_grouped_help_hides_suppressed_and_preserves_ungrouped_commands(
        self,
    ) -> None:
        parser = AikitoArgumentParser(
            prog="demo",
            command_groups=(("Core", ("alpha",)),),
        )
        subparsers = parser.add_subparsers(dest="command", metavar="<command>")
        subparsers.add_parser("alpha", help="Alpha command")
        subparsers.add_parser("secret", help=argparse.SUPPRESS)
        subparsers.add_parser("extra", help="Ungrouped command")

        help_text = parser.format_help()
        self.assertIn("Core:", help_text)
        self.assertIn("alpha", help_text)
        self.assertNotIn("secret", help_text)
        self.assertIn("Other Commands:", help_text)
        self.assertIn("extra", help_text)
        self.assertLess(help_text.index("Core:"), help_text.index("Other Commands:"))

    def test_cli_help_subprocess_exits_zero_with_grouped_output(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        for argv, expected_headers in (
            (["--help"], ("Setup & Sync:", "Manage Resources:", "Utilities:")),
            (
                ["remote", "--help"],
                (
                    "Connection & Binding:",
                    "Sync & Background Service:",
                    "Keys & Credentials:",
                ),
            ),
        ):
            result = subprocess.run(
                [sys.executable, "-m", "aikito", *argv],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for header in expected_headers:
                self.assertIn(header, result.stdout)

    def test_grouped_help_preserves_completion_cli_schema(self) -> None:
        schema = extract_cli_schema(AIKITO_CLI.build_parser())
        commands = schema["commands"]
        for _, names in TOP_LEVEL_COMMAND_GROUPS:
            for name in names:
                self.assertIn(name, commands)
        self.assertIn("remove", commands)
        remote_commands = commands["remote"]["subcommands"]
        for _, names in REMOTE_COMMAND_GROUPS:
            for name in names:
                self.assertIn(name, remote_commands)
        self.assertIn("disable", remote_commands)


class CliGitCommandTest(unittest.TestCase):
    def test_git_command_forwards_arguments_to_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            (ws / ".git").mkdir()

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("aikito.cli.shutil.which", return_value="/usr/bin/git"),
                patch(
                    "aikito.cli.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        ["/usr/bin/git", "-C", str(ws), "status"], 0
                    ),
                ) as mock_run,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "status"])
                args.func(args)

            mock_run.assert_called_once()
            called_cmd = mock_run.call_args[0][0]
            self.assertEqual(called_cmd, ["/usr/bin/git", "-C", str(ws), "status"])

    def test_git_command_strips_leading_double_dash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            (ws / ".git").mkdir()

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("aikito.cli.shutil.which", return_value="/usr/bin/git"),
                patch(
                    "aikito.cli.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0),
                ) as mock_run,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "--", "log", "-n", "1"])
                args.func(args)

            mock_run.assert_called_once()
            called_cmd = mock_run.call_args[0][0]
            self.assertEqual(
                called_cmd, ["/usr/bin/git", "-C", str(ws), "log", "-n", "1"]
            )

    def test_git_command_propagates_nonzero_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            (ws / ".git").mkdir()

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("aikito.cli.shutil.which", return_value="/usr/bin/git"),
                patch(
                    "aikito.cli.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 42),
                ),
                self.assertRaises(SystemExit) as ctx,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "status"])
                args.func(args)

            self.assertEqual(ctx.exception.code, 42)

    def test_git_command_fails_if_workspace_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "nonexistent"

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
                self.assertRaises(SystemExit) as ctx,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "status"])
                args.func(args)

            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("Workspace does not exist", mock_stderr.getvalue())

    def test_git_command_fails_if_workspace_not_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
                self.assertRaises(SystemExit) as ctx,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "status"])
                args.func(args)

            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("is not a Git repository", mock_stderr.getvalue())

    def test_git_command_fails_if_git_binary_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            (ws / ".git").mkdir()

            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch("aikito.cli.shutil.which", return_value=None),
                patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
                self.assertRaises(SystemExit) as ctx,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["git", "status"])
                args.func(args)

            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("'git' executable not found", mock_stderr.getvalue())


class CliNoticePlacementTest(unittest.TestCase):
    def test_status_calls_notice_after_rendering(self) -> None:
        call_order = []

        def mock_render(*args, **kwargs):
            call_order.append("render")
            return "Status Report"

        def mock_notice(*args, **kwargs):
            call_order.append("notice")
            return ()

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            with (
                patch.object(
                    AIKITO_CLI,
                    "resolve_workspace_with_source",
                    return_value=(ws, "default"),
                ),
                patch.object(
                    AIKITO_CLI, "get_status_report_data", return_value=MagicMock()
                ),
                patch.object(
                    AIKITO_CLI, "render_status_report", side_effect=mock_render
                ),
                patch.object(
                    AIKITO_CLI, "print_bundled_skill_notice", side_effect=mock_notice
                ),
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["status"])
                args.func(args)

        self.assertEqual(call_order, ["render", "notice"])

    def test_doctor_calls_notice_after_rendering(self) -> None:
        call_order = []

        mock_report = MagicMock()
        mock_report.fail_count = 0

        def mock_render(*args, **kwargs):
            call_order.append("render")
            return "Doctor Report"

        def mock_notice(*args, **kwargs):
            call_order.append("notice")
            return ()

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            ws.mkdir()
            with (
                patch.object(AIKITO_CLI, "get_aikito_dir", return_value=ws),
                patch.object(AIKITO_CLI, "run_doctor", return_value=mock_report),
                patch.object(
                    AIKITO_CLI, "render_doctor_report", side_effect=mock_render
                ),
                patch.object(
                    AIKITO_CLI, "print_bundled_skill_notice", side_effect=mock_notice
                ),
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["doctor"])
                args.func(args)

        self.assertEqual(call_order, ["render", "notice"])

    def test_show_skill_calls_notice_after_printing(self) -> None:
        call_order = []

        def mock_notice(*args, **kwargs):
            call_order.append("notice")
            return ()

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            skill_dir = ws / "skills" / "my-skill"
            skill_dir.mkdir(parents=True)
            skill_file = skill_dir / "SKILL.md"
            skill_file.write_text("Skill Content\n", encoding="utf-8")

            with (
                patch.object(AIKITO_SHOW, "resolve_workspace", return_value=ws),
                patch.object(
                    AIKITO_SHOW,
                    "resolve_skill_target_for_command",
                    return_value=skill_file,
                ),
                patch.object(
                    AIKITO_SHOW, "print_bundled_skill_notice", side_effect=mock_notice
                ),
                patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
            ):
                parser = AIKITO_CLI.build_parser()
                args = parser.parse_args(["show", "skill", "my-skill"])
                args.func(args)

            self.assertIn("Skill Content", mock_stdout.getvalue())
            self.assertEqual(call_order, ["notice"])


if __name__ == "__main__":
    unittest.main()
