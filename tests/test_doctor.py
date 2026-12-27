from layout_helpers import write_agents
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aikito.doctor import (
    check_adoption,
    check_config_syntax,
    check_conflict_markers,
    check_drift,
    check_environment,
    check_orphans,
    check_projects,
    check_security,
    check_symlinks,
    run_doctor,
)
from aikito.diagnostics import Finding, FindingAction
from aikito.link import (
    SymlinkVerdict,
    classify_symlink,
    symlink_verdict_to_status,
)
from aikito.mcp import AgentSpec
from aikito.render import (
    DoctorReport,
    DoctorSection,
    render_doctor_report,
)
from aikito.config_runtime import ConfigOperation, ConfigTarget
from aikito.instructions import (
    OVERLAY_INSTRUCTION_BLOCK_START,
    OVERLAY_MANAGED_BLOCK,
    get_global_instruction_path,
)
from aikito.subagent import SubagentPlan

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# link tests
# ---------------------------------------------------------------------------


class ClassifySymlinkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ok_valid_symlink(self) -> None:
        source = self.root / "source.md"
        source.write_text("content")
        link = self.root / "link.md"
        link.symlink_to(source)
        self.assertEqual(classify_symlink(link, source), SymlinkVerdict.OK)

    def test_dangling_symlink(self) -> None:
        nonexistent = self.root / "ghost.md"
        link = self.root / "link.md"
        link.symlink_to(nonexistent)
        self.assertEqual(classify_symlink(link, nonexistent), SymlinkVerdict.DANGLING)

    def test_wrong_target(self) -> None:
        source_a = self.root / "a.md"
        source_a.write_text("a")
        source_b = self.root / "b.md"
        source_b.write_text("b")
        link = self.root / "link.md"
        link.symlink_to(source_a)
        self.assertEqual(classify_symlink(link, source_b), SymlinkVerdict.WRONG_TARGET)

    def test_not_symlink_regular_file(self) -> None:
        path = self.root / "plain.md"
        path.write_text("plain")
        expected = self.root / "other.md"
        expected.write_text("other")
        self.assertEqual(classify_symlink(path, expected), SymlinkVerdict.NOT_SYMLINK)

    def test_missing_path(self) -> None:
        path = self.root / "missing.md"
        expected = self.root / "expected.md"
        self.assertEqual(classify_symlink(path, expected), SymlinkVerdict.MISSING)

    def test_status_mapping(self) -> None:
        self.assertEqual(symlink_verdict_to_status(SymlinkVerdict.OK), "OK")
        self.assertEqual(symlink_verdict_to_status(SymlinkVerdict.DANGLING), "CONFLICT")
        self.assertEqual(
            symlink_verdict_to_status(SymlinkVerdict.WRONG_TARGET), "CONFLICT"
        )
        self.assertEqual(
            symlink_verdict_to_status(SymlinkVerdict.NOT_SYMLINK), "CONFLICT"
        )
        self.assertEqual(symlink_verdict_to_status(SymlinkVerdict.MISSING), "MISSING")


# ---------------------------------------------------------------------------
# render_doctor_report tests
# ---------------------------------------------------------------------------


