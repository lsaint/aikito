import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aikito import cli as AIKITO_CLI
from aikito import cli_show as AIKITO_SHOW

ROOT = Path(__file__).resolve().parents[1]


class EditMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_edit_memory_parser(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["edit", "memory", "test-note"])
        self.assertEqual(args.command, "edit")
        self.assertEqual(args.edit_target, "memory")
        self.assertEqual(args.target, "test-note")
        self.assertEqual(args.func, AIKITO_CLI.cmd_edit_memory)

    def test_edit_memory_invokes_editor_with_shlex(self) -> None:
        global_note = self.aikito_dir / "memory" / "notes" / "edit-note.md"
        global_note.write_text("---\ncategory: Notes\n---\n\n# Edit Note")

        mock_proc = MagicMock()
        mock_proc.returncode = 0

        with (
            patch("os.environ", {"EDITOR": "code --wait"}),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "memory", "edit-note"])
            args.func(args)
            mock_run.assert_called_once_with(["code", "--wait", str(global_note)])

    def test_edit_memory_ignores_legacy_index(self) -> None:
        global_note = self.aikito_dir / "memory" / "notes" / "legacy-note.md"
        global_note.write_text("# Legacy Note\n", encoding="utf-8")
        (self.aikito_dir / "memory" / "index.md").write_text(
            "## Decisions\n- [[legacy-note|Legacy Note]]\n", encoding="utf-8"
        )

        with (
            patch.object(AIKITO_CLI, "open_in_editor"),
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["edit", "memory", "legacy-note"]
            )
            args.func(args)

        self.assertEqual(global_note.read_text(encoding="utf-8"), "# Legacy Note\n")

    def test_edit_memory_does_not_expose_legacy_indexes_as_notes(
        self,
    ) -> None:
        global_index = self.aikito_dir / "memory" / "index.md"
        global_index.write_text("# Memory Index\n", encoding="utf-8")
        project_memory = self.aikito_dir / "projects" / "demo" / "memory"
        project_memory.mkdir(parents=True)
        (project_memory / "index.md").write_text(
            "# Project Memory Index\n", encoding="utf-8"
        )

        with (
            patch.object(AIKITO_CLI, "open_in_editor") as mock_editor,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            for target in ("global/index", "demo/index"):
                args = AIKITO_CLI.build_parser().parse_args(["edit", "memory", target])
                with self.assertRaises(SystemExit) as cm:
                    args.func(args)
                self.assertEqual(cm.exception.code, 1)

        mock_editor.assert_not_called()
        self.assertIn("Memory note 'global/index' not found", mock_stderr.getvalue())
        self.assertIn("Memory note 'demo/index' not found", mock_stderr.getvalue())
        self.assertFalse((self.aikito_dir / "index.md").exists())
        self.assertFalse((project_memory.parent / "index.md").exists())

    def test_edit_memory_conflict_suggests_edit_command(self) -> None:
        project_notes = self.aikito_dir / "projects" / "doxturbo" / "memory" / "notes"
        project_notes.mkdir(parents=True)
        (self.aikito_dir / "memory" / "notes" / "conflict.md").write_text(
            "# Global Conflict"
        )
        (project_notes / "conflict.md").write_text("# Project Conflict")

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "memory", "conflict"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        error_message = mock_stderr.getvalue()
        self.assertIn("aikito edit memory global/notes/conflict", error_message)
        self.assertIn("aikito edit memory doxturbo/notes/conflict", error_message)
        self.assertNotIn("aikito show memory", error_message)

    def test_path_escape_prevention(self) -> None:
        outside_dir = Path(self.temporary_directory.name) / "outside"
        outside_dir.mkdir()
        outside_file = outside_dir / "secret.md"
        outside_file.write_text("secret")

        # Create a symlink in memory pointing outside
        bad_symlink = self.aikito_dir / "memory" / "notes" / "escaped.md"
        bad_symlink.symlink_to(outside_file)

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["show", "memory", "escaped"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("[ERROR] Path escape detected", mock_stderr.getvalue())


class EditInstructionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        self.home = self.aikito_dir / "home"
        self.project_path = self.aikito_dir / "project-code"
        project_dir = self.aikito_dir / "projects" / "doxturbo"
        project_dir.mkdir(parents=True)
        self.instructions_file = project_dir / "AGENTS.md"
        self.instructions_file.write_text("", encoding="utf-8")
        (project_dir / "agent.toml").write_text(
            f'name = "doxturbo"\npath = "{self.project_path.as_posix()}"\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_edit_instructions_parser(self) -> None:
        args = AIKITO_CLI.build_parser().parse_args(
            ["edit", "instructions", "doxturbo"]
        )

        self.assertEqual(args.command, "edit")
        self.assertEqual(args.edit_target, "instructions")
        self.assertEqual(args.target, "doxturbo")
        self.assertEqual(args.func, AIKITO_CLI.cmd_edit_instructions)

    def test_edit_instructions_invokes_editor(self) -> None:
        mock_proc = MagicMock(returncode=0)
        with (
            patch("os.environ", {"EDITOR": "code --wait"}),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch.object(Path, "home", return_value=self.home),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["edit", "instructions", "doxturbo"]
            )
            args.func(args)

        mock_run.assert_called_once_with(
            ["code", "--wait", str(self.instructions_file)]
        )


class EditSkillTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.temporary_directory.name)
        (self.aikito_dir / "skills").mkdir(parents=True)
        (self.aikito_dir / "skills.toml").write_text('skills = ["durable-memory"]\n')

        skill_dir = self.aikito_dir / "skills" / "durable-memory"
        skill_dir.mkdir()
        self.skill_file = skill_dir / "SKILL.md"
        self.skill_file.write_text("# Durable Memory")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_edit_skill_parser(self) -> None:
        parser = AIKITO_CLI.build_parser()
        args = parser.parse_args(["edit", "skill", "durable-memory"])
        self.assertEqual(args.command, "edit")
        self.assertEqual(args.edit_target, "skill")
        self.assertEqual(args.target, "durable-memory")
        self.assertEqual(args.func, AIKITO_CLI.cmd_edit_skill)

        args_alias = parser.parse_args(["edit", "skills", "dur"])
        self.assertEqual(args_alias.edit_target, "skills")
        self.assertEqual(args_alias.target, "dur")
        self.assertEqual(args_alias.func, AIKITO_CLI.cmd_edit_skill)

    def test_edit_skill_invokes_editor(self) -> None:
        mock_proc = MagicMock()
        mock_proc.returncode = 0

        with (
            patch("os.environ", {"EDITOR": "nano"}),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "skill", "dur"])
            args.func(args)
            mock_run.assert_called_once_with(["nano", str(self.skill_file)])

    def test_edit_skill_whitespace_editor_fallback_to_vi(self) -> None:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        expected_editor = "notepad" if sys.platform == "win32" else "vi"

        with (
            patch("os.environ", {"VISUAL": "   ", "EDITOR": "   "}),
            patch("subprocess.run", return_value=mock_proc) as mock_run,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "skill", "dur"])
            args.func(args)
            mock_run.assert_called_once_with([expected_editor, str(self.skill_file)])

    def test_edit_skill_conflict_suggests_edit_command(self) -> None:
        s1 = self.aikito_dir / "skills" / "gino-code-review"
        s1.mkdir()
        (s1 / "SKILL.md").write_text("s1")
        s2 = self.aikito_dir / "skills" / "gino-jira"
        s2.mkdir()
        (s2 / "SKILL.md").write_text("s2")

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["edit", "skill", "gino"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)

        self.assertEqual(cm.exception.code, 1)
        err = mock_stderr.getvalue()
        self.assertIn("[CONFLICT]", err)
        self.assertIn("aikito edit skill gino-code-review", err)
        self.assertIn("aikito edit skill gino-jira", err)

    def test_skill_path_escape_prevention(self) -> None:
        outside_dir = Path(self.temporary_directory.name) / "outside"
        outside_dir.mkdir()
        outside_file = outside_dir / "SKILL.md"
        outside_file.write_text("secret skill")

        # Create a symlink in skills pointing outside
        bad_symlink_dir = self.aikito_dir / "skills" / "escaped-skill"
        bad_symlink_dir.mkdir()
        bad_symlink_file = bad_symlink_dir / "SKILL.md"
        bad_symlink_file.symlink_to(outside_file)

        (self.aikito_dir / "skills.toml").write_text('skills = ["escaped-skill"]\n')

        with (
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
            patch.object(
                AIKITO_SHOW, "resolve_workspace", return_value=self.aikito_dir
            ),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["show", "skill", "escaped-skill"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn(
                "[ERROR] Path escape detected for skill", mock_stderr.getvalue()
            )


class TestMemoryRenameAndRemove(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.tmp.name)
        (self.aikito_dir / "memory" / "notes").mkdir(parents=True)
        (self.aikito_dir / "memory" / "index.md").write_text(
            "- [[note-a|Note A Title]]\n"
        )
        (self.aikito_dir / "memory" / "notes" / "note-a.md").write_text(
            "# Note A Title\nContent"
        )
        (self.aikito_dir / "memory" / "notes" / "note-b.md").write_text(
            "# Note B\nLinks to [[note-a]] and [[note-a|Custom Text]]."
        )
        (self.aikito_dir / "memory" / "index.md").write_text(
            "- [[note-a|Note A Title]]\n- [[note-b|Note B]]\n"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rename_memory_success(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "note-a", "note-alpha"]
            )
            args.func(args)

        self.assertFalse((self.aikito_dir / "memory" / "notes" / "note-a.md").exists())
        self.assertTrue(
            (self.aikito_dir / "memory" / "notes" / "note-alpha.md").exists()
        )

        # Legacy indexes are preserved but ignored.
        index_text = (self.aikito_dir / "memory" / "index.md").read_text()
        self.assertEqual(index_text, "- [[note-a|Note A Title]]\n- [[note-b|Note B]]\n")

        # Check note-b inbound references updated
        note_b_text = (self.aikito_dir / "memory" / "notes" / "note-b.md").read_text()
        self.assertIn("[[note-alpha]]", note_b_text)
        self.assertIn("[[note-alpha|Custom Text]]", note_b_text)
        self.assertNotIn("[[note-a]]", note_b_text)
        self.assertNotIn("[[note-a|", note_b_text)

        out = mock_stdout.getvalue()
        self.assertIn("[OK] Renamed memory note 'note-a' → 'note-alpha'", out)
        self.assertIn("Updated inbound wikilinks in 1 file(s)", out)

    def test_rename_memory_invalid_name(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "note-a", "Invalid_Name"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("Must be kebab-case", mock_stderr.getvalue())

    def test_rename_memory_already_exists(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "note-a", "note-b"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("already exists", mock_stderr.getvalue())

    def test_rename_memory_preserves_optional_category(self) -> None:
        bad_note = self.aikito_dir / "memory" / "notes" / "bad.md"
        bad_note.write_text("# Bad Note\n", encoding="utf-8")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "bad", "repaired"]
            )
            args.func(args)

        repaired = self.aikito_dir / "memory" / "notes" / "repaired.md"
        self.assertFalse(bad_note.exists())
        self.assertEqual(repaired.read_text(encoding="utf-8"), "# Bad Note\n")

    def test_rename_memory_is_not_blocked_by_note_without_category(self) -> None:
        bad_note = self.aikito_dir / "memory" / "notes" / "bad.md"
        bad_note.write_text("# Bad Note\n", encoding="utf-8")
        target = self.aikito_dir / "memory" / "notes" / "note-a.md"

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "note-a", "renamed"]
            )
            args.func(args)

        self.assertFalse(target.exists())
        self.assertTrue(target.with_name("renamed.md").exists())
        self.assertEqual(bad_note.read_text(encoding="utf-8"), "# Bad Note\n")

    def test_rm_memory_success_and_warn_inbound(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["rm", "memory", "note-a"])
            args.func(args)

        self.assertFalse((self.aikito_dir / "memory" / "notes" / "note-a.md").exists())
        index_text = (self.aikito_dir / "memory" / "index.md").read_text()
        self.assertIn("[[note-a", index_text)

        out = mock_stdout.getvalue()
        self.assertIn("[OK] Removed memory note 'note-a'", out)
        self.assertIn("[WARN] 1 inbound reference(s) still exist", out)

    def test_rm_memory_allows_malformed_target_to_remove_itself(self) -> None:
        bad_note = self.aikito_dir / "memory" / "notes" / "bad.md"
        bad_note.write_text("# Bad Note\n", encoding="utf-8")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["rm", "memory", "bad"])
            args.func(args)

        self.assertFalse(bad_note.exists())

    def test_rm_memory_is_not_blocked_by_note_without_category(self) -> None:
        bad_note = self.aikito_dir / "memory" / "notes" / "bad.md"
        bad_note.write_text("# Bad Note\n", encoding="utf-8")
        target = self.aikito_dir / "memory" / "notes" / "note-a.md"

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
        ):
            args = AIKITO_CLI.build_parser().parse_args(["rm", "memory", "note-a"])
            args.func(args)

        self.assertFalse(target.exists())
        self.assertEqual(bad_note.read_text(encoding="utf-8"), "# Bad Note\n")

    def test_remove_memory_alias(self) -> None:
        (self.aikito_dir / "memory" / "notes" / "solo-note.md").write_text("# Solo")
        (self.aikito_dir / "memory" / "index.md").write_text(
            "- [[note-a|Note A Title]]\n- [[note-b|Note B]]\n- [[solo-note|Solo]]\n"
        )

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["remove", "memory", "solo-note"]
            )
            args.func(args)

        self.assertFalse(
            (self.aikito_dir / "memory" / "notes" / "solo-note.md").exists()
        )
        out = mock_stdout.getvalue()
        self.assertIn("[OK] Removed memory note 'solo-note'", out)
        self.assertIn("No inbound references found", out)

    def test_rename_legacy_index_is_not_exposed_as_note(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "index", "new-index"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("Memory note 'index' not found", mock_stderr.getvalue())

    def test_rm_legacy_index_is_not_exposed_as_note(self) -> None:
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["rm", "memory", "index"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("Memory note 'index' not found", mock_stderr.getvalue())
        self.assertTrue((self.aikito_dir / "memory" / "index.md").exists())

    def test_rename_memory_conflict_handling(self) -> None:
        proj_notes = self.aikito_dir / "projects" / "p1" / "memory" / "notes"
        proj_notes.mkdir(parents=True)
        (proj_notes / "note-a.md").write_text("# Proj Note A")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "note-a", "new-name"]
            )
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            err = mock_stderr.getvalue()
            self.assertIn("[CONFLICT] Multiple memory notes match 'note-a'", err)
            self.assertIn("global/notes/note-a", err)
            self.assertIn("p1/notes/note-a", err)
            self.assertIn("aikito rename memory global/notes/note-a", err)

    def test_rm_memory_conflict_handling(self) -> None:
        proj_notes = self.aikito_dir / "projects" / "p1" / "memory" / "notes"
        proj_notes.mkdir(parents=True)
        (proj_notes / "note-a.md").write_text("# Proj Note A")

        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stderr", new_callable=io.StringIO) as mock_stderr,
        ):
            args = AIKITO_CLI.build_parser().parse_args(["rm", "memory", "note-a"])
            with self.assertRaises(SystemExit) as cm:
                args.func(args)
            self.assertEqual(cm.exception.code, 1)
            err = mock_stderr.getvalue()
            self.assertIn("[CONFLICT] Multiple memory notes match 'note-a'", err)
            self.assertIn("global/notes/note-a", err)
            self.assertIn("p1/notes/note-a", err)
            self.assertIn("aikito rm memory global/notes/note-a", err)

    def test_rename_memory_isolated_to_same_scope(self) -> None:
        # Create demo project with its own note-a and note-other that references its own [[note-a]]
        proj_notes = self.aikito_dir / "projects" / "demo" / "memory" / "notes"
        proj_notes.mkdir(parents=True)
        (proj_notes / "note-a.md").write_text("# Demo Note A")
        (proj_notes / "proj-other.md").write_text("See [[note-a]] in demo.")
        with (
            patch.object(AIKITO_CLI, "get_aikito_dir", return_value=self.aikito_dir),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            # Rename global note-a to global-note-a using full identifier
            args = AIKITO_CLI.build_parser().parse_args(
                ["rename", "memory", "global/notes/note-a", "global-note-a"]
            )
            args.func(args)

        # Global note and its inbound refs are renamed
        self.assertTrue(
            (self.aikito_dir / "memory" / "notes" / "global-note-a.md").exists()
        )
        global_note_b = (self.aikito_dir / "memory" / "notes" / "note-b.md").read_text()
        self.assertIn("[[global-note-a]]", global_note_b)

        # Demo project's note and its wikilinks MUST REMAIN UNTOUCHED
        self.assertTrue((proj_notes / "note-a.md").exists())
        demo_other = (proj_notes / "proj-other.md").read_text()
        self.assertEqual(demo_other, "See [[note-a]] in demo.")


if __name__ == "__main__":
    unittest.main()
