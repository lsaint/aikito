"""Tests for 'aikito sync project --on-drift' policies and drift UX."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from layout_helpers import write_agents

from aikito.project import collect_project_summaries
from aikito.project_sync import sync_project


def _write_minimal_workspace(
    root: Path,
    *,
    skills: dict[str, str],
    project_name: str = "demo",
    extra_checkouts: list[Path] | None = None,
) -> tuple[Path, Path, Path]:
    """Create a workspace + copy-mode project and run initial sync."""
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    write_agents(workspace, "[agents]\n")

    for skill_name, content in skills.items():
        skill_dir = workspace / "skills" / skill_name
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")

    project_path = root / project_name
    project_path.mkdir(parents=True, exist_ok=True)
    all_paths = [project_path] + (extra_checkouts or [])
    for p in all_paths:
        p.mkdir(parents=True, exist_ok=True)

    project_dir = workspace / "projects" / project_name
    project_dir.mkdir(parents=True, exist_ok=True)
    skill_list = ", ".join(f'"{name}"' for name in skills)
    if len(all_paths) == 1:
        path_line = f'path = "{project_path.as_posix()}"\n'
    else:
        paths_toml = ", ".join(f'"{p.as_posix()}"' for p in all_paths)
        path_line = f"paths = [{paths_toml}]\n"

    (project_dir / "agent.toml").write_text(
        f'{path_line}sync_mode = "copy"\nskills = [{skill_list}]\n',
        encoding="utf-8",
    )

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        ok = sync_project(workspace, home, project_name)
    assert ok, "Initial sync_project should succeed"
    return home, workspace, project_path


class ProjectSyncOnDriftTests(unittest.TestCase):
    """Unit and CLI integration tests for --on-drift policies."""

    def test_default_fail_prints_bidirectional_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td), skills={"alpha": "canonical v1\n"}
            )
            (project_path / ".agents" / "skills" / "alpha" / "SKILL.md").write_text(
                "project edited\n", encoding="utf-8"
            )

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(workspace, home, "demo")

            self.assertFalse(ok)
            stderr = err.getvalue()
            self.assertIn("[HINT]", stderr)
            self.assertIn("--on-drift=ask", stderr)
            self.assertIn("--on-drift=project", stderr)
            self.assertIn("--on-drift=workspace", stderr)
            self.assertIn("--on-drift=detach", stderr)

    def test_on_drift_workspace_overwrites_project_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td), skills={"alpha": "canonical v1\n"}
            )
            runtime_file = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            runtime_file.write_text("project edited\n", encoding="utf-8")

            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                ok = sync_project(workspace, home, "demo", on_drift="workspace")

            self.assertTrue(ok)
            self.assertEqual(runtime_file.read_text(encoding="utf-8"), "canonical v1\n")
            summary = collect_project_summaries(workspace, home)[0]
            self.assertEqual(summary.runtime_status, "OK")

    def test_on_drift_project_pulls_into_workspace_and_reconciles_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td), skills={"alpha": "canonical v1\n"}
            )
            runtime_file = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            canonical_file = workspace / "skills" / "alpha" / "SKILL.md"
            runtime_file.write_text("formatted in repo\n", encoding="utf-8")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(workspace, home, "demo", on_drift="project")

            self.assertTrue(ok, err.getvalue())
            self.assertIn("[PULL]", out.getvalue())
            self.assertEqual(
                canonical_file.read_text(encoding="utf-8"), "formatted in repo\n"
            )
            self.assertEqual(
                runtime_file.read_text(encoding="utf-8"), "formatted in repo\n"
            )
            summary = collect_project_summaries(workspace, home)[0]
            self.assertEqual(summary.runtime_status, "OK")

    def test_on_drift_project_dry_run_makes_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td), skills={"alpha": "canonical v1\n"}
            )
            runtime_file = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            canonical_file = workspace / "skills" / "alpha" / "SKILL.md"
            runtime_file.write_text("formatted in repo\n", encoding="utf-8")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(
                    workspace, home, "demo", on_drift="project", dry_run=True
                )

            self.assertTrue(ok, err.getvalue())
            self.assertIn("[DRY RUN PULL]", out.getvalue())
            self.assertEqual(
                canonical_file.read_text(encoding="utf-8"), "canonical v1\n"
            )

    def test_on_drift_project_rejects_divergent_multi_checkout_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            second_checkout = root / "demo-2"
            home, workspace, project_path = _write_minimal_workspace(
                root,
                skills={"alpha": "canonical v1\n"},
                extra_checkouts=[second_checkout],
            )
            (project_path / ".agents" / "skills" / "alpha" / "SKILL.md").write_text(
                "edit from checkout 1\n", encoding="utf-8"
            )
            (second_checkout / ".agents" / "skills" / "alpha" / "SKILL.md").write_text(
                "edit from checkout 2\n", encoding="utf-8"
            )

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(workspace, home, "demo", on_drift="project")

            self.assertFalse(ok)
            self.assertIn(
                "drifted differently across multiple active checkouts", err.getvalue()
            )
            self.assertEqual(
                (workspace / "skills" / "alpha" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "canonical v1\n",
            )

    def test_on_drift_detach_unregisters_skill_and_preserves_project_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td),
                skills={"alpha": "canonical alpha\n", "beta": "canonical beta\n"},
            )
            runtime_alpha = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            runtime_alpha.write_text("team owned alpha\n", encoding="utf-8")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(workspace, home, "demo", on_drift="detach")

            self.assertTrue(ok, err.getvalue())
            self.assertIn("[DETACH]", out.getvalue())
            self.assertEqual(
                runtime_alpha.read_text(encoding="utf-8"), "team owned alpha\n"
            )
            self.assertEqual(
                (workspace / "skills" / "alpha" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "canonical alpha\n",
            )
            config = tomllib.loads(
                (workspace / "projects" / "demo" / "agent.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(config["skills"], ["beta"])
            summary = collect_project_summaries(workspace, home)[0]
            self.assertEqual(summary.runtime_status, "OK")

    def test_on_drift_detach_dry_run_makes_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td), skills={"alpha": "canonical alpha\n"}
            )
            (project_path / ".agents" / "skills" / "alpha" / "SKILL.md").write_text(
                "team owned alpha\n", encoding="utf-8"
            )

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(
                    workspace, home, "demo", on_drift="detach", dry_run=True
                )

            self.assertTrue(ok, err.getvalue())
            self.assertIn("[DRY RUN DETACH]", out.getvalue())
            config = tomllib.loads(
                (workspace / "projects" / "demo" / "agent.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(config["skills"], ["alpha"])

    def test_on_drift_ask_supports_mixed_per_skill_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td),
                skills={
                    "a-pull": "canon a\n",
                    "b-overwrite": "canon b\n",
                    "c-detach": "canon c\n",
                },
            )
            (project_path / ".agents" / "skills" / "a-pull" / "SKILL.md").write_text(
                "repo a\n", encoding="utf-8"
            )
            (
                project_path / ".agents" / "skills" / "b-overwrite" / "SKILL.md"
            ).write_text("repo b\n", encoding="utf-8")
            (project_path / ".agents" / "skills" / "c-detach" / "SKILL.md").write_text(
                "repo c\n", encoding="utf-8"
            )

            answers = iter(["p", "w", "d"])
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(
                    workspace,
                    home,
                    "demo",
                    on_drift="ask",
                    input_fn=lambda _prompt: next(answers),
                )

            self.assertTrue(ok, err.getvalue())
            self.assertEqual(
                (workspace / "skills" / "a-pull" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "repo a\n",
            )
            self.assertEqual(
                (
                    project_path / ".agents" / "skills" / "b-overwrite" / "SKILL.md"
                ).read_text(encoding="utf-8"),
                "canon b\n",
            )
            self.assertEqual(
                (
                    project_path / ".agents" / "skills" / "c-detach" / "SKILL.md"
                ).read_text(encoding="utf-8"),
                "repo c\n",
            )
            config = tomllib.loads(
                (workspace / "projects" / "demo" / "agent.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(config["skills"], ["a-pull", "b-overwrite"])
            summary = collect_project_summaries(workspace, home)[0]
            self.assertEqual(summary.runtime_status, "OK")

    def test_on_drift_ask_quit_has_zero_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, project_path = _write_minimal_workspace(
                Path(td),
                skills={"a-first": "canon a\n", "b-second": "canon b\n"},
            )
            (project_path / ".agents" / "skills" / "a-first" / "SKILL.md").write_text(
                "repo a\n", encoding="utf-8"
            )
            (project_path / ".agents" / "skills" / "b-second" / "SKILL.md").write_text(
                "repo b\n", encoding="utf-8"
            )

            answers = iter(["p", "q"])
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(
                    workspace,
                    home,
                    "demo",
                    on_drift="ask",
                    input_fn=lambda _prompt: next(answers),
                )

            self.assertFalse(ok)
            self.assertIn("Aborted without making changes", out.getvalue())
            self.assertEqual(
                (workspace / "skills" / "a-first" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "canon a\n",
            )

    def test_conflicting_force_and_on_drift_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home, workspace, _ = _write_minimal_workspace(
                Path(td), skills={"alpha": "canon\n"}
            )
            err = io.StringIO()
            with redirect_stderr(err):
                ok = sync_project(
                    workspace, home, "demo", force=True, on_drift="project"
                )
            self.assertFalse(ok)
            self.assertIn(
                "Cannot combine --force with --on-drift=project", err.getvalue()
            )

    def test_cli_end_to_end_on_drift_project_and_show_project_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home, workspace, project_path = _write_minimal_workspace(
                root, skills={"alpha": "canonical v1\n"}
            )
            runtime_file = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            runtime_file.write_text("edited via pr\n", encoding="utf-8")

            # Write a synthetic blocked auto-apply worker status for drift
            worker_status_path = home / ".config" / "aikito" / "worker_status.json"
            worker_status_path.parent.mkdir(parents=True, exist_ok=True)
            worker_status_path.write_text(
                json.dumps(
                    {
                        "workspace": str(workspace),
                        "project_apply": {
                            "last_checked": "2026-12-11T08:00:00+00:00",
                            "checkouts": [
                                {
                                    "project": "demo",
                                    "checkout": str(project_path),
                                    "status": "blocked",
                                    "reason": f"Project skill 'alpha' drifted at {runtime_file.parent}",
                                }
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["HOME"] = str(home)
            env["AIKITO_DIR"] = str(workspace)

            show_res = subprocess.run(
                [sys.executable, "-m", "aikito", "show", "project", "demo"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(show_res.returncode, 0, show_res.stderr)
            self.assertIn("--on-drift=ask", show_res.stdout)
            self.assertNotIn("grant filesystem access", show_res.stdout)

            sync_res = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "aikito",
                    "sync",
                    "project",
                    "demo",
                    "--on-drift=project",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sync_res.returncode, 0, sync_res.stderr)
            self.assertEqual(
                (workspace / "skills" / "alpha" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
                "edited via pr\n",
            )

    def test_git_tracked_unmanaged_copy_warns_without_blocking_and_supports_reconcile(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir(parents=True, exist_ok=True)
            workspace = root / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            write_agents(workspace, "[agents]\n")
            (workspace / "skills.toml").write_text("skills = []\n", encoding="utf-8")
            (workspace / "global").mkdir(parents=True, exist_ok=True)
            (workspace / "global" / "AGENTS.md").write_text(
                "# Global\n", encoding="utf-8"
            )
            (workspace / "mcps").mkdir(parents=True, exist_ok=True)

            skill_dir = workspace / "skills" / "alpha"
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text("canonical v2\n", encoding="utf-8")

            project_path = root / "demo"
            project_path.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init", str(project_path)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(project_path),
                    "config",
                    "user.email",
                    "t@example.com",
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(project_path), "config", "user.name", "Test"],
                check=True,
                capture_output=True,
            )
            tracked_skill = project_path / ".agents" / "skills" / "alpha" / "SKILL.md"
            tracked_skill.parent.mkdir(parents=True, exist_ok=True)
            tracked_skill.write_text("committed v1\n", encoding="utf-8")
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(project_path),
                    "add",
                    ".agents/skills/alpha/SKILL.md",
                ],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(project_path), "commit", "-m", "add skill copy"],
                check=True,
                capture_output=True,
            )

            project_dir = workspace / "projects" / "demo"
            project_dir.mkdir(parents=True, exist_ok=True)
            (project_dir / "agent.toml").write_text(
                f'path = "{project_path.as_posix()}"\nsync_mode = "copy"\nskills = ["alpha"]\n',
                encoding="utf-8",
            )

            # Default sync succeeds with a warning and preserves the git-tracked file.
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                ok = sync_project(workspace, home, "demo")
            self.assertTrue(ok, err.getvalue())
            self.assertIn("[WARN]", out.getvalue())
            self.assertEqual(
                tracked_skill.read_text(encoding="utf-8"), "committed v1\n"
            )

            # Workspace-wide dry-run reports 0 conflicts and Safe to apply.
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["AIKITO_DIR"] = str(workspace)
            dry_res = subprocess.run(
                [sys.executable, "-m", "aikito", "sync", "--dry-run"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(dry_res.returncode, 0, dry_res.stdout + dry_res.stderr)
            self.assertIn("Warnings:  1", dry_res.stdout)
            self.assertIn("Conflicts: 0", dry_res.stdout)
            self.assertIn("Safe to apply", dry_res.stdout)

            # --on-drift=project still pulls the git-tracked copy into workspace canonical.
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                ok_pull = sync_project(workspace, home, "demo", on_drift="project")
            self.assertTrue(ok_pull)
            self.assertEqual(
                (skill_dir / "SKILL.md").read_text(encoding="utf-8"),
                "committed v1\n",
            )

            # Updating canonical and running --force overwrites the git-tracked copy.
            (skill_dir / "SKILL.md").write_text("canonical v3\n", encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                ok_force = sync_project(workspace, home, "demo", force=True)
            self.assertTrue(ok_force)
            self.assertEqual(
                tracked_skill.read_text(encoding="utf-8"), "canonical v3\n"
            )


if __name__ == "__main__":
    unittest.main()