class RenderDoctorReportTest(unittest.TestCase):
    def _make_report(self) -> DoctorReport:
        return DoctorReport(
            sections=[
                DoctorSection(
                    name="Symlinks",
                    findings=[
                        Finding(status="OK", message="Global instructions OK"),
                        Finding(
                            status="FAIL",
                            message="Project foo: dangling symlink",
                            fix_hint="aikito sync project foo",
                        ),
                    ],
                ),
                DoctorSection(
                    name="Environment",
                    findings=[
                        Finding(status="WARN", message="opencode not found in $PATH"),
                    ],
                ),
            ]
        )

    def test_renders_section_names(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(report, is_tty=True, no_color=True)
        self.assertIn("Symlinks", rendered)
        self.assertIn("Environment", rendered)

    def test_renders_fix_hint(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(report, is_tty=True, no_color=True)
        self.assertIn("aikito sync project foo", rendered)

    def test_renders_structured_finding_details_and_actions(self) -> None:
        finding = Finding(
            status="WARN",
            message="MCP server cannot be adopted",
            resource="mcp/example",
            source="~/.codex/config.toml",
            reason="invalid TOML",
            actions=(FindingAction("Skip", "aikito adopt --skip mcp/example"),),
        )
        report = DoctorReport(
            sections=[DoctorSection(name="Adoption", findings=[finding])]
        )

        rendered = render_doctor_report(report, is_tty=False, no_color=True)

        self.assertIn("Resource: mcp/example", rendered)
        self.assertIn("Source: ~/.codex/config.toml", rendered)
        self.assertIn("Reason: invalid TOML", rendered)
        self.assertIn("Skip: aikito adopt --skip mcp/example", rendered)

    def test_summary_shows_counts(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(report, is_tty=True, no_color=True)
        self.assertIn("1 issue", rendered)
        self.assertIn("1 warning", rendered)

    def test_ascii_fallback(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(
            report, is_tty=False, no_color=True, use_unicode=False
        )
        self.assertIn("[OK]", rendered)
        self.assertIn("[FAIL]", rendered)
        self.assertIn("[WARN]", rendered)
        self.assertNotIn("╭", rendered)

    def test_all_ok_summary(self) -> None:
        report = DoctorReport(
            sections=[
                DoctorSection(
                    name="Test",
                    findings=[
                        Finding(status="OK", message="Everything fine"),
                    ],
                )
            ]
        )
        rendered = render_doctor_report(report, is_tty=True, no_color=True)
        self.assertIn("All checks passed", rendered)

    def test_box_right_border_alignment(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(report, is_tty=True, no_color=True)
        lines = rendered.splitlines()
        # Find all title box header lines (starting with ╭, │, or ╰)
        box_lines = [line for line in lines if line.startswith(("╭", "│", "╰"))]
        widths = [len(line) for line in box_lines]
        # All title box header lines across ALL sections must have identical width (max_title_w + 5)!
        self.assertEqual(
            len(set(widths)),
            1,
            msg=f"Title box lines have inconsistent widths: {widths}",
        )
        self.assertEqual(
            widths[0], 16
        )  # len("Environment") = 11 -> inner 14 -> total 16
        for line in box_lines:
            self.assertTrue(line.endswith(("╮", "│", "╯")))

    def test_use_unicode_defaults_to_true_even_if_not_tty(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(
            report, is_tty=False, no_color=True, use_unicode=True
        )
        self.assertIn("╭", rendered)
        self.assertIn("│", rendered)
        self.assertIn("✓", rendered)

    def test_use_unicode_follows_is_tty_when_unspecified(self) -> None:
        report = self._make_report()
        rendered = render_doctor_report(report, is_tty=False, no_color=True)
        self.assertIn("[OK]", rendered)
        self.assertIn("[FAIL]", rendered)
        self.assertIn("[WARN]", rendered)
        self.assertNotIn("╭", rendered)
        self.assertNotIn("✓", rendered)

    def test_fail_count(self) -> None:
        report = self._make_report()
        self.assertEqual(report.fail_count, 1)
        self.assertEqual(report.warn_count, 1)


# ---------------------------------------------------------------------------
# Doctor project runtime tests
# ---------------------------------------------------------------------------


class CheckProjectsTest(unittest.TestCase):
    def test_empty_project_leftover_is_not_invalid_config(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            (workspace / "projects" / "gone" / "memory" / "notes").mkdir(parents=True)
            write_agents(workspace, "[agents.codex]\n")

            section = check_projects(workspace, root)

        self.assertFalse(any("gone" in f.message for f in section.findings))

    def test_project_directory_with_files_but_no_config_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            notes = workspace / "projects" / "broken" / "memory" / "notes"
            notes.mkdir(parents=True)
            (notes / "keep.md").write_text("# Keep\n", encoding="utf-8")
            write_agents(workspace, "[agents.codex]\n")

            section = check_projects(workspace, root)

        failures = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("Project 'broken'" in f.message for f in failures))

    def test_reports_missing_native_instructions_with_sync_hint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = root / "project"
            definition = workspace / "projects" / "demo"
            project.mkdir()
            definition.mkdir(parents=True)
            write_agents(
                workspace, '[agents.codex]\nproject_instruction_path = "AGENTS.md"\n'
            )
            (definition / "agent.toml").write_text(
                f'path = "{project.as_posix()}"\nskills = []\n', encoding="utf-8"
            )
            (definition / "AGENTS.md").write_text("Rules\n", encoding="utf-8")
            (definition / "memory").mkdir()

            section = check_projects(workspace, root)

        failures = [finding for finding in section.findings if finding.status == "FAIL"]
        self.assertEqual(len(failures), 1)
        self.assertIn("Project 'demo': MISSING — 1 missing", failures[0].message)
        self.assertTrue(any(f.fix_hint == "aikito sync project demo" for f in failures))

    def test_conflict_suppresses_sync_hint_for_same_project(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project = root / "project"
            definition = workspace / "projects" / "demo"
            project.mkdir()
            (root / ".claude").mkdir()
            definition.mkdir(parents=True)
            write_agents(
                workspace,
                '[agents.codex]\nproject_instruction_path = "AGENTS.md"\n'
                "[agents.claude-code]\n"
                'project_instruction_path = ".claude/CLAUDE.md"\n',
            )
            (definition / "agent.toml").write_text(
                f'path = "{project.as_posix()}"\nskills = []\n', encoding="utf-8"
            )

            (definition / "AGENTS.md").write_text("Rules\n", encoding="utf-8")
            (definition / "memory").mkdir()
            (project / "AGENTS.md").write_text("Unmanaged\n", encoding="utf-8")

            section = check_projects(workspace, root)

        self.assertEqual(len(section.findings), 1)
        finding = section.findings[0]
        self.assertEqual(finding.status, "FAIL")
        self.assertIn("Project 'demo': CONFLICT", finding.message)
        self.assertIn("1 missing, 1 conflict", finding.message)
        self.assertEqual(finding.fix_hint, "aikito show project demo")

    def test_multiple_failing_projects_consolidates_sync_action(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project1_path = root / "p1"
            project2_path = root / "p2"
            project1_path.mkdir()
            project2_path.mkdir()
            project1_dir = workspace / "projects" / "p1"
            project2_dir = workspace / "projects" / "p2"
            project1_dir.mkdir(parents=True)
            project2_dir.mkdir(parents=True)
            write_agents(
                workspace, '[agents.codex]\nproject_instruction_path = "AGENTS.md"\n'
            )
            (project1_dir / "agent.toml").write_text(
                f'path = "{project1_path.as_posix()}"\nskills = []\n',
                encoding="utf-8",
            )
            (project2_dir / "agent.toml").write_text(
                f'path = "{project2_path.as_posix()}"\nskills = []\n',
                encoding="utf-8",
            )
            (project1_dir / "AGENTS.md").write_text("Rules\n", encoding="utf-8")
            (project2_dir / "AGENTS.md").write_text("Rules\n", encoding="utf-8")
            (project1_dir / "memory").mkdir()
            (project2_dir / "memory").mkdir()

            section = check_projects(workspace, root)

        failures = [finding for finding in section.findings if finding.status == "FAIL"]
        self.assertEqual(len(failures), 2)
        # Earlier project has empty fix_hint (not repeating redundant hint)
        self.assertEqual(failures[0].fix_hint, "")
        # Last project displays the consolidated 'aikito sync' action at the bottom
        self.assertEqual(failures[1].fix_hint, "aikito sync")

    def test_doctor_projects_copy_drift_hints_aikito_diff(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project_path = root / "demo"
            canonical_skill = workspace / "skills" / "my-skill"
            runtime_skill = project_path / ".agents" / "skills" / "my-skill"
            project_dir = workspace / "projects" / "demo"
            canonical_skill.mkdir(parents=True)
            runtime_skill.mkdir(parents=True)
            project_dir.mkdir(parents=True)
            write_agents(workspace, "[agents]\n")
            (project_dir / "agent.toml").write_text(
                f'path = "{project_path.as_posix()}"\nsync_mode = "copy"\nskills = ["my-skill"]\n',
                encoding="utf-8",
            )
            (canonical_skill / "SKILL.md").write_text("canonical\n", encoding="utf-8")
            (runtime_skill / "SKILL.md").write_text("modified\n", encoding="utf-8")

            section = check_projects(workspace, root)

        failures = [finding for finding in section.findings if finding.status == "FAIL"]
        self.assertEqual(len(failures), 1)
        self.assertIn("Project 'demo': DRIFT", failures[0].message)
        self.assertEqual(failures[0].fix_hint, "aikito diff project demo")

    def test_broken_project_skill_symlink_and_missing_canonical_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            project_path = root / "demo"
            project_dir = workspace / "projects" / "demo"
            (root / ".agents" / "skills").mkdir(parents=True)
            runtime_skills = project_path / ".agents" / "skills"
            runtime_skills.mkdir(parents=True)
            project_dir.mkdir(parents=True)
            write_agents(workspace, "[agents]\n")
            (project_dir / "agent.toml").write_text(
                f'path = "{project_path.as_posix()}"\nskills = ["missing-skill"]\n',
                encoding="utf-8",
            )
            (runtime_skills / "missing-skill").symlink_to(
                workspace / "skills" / "missing-skill"
            )

            projects_sec = check_projects(workspace, root)
            symlinks_sec = check_symlinks(workspace, root)

        proj_fails = [f for f in projects_sec.findings if f.status == "FAIL"]
        self.assertEqual(len(proj_fails), 1)
        self.assertIn("Project 'demo': CONFLICT", proj_fails[0].message)
        self.assertIn("canonical skill source missing", proj_fails[0].reason)
        self.assertEqual(proj_fails[0].fix_hint, "aikito show project demo")

        sym_fails = [f for f in symlinks_sec.findings if f.status == "FAIL"]
        self.assertEqual(sym_fails, [])


# ---------------------------------------------------------------------------
# Doctor check_config_syntax tests
# ---------------------------------------------------------------------------


class CheckConfigSyntaxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.aikito_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_minimal_toml_files(self) -> None:
        write_agents(self.aikito_dir, "[agents]\n")
        (self.aikito_dir / "skills.toml").write_text("skills = []\n")
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)

    def test_valid_toml_files_produce_ok_findings(self) -> None:
        self._write_minimal_toml_files()
        section = check_config_syntax(self.aikito_dir, self.home)
        fail_messages = [f.message for f in section.findings if f.status == "FAIL"]
        self.assertEqual(fail_messages, [], msg=f"Unexpected failures: {fail_messages}")

    def test_invalid_toml_produces_fail(self) -> None:
        self._write_minimal_toml_files()
        (self.aikito_dir / "skills.toml").write_text("not valid toml ::::\n")
        section = check_config_syntax(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any("skills.toml" in f.message for f in fails),
            msg=f"Expected skills.toml failure, got: {[f.message for f in fails]}",
        )

    def test_conflicted_toml_not_reported_as_parse_error(self) -> None:
        # When a TOML file has Git conflict markers, check_config_syntax must
        # silently skip it (check_conflict_markers already reports it).
        self._write_minimal_toml_files()
        (self.aikito_dir / "skills.toml").write_text(
            '<<<<<<< HEAD\nskills = ["a"]\n=======\nskills = ["b"]\n>>>>>>> branch\n',
            encoding="utf-8",
        )
        section = check_config_syntax(self.aikito_dir, self.home)
        # Must NOT produce a parse-error finding for skills.toml
        parse_error_findings = [
            f
            for f in section.findings
            if f.status == "FAIL" and "skills.toml" in f.message
        ]
        self.assertEqual(
            parse_error_findings,
            [],
            msg=f"check_config_syntax must skip conflicted TOML, got: {[f.message for f in parse_error_findings]}",
        )

    def test_missing_toml_produces_fail(self) -> None:
        # Don't create any files
        section = check_config_syntax(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any("agents: directory not found" in f.message for f in fails),
            msg="Expected missing Agent directory failure",
        )

    def test_missing_bundled_agent_fields_produce_fixable_warning(self) -> None:
        self._write_minimal_toml_files()
        write_agents(self.aikito_dir, '[agents.codex]\ndisplay_name = "Custom Codex"\n')

        section = check_config_syntax(self.aikito_dir, self.home)

        warnings = [
            finding
            for finding in section.findings
            if finding.status == "WARN"
            and "project_instruction_path" in finding.message
        ]
        self.assertTrue(warnings)
        self.assertTrue(all(f.fix_hint == "aikito doctor --fix" for f in warnings))

    def test_installed_unregistered_agent_produces_fixable_warning(self) -> None:
        self._write_minimal_toml_files()
        write_agents(
            self.aikito_dir,
            '[agents.codex]\ndisplay_name = "Codex"\n'
            'project_instruction_path = "AGENTS.md"\n'
            'instruction_path = ".codex/AGENTS.md"\n'
            'skills_path = ".agents/skills"\n'
            '\n[agents.codex.runner]\ncommand = ["codex", "{prompt}"]\n',
        )

        with patch(
            "aikito.doctor.detect_existing_agents",
            return_value=[("Grok Build", self.home / ".grok")],
        ):
            section = check_config_syntax(self.aikito_dir, self.home)

        warnings = [
            finding
            for finding in section.findings
            if finding.status == "WARN"
            and "agents/grok.toml: installed Agent is not registered" in finding.message
        ]
        self.assertTrue(warnings)
        self.assertTrue(all(f.fix_hint == "aikito doctor --fix" for f in warnings))

    def test_registered_undetected_agent_reported_as_offline(self) -> None:
        self._write_minimal_toml_files()
        write_agents(self.aikito_dir, '[agents.grok]\ndisplay_name = "Grok Build"\n')

        with patch("aikito.agents.shutil.which", return_value=None):
            section = check_config_syntax(self.aikito_dir, self.home)

        finding = next(
            finding
            for finding in section.findings
            if "offline on this host" in finding.message
        )
        self.assertEqual(finding.status, "OK")
        self.assertIn(
            "agents/grok.toml: registered Agent is offline on this host",
            finding.message,
        )

    def test_empty_native_config_reports_warn(self) -> None:
        self._write_minimal_toml_files()
        write_agents(
            self.aikito_dir,
            '[agents.agy]\ndisplay_name = "Antigravity CLI"\n[agents.agy.mcp]\nconfig_path = ".gemini/config/mcp_config.json"\nconfig_format = "agy_json"\n',
        )
        agy_cfg = self.home / ".gemini" / "config" / "mcp_config.json"
        agy_cfg.parent.mkdir(parents=True, exist_ok=True)
        agy_cfg.write_text("", encoding="utf-8")

        section = check_config_syntax(self.aikito_dir, self.home)
        warns = [
            f
            for f in section.findings
            if f.status == "WARN" and "empty file" in f.message
        ]
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0].fix_hint, "aikito sync mcp")

    def test_project_config_reports_offline_candidate_details(self) -> None:
        self._write_minimal_toml_files()
        proj_dir = self.aikito_dir / "projects" / "p1"
        proj_dir.mkdir(parents=True)
        (proj_dir / "agent.toml").write_text(
            '[paths]\nmac = "~/nonexistent_mac"\nwin = "D:/nonexistent_win"\n',
            encoding="utf-8",
        )
        section = check_config_syntax(self.aikito_dir, self.home)
        finding = next(
            f
            for f in section.findings
            if f.status == "OK" and "offline on this host" in f.message
        )
        self.assertIn("[mac] ~/nonexistent_mac", finding.message)
        self.assertIn("[win] D:/nonexistent_win", finding.message)


class CheckSymlinksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.aikito_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()

        write_agents(
            self.aikito_dir,
            """
[agents.claude-code]
display_name = "Claude Code"
skills_path = ".claude/skills"
""".strip(),
        )
        (self.aikito_dir / "skills.toml").write_text('skills = ["my-skill"]\n')
        skill_dir = self.aikito_dir / "skills" / "my-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("# My Skill")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_missing_skill_symlink_reports_fail(self) -> None:
        (self.home / ".claude" / "skills").mkdir(parents=True)

        section = check_symlinks(self.aikito_dir, self.home)
        fail_findings = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any(
                "Claude Code skills" in f.message
                or "Global skill 'my-skill': missing symlink" in f.message
                for f in fail_findings
            ),
            msg=f"Expected missing/conflict skill symlink failure, got: {[f.message for f in fail_findings]}",
        )

    def test_doctor_global_skills_parity_with_plan(self) -> None:
        container = self.home / ".agents" / "skills"
        container.mkdir(parents=True)
        # Create correct managed entry
        (container / "my-skill").symlink_to(self.aikito_dir / "skills" / "my-skill")
        # Create correct consumer link
        claude_skills = self.home / ".claude" / "skills"
        claude_skills.parent.mkdir(parents=True, exist_ok=True)
        claude_skills.symlink_to(container)

        section = check_symlinks(self.aikito_dir, self.home)
        fail_findings = [f for f in section.findings if f.status == "FAIL"]
        self.assertEqual(len(fail_findings), 0)
        self.assertTrue(
            any(
                "Global skills OK" in f.message
                for f in section.findings
                if f.status == "OK"
            )
        )

    def test_doctor_and_sync_dry_run_parity_on_unmanaged_directory_and_wrong_link(
        self,
    ) -> None:
        container = self.home / ".agents" / "skills"
        container.mkdir(parents=True)
        # Create unmanaged directory inside container (INV-GLB-03)
        (container / "unmanaged-dir").mkdir()
        # Create external symlink for consumer (INV-GLB-05)
        claude_skills = self.home / ".claude" / "skills"
        claude_skills.parent.mkdir(parents=True, exist_ok=True)
        external = self.root / "external"
        external.mkdir()
        claude_skills.symlink_to(external)

        # 1. Doctor explanation
        section = check_symlinks(self.aikito_dir, self.home)
        fail_findings = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any(
                "Claude Code skills" in f.message
                and "unauthorized destination" in f.message
                for f in fail_findings
            )
        )

        orphans = check_orphans(self.aikito_dir, self.home)
        orphan_fails = [f for f in orphans.findings if f.status == "FAIL"]
        self.assertFalse(any("unmanaged-dir" in f.message for f in orphan_fails))

        # 2. Plan / dry-run explanation
        from aikito.global_skills import build_global_skill_batch, plan_global_skills

        batch = build_global_skill_batch(
            self.aikito_dir, self.home, skills=["my-skill"], container_path=container
        )
        plan = plan_global_skills(batch, self.home, dry_run=True)
        consumer_conflicts = [op for op in plan.consumer_ops if op.action == "CONFLICT"]
        self.assertTrue(
            any("unauthorized destination" in op.reason for op in consumer_conflicts)
        )
        entry_conflicts = [op for op in plan.entry_ops if op.action == "CONFLICT"]
        self.assertFalse(
            any("unmanaged-dir" in str(op.target_path) for op in entry_conflicts)
        )

    def test_shared_same_object_instruction_target_is_not_rechecked(self) -> None:
        shared = self.home / ".shared" / "AGENTS.md"
        shared.parent.mkdir()
        global_source = self.aikito_dir / "global" / "AGENTS.md"
        global_source.parent.mkdir()
        global_source.write_text("# Global\n", encoding="utf-8")
        shared.symlink_to(global_source)
        write_agents(
            self.aikito_dir,
            """
[agents.custom-a]
display_name = "Custom A"
instruction_path = ".shared/AGENTS.md"

[agents.custom-b]
display_name = "Custom B"
instruction_path = ".shared/AGENTS.md"
""".strip(),
        )

        with patch(
            "aikito.doctor.classify_symlink", wraps=classify_symlink
        ) as classify:
            section = check_symlinks(self.aikito_dir, self.home)

        self.assertEqual(classify.call_count, 0)
        self.assertTrue(
            any(
                f.status == "OK"
                and "Global instructions OK (1 targets across 2 agents)" in f.message
                for f in section.findings
            )
        )


# ---------------------------------------------------------------------------
# Doctor check_orphans tests
# ---------------------------------------------------------------------------


class CheckOrphansTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.aikito_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()

        write_agents(
            self.aikito_dir,
            """
[agents.claude-code]
display_name = "Claude Code"
[agents.claude-code.mcp]
config_path = ".claude.json"
config_format = "claude_json"
name_style = "verbatim"
""".strip(),
        )
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)
        (self.aikito_dir / "skills.toml").write_text("skills = []\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unmanaged_user_mcp_is_not_reported_as_orphan(self) -> None:
        # mcps/ defines active server 'active-server'
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        (self.aikito_dir / "mcps/active-server.toml").write_text(
            """
transport = "remote"
url = "https://example.com/active"
agents = ["claude-code"]
""".strip()
        )
        # .claude.json contains 'active-server' AND 'user-custom-server'
        (self.home / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "active-server": {
                            "type": "http",
                            "url": "https://example.com/active",
                        },
                        "user-custom-server": {
                            "type": "http",
                            "url": "https://user.com",
                        },
                    }
                }
            )
        )
        # mcp-state.json has NO record of user-custom-server
        state_dir = self.home / ".local/state/aikito"
        state_dir.mkdir(parents=True)
        (state_dir / "mcp-state.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": {
                        "claude-code:active-server": {
                            "config_path": str(self.home / ".claude.json"),
                            "target_name": "active-server",
                        }
                    },
                }
            )
        )

        section = check_orphans(self.aikito_dir, self.home)
        fails = [f.message for f in section.findings if f.status == "FAIL"]
        self.assertEqual(
            fails,
            [],
            msg=f"User custom server should not be reported as orphan: {fails}",
        )

    def test_empty_project_leftover_is_reported_as_fixable_warning(self) -> None:
        (self.aikito_dir / "projects" / "gone" / "memory" / "notes").mkdir(parents=True)

        section = check_orphans(self.aikito_dir, self.home)

        warnings = [f for f in section.findings if "projects/gone" in f.message]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].status, "WARN")
        self.assertEqual(warnings[0].fix_hint, "aikito doctor --fix")

    def test_residual_previously_managed_mcp_is_reported_as_orphan(self) -> None:
        # mcps directory has NO servers defined
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        # .claude.json contains 'old-removed-server'
        (self.home / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "old-removed-server": {
                            "type": "http",
                            "url": "https://example.com/old",
                        },
                    }
                }
            )
        )
        # mcp-state.json DOES record old-removed-server as previously managed
        state_dir = self.home / ".local/state/aikito"
        state_dir.mkdir(parents=True)
        (state_dir / "mcp-state.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "entries": {
                        "claude-code:old-removed-server": {
                            "config_path": str(self.home / ".claude.json"),
                            "target_name": "old-removed-server",
                        }
                    },
                }
            )
        )

        section = check_orphans(self.aikito_dir, self.home)
        fails = [f.message for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any("residual managed MCP entry 'old-removed-server'" in m for m in fails),
            msg=f"Expected residual orphan error, got: {fails}",
        )

    def test_orphan_skill_directory_is_reported_as_warning(self) -> None:
        skills_dir = self.aikito_dir / "skills"
        skills_dir.mkdir()
        (skills_dir / "orphan-skill-dir").mkdir()

        section = check_orphans(self.aikito_dir, self.home)
        warn_findings = [f for f in section.findings if f.status == "WARN"]
        self.assertTrue(
            any(
                "skills/orphan-skill-dir: empty directory, safe to delete" in f.message
                for f in warn_findings
            ),
            msg=f"Expected empty orphan skill directory warning, got: {[f.message for f in warn_findings]}",
        )
        self.assertTrue(
            any(
                "Remove the empty directory manually:" in f.fix_hint
                for f in warn_findings
            ),
            msg=f"Expected manual removal fix_hint for empty orphan skill, got: {[f.fix_hint for f in warn_findings]}",
        )

        # Add a file to make it non-empty
        (skills_dir / "orphan-skill-dir" / "SKILL.md").write_text("dummy")
        section2 = check_orphans(self.aikito_dir, self.home)
        warn_findings2 = [f for f in section2.findings if f.status == "WARN"]
        self.assertTrue(
            any(
                "skills/orphan-skill-dir: orphan skill directory (not in skills.toml or any project agent.toml)"
                in f.message
                for f in warn_findings2
            ),
            msg=f"Expected non-empty orphan skill directory warning, got: {[f.message for f in warn_findings2]}",
        )

    def test_dangling_symlink_in_orphan_skill_directory_not_reported_as_empty(
        self,
    ) -> None:
        skills_dir = self.aikito_dir / "skills"
        skills_dir.mkdir(exist_ok=True)
        orphan_dir = skills_dir / "orphan-with-dangling"
        orphan_dir.mkdir()

        # Create a dangling symlink inside orphan skill dir
        (orphan_dir / "broken.link").symlink_to(self.root / "nonexistent")

        section = check_orphans(self.aikito_dir, self.home)
        warn_findings = [f for f in section.findings if f.status == "WARN"]
        self.assertTrue(
            any(
                "skills/orphan-with-dangling: orphan skill directory" in f.message
                for f in warn_findings
            ),
            msg=f"Expected non-empty warning for orphan skill with dangling symlink, got: {[f.message for f in warn_findings]}",
        )
        self.assertFalse(
            any(
                "skills/orphan-with-dangling: empty directory" in f.message
                for f in warn_findings
            ),
            msg="Dangling symlink inside orphan skill dir must not be reported as empty directory",
        )


