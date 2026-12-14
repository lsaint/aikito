"""Contract tests for Aikito's public Python API surface and invariants."""

from __future__ import annotations

import ast
import inspect
import os
import re
import tempfile
import unittest
from dataclasses import FrozenInstanceError, is_dataclass
from pathlib import Path
from unittest.mock import patch

from layout_helpers import write_agents

import aikito
from aikito import (
    AmbiguousProjectPathError,
    InvalidProjectConfigError,
    InvalidWorkspaceError,
    NoAvailableProjectPathError,
    PreparedProject,
    Project,
    ProjectError,
    ProjectNotFoundError,
    ProjectPrepareConflictError,
    UnsupportedProjectAgentError,
    Workspace,
    WorkspaceError,
    WorkspaceFinding,
    WorkspaceInspectionResult,
    WorkspaceNotFoundError,
    WorkspaceOperationView,
    WorkspaceProjectView,
    WorkspaceSyncPreview,
    __version__,
)

ROOT = Path(__file__).resolve().parents[1]


def _snapshot_tree(root: Path) -> dict[str, tuple[str, bytes | str]]:
    """Capture a deterministic snapshot of files and symlinks under root."""
    snapshot: dict[str, tuple[str, bytes | str]] = {}
    if not root.exists():
        return snapshot
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in dirnames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                snapshot[rel] = ("symlink", os.readlink(p))
            else:
                snapshot[rel] = ("dir", "")
        for name in filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                snapshot[rel] = ("symlink", os.readlink(p))
            else:
                snapshot[rel] = ("file", p.read_bytes())
    return snapshot


class PublicApiSurfaceContractTest(unittest.TestCase):
    """Guard INV-API-01 and INV-API-07: exports, lazy loading, typing, exceptions."""

    def test_all_exports_and_dir_match_contract(self) -> None:
        expected = [
            "AmbiguousProjectPathError",
            "InvalidProjectConfigError",
            "InvalidWorkspaceError",
            "NoAvailableProjectPathError",
            "PreparedProject",
            "Project",
            "ProjectError",
            "ProjectNotFoundError",
            "ProjectPrepareConflictError",
            "UnsupportedProjectAgentError",
            "Workspace",
            "WorkspaceError",
            "WorkspaceFinding",
            "WorkspaceInspectionResult",
            "WorkspaceNotFoundError",
            "WorkspaceOperationView",
            "WorkspaceProjectView",
            "WorkspaceSyncPreview",
            "__version__",
        ]
        self.assertEqual(aikito.__all__, expected)
        self.assertTrue(set(expected).issubset(set(dir(aikito))))
        for name in expected:
            self.assertIsNotNone(getattr(aikito, name))
        self.assertIsInstance(__version__, str)

        with self.assertRaises(AttributeError):
            _ = aikito.nonexistent_public_symbol  # type: ignore[attr-defined]

    def test_py_typed_marker_exists(self) -> None:
        assert aikito.__file__ is not None
        py_typed = Path(aikito.__file__).resolve().with_name("py.typed")
        self.assertTrue(py_typed.is_file(), f"Missing PEP 561 marker: {py_typed}")

    def test_invariants_doc_all_matches_package_all(self) -> None:
        invariants_path = ROOT / "docs" / "architecture" / "invariants-api.md"
        content = invariants_path.read_text(encoding="utf-8")
        match = re.search(
            r"```python\n(__all__\s*=\s*\[.*?\])\n```", content, re.DOTALL
        )
        self.assertIsNotNone(match, "Expected __all__ block in invariants-api.md")
        assert match is not None
        parsed = ast.parse(match.group(1))
        assign = parsed.body[0]
        assert isinstance(assign, ast.Assign)
        documented_all = ast.literal_eval(assign.value)
        self.assertEqual(documented_all, aikito.__all__)

    def test_exception_hierarchies_and_attributes(self) -> None:
        for exc_cls in (
            ProjectNotFoundError,
            InvalidProjectConfigError,
            NoAvailableProjectPathError,
            AmbiguousProjectPathError,
            UnsupportedProjectAgentError,
            ProjectPrepareConflictError,
        ):
            self.assertTrue(issubclass(exc_cls, ProjectError))
            self.assertTrue(issubclass(exc_cls, RuntimeError))

        ambiguous = AmbiguousProjectPathError("demo", (Path("/a"), Path("/b")))
        self.assertEqual(ambiguous.project_name, "demo")
        self.assertEqual(ambiguous.paths, (Path("/a"), Path("/b")))

        conflict = ProjectPrepareConflictError("demo", ("conflict-1",))
        self.assertEqual(conflict.project_name, "demo")
        self.assertEqual(conflict.conflicts, ("conflict-1",))

        self.assertTrue(issubclass(WorkspaceError, RuntimeError))
        self.assertTrue(issubclass(WorkspaceNotFoundError, WorkspaceError))
        self.assertTrue(issubclass(WorkspaceNotFoundError, FileNotFoundError))
        self.assertTrue(issubclass(InvalidWorkspaceError, WorkspaceError))
        self.assertTrue(issubclass(InvalidWorkspaceError, ValueError))

    def test_project_prepare_has_no_force_parameter(self) -> None:
        params = inspect.signature(Project.prepare).parameters
        self.assertNotIn("force", params)


