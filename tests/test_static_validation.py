import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from layout_helpers import write_agents

from aikito.doctor import check_validation, run_doctor
from aikito.instructions import OVERLAY_MANAGED_BLOCK
from aikito.templating import load_global_agents_template

ROOT = Path(__file__).resolve().parents[1]


class StaticValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = self.root / "workspace"
        self.home = self.root / "home"
        self.ws.mkdir()
        self.home.mkdir()
        (self.ws / "layout.toml").write_text("version = 2\n", encoding="utf-8")
        (self.ws / "skills.toml").write_text("skills = []\n", encoding="utf-8")
        (self.ws / "skills").mkdir()
        (self.ws / "mcps").mkdir()
        (self.ws / "subagents").mkdir()
        (self.ws / "projects").mkdir()
        (self.ws / "global").mkdir()
        (self.ws / "global" / "AGENTS.md").write_text("", encoding="utf-8")
        write_agents(
            self.ws,
            """
[agents.codex]
display_name = "Codex"
instruction_path = ".codex/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".agents/skills"

[agents.codex.subagents]
config_path = ".codex/agents"
config_format = "codex_toml"

[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"
""".strip(),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_clean_workspace_reports_ok(self) -> None:
        section = check_validation(self.ws, self.home)
        self.assertEqual(section.name, "Validation")
        self.assertEqual(len(section.findings), 1)
        self.assertEqual(section.findings[0].status, "OK")

    def test_mcp_compatibility_warns_unsupported_and_respects_disabled_override(
        self,
    ) -> None:
        write_agents(
            self.ws,
            """
[agents.codex]
display_name = "Codex"
instruction_path = ".codex/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".agents/skills"
[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"

[agents.minimal]
display_name = "Minimal Agent"
instruction_path = ".minimal/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".minimal/skills"

[agents.disabled-mcp]
display_name = "Disabled MCP"
instruction_path = ".disabled/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".disabled/skills"
[agents.disabled-mcp.mcp]
config_path = ".disabled/mcp.json"
config_format = "unsupported"
reason = "Platform lacks MCP support"
""".strip(),
        )
        (self.ws / "mcps" / "github.toml").write_text(
            """
transport = "remote"
url = "https://example.com/mcp"
agents = ["codex", "minimal", "disabled-mcp", "ghost"]

[overrides.disabled-mcp]
enabled = false
""".strip(),
            encoding="utf-8",
        )

        section = check_validation(self.ws, self.home)
        codes = {(f.status, f.code, f.resource): f for f in section.findings}
        self.assertIn(("WARN", "compat.unsupported_mcp", "mcp/github"), codes)
        # Unknown agent is owned by Drift (MCPConfigError) to avoid duplicate FAILs.
        self.assertNotIn(("FAIL", "compat.unknown_agent", "mcp/github"), codes)
        # Explicit overrides.disabled-mcp.enabled = false must not warn.
        unsupported_warns = [
            f for f in section.findings if f.code == "compat.unsupported_mcp"
        ]
        self.assertEqual(len(unsupported_warns), 1)
        self.assertIn("minimal", unsupported_warns[0].message)

        report = run_doctor(self.ws, self.home)
        by_name = {s.name: s for s in report.sections}
        drift_fails = [f for f in by_name["Drift"].findings if f.status == "FAIL"]
        validation_fails = [
            f for f in by_name["Validation"].findings if f.status == "FAIL"
        ]
        self.assertEqual(len(drift_fails), 1)
        self.assertIn("unknown agent 'ghost'", drift_fails[0].message)
        self.assertEqual(validation_fails, [])

    def test_subagent_compatibility_and_installed_prerequisite_check(self) -> None:
        write_agents(
            self.ws,
            """
[agents.minimal]
display_name = "Minimal Agent"
instruction_path = ".minimal/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".minimal/skills"

[agents.pi]
display_name = "Pi"
instruction_path = ".pi/agent/AGENTS.md"
project_instruction_path = "AGENTS.md"
skills_path = ".agents/skills"
[agents.pi.detect]
commands = []
paths = [".pi"]
[agents.pi.subagents]
config_path = ".pi/agent/agents"
config_format = "pi_markdown"
requires_path = ".pi/agent/extensions/subagent/index.ts"
""".strip(),
        )
        (self.ws / "subagents" / "reviewer.md").write_text(
            '---\ndescription: "Reviewer"\nagents: ["minimal", "pi", "unknown-agent"]\n---\nReview code.\n',
            encoding="utf-8",
        )

        # When pi is NOT installed on host, requires_path should not warn.
        section_offline = check_validation(self.ws, self.home)
        codes_offline = {f.code for f in section_offline.findings}
        self.assertNotIn("compat.unsupported_subagent", codes_offline)
        self.assertNotIn("compat.unknown_agent", codes_offline)
        self.assertNotIn("compat.missing_subagent_prerequisite", codes_offline)

        # Drift owns missing [subagents] / unknown agent as a single FAIL without WARN/FAIL duplication.
        report = run_doctor(self.ws, self.home)
        by_name = {s.name: s for s in report.sections}
        drift_fails = [f for f in by_name["Drift"].findings if f.status == "FAIL"]
        self.assertEqual(len(drift_fails), 1)
        self.assertEqual(
            [
                f
                for f in by_name["Validation"].findings
                if f.code in ("compat.unknown_agent", "compat.unsupported_subagent")
            ],
            [],
        )

        # When pi IS installed without the extension, warn about missing prerequisite.
        (self.home / ".pi").mkdir()
        section_installed = check_validation(self.ws, self.home)
        prereq = [
            f
            for f in section_installed.findings
            if f.code == "compat.missing_subagent_prerequisite"
        ]
        self.assertEqual(len(prereq), 1)
        self.assertIn("Pi (pi)", prereq[0].message)

    def test_agent_missing_instruction_or_skills_capability_warns(self) -> None:
        write_agents(
            self.ws,
            """
[agents.limited]
display_name = "Limited Agent"
[agents.limited.detect]
commands = []
paths = [".limited"]
""".strip(),
        )
        (self.ws / "global" / "AGENTS.md").write_text("# Global\n", encoding="utf-8")
        (self.ws / "skills.toml").write_text('skills = ["s1"]\n', encoding="utf-8")
        (self.ws / "skills" / "s1").mkdir()
        for proj_name in ("backend", "frontend"):
            proj_dir = self.ws / "projects" / proj_name
            proj_dir.mkdir()
            (proj_dir / "agent.toml").write_text(
                f'path = "~/missing-{proj_name}"\n', encoding="utf-8"
            )
            (proj_dir / "AGENTS.md").write_text(f"# {proj_name}\n", encoding="utf-8")

        # Uninstalled agent produces zero capability-gap noise.
        section_uninstalled = check_validation(self.ws, self.home)
        self.assertEqual(
            [
                f
                for f in section_uninstalled.findings
                if f.code == "compat.agent_capability_gap"
            ],
            [],
        )

        # Installed agent aggregates all capability gaps across projects into one WARN with fix_hint.
        (self.home / ".limited").mkdir()
        section_installed = check_validation(self.ws, self.home)
        gaps = [
            f
            for f in section_installed.findings
            if f.code == "compat.agent_capability_gap"
        ]
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0].status, "WARN")
        self.assertEqual(gaps[0].source, "agents/limited.toml")
        self.assertIn("instruction_path", gaps[0].message)
        self.assertIn("skills_path", gaps[0].message)
        self.assertIn("project_instruction_path", gaps[0].message)
        self.assertIn("agents/limited.toml", gaps[0].fix_hint)
        self.assertIn("backend", gaps[0].reason)
        self.assertIn("frontend", gaps[0].reason)

    def test_scope_integrity_collisions_duplicates_and_offline_missing_skills(
        self,
    ) -> None:
        (self.ws / "skills" / "python-review").mkdir()
        (self.ws / "skills" / "CaseSkill").mkdir()
        (self.ws / "skills" / "caseskill").mkdir(exist_ok=True)
        (self.ws / "skills.toml").write_text(
            'skills = ["python-review", "python-review", "CaseSkill"]\n',
            encoding="utf-8",
        )
        proj_dir = self.ws / "projects" / "backend"
        proj_dir.mkdir()
        (proj_dir / "agent.toml").write_text(
            'path = "~/offline-backend"\n'
            'skills = ["python-review", "caseskill", "nonexistent-skill", "aikito"]\n',
            encoding="utf-8",
        )

        section = check_validation(self.ws, self.home)
        codes = {(f.status, f.code): f for f in section.findings}
        self.assertIn(("WARN", "scope.duplicate_skill"), codes)
        self.assertIn(("WARN", "scope.skill_collision"), codes)
        self.assertIn(("WARN", "scope.skill_case_collision"), codes)
        self.assertIn(("FAIL", "scope.missing_skill_source"), codes)
        missing_msgs = [
            f.message
            for f in section.findings
            if f.code == "scope.missing_skill_source"
        ]
        self.assertEqual(len(missing_msgs), 1)
        self.assertIn("nonexistent-skill", missing_msgs[0])
        self.assertFalse(any("aikito" in m for m in missing_msgs))

    def test_scope_within_file_case_collision_fails(self) -> None:
        (self.ws / "skills.toml").write_text(
            'skills = ["Review", "review"]\n', encoding="utf-8"
        )
        section = check_validation(self.ws, self.home)
        fails = [f for f in section.findings if f.code == "scope.case_collision"]
        self.assertEqual(len(fails), 1)
        self.assertEqual(fails[0].status, "FAIL")

    def test_instruction_duplication_global_vs_project_and_project_vs_project(
        self,
    ) -> None:
        shared_body = (
            "Always run unit tests and static type checks across every changed "
            "module before proposing a final patch to the repository."
        )
        extra_para_a = (
            "Maintain strict module boundaries between domain planning and filesystem "
            "execution layers in all new Python modules."
        )
        extra_para_b = (
            "Document every public configuration flag in the project reference before "
            "releasing a new minor version."
        )
        (self.ws / "global" / "AGENTS.md").write_text(
            f"# Global\n\n{shared_body}\n\n{extra_para_a}\n\n{OVERLAY_MANAGED_BLOCK}\n",
            encoding="utf-8",
        )

        # Project 1: identical to global (ignoring OVERLAY_MANAGED_BLOCK)
        p1 = self.ws / "projects" / "alpha"
        p1.mkdir()
        (p1 / "agent.toml").write_text('path = "~/alpha"\n', encoding="utf-8")
        (p1 / "AGENTS.md").write_text(
            f"# Global\n\n{shared_body}\n\n{extra_para_a}\n", encoding="utf-8"
        )

        # Project 2 & 3: partial overlap with global, identical to each other
        p2 = self.ws / "projects" / "beta"
        p2.mkdir()
        (p2 / "agent.toml").write_text('path = "~/beta"\n', encoding="utf-8")
        (p2 / "AGENTS.md").write_text(
            f"# Project\n\n{shared_body}\n\n{extra_para_b}\n", encoding="utf-8"
        )

        p3 = self.ws / "projects" / "gamma"
        p3.mkdir()
        (p3 / "agent.toml").write_text('path = "~/gamma"\n', encoding="utf-8")
        (p3 / "AGENTS.md").write_text(
            f"# Project\n\n{shared_body}\n\n{extra_para_b}\n", encoding="utf-8"
        )

        # Project 4: empty AGENTS.md should produce no warning
        p4 = self.ws / "projects" / "empty"
        p4.mkdir()
        (p4 / "agent.toml").write_text('path = "~/empty"\n', encoding="utf-8")
        (p4 / "AGENTS.md").write_text("", encoding="utf-8")

        section = check_validation(self.ws, self.home)
        by_code = [f.code for f in section.findings]
        self.assertIn("duplication.identical_instruction", by_code)
        self.assertIn("duplication.overlapping_instruction", by_code)
        self.assertIn("duplication.identical_project_instruction", by_code)
        self.assertFalse(any("empty" in f.resource for f in section.findings))

    def test_cli_doctor_json_exposes_validation_section(self) -> None:
        (self.ws / "skills" / "shared-skill").mkdir()
        (self.ws / "skills.toml").write_text(
            'skills = ["shared-skill"]\n', encoding="utf-8"
        )
        proj = self.ws / "projects" / "svc"
        proj.mkdir()
        (proj / "agent.toml").write_text(
            'path = "~/offline-svc"\nskills = ["shared-skill"]\n', encoding="utf-8"
        )

        env = {
            **os.environ,
            "AIKITO_DIR": str(self.ws),
            "HOME": str(self.home),
            "PYTHONPATH": str(ROOT / "src"),
        }
        proc = subprocess.run(
            [sys.executable, "-m", "aikito", "doctor", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        data = json.loads(proc.stdout)
        validation = next(s for s in data["sections"] if s["name"] == "Validation")
        self.assertTrue(
            any(f["code"] == "scope.skill_collision" for f in validation["findings"])
        )
        self.assertGreaterEqual(data["warn_count"], 1)

    def test_run_doctor_reuses_cached_agents_without_extra_loads(self) -> None:
        report = run_doctor(self.ws, self.home)
        self.assertIn("Validation", [s.name for s in report.sections])

    def test_instruction_references_validate_existence_scope_and_ignore_noise(
        self,
    ) -> None:
        # Prepare workspace resources
        (self.ws / "skills" / "enabled-skill").mkdir()
        (self.ws / "skills" / "enabled-skill" / "SKILL.md").write_text(
            "# Enabled\n", encoding="utf-8"
        )
        (self.ws / "skills" / "unenabled-skill").mkdir()
        (self.ws / "skills" / "unenabled-skill" / "SKILL.md").write_text(
            "# Unenabled\n", encoding="utf-8"
        )
        (self.ws / "skills.toml").write_text(
            'skills = ["durable-memory"]\n', encoding="utf-8"
        )
        (self.ws / "subagents" / "reviewer.md").write_text(
            '---\ndescription: "R"\nagents: ["codex"]\n---\nReview\n',
            encoding="utf-8",
        )
        (self.ws / "mcps" / "github.toml").write_text(
            'transport = "remote"\nurl = "https://example.com"\nagents = ["codex"]\n',
            encoding="utf-8",
        )
        (self.ws / "memory" / "notes").mkdir(parents=True)
        (self.ws / "memory" / "notes" / "git-rules.md").write_text(
            "# Git\n", encoding="utf-8"
        )

        proj = self.ws / "projects" / "backend"
        (proj / "memory" / "notes").mkdir(parents=True)
        (proj / "memory" / "notes" / "api-design.md").write_text(
            "# API\n", encoding="utf-8"
        )
        (proj / "agent.toml").write_text(
            'path = "~/offline-backend"\nskills = ["enabled-skill"]\n',
            encoding="utf-8",
        )
        (proj / "AGENTS.md").write_text(
            "\n".join(
                [
                    "# Backend Rules",
                    "Read @skills/enabled-skill/SKILL.md.",
                    "Also follow `@skills/durable-memory/SKILL.md`.",
                    "Review via @subagents/reviewer and @mcps/github.",
                    "See @memory/api-design.md and @memory/git-rules.",
                    "Check [[api-design#Overview|API]] and [[git-rules]] and [[#Local]].",
                    "Ignore dev@example.com, @decorator, @app/foo.py, [[<template>]].",
                    "",
                    "Now broken/unenabled refs:",
                    "- @skills/unenabled-skill/SKILL.md",
                    "- @skills/missing-skill/SKILL.md",
                    "- @subagents/ghost.md",
                    "- @mcps/missing",
                    "- @memory/architecture.md",
                    "- [[missing-note]]",
                    "",
                    "```bash",
                    "echo '@skills/codeblock-ignored/SKILL.md' [[ignored-note]]",
                    "```",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        section = check_validation(self.ws, self.home)
        by_res = {(f.status, f.code, f.resource): f for f in section.findings}

        self.assertIn(("WARN", "ref.unenabled_skill", "skill/unenabled-skill"), by_res)
        self.assertIn(
            ("FAIL", "ref.missing_resource", "@skills/missing-skill/SKILL.md"), by_res
        )
        self.assertIn(("FAIL", "ref.missing_resource", "@subagents/ghost.md"), by_res)
        self.assertIn(("FAIL", "ref.missing_resource", "@mcps/missing"), by_res)
        self.assertIn(
            ("FAIL", "ref.missing_resource", "@memory/architecture.md"), by_res
        )
        self.assertIn(("FAIL", "ref.missing_memory_note", "[[missing-note]]"), by_res)

        # Valid refs & noise must not produce findings
        all_resources = {f.resource for f in section.findings}
        for ok_ref in (
            "@skills/enabled-skill/SKILL.md",
            "skill/enabled-skill",
            "@skills/durable-memory/SKILL.md",
            "@subagents/reviewer",
            "@mcps/github",
            "@memory/api-design.md",
            "@memory/git-rules",
            "[[api-design#Overview]]",
            "[[git-rules]]",
            "[[#Local]]",
            "[[<template>]]",
            "@skills/codeblock-ignored/SKILL.md",
            "[[ignored-note]]",
        ):
            self.assertNotIn(ok_ref, all_resources)

    def test_global_instruction_cannot_bare_link_project_note(self) -> None:
        proj = self.ws / "projects" / "backend"
        (proj / "memory" / "notes").mkdir(parents=True)
        (proj / "memory" / "notes" / "backend-only.md").write_text(
            "# Backend Only\n", encoding="utf-8"
        )
        (proj / "agent.toml").write_text('path = "~/offline"\n', encoding="utf-8")

        # Bare [[backend-only]] in global fails; explicit [[backend/backend-only]] passes.
        (self.ws / "global" / "AGENTS.md").write_text(
            "See [[backend-only]] and [[backend/backend-only]].\n",
            encoding="utf-8",
        )

        section = check_validation(self.ws, self.home)
        mem_fails = [f for f in section.findings if f.code == "ref.missing_memory_note"]
        self.assertEqual(len(mem_fails), 1)
        self.assertEqual(mem_fails[0].resource, "[[backend-only]]")
        self.assertEqual(mem_fails[0].source, "global/AGENTS.md")

    def test_cli_doctor_json_reports_missing_instruction_reference(self) -> None:
        (self.ws / "global" / "AGENTS.md").write_text(
            "Read @skills/does-not-exist/SKILL.md\n", encoding="utf-8"
        )
        env = {
            **os.environ,
            "AIKITO_DIR": str(self.ws),
            "HOME": str(self.home),
            "PYTHONPATH": str(ROOT / "src"),
        }
        proc = subprocess.run(
            [sys.executable, "-m", "aikito", "doctor", "--json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        validation = next(s for s in data["sections"] if s["name"] == "Validation")
        self.assertTrue(
            any(
                f["code"] == "ref.missing_resource"
                and f["resource"] == "@skills/does-not-exist/SKILL.md"
                for f in validation["findings"]
            )
        )

    def test_default_global_template_reference_validates_with_bundled_skills(
        self,
    ) -> None:
        template = load_global_agents_template()
        self.assertIn("@skills/durable-memory", template)
        (self.ws / "skills.toml").write_text(
            'skills = ["aikito", "durable-memory"]\n', encoding="utf-8"
        )
        (self.ws / "global" / "AGENTS.md").write_text(template, encoding="utf-8")

        section = check_validation(self.ws, self.home)
        self.assertEqual(len(section.findings), 1)
        self.assertEqual(section.findings[0].status, "OK")

    def test_instruction_references_skip_nested_unclosed_indented_code_and_urls(
        self,
    ) -> None:
        (self.ws / "global" / "AGENTS.md").write_text(
            "\n".join(
                [
                    "# Examples",
                    "",
                    "URL example: https://github.com/@skills/url-ignored",
                    "Also mailto:dev@mcps/url-ignored and ssh://git@subagents/url-ignored",
                    "",
                    "- Nested bullet still checked:",
                    "    - @skills/still-checked-list",
                    "",
                    "Indented code block:",
                    "",
                    "    @skills/indented-ignored",
                    "",
                    "\t@memory/tab-ignored",
                    "",
                    "````markdown",
                    "```bash",
                    "@skills/nested-ignored",
                    "```",
                    "````",
                    "",
                    "```bash",
                    "@skills/unclosed-ignored",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        section = check_validation(self.ws, self.home)
        ref_fails = [f for f in section.findings if f.code == "ref.missing_resource"]
        self.assertEqual(
            [f.resource for f in ref_fails],
            ["@skills/still-checked-list"],
        )


if __name__ == "__main__":
    unittest.main()