# ---------------------------------------------------------------------------
# Doctor check_environment basic tests
# ---------------------------------------------------------------------------


class CheckEnvironmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.aikito_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        # Create minimal projects dir so iteration doesn't crash
        (self.aikito_dir / "projects").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_no_env_var_produces_ok_finding(self) -> None:
        with patch.dict("os.environ", {}, clear=False):
            env = {
                k: v for k, v in __import__("os").environ.items() if k != "AIKITO_DIR"
            }
            with patch.dict("os.environ", env, clear=True):
                section = check_environment(self.aikito_dir, self.home)
        ok_messages = [f.message for f in section.findings if f.status == "OK"]
        self.assertTrue(
            any("AIKITO_DIR not set" in m for m in ok_messages),
            msg=f"Expected AIKITO_DIR not set OK, got: {ok_messages}",
        )

    def test_wrong_env_var_produces_warn(self) -> None:
        wrong_path = str(self.root / "wrong")
        with patch.dict("os.environ", {"AIKITO_DIR": wrong_path}):
            section = check_environment(self.aikito_dir, self.home)
        warn_messages = [f.message for f in section.findings if f.status == "WARN"]
        self.assertTrue(
            any("AIKITO_DIR" in m for m in warn_messages),
            msg=f"Expected AIKITO_DIR warning, got: {warn_messages}",
        )

    def test_agent_cli_found_omits_uninstalled_warnings(self) -> None:
        def fake_which(cmd: str) -> str | None:
            return "/usr/local/bin/agy" if cmd == "agy" else None

        with patch("shutil.which", side_effect=fake_which):
            section = check_environment(self.aikito_dir, self.home)

        cli_warns = [
            f.message
            for f in section.findings
            if f.status == "WARN" and "CLI not found" in f.message
        ]
        self.assertEqual(cli_warns, [])
        self.assertTrue(
            any(
                "agy CLI found" in f.message
                for f in section.findings
                if f.status == "OK"
            )
        )

    def test_no_agent_clis_found_produces_single_warn(self) -> None:
        with patch("shutil.which", return_value=None):
            section = check_environment(self.aikito_dir, self.home)

        no_cli_warns = [
            f.message
            for f in section.findings
            if f.status == "WARN" and "No supported agent CLI found" in f.message
        ]
        self.assertEqual(len(no_cli_warns), 1)