class ProjectPrepareSymlinkContractTest(unittest.TestCase):
    """Guard INV-API-05 symlink capability behavior for copy vs link modes."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.ws = self.home / "aikito"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "config.toml").write_text(
            '[workspace]\nversion = "1.0"\n', encoding="utf-8"
        )
        write_agents(
            self.ws,
            "[agents.pi]\n"
            'display_name = "Pi"\n'
            'instruction_path = ".pi/AGENTS.md"\n'
            'project_instruction_path = "AGENTS.md"\n',
        )
        skill_dir = self.ws / "skills" / "demo-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo-skill\n---\n# Demo Skill\n", encoding="utf-8"
        )
        self.checkout = self.home / "repos" / "demo"
        self.checkout.mkdir(parents=True, exist_ok=True)
        self.proj_dir = self.ws / "projects" / "demo"
        self.proj_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_copy_mode_skills_only_succeeds_without_symlink_support(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "demo"\n'
            f'path = "{self.checkout.as_posix()}"\n'
            f'sync_mode = "copy"\n'
            f'skills = ["demo-skill"]\n',
            encoding="utf-8",
        )
        project = Project.load("demo", workspace=self.ws, home=self.home)
        with patch("aikito.project_runtime.can_symlink", return_value=False):
            prepared = project.prepare(agent="pi")

        self.assertIsInstance(prepared, PreparedProject)
        self.assertEqual(prepared.cwd, self.checkout.resolve())
        copied_skill = self.checkout / ".agents" / "skills" / "demo-skill"
        self.assertTrue(copied_skill.is_dir())
        self.assertFalse(copied_skill.is_symlink())
        self.assertTrue((copied_skill / "SKILL.md").is_file())

    def test_link_mode_requires_symlink_support_and_blocks_writes(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "demo"\n'
            f'path = "{self.checkout.as_posix()}"\n'
            f'sync_mode = "link"\n'
            f'skills = ["demo-skill"]\n',
            encoding="utf-8",
        )
        project = Project.load("demo", workspace=self.ws, home=self.home)
        with (
            patch("aikito.project_runtime.can_symlink", return_value=False),
            self.assertRaises(ProjectPrepareConflictError) as ctx,
        ):
            project.prepare(agent="pi")

        self.assertIn("Symbolic link support", " ".join(ctx.exception.conflicts))
        self.assertFalse((self.checkout / ".agents").exists())

    def test_copy_mode_with_project_instructions_still_requires_symlink(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "demo"\n'
            f'path = "{self.checkout.as_posix()}"\n'
            f'sync_mode = "copy"\n'
            f'skills = ["demo-skill"]\n',
            encoding="utf-8",
        )
        (self.proj_dir / "AGENTS.md").write_text("# Project Rules\n", encoding="utf-8")
        project = Project.load("demo", workspace=self.ws, home=self.home)
        with (
            patch("aikito.project_runtime.can_symlink", return_value=False),
            self.assertRaises(ProjectPrepareConflictError),
        ):
            project.prepare(agent="pi")

        self.assertFalse((self.checkout / "AGENTS.md").exists())
        self.assertFalse((self.checkout / ".agents").exists())

    def test_noop_reprepare_succeeds_without_symlink_support(self) -> None:
        (self.proj_dir / "agent.toml").write_text(
            f'name = "demo"\n'
            f'path = "{self.checkout.as_posix()}"\n'
            f'sync_mode = "link"\n'
            f'skills = ["demo-skill"]\n',
            encoding="utf-8",
        )
        project = Project.load("demo", workspace=self.ws, home=self.home)
        first = project.prepare(agent="pi")
        with patch("aikito.project_runtime.can_symlink", return_value=False):
            second = project.prepare(agent="pi")

        self.assertEqual(first, second)


class WorkspaceReadOnlyAndSanitizationContractTest(unittest.TestCase):
    """Guard INV-API-08 through INV-API-11: read-only, immutability, sanitization."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True, exist_ok=True)
        self.ws = self.home / "custom-ws"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "config.toml").write_text(
            '[workspace]\nversion = "1.0"\n', encoding="utf-8"
        )
        (self.ws / "skills.toml").write_text(
            'skills = ["my-skill"]\n', encoding="utf-8"
        )
        write_agents(
            self.ws,
            "[agents.claude-code]\n"
            'display_name = "Claude Code"\n'
            'instruction_path = ".claude/CLAUDE.md"\n'
            'skills_path = ".claude/skills"\n'
            'mcp_config_path = ".claude/mcp.json"\n'
            'mcp_format = "standard"\n',
        )
        (self.home / ".claude").mkdir(parents=True, exist_ok=True)
        (self.ws / "global").mkdir(parents=True, exist_ok=True)
        (self.ws / "global" / "AGENTS.md").write_text(
            "# Global Rules\n", encoding="utf-8"
        )
        skill_dir = self.ws / "skills" / "my-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: my-skill\n---\n# Skill\n", encoding="utf-8"
        )
        (self.ws / "subagents").mkdir(parents=True, exist_ok=True)

        # Include an MCP definition with secret credentials to verify sanitization.
        self.secret_token = "aikito-super-secret-token-987654321"
        (self.ws / "mcps").mkdir(parents=True, exist_ok=True)
        (self.ws / "mcps" / "secret-mcp.toml").write_text(
            'name = "secret-mcp"\n'
            'transport = "stdio"\n'
            'command = "npx"\n'
            'args = ["-y", "example-mcp"]\n'
            "[env]\n"
            f'API_TOKEN = "{self.secret_token}"\n',
            encoding="utf-8",
        )

        checkout = self.home / "checkouts" / "proj-a"
        checkout.mkdir(parents=True, exist_ok=True)
        proj_dir = self.ws / "projects" / "proj-a"
        proj_dir.mkdir(parents=True, exist_ok=True)
        (proj_dir / "agent.toml").write_text(
            f'name = "proj-a"\npath = "{checkout.as_posix()}"\nskills = []\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_workspace_load_validation_errors(self) -> None:
        with self.assertRaises(InvalidWorkspaceError):
            Workspace.load("relative/workspace", home=self.home)

        with self.assertRaises(WorkspaceNotFoundError):
            Workspace.load(self.home / "does-not-exist", home=self.home)

        self.assertFalse((self.home / ".config" / "aikito" / "workspace").exists())

    def test_workspace_inspect_and_plan_sync_are_strictly_read_only(self) -> None:
        before_home = _snapshot_tree(self.home)

        ws = Workspace.load(self.ws, home=self.home)
        inspection = ws.inspect()
        preview = ws.plan_sync()

        after_home = _snapshot_tree(self.home)
        self.assertEqual(before_home, after_home)
        self.assertFalse((self.home / ".config" / "aikito" / "workspace").exists())
        self.assertFalse((self.ws / ".aikito.lock").exists())

        self.assertIsInstance(inspection, WorkspaceInspectionResult)
        self.assertIsInstance(preview, WorkspaceSyncPreview)

    def test_public_models_are_frozen_and_sanitized(self) -> None:
        ws = Workspace.load(self.ws, home=self.home)
        inspection = ws.inspect()
        preview = ws.plan_sync()

        models: list[object] = [inspection, preview]
        models.extend(inspection.projects)
        models.extend(inspection.diagnostics)
        models.extend(preview.findings)
        models.extend(preview.operation_views)

        for model in models:
            self.assertTrue(is_dataclass(model))
            first_field = next(iter(model.__dataclass_fields__))  # type: ignore[attr-defined]
            with self.assertRaises((FrozenInstanceError, AttributeError)):
                setattr(model, first_field, "mutated")

        # Verify no secret values leak into any public inspection or preview representation.
        serialized = f"{inspection!r}\n{preview!r}"
        self.assertNotIn(self.secret_token, serialized)
        self.assertIn("secret-mcp", inspection.mcps)

        # Verify expected public model types are used everywhere.
        for proj in inspection.projects:
            self.assertIsInstance(proj, WorkspaceProjectView)
        for finding in inspection.diagnostics + preview.findings:
            self.assertIsInstance(finding, WorkspaceFinding)
        for view in preview.operation_views:
            self.assertIsInstance(view, WorkspaceOperationView)


if __name__ == "__main__":
    unittest.main()