# ---------------------------------------------------------------------------
# Doctor check_drift and check_security tests
# ---------------------------------------------------------------------------


class CheckDriftAndSecurityTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.aikito_dir.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        # Marker directory: simulate an installed Claude Code so canonical
        # detection passes without depending on the host PATH.
        (self.home / ".claude").mkdir()

        write_agents(
            self.aikito_dir,
            """
[agents.claude-code]
display_name = "Claude Code"
[agents.claude-code.mcp]
config_path = ".claude.json"
config_format = "claude_json"
""".strip(),
        )
        (self.aikito_dir / "skills.toml").write_text("skills = []\n")
        (self.aikito_dir / "mcps").mkdir(parents=True, exist_ok=True)
        (self.aikito_dir / "mcps/test-server.toml").write_text(
            """
transport = "remote"
url = "https://example.com"
agents = ["claude-code"]
""".strip()
        )
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_unreadable_mcp_config_reports_fail_instead_of_crashing(self) -> None:
        cfg = self.home / ".claude.json"
        cfg.write_text("corrupt binary data")

        orig_read_text = Path.read_text

        def mock_read_text(self_path, *args, **kwargs):
            if self_path.name == ".claude.json":
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            return orig_read_text(self_path, *args, **kwargs)

        with patch.object(Path, "read_text", side_effect=mock_read_text, autospec=True):
            from aikito.doctor import check_config_syntax, check_drift

            syntax_section = check_config_syntax(self.aikito_dir, self.home)
            drift_section = check_drift(self.aikito_dir, self.home)

            syntax_fails = [f for f in syntax_section.findings if f.status == "FAIL"]
            drift_fails = [f for f in drift_section.findings if f.status == "FAIL"]

            self.assertTrue(
                any(
                    "Claude Code config: read/parse error" in f.message
                    for f in syntax_fails
                ),
                msg=f"Expected syntax read error FAIL, got: {[f.message for f in syntax_fails]}",
            )
            self.assertTrue(
                any(
                    "claude-code × test-server: config parse error" in f.message
                    for f in drift_fails
                ),
                msg=f"Expected drift read error FAIL, got: {[f.message for f in drift_fails]}",
            )

    def test_check_security_runs_cleanly(self) -> None:
        (self.aikito_dir / ".gitignore").write_text("/.local/\n")

        section = check_security(self.aikito_dir, self.home)
        self.assertEqual(section.name, "Security")
        self.assertTrue(len(section.findings) > 0)

    def test_check_security_windows_developer_mode(self) -> None:
        (self.aikito_dir / ".gitignore").write_text("/.local/\n")
        with patch("aikito.doctor.is_windows", return_value=True):
            with patch("aikito.doctor.can_symlink", return_value=True):
                sec = check_security(self.aikito_dir, self.home)
                self.assertTrue(
                    any(
                        "Developer Mode" in f.message and f.status == "OK"
                        for f in sec.findings
                    )
                )

            with patch("aikito.doctor.can_symlink", return_value=False):
                sec = check_security(self.aikito_dir, self.home)
                self.assertTrue(
                    any(
                        "Developer Mode" in f.message and f.status == "FAIL"
                        for f in sec.findings
                    )
                )

    def test_missing_managed_subagent_is_reported_in_drift(self) -> None:
        missing_target = self.home / ".copilot" / "agents" / "formatter.agent.md"
        target = ConfigTarget(
            path=missing_target,
            logical_identity="formatter",
            agent="github-copilot",
        )
        op = ConfigOperation(
            target=target,
            action="CREATE",
            reason="Target file does not exist",
        )
        plan = SubagentPlan(operations=(op,), file_plans=())

        with patch(
            "aikito.workspace.inspection.build_subagent_plan", return_value=plan
        ):
            section = check_drift(self.aikito_dir, self.home)

        failures = [finding for finding in section.findings if finding.status == "FAIL"]
        self.assertTrue(
            any(
                "github-copilot/formatter: managed subagent missing" in finding.message
                and finding.fix_hint == "aikito sync subagents"
                for finding in failures
            )
        )

    def test_missing_mcp_credential_suggests_refreshing_shell(self) -> None:
        spec = AgentSpec(
            agent="agy",
            server="atlassian-rovo",
            config_path=self.home / ".gemini/config/mcp_config.json",
            config_format="agy_json",
            target_name="atlassian-rovo",
            desired={"headers": {}},
            missing_credential_env="ATLASSIAN_ROVO_TOKEN",
        )

        with (
            patch("aikito.workspace.inspection.load_agent_specs", return_value=[spec]),
            patch(
                "aikito.workspace.inspection.WorkspaceInspectionContext.mcp_status",
                return_value="DRIFT",
            ),
            patch(
                "aikito.workspace.inspection.build_subagent_plan",
                return_value=SubagentPlan(operations=(), file_plans=()),
            ),
        ):
            section = check_drift(self.aikito_dir, self.home)

        warnings = [finding for finding in section.findings if finding.status == "WARN"]
        self.assertTrue(
            any(
                "credential-dependent MCP config differs" in finding.message
                and "ATLASSIAN_ROVO_TOKEN" in finding.message
                and finding.fix_hint == "open a new shell and run: aikito doctor"
                for finding in warnings
            )
        )
        self.assertFalse(
            any(finding.fix_hint == "aikito sync mcp" for finding in warnings)
        )

    def test_check_drift_distinguishes_update_and_drift_hints(self) -> None:
        spec_update = AgentSpec(
            agent="claude",
            server="srv1",
            config_path=self.home / ".claude.json",
            config_format="claude_json",
            target_name="srv1",
            desired={"url": "https://v2.com"},
        )
        spec_drift = AgentSpec(
            agent="claude",
            server="srv2",
            config_path=self.home / ".claude.json",
            config_format="claude_json",
            target_name="srv2",
            desired={"url": "https://v1.com"},
        )

        def eval_status(spec: AgentSpec, **kwargs: Any) -> str:
            return "UPDATE" if spec.server == "srv1" else "DRIFT"

        with (
            patch(
                "aikito.workspace.inspection.load_agent_specs",
                return_value=[spec_update, spec_drift],
            ),
            patch(
                "aikito.workspace.inspection.WorkspaceInspectionContext.mcp_status",
                side_effect=eval_status,
            ),
            patch(
                "aikito.workspace.inspection.build_subagent_plan",
                return_value=SubagentPlan(operations=(), file_plans=()),
            ),
        ):
            section = check_drift(self.aikito_dir, self.home)

        failures = [f for f in section.findings if f.status == "FAIL"]
        self.assertEqual(len(failures), 2)
        f_update = next(f for f in failures if "srv1" in f.message)
        f_drift = next(f for f in failures if "srv2" in f.message)

        # UPDATE suggests normal sync; DRIFT suggests --force
        self.assertEqual(f_update.fix_hint, "aikito sync mcp")
        self.assertEqual(f_drift.fix_hint, "aikito sync mcp --force")


# ---------------------------------------------------------------------------
# run_doctor integration test on the real workspace
# ---------------------------------------------------------------------------


class AdoptionDoctorTest(unittest.TestCase):
    def test_adoption_section_reuses_actionable_findings_as_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            workspace = root / "workspace"
            home = root / "home"
            (workspace / "global").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)
            source = home / ".codex" / "config.toml"
            source.write_text(
                '[mcp_servers."../escape"]\nurl = "https://example.com/mcp"\n',
                encoding="utf-8",
            )

            section = check_adoption(workspace, home)

        finding = next(
            item for item in section.findings if item.code == "adopt.invalid_mcp"
        )
        self.assertEqual(section.name, "Adoption")
        self.assertEqual(finding.status, "WARN")
        self.assertEqual(finding.source, str(source))
        self.assertEqual(
            finding.actions[0].command, "aikito adopt --skip mcp/../escape"
        )


class RunDoctorIntegrationTest(unittest.TestCase):
    def test_run_doctor_returns_report(self) -> None:
        # Run against the actual aikito workspace (read-only)
        report = run_doctor(ROOT, Path(tempfile.gettempdir()))
        self.assertIsInstance(report, DoctorReport)
        self.assertTrue(len(report.sections) == 12)
        # All section names present
        names = {s.name for s in report.sections}
        for expected in (
            "Symlinks",
            "Orphans",
            "LocalState",
            "Memory",
            "Configuration",
            "Drift",
            "Security",
            "Environment",
            "Adoption",
            "ConflictMarkers",
            "Projects",
            "Validation",
        ):
            self.assertIn(expected, names)

    def test_run_doctor_calls_on_progress(self) -> None:
        stages_called: list[object] = []
        report = run_doctor(
            ROOT,
            Path(tempfile.gettempdir()),
            on_progress=stages_called.append,
        )
        self.assertIsInstance(report, DoctorReport)
        self.assertEqual(
            stages_called,
            [
                "Symlinks",
                "Orphans",
                "LocalState",
                "Memory",
                "Drift",
                "Security",
                "Environment",
                "Adoption",
                "ConflictMarkers",
                "Projects",
                "Validation",
                "Configuration",
                None,
            ],
        )

    def test_memory_integrity_cross_note_check_does_not_crash_on_real_workspace(
        self,
    ) -> None:
        # Real-workspace run is a smoke test only — it may legitimately surface
        # existing dangling links, which is the point of the check, not a bug.
        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(ROOT, Path(tempfile.gettempdir()))
        self.assertEqual(section.name, "Memory")


class CrossNoteWikilinkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.home = self.root / "home"
        self.home.mkdir()
        mem = self.aikito_dir / "memory"
        self.notes_dir = mem / "notes"
        self.notes_dir.mkdir(parents=True)
        (mem / "index.md").write_text("- [[note-a]]\n- [[note-b]]\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dangling_cross_note_link_reported(self) -> None:
        from aikito.doctor import check_memory_integrity

        (self.notes_dir / "note-a.md").write_text("See [[note-b]] and [[ghost-note]].")
        (self.notes_dir / "note-b.md").write_text("No links here.")
        section = check_memory_integrity(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any("note-a" in f.message and "ghost-note" in f.message for f in fails),
            msg=f"Expected dangling cross-note link FAIL, got: {[f.message for f in fails]}",
        )

    def test_valid_cross_note_link_produces_no_fail(self) -> None:
        from aikito.doctor import check_memory_integrity

        (self.notes_dir / "note-a.md").write_text("See [[note-b]].")
        (self.notes_dir / "note-b.md").write_text("No links here.")
        section = check_memory_integrity(self.aikito_dir, self.home)
        fails = [
            f
            for f in section.findings
            if f.status == "FAIL" and "links to" in f.message
        ]
        self.assertEqual(fails, [])

    def test_cross_scope_links(self) -> None:
        from aikito.doctor import check_memory_integrity

        for proj in ("alpha", "beta"):
            (self.aikito_dir / "projects" / proj / "memory" / "notes").mkdir(
                parents=True
            )
        alpha = self.aikito_dir / "projects" / "alpha" / "memory" / "notes"
        beta = self.aikito_dir / "projects" / "beta" / "memory" / "notes"
        (self.notes_dir / "g-note.md").write_text("x")
        (beta / "b-note.md").write_text("x")
        (alpha / "a-note.md").write_text(
            "[[g-note]] [[global/g-note]] [[beta/b-note]] [[beta/ghost]] [[nope]]"
        )
        section = check_memory_integrity(self.aikito_dir, self.home)
        msgs = [
            f.message
            for f in section.findings
            if f.status == "FAIL" and "links to" in f.message
        ]
        self.assertEqual(len(msgs), 2, msg=msgs)
        self.assertTrue(any("[[beta/ghost]]" in m for m in msgs))
        self.assertTrue(any("[[nope]]" in m for m in msgs))


# ---------------------------------------------------------------------------
# check_memory_integrity (freshness) tests
# ---------------------------------------------------------------------------


class CheckMemoryFreshnessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.notes_dir = self.aikito_dir / "memory" / "notes"
        self.notes_dir.mkdir(parents=True)
        self.home = self.root / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_no_notes_reports_ok(self) -> None:
        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(self.aikito_dir, self.home)
        self.assertEqual(section.name, "Memory")
        self.assertTrue(all(f.status == "OK" for f in section.findings))

    def test_untracked_note_is_skipped_not_flagged(self) -> None:
        # A note with no git history (no repo at all here) should not crash
        # or be reported, since staleness can't be determined without history.
        (self.notes_dir / "orphan.md").write_text("content")
        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(self.aikito_dir, self.home)
        warns = [f for f in section.findings if f.status == "WARN"]
        self.assertEqual(warns, [])

    def test_stale_note_detected_via_git_history(self) -> None:
        import subprocess as sp

        sp.run(["git", "init", str(self.aikito_dir)], check=True, capture_output=True)
        sp.run(
            [
                "git",
                "-C",
                str(self.aikito_dir),
                "config",
                "user.email",
                "t@example.com",
            ],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "config", "user.name", "t"],
            check=True,
            capture_output=True,
        )

        note = self.notes_dir / "old-note.md"
        note.write_text("stale content")
        old_date = "2020-01-01T00:00:00"
        env = {"GIT_AUTHOR_DATE": old_date, "GIT_COMMITTER_DATE": old_date}
        import os

        full_env = {**os.environ, **env}
        sp.run(
            ["git", "-C", str(self.aikito_dir), "add", "memory/notes/old-note.md"],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "commit", "-m", "add old note"],
            check=True,
            capture_output=True,
            env=full_env,
        )

        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(self.aikito_dir, self.home)
        warns = [f for f in section.findings if f.status == "WARN"]
        self.assertTrue(
            any("old-note" in f.message for f in warns),
            msg=f"Expected old-note staleness WARN, got: {[f.message for f in section.findings]}",
        )

    def test_fresh_note_not_flagged(self) -> None:
        import subprocess as sp

        sp.run(["git", "init", str(self.aikito_dir)], check=True, capture_output=True)
        sp.run(
            [
                "git",
                "-C",
                str(self.aikito_dir),
                "config",
                "user.email",
                "t@example.com",
            ],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "config", "user.name", "t"],
            check=True,
            capture_output=True,
        )

        note = self.notes_dir / "new-note.md"
        note.write_text("fresh content")
        sp.run(
            ["git", "-C", str(self.aikito_dir), "add", "memory/notes/new-note.md"],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "commit", "-m", "add new note"],
            check=True,
            capture_output=True,
        )

        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(self.aikito_dir, self.home)
        warns = [f for f in section.findings if f.status == "WARN"]
        self.assertEqual(warns, [])

    def test_fresh_note_project_override_uses_actual_stale_days(self) -> None:
        import shutil
        import subprocess as sp

        shutil.rmtree(self.notes_dir, ignore_errors=True)

        sp.run(["git", "init", str(self.aikito_dir)], check=True, capture_output=True)
        sp.run(
            [
                "git",
                "-C",
                str(self.aikito_dir),
                "config",
                "user.email",
                "t@example.com",
            ],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "config", "user.name", "t"],
            check=True,
            capture_output=True,
        )

        proj_dir = self.aikito_dir / "projects" / "p1"
        proj_notes = proj_dir / "memory" / "notes"
        proj_notes.mkdir(parents=True)
        (proj_dir / "agent.toml").write_text("[memory]\nstale_days = 7\n")
        (proj_notes / "proj-note.md").write_text("content")

        sp.run(
            ["git", "-C", str(self.aikito_dir), "add", "projects/p1"],
            check=True,
            capture_output=True,
        )
        sp.run(
            ["git", "-C", str(self.aikito_dir), "commit", "-m", "add proj note"],
            check=True,
            capture_output=True,
        )

        from aikito.doctor import check_memory_integrity

        section = check_memory_integrity(self.aikito_dir, self.home)
        ok_messages = [f.message for f in section.findings if f.status == "OK"]
        self.assertIn("No memory notes older than 7 days", ok_messages)


class DoctorJsonSerialisableTest(unittest.TestCase):
    def test_doctor_json_serialisable(self) -> None:
        report = run_doctor(ROOT, Path(tempfile.gettempdir()))
        data = {
            "sections": [
                {
                    "name": s.name,
                    "findings": [
                        {
                            "status": f.status,
                            "message": f.message,
                            "fix_hint": f.fix_hint,
                        }
                        for f in s.findings
                    ],
                }
                for s in report.sections
            ],
            "fail_count": report.fail_count,
            "warn_count": report.warn_count,
        }
        # Must not raise
        serialised = json.dumps(data)
        parsed = json.loads(serialised)
        self.assertEqual(parsed["fail_count"], report.fail_count)


class MemoryFormatAndNamingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.home = self.root / "home"
        self.home.mkdir()
        mem = self.aikito_dir / "memory"
        self.notes_dir = mem / "notes"
        self.notes_dir.mkdir(parents=True)
        self.index_file = mem / "index.md"
        self.index_file.write_text("- [[valid-note|Valid Note]]\n")
        (self.notes_dir / "valid-note.md").write_text("# Valid Note")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_invalid_note_filename_fails(self) -> None:
        from aikito.doctor import check_memory_integrity

        (self.notes_dir / "Invalid_Name.md").write_text("# Invalid")
        (self.notes_dir / ("a" * 51 + ".md")).write_text("# Too Long")
        self.index_file.write_text(
            "- [[valid-note|Valid Note]]\n- [[Invalid_Name|Invalid]]\n- [["
            + "a" * 51
            + "|Too Long]]\n"
        )
        section = check_memory_integrity(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(
            any(
                "Invalid_Name" in f.message and "invalid filename" in f.message
                for f in fails
            )
        )
        self.assertTrue(
            any(
                "a" * 51 in f.message and "invalid filename" in f.message for f in fails
            )
        )

    def test_legacy_index_is_ignored(self) -> None:
        from aikito.doctor import check_memory_integrity

        (self.notes_dir / "note-b.md").write_text("# Note B")
        self.index_file.write_text(
            "- [[valid-note|Valid Note]]\n- [[note-b]] — Trailing Description\n"
        )
        section = check_memory_integrity(self.aikito_dir, self.home)
        self.assertFalse(
            any("index" in finding.message for finding in section.findings)
        )

    def test_note_without_category_is_valid(self) -> None:
        from aikito.doctor import check_memory_integrity

        (self.notes_dir / "bad.md").write_text("# Bad\n", encoding="utf-8")

        section = check_memory_integrity(self.aikito_dir, self.home)
        related = [
            finding
            for finding in section.findings
            if "bad" in finding.message or "bad" in finding.fix_hint
        ]

        self.assertEqual(related, [])

    def test_nested_note_directories_warn_that_they_are_not_scanned(self) -> None:
        from aikito.doctor import check_memory_integrity

        nested = self.notes_dir / "archive"
        nested.mkdir()
        (nested / "hidden.md").write_text("# Hidden\n", encoding="utf-8")

        section = check_memory_integrity(self.aikito_dir, self.home)
        warnings = [
            finding
            for finding in section.findings
            if finding.status == "WARN" and "archive/" in finding.message
        ]

        self.assertEqual(len(warnings), 1)
        self.assertIn("is not scanned", warnings[0].message)
        self.assertIn("directly", warnings[0].fix_hint)


class DoctorFixesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.aikito_dir = self.root / "aikito"
        self.home = self.root / "home"
        self.home.mkdir()
        mem = self.aikito_dir / "memory"
        self.notes_dir = mem / "notes"
        self.notes_dir.mkdir(parents=True)
        self.index_file = mem / "index.md"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_run_doctor_fixes_removes_only_empty_project_leftovers(self) -> None:
        from aikito.doctor import run_doctor_fixes

        projects = self.aikito_dir / "projects"
        (projects / "gone" / "memory" / "notes").mkdir(parents=True)
        kept_notes = projects / "kept" / "memory" / "notes"
        kept_notes.mkdir(parents=True)
        (kept_notes / "keep.md").write_text("# Keep\n", encoding="utf-8")

        result = run_doctor_fixes(self.aikito_dir, self.home)

        self.assertFalse((projects / "gone").exists())
        self.assertTrue((kept_notes / "keep.md").is_file())
        self.assertTrue(any("projects/gone" in fix for fix in result))

    def test_run_doctor_fixes_adds_missing_agent_fields_without_overwrite(self) -> None:
        from aikito.doctor import run_doctor_fixes

        self.aikito_dir.mkdir(exist_ok=True)
        agents_path = self.aikito_dir / "agents" / "codex.toml"
        agents_path.parent.mkdir(exist_ok=True)
        agents_path.write_text(
            '[agents.codex]\ndisplay_name = "Custom Codex"\n', encoding="utf-8"
        )

        result = run_doctor_fixes(self.aikito_dir, self.home)

        with agents_path.open("rb") as config_file:
            codex = tomllib.load(config_file)["agents"]["codex"]
        self.assertEqual(codex["display_name"], "Custom Codex")
        self.assertEqual(codex["project_instruction_path"], "AGENTS.md")
        self.assertEqual(codex["runner"]["command"][0], "codex")
        self.assertTrue(any("project_instruction_path" in fix for fix in result))

    def test_run_doctor_fixes_registers_installed_supported_agent(self) -> None:
        from aikito.doctor import run_doctor_fixes

        self.aikito_dir.mkdir(exist_ok=True)
        agents_path = self.aikito_dir / "agents" / "grok.toml"
        agents_path.parent.mkdir(exist_ok=True)
        (self.home / ".grok").mkdir()

        with patch("aikito.init.shutil.which", return_value=None):
            result = run_doctor_fixes(self.aikito_dir, self.home)

        with agents_path.open("rb") as config_file:
            grok = tomllib.load(config_file)["agents"]["grok"]
        self.assertEqual(grok["project_instruction_path"], "AGENTS.md")
        self.assertEqual(grok["runner"]["command"][0], "grok")
        self.assertTrue(any("agents/grok.toml" in fix for fix in result))

    def test_check_projects_reports_offline_project_as_ok(self) -> None:
        workspace = self.aikito_dir
        definition = workspace / "projects" / "p1"
        definition.mkdir(parents=True)
        (definition / "agent.toml").write_text(
            '[paths]\nmac = "~/nonexistent_mac"\nwin = "D:/nonexistent_win"\n',
            encoding="utf-8",
        )
        section = check_projects(workspace, self.home)
        oks = [
            f
            for f in section.findings
            if f.status == "OK" and "offline on this host" in f.message
        ]
        self.assertEqual(len(oks), 1)
        self.assertIn("Project 'p1': offline on this host", oks[0].message)
        self.assertFalse(any(f.status == "FAIL" for f in section.findings))

    def test_run_doctor_fixes_ignores_legacy_index(self) -> None:
        from aikito.doctor import run_doctor_fixes

        # 1. Existing note
        (self.notes_dir / "existing-note.md").write_text(
            "# Existing Title\nContent", encoding="utf-8"
        )
        # 2. Missing note (not in index)
        (self.notes_dir / "missing-note.md").write_text(
            "# Missing Title\nContent", encoding="utf-8"
        )
        # 3. Bare note (format normalization)
        (self.notes_dir / "bare-note.md").write_text(
            "# Bare Note Title\nContent", encoding="utf-8"
        )
        # 4. Old format note
        (self.notes_dir / "old-format.md").write_text(
            "# Old Title\nContent", encoding="utf-8"
        )

        # index.md with dangling note, bare note, old format note, but missing "missing-note"
        self.index_file.write_text(
            "- [[existing-note|Existing Title]]\n"
            "- [[ghost-note|Dangling Note]]\n"
            "- [[bare-note]]\n"
            "- [[old-format]] — Custom Description\n",
            encoding="utf-8",
        )

        original_index = self.index_file.read_text(encoding="utf-8")
        result = run_doctor_fixes(self.aikito_dir, self.home)

        self.assertEqual(result, [])
        self.assertEqual(self.index_file.read_text(encoding="utf-8"), original_index)
        for note in self.notes_dir.glob("*.md"):
            self.assertNotIn("category:", note.read_text(encoding="utf-8"))


class ConflictMarkersTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.aikito_dir = Path(self.tmp.name)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        # Minimal workspace structure
        for name in ("layout.toml", "skills.toml"):
            (self.aikito_dir / name).write_text("", encoding="utf-8")
        (self.aikito_dir / "agents").mkdir(exist_ok=True)
        (self.aikito_dir / "subagents").mkdir(exist_ok=True)
        (self.aikito_dir / "mcps").mkdir()
        (self.aikito_dir / "projects").mkdir()
        self.notes_dir = self.aikito_dir / "memory" / "notes"
        self.notes_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_note(self, name: str, content: str) -> Path:
        p = self.notes_dir / f"{name}.md"
        p.write_text(content, encoding="utf-8")
        return p

    # ------------------------------------------------------------------
    # Clean cases
    # ------------------------------------------------------------------

    def test_no_notes_no_files_reports_ok(self) -> None:
        section = check_conflict_markers(self.aikito_dir, self.home)
        self.assertFalse(any(f.status == "FAIL" for f in section.findings))
        ok_msgs = [f.message for f in section.findings if f.status == "OK"]
        self.assertTrue(any("No conflict markers detected" in m for m in ok_msgs))

    def test_clean_note_reports_ok(self) -> None:
        self._make_note("clean", "# Clean Note\n\nNo conflicts here.\n")
        section = check_conflict_markers(self.aikito_dir, self.home)
        self.assertFalse(any(f.status == "FAIL" for f in section.findings))

    def test_clean_toml_reports_ok(self) -> None:
        (self.aikito_dir / "skills.toml").write_text(
            'skills = ["my-skill"]\n', encoding="utf-8"
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        self.assertFalse(any(f.status == "FAIL" for f in section.findings))

    # ------------------------------------------------------------------
    # Markdown conflict detection
    # ------------------------------------------------------------------

    def test_conflict_in_markdown_note_reports_fail(self) -> None:
        self._make_note(
            "conflicted",
            "# Note\n<<<<<<< HEAD\nversion A\n=======\nversion B\n>>>>>>> branch\n",
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertGreaterEqual(len(fails), 3)  # three conflict marker lines
        messages = " ".join(f.message for f in fails)
        self.assertIn("Git conflict marker detected", messages)

    def test_conflict_marker_line_number_reported(self) -> None:
        content = "# Note\nOK line\n<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> br\n"
        self._make_note("numbered", content)
        section = check_conflict_markers(self.aikito_dir, self.home)
        fail_messages = [f.message for f in section.findings if f.status == "FAIL"]
        # Line 3 is '<<<<<<<', line 5 is '=======', line 7 is '>>>>>>>'
        self.assertTrue(any(":3:" in m for m in fail_messages))
        self.assertTrue(any(":5:" in m for m in fail_messages))
        self.assertTrue(any(":7:" in m for m in fail_messages))

    def test_conflict_fix_hint_present(self) -> None:
        self._make_note("hint", "<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> br\n")
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any(f.fix_hint for f in fails))

    # ------------------------------------------------------------------
    # TOML conflict detection
    # ------------------------------------------------------------------

    def test_conflict_in_toml_reports_fail(self) -> None:
        (self.aikito_dir / "skills.toml").write_text(
            '<<<<<<< HEAD\nskills = ["a"]\n=======\nskills = ["b"]\n>>>>>>> branch\n',
            encoding="utf-8",
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("skills.toml" in f.message for f in fails))
        self.assertTrue(any("Git conflict marker detected" in f.message for f in fails))

    def test_toml_conflict_reports_all_marker_lines(self) -> None:
        content = '<<<<<<< HEAD\nskills = ["a"]\n=======\nskills = ["b"]\n>>>>>>> br\n'
        (self.aikito_dir / "skills.toml").write_text(content, encoding="utf-8")
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        # All three marker lines (1, 3, 5) must be reported
        fail_messages = " ".join(f.message for f in fails)
        self.assertIn(":1:", fail_messages)
        self.assertIn(":3:", fail_messages)
        self.assertIn(":5:", fail_messages)

    def test_conflict_in_mcp_toml_reported(self) -> None:
        mcp_file = self.aikito_dir / "mcps" / "my-server.toml"
        mcp_file.write_text(
            "<<<<<<< HEAD\nkey = 1\n=======\nkey = 2\n>>>>>>> br\n", encoding="utf-8"
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("my-server.toml" in f.message for f in fails))

    def test_conflict_in_project_agent_toml_reported(self) -> None:
        proj_dir = self.aikito_dir / "projects" / "myproject"
        proj_dir.mkdir(parents=True)
        (proj_dir / "agent.toml").write_text(
            '<<<<<<< HEAD\npath = "/a"\n=======\npath = "/b"\n>>>>>>> br\n',
            encoding="utf-8",
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("agent.toml" in f.message for f in fails))

    def test_conflict_in_workspace_config_toml_reported(self) -> None:
        cfg = self.aikito_dir / "config.toml"
        cfg.write_text(
            "<<<<<<< HEAD\n[memory]\nstale_days = 14\n=======\n[memory]\nstale_days = 7\n>>>>>>> br\n",
            encoding="utf-8",
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("config.toml" in f.message for f in fails))
        fail_msgs = " ".join(f.message for f in fails)
        self.assertIn(":1:", fail_msgs)
        self.assertIn(":4:", fail_msgs)
        self.assertIn(":7:", fail_msgs)
        self.assertTrue(all(f.fix_hint for f in fails))

    def test_conflict_in_config_toml_full_doctor_report(self) -> None:
        cfg = self.aikito_dir / "config.toml"
        cfg.write_text(
            "<<<<<<< HEAD\n[memory]\nstale_days = 14\n=======\n[memory]\nstale_days = 7\n>>>>>>> br\n",
            encoding="utf-8",
        )
        report = run_doctor(self.aikito_dir, self.home)
        cm_section = next(
            (s for s in report.sections if s.name == "ConflictMarkers"), None
        )
        self.assertIsNotNone(cm_section)
        fails = [f for f in cm_section.findings if f.status == "FAIL"]
        self.assertTrue(any("config.toml" in f.message for f in fails))

        # Also verify Configuration section does not report duplicate parse error
        cfg_section = next(
            (s for s in report.sections if s.name == "Configuration"), None
        )
        self.assertIsNotNone(cfg_section)
        cfg_fails = [
            f
            for f in cfg_section.findings
            if f.status == "FAIL" and "config.toml" in f.message
        ]
        self.assertEqual(cfg_fails, [])

    # ------------------------------------------------------------------
    # Project memory notes
    # ------------------------------------------------------------------

    def test_conflict_in_project_memory_note_reported(self) -> None:
        proj_notes = self.aikito_dir / "projects" / "proj1" / "memory" / "notes"
        proj_notes.mkdir(parents=True)
        proj_agent = self.aikito_dir / "projects" / "proj1" / "agent.toml"
        proj_agent.write_text('path = "/nonexistent"\n', encoding="utf-8")
        (proj_notes / "proj-note.md").write_text(
            "<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> br\n", encoding="utf-8"
        )
        section = check_conflict_markers(self.aikito_dir, self.home)
        fails = [f for f in section.findings if f.status == "FAIL"]
        self.assertTrue(any("proj-note.md" in f.message for f in fails))

    # ------------------------------------------------------------------
    # Checked-file count
    # ------------------------------------------------------------------

    def test_ok_message_includes_file_count(self) -> None:
        self._make_note("a", "# A\n")
        self._make_note("b", "# B\n")
        section = check_conflict_markers(self.aikito_dir, self.home)
        ok_msgs = [f.message for f in section.findings if f.status == "OK"]
        # Two notes and two top-level configuration files.
        self.assertTrue(any("4 files checked" in m for m in ok_msgs))


class DoctorOverlayGuidanceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "aikito"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project_path = self.root / "demo"
        self.project_path.mkdir()
        self.project_dir = self.workspace / "projects" / "demo"
        self.project_dir.mkdir(parents=True)
        write_agents(
            self.workspace,
            "[agents.codex]\nproject_instruction_path = 'AGENTS.md'\n",
        )
        (self.project_dir / "agent.toml").write_text(
            f'path = "{self.project_path.as_posix()}"\nskills = []\n',
            encoding="utf-8",
        )
        (self.project_dir / "AGENTS.md").write_text(
            "# Project Rules\n", encoding="utf-8"
        )
        (self.project_dir / "memory").mkdir()
        # Set up overlay target in checkout
        overlay_dir = self.project_path / ".agents"
        overlay_dir.mkdir(parents=True)
        (overlay_dir / "AGENTS.md").symlink_to(self.project_dir / "AGENTS.md")

        self.global_agents = get_global_instruction_path(self.workspace)
        self.global_agents.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_overlay_guidance_ok_when_block_present_and_correct(self) -> None:
        self.global_agents.write_text(
            f"# Global Rules\n\n{OVERLAY_MANAGED_BLOCK}\n", encoding="utf-8"
        )
        section = check_projects(self.workspace, self.home)
        ok_findings = [
            f
            for f in section.findings
            if f.status == "OK"
            and "overlay instruction guidance block is active" in f.message
        ]
        self.assertEqual(len(ok_findings), 1)

    def test_overlay_guidance_warns_when_missing(self) -> None:
        self.global_agents.write_text(
            "# Global Rules\nNo overlay block here.\n", encoding="utf-8"
        )
        section = check_projects(self.workspace, self.home)
        warn_findings = [
            f
            for f in section.findings
            if f.status == "WARN"
            and "missing overlay instruction guidance block" in f.message
        ]
        self.assertEqual(len(warn_findings), 1)
        self.assertEqual(warn_findings[0].fix_hint, "aikito doctor --fix")

    def test_overlay_guidance_warns_when_corrupted(self) -> None:
        self.global_agents.write_text(
            f"# Global Rules\n\n{OVERLAY_INSTRUCTION_BLOCK_START}\nIncomplete\n",
            encoding="utf-8",
        )
        section = check_projects(self.workspace, self.home)
        warn_findings = [
            f
            for f in section.findings
            if f.status == "WARN" and "corrupted overlay instruction" in f.message
        ]
        self.assertEqual(len(warn_findings), 1)
        self.assertEqual(warn_findings[0].fix_hint, "aikito doctor --fix")

    def test_doctor_fix_restores_corrupted_block_preserving_custom_content(
        self,
    ) -> None:
        from aikito.doctor import run_doctor_fixes

        custom_header = "# My Custom Instructions\nKeep this rule!\n"
        custom_footer = "## Footer Rules\nDo not lose this!\n"
        corrupted_text = (
            f"{custom_header}\n"
            f"{OVERLAY_INSTRUCTION_BLOCK_START}\n"
            f"Some broken overlay text\n\n"
            f"{custom_footer}"
        )
        self.global_agents.write_text(corrupted_text, encoding="utf-8")

        fixes = run_doctor_fixes(self.workspace, self.home)
        self.assertTrue(
            any("restored corrupted overlay instruction block" in f for f in fixes)
        )

        recovered = self.global_agents.read_text(encoding="utf-8")
        self.assertIn("# My Custom Instructions", recovered)
        self.assertIn("Keep this rule!", recovered)
        self.assertIn("## Footer Rules", recovered)
        self.assertIn("Do not lose this!", recovered)
        self.assertIn(OVERLAY_MANAGED_BLOCK, recovered)

        section = check_projects(self.workspace, self.home)
        warn_findings = [
            f
            for f in section.findings
            if f.status == "WARN" and "overlay instruction" in f.message
        ]
        self.assertEqual(len(warn_findings), 0)
        ok_findings = [
            f
            for f in section.findings
            if f.status == "OK"
            and "overlay instruction guidance block is active" in f.message
        ]
        self.assertEqual(len(ok_findings), 1)

    def test_doctor_fix_initializes_empty_file(self) -> None:
        from aikito.doctor import run_doctor_fixes

        self.global_agents.write_text("", encoding="utf-8")
        fixes = run_doctor_fixes(self.workspace, self.home)
        self.assertTrue(
            any("initialized overlay instruction block" in f for f in fixes)
        )
        self.assertIn(
            OVERLAY_MANAGED_BLOCK,
            self.global_agents.read_text(encoding="utf-8"),
        )

        section = check_projects(self.workspace, self.home)
        ok_findings = [
            f
            for f in section.findings
            if f.status == "OK"
            and "overlay instruction guidance block is active" in f.message
        ]
        self.assertEqual(len(ok_findings), 1)

    def test_doctor_memory_wikilink_strips_heading_anchor(self) -> None:
        from aikito.doctor import check_memory_integrity

        notes_dir = self.workspace / "memory" / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        (notes_dir / "target-note.md").write_text(
            "# Target\n## Details\n", encoding="utf-8"
        )
        (notes_dir / "source-note.md").write_text(
            "See [[target-note#Details]] and [[global/target-note#Details|alias]].\n",
            encoding="utf-8",
        )

        section = check_memory_integrity(self.workspace, self.home)
        link_fails = [
            f
            for f in section.findings
            if f.status == "FAIL" and "links to" in f.message
        ]
        self.assertEqual(link_fails, [])

    def test_doctor_report_to_dict_schema_with_and_without_fixes(self) -> None:
        report = DoctorReport(
            sections=[
                DoctorSection(
                    name="Projects",
                    findings=[
                        Finding(
                            status="FAIL",
                            message="Broken link",
                            fix_hint="aikito sync",
                            code="project.runtime",
                            resource="demo",
                            source="projects/demo/agent.toml",
                            reason="missing target",
                            actions=(FindingAction("Sync", "aikito sync"),),
                        ),
                        Finding(status="WARN", message="Minor notice"),
                    ],
                )
            ]
        )
        without_fixes = report.to_dict()
        self.assertEqual(without_fixes["fail_count"], 1)
        self.assertEqual(without_fixes["warn_count"], 1)
        self.assertNotIn("fixes", without_fixes)
        self.assertEqual(
            without_fixes["sections"][0]["findings"][0]["actions"],
            [{"label": "Sync", "command": "aikito sync"}],
        )

        with_fixes = report.to_dict(fixes=["cleaned state"])
        self.assertEqual(with_fixes["fixes"], ["cleaned state"])

    def test_run_doctor_reuses_single_inspection_context_across_checks(self) -> None:
        from aikito.agents import load_agent_definitions as real_load_agents
        from aikito.mcp import load_agent_specs as real_load_mcp_specs
        from aikito.project import (
            collect_project_summaries as real_collect_project_summaries,
        )
        from aikito.subagent import (
            load_subagent_definitions as real_load_subagents,
        )

        # Make project offline so dry-run auto-apply doesn't re-enter checkout planner
        offline_proj = self.workspace / "projects" / "offline-demo"
        offline_proj.mkdir(parents=True, exist_ok=True)
        (offline_proj / "agent.toml").write_text(
            'path = "~/not-present-on-host"\n', encoding="utf-8"
        )
        (self.workspace / "skills.toml").write_text("skills = []\n", encoding="utf-8")
        (self.workspace / "mcps").mkdir(exist_ok=True)
        (self.workspace / "subagents").mkdir(exist_ok=True)
        (self.workspace / "projects" / "demo" / "agent.toml").write_text(
            'path = "~/also-offline"\n', encoding="utf-8"
        )

        with (
            patch(
                "aikito.workspace.inspection.load_agent_definitions",
                wraps=real_load_agents,
            ) as spy_agents,
            patch(
                "aikito.workspace.inspection.load_agent_specs",
                wraps=real_load_mcp_specs,
            ) as spy_mcp,
            patch(
                "aikito.workspace.inspection.load_subagent_definitions",
                wraps=real_load_subagents,
            ) as spy_subagents,
            patch(
                "aikito.workspace.inspection.collect_project_summaries",
                wraps=real_collect_project_summaries,
            ) as spy_projects,
        ):
            report = run_doctor(self.workspace, self.home)

        self.assertIsInstance(report, DoctorReport)
        self.assertEqual(spy_agents.call_count, 1)
        self.assertEqual(spy_mcp.call_count, 1)
        self.assertEqual(spy_subagents.call_count, 1)
        self.assertEqual(spy_projects.call_count, 1)


if __name__ == "__main__":
    unittest.main()
