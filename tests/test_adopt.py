import io
import json
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from layout_helpers import write_agents

from aikito import cli as AIKITO_CLI
from aikito.adopt import (
    AdoptExecutionResult,
    AdoptFilePlan,
    AdoptRequest,
    AdoptSkipError,
    _write_text_atomic,
    apply_adopt_skips,
    build_adopt_plan,
    collect_adopt_findings,
    execute_adoption,
    summarize_adopt_plan,
)
from aikito.mcp import load_agent_specs
from aikito.subagent import load_subagent_definitions
from aikito.templating import (
    load_agents_template,
    load_default_memory_instruction,
    load_global_agents_template,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MEMORY_INSTRUCTION = load_default_memory_instruction()
GLOBAL_AGENTS_TEMPLATE = load_global_agents_template()


class AikitoAdoptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.fake_home = self.root / "home"
        self.target_path = self.root / "aikito"

        self.fake_home.mkdir(parents=True)
        self.target_path.mkdir(parents=True)

        (self.target_path / "global").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_adopt_instructions_merge_when_identical(self) -> None:
        # Create identical instructions in codex and claude-code
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text(
            "Same Global Instructions", encoding="utf-8"
        )

        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "CLAUDE.md").write_text(
            "Same Global Instructions", encoding="utf-8"
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertFalse(plan.instructions.has_conflict)
        self.assertEqual(plan.instructions.merged_content, "Same Global Instructions")

        # Execute adopt without dry-run -> should write file
        success = execute_adoption(plan, dry_run=False)
        self.assertTrue(success)

        target_file = self.target_path / "global" / "AGENTS.md"
        self.assertTrue(target_file.is_file())
        self.assertEqual(
            target_file.read_text(encoding="utf-8"), "Same Global Instructions"
        )

    def test_adopt_instructions_conflict_when_different(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Codex Rules", encoding="utf-8")

        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "CLAUDE.md").write_text("Claude Rules", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(plan.instructions.has_conflict)

    def test_adopt_appends_default_memory_instruction_to_user_instructions(
        self,
    ) -> None:
        (self.target_path / "global" / "AGENTS.md").write_text(
            GLOBAL_AGENTS_TEMPLATE, encoding="utf-8"
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text(
            "# User Instructions\n\n- Keep existing behavior.\n", encoding="utf-8"
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertFalse(plan.instructions.has_conflict)
        self.assertEqual(
            plan.instructions.merged_content,
            "# User Instructions\n\n- Keep existing behavior.\n\n"
            + DEFAULT_MEMORY_INSTRUCTION,
        )

        execute_adoption(plan, dry_run=False)
        merged = (self.target_path / "global" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Keep existing behavior", merged)
        self.assertEqual(merged.count("## Persistent Memory"), 1)

    def test_adopt_default_memory_instruction_merge_is_idempotent(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        source = codex_dir / "AGENTS.md"
        source.write_text("# User Instructions\n", encoding="utf-8")
        target = self.target_path / "global" / "AGENTS.md"
        target.write_text(GLOBAL_AGENTS_TEMPLATE, encoding="utf-8")

        first_plan = build_adopt_plan(self.target_path, self.fake_home)
        execute_adoption(first_plan, dry_run=False)
        first_content = target.read_text(encoding="utf-8")

        second_plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertFalse(second_plan.instructions.has_conflict)
        execute_adoption(second_plan, dry_run=False)

        self.assertEqual(target.read_text(encoding="utf-8"), first_content)
        self.assertEqual(first_content.count("## Persistent Memory"), 1)

    def test_adopt_does_not_duplicate_existing_default_memory_instruction(
        self,
    ) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        imported = f"# User Instructions\n\n{DEFAULT_MEMORY_INSTRUCTION}"
        (codex_dir / "AGENTS.md").write_text(imported, encoding="utf-8")
        (self.target_path / "global" / "AGENTS.md").write_text(
            GLOBAL_AGENTS_TEMPLATE, encoding="utf-8"
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertFalse(plan.instructions.has_conflict)
        self.assertEqual(
            plan.instructions.merged_content.count("## Persistent Memory"), 1
        )

    def test_adopt_reports_conflict_with_custom_canonical_instructions(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("# Imported\n", encoding="utf-8")
        canonical = self.target_path / "global" / "AGENTS.md"
        canonical.write_text("# Existing Canonical Rules\n", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertTrue(plan.instructions.has_conflict)
        self.assertIsNone(plan.instructions.merged_content)
        self.assertFalse(execute_adoption(plan, dry_run=False))
        self.assertEqual(
            canonical.read_text(encoding="utf-8"), "# Existing Canonical Rules\n"
        )

    def test_adopt_apply_blocks_all_writes_when_instructions_conflict(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Codex Rules\n", encoding="utf-8")
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "CLAUDE.md").write_text("Claude Rules\n", encoding="utf-8")
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps({"mcpServers": {"example": {"url": "https://example.com/mcp"}}}),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertFalse(execute_adoption(plan, dry_run=False))
        self.assertFalse((self.target_path / "mcps" / "example.toml").exists())

    def test_empty_adopt_plan_is_a_no_op_without_apply_hint(self) -> None:
        plan = build_adopt_plan(self.target_path, self.fake_home)
        output = io.StringIO()

        with redirect_stdout(output):
            self.assertTrue(execute_adoption(plan, dry_run=True))

        rendered = output.getvalue()
        self.assertIn("No adoptable Agent configuration found", rendered)
        self.assertNotIn("adopt --apply", rendered)

    def test_adopt_summary_counts_pending_resources(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.example]\nurl = "https://example.com/mcp"\n', encoding="utf-8"
        )

        summary = summarize_adopt_plan(
            build_adopt_plan(self.target_path, self.fake_home)
        )

        self.assertEqual(summary.instruction_updates, 1)
        self.assertEqual(summary.mcp_imports, 1)
        self.assertEqual(summary.subagent_imports, 0)
        self.assertEqual(summary.conflicts, 0)
        self.assertEqual(summary.errors, 0)
        self.assertEqual(summary.skipped, 0)

    def test_adopt_invalid_mcp_blocks_all_writes_before_backup(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers."../escape"]\nurl = "https://example.com/mcp"\n',
            encoding="utf-8",
        )
        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(summarize_adopt_plan(plan).errors, 1)
        self.assertFalse(execute_adoption(plan, dry_run=False))
        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())
        self.assertFalse((self.fake_home / ".aikito" / "backups").exists())
        self.assertFalse((self.target_path.parent / "escape.toml").exists())

    def test_adopt_malformed_source_blocks_all_writes_before_backup(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text("invalid = [\n", encoding="utf-8")
        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(summarize_adopt_plan(plan).errors, 1)
        self.assertFalse(execute_adoption(plan, dry_run=False))
        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())
        self.assertFalse((self.fake_home / ".aikito" / "backups").exists())

    def test_adopt_malformed_agent_registry_blocks_all_writes(self) -> None:
        write_agents(self.target_path, "[agents.codex\n")
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps({"mcpServers": {"example": {"url": "https://example.com/mcp"}}}),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(len(plan.errors), 1)
        self.assertEqual(plan.errors[0].resource, "agents")
        self.assertFalse(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertFalse((self.target_path / "mcps").exists())

    def test_adopt_skip_invalid_mcp_applies_remaining_resources(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers."../escape"]\nurl = "https://example.com/mcp"\n',
            encoding="utf-8",
        )
        plan = apply_adopt_skips(
            build_adopt_plan(self.target_path, self.fake_home),
            ["mcp/../escape"],
        )

        self.assertTrue(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertEqual(summarize_adopt_plan(plan).skipped, 1)
        self.assertTrue((self.target_path / "global" / "AGENTS.md").is_file())
        self.assertFalse((self.target_path.parent / "escape.toml").exists())

    def test_adopt_skip_instructions_allows_other_resources(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Codex Rules\n", encoding="utf-8")
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "CLAUDE.md").write_text("Claude Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.example]\nurl = "https://example.com/mcp"\n', encoding="utf-8"
        )
        plan = apply_adopt_skips(
            build_adopt_plan(self.target_path, self.fake_home), ["instructions"]
        )

        self.assertTrue(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())
        self.assertTrue((self.target_path / "mcps" / "example.toml").is_file())

    def test_adopt_mcp_canonicalizes_underscore_to_existing_hyphen_server(self) -> None:
        write_agents(self.target_path, load_agents_template())
        mcps_dir = self.target_path / "mcps"
        mcps_dir.mkdir(parents=True)
        (mcps_dir / "atlassian-rovo.toml").write_text(
            'transport = "remote"\nurl = "https://mcp.atlassian.com/v2/mcp"\nagents = ["claude-code"]\n',
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.atlassian_rovo]\nurl = "https://mcp.atlassian.com/v2/mcp"\n',
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "atlassian-rovo")
        self.assertEqual(plan.mcp_servers[0].agents, ["codex"])

        summary = summarize_adopt_plan(plan)
        self.assertEqual(summary.mcp_imports, 0)

        self.assertTrue(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertFalse((mcps_dir / "atlassian_rovo.toml").exists())
        self.assertTrue((mcps_dir / "atlassian-rovo.toml").exists())

    def test_adopt_mcp_unifies_hyphen_and_underscore_across_agents(self) -> None:
        write_agents(self.target_path, load_agents_template())
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps(
                {"mcpServers": {"atlassian-rovo": {"url": "https://example.com"}}}
            ),
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.atlassian_rovo]\nurl = "https://example.com"\n',
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "atlassian-rovo")
        self.assertEqual(sorted(plan.mcp_servers[0].agents), ["claude-code", "codex"])

        summary = summarize_adopt_plan(plan)
        self.assertEqual(summary.mcp_imports, 1)

        self.assertTrue(execute_adoption(plan, dry_run=False, verbose=False))
        mcps_dir = self.target_path / "mcps"
        self.assertTrue((mcps_dir / "atlassian-rovo.toml").exists())
        self.assertFalse((mcps_dir / "atlassian_rovo.toml").exists())

    def test_adopt_mcp_keeps_verbatim_hyphen_and_underscore_names_distinct(
        self,
    ) -> None:
        write_agents(self.target_path, load_agents_template())
        (self.fake_home / ".claude.json").write_text(
            json.dumps(
                {"mcpServers": {"example-server": {"url": "https://first.example.com"}}}
            ),
            encoding="utf-8",
        )
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "example_server": {"url": "https://second.example.com"}
                    }
                }
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(
            {server.server_name for server in plan.mcp_servers},
            {"example-server", "example_server"},
        )
        self.assertEqual(plan.errors, ())

    def test_adopt_mcp_blocks_different_urls_after_name_mapping(self) -> None:
        write_agents(self.target_path, load_agents_template())
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps({"mcpServers": {"company-api": {"url": "https://claude.test"}}}),
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.company_api]\nurl = "https://codex.test"\n',
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(len(plan.errors), 1)
        self.assertEqual(plan.errors[0].code, "adopt.mcp_conflict")
        self.assertFalse(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertFalse((self.target_path / "mcps").exists())

    def test_adopt_mcp_ignores_agent_specific_fields_when_urls_match(self) -> None:
        write_agents(self.target_path, load_agents_template())
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "atlassian-rovo": {
                            "type": "http",
                            "url": "https://mcp.atlassian.com/v2/mcp",
                            "headers": {
                                "Authorization": "${ATLASSIAN_MCP_AUTHORIZATION}"
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(
            """
[mcp_servers.atlassian_rovo]
url = "https://mcp.atlassian.com/v2/mcp"
env_http_headers = { Authorization = "ATLASSIAN_MCP_AUTHORIZATION" }
""".lstrip(),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)

        self.assertEqual(plan.errors, ())
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "atlassian-rovo")
        self.assertEqual(sorted(plan.mcp_servers[0].agents), ["claude-code", "codex"])

    def test_adopt_mcp_skips_agent_builtin_servers(self) -> None:
        write_agents(
            self.target_path,
            """
[agents.codex]
display_name = "Codex"
[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"
builtin_mcps = ["openaiDeveloperDocs"]
""".lstrip(),
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.openaiDeveloperDocs]\nurl = "https://developers.openai.com/mcp"\n',
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 0)
        self.assertEqual(plan.builtin_mcps, (("openaiDeveloperDocs", "codex"),))

        summary = summarize_adopt_plan(plan)
        self.assertEqual(summary.mcp_imports, 0)

        self.assertTrue(execute_adoption(plan, dry_run=False, verbose=False))
        self.assertFalse(
            (self.target_path / "mcps" / "openaiDeveloperDocs.toml").exists()
        )

    def test_adopt_mcp_reports_builtin_skip_when_plan_has_no_changes(self) -> None:
        write_agents(
            self.target_path,
            """
[agents.codex]
display_name = "Codex"
[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"
builtin_mcps = ["openaiDeveloperDocs"]
""".lstrip(),
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.openaiDeveloperDocs]\nurl = "https://developers.openai.com/mcp"\n',
            encoding="utf-8",
        )
        output = io.StringIO()

        with redirect_stdout(output):
            self.assertTrue(
                execute_adoption(
                    build_adopt_plan(self.target_path, self.fake_home),
                    dry_run=True,
                    verbose=True,
                )
            )

        self.assertIn(
            "[SKIP MCP] Server 'openaiDeveloperDocs' is built-in to codex",
            output.getvalue(),
        )

    def test_adopt_mcp_keeps_builtin_server_when_shared_with_another_agent(
        self,
    ) -> None:
        write_agents(
            self.target_path,
            """
[agents.codex]
display_name = "Codex"
[agents.codex.mcp]
config_path = ".codex/config.toml"
config_format = "toml"
builtin_mcps = ["sharedServer"]
[agents.claude-code]
display_name = "Claude Code"
[agents.claude-code.mcp]
config_path = ".claude.json"
config_format = "claude_json"
""".lstrip(),
        )
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "claude_desktop_config.json").write_text(
            json.dumps(
                {"mcpServers": {"sharedServer": {"url": "https://example.com"}}}
            ),
            encoding="utf-8",
        )
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        (codex_dir / "config.toml").write_text(
            '[mcp_servers.sharedServer]\nurl = "https://example.com"\n',
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "sharedServer")
        self.assertEqual(sorted(plan.mcp_servers[0].agents), ["claude-code", "codex"])
        self.assertEqual(len(plan.builtin_mcps), 0)

    def test_adopt_rejects_unknown_skip_target(self) -> None:
        plan = build_adopt_plan(self.target_path, self.fake_home)

        with self.assertRaises(AdoptSkipError) as raised:
            apply_adopt_skips(plan, ["mcp/missing"])

        self.assertIn("Unknown adoption skip target", str(raised.exception))

    def test_adopt_findings_include_source_reason_and_skip_action(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        source = codex_dir / "config.toml"
        source.write_text(
            '[mcp_servers."../escape"]\nurl = "https://example.com/mcp"\n',
            encoding="utf-8",
        )

        findings = collect_adopt_findings(
            build_adopt_plan(self.target_path, self.fake_home)
        )

        finding = next(item for item in findings if item.code == "adopt.invalid_mcp")
        self.assertEqual(finding.resource, "mcp/../escape")
        self.assertEqual(finding.source, str(source))
        self.assertTrue(finding.reason)
        self.assertEqual(
            finding.actions[0].command, "aikito adopt --skip mcp/../escape"
        )

    def test_cli_adopt_applies_by_default(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        output = io.StringIO()

        with (
            patch("pathlib.Path.home", return_value=self.fake_home),
            redirect_stdout(output),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["adopt", str(self.target_path)]
            )
            args.func(args)

        self.assertEqual(
            (self.target_path / "global" / "AGENTS.md").read_text(encoding="utf-8"),
            "Shared Rules",
        )
        self.assertIn("Adoption plan", output.getvalue())
        self.assertNotIn("Global Instructions Adoption", output.getvalue())

    def test_cli_adopt_dry_run_is_read_only_and_verbose_is_detailed(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        source = codex_dir / "AGENTS.md"
        source.write_text("Shared Rules\n", encoding="utf-8")
        concise_output = io.StringIO()
        output = io.StringIO()

        with (
            patch("pathlib.Path.home", return_value=self.fake_home),
            redirect_stdout(concise_output),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["adopt", str(self.target_path), "--dry-run"]
            )
            args.func(args)

        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())
        self.assertIn("Safe to apply", concise_output.getvalue())
        self.assertNotIn(str(source), concise_output.getvalue())

        with (
            patch("pathlib.Path.home", return_value=self.fake_home),
            redirect_stdout(output),
        ):
            args = AIKITO_CLI.build_parser().parse_args(
                ["adopt", str(self.target_path), "--dry-run", "--verbose"]
            )
            args.func(args)

        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())
        self.assertIn("Global Instructions Adoption", output.getvalue())
        self.assertIn(str(source), output.getvalue())
        self.assertIn("No files were modified", output.getvalue())

    def test_cli_adopt_accepts_repeatable_skip_targets(self) -> None:
        args = AIKITO_CLI.build_parser().parse_args(
            [
                "adopt",
                str(self.target_path),
                "--skip",
                "instructions",
                "--skip",
                "mcp/example",
            ]
        )

        self.assertEqual(args.skip, ["instructions", "mcp/example"])

    def test_cli_adopt_rejects_removed_apply_flag(self) -> None:
        error = io.StringIO()

        with redirect_stderr(error), self.assertRaises(SystemExit):
            AIKITO_CLI.build_parser().parse_args(["adopt", "--apply"])

        self.assertIn("unrecognized arguments: --apply", error.getvalue())

    def test_adopt_apply_points_to_safe_sync(self) -> None:
        write_agents(self.target_path, load_agents_template())
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        plan = build_adopt_plan(self.target_path, self.fake_home)
        output = io.StringIO()

        with redirect_stdout(output):
            self.assertTrue(execute_adoption(plan, dry_run=False))

        self.assertIn("aikito sync", output.getvalue())
        self.assertNotIn("aikito sync --dry-run", output.getvalue())

        from aikito.instructions import (
            build_global_instruction_batch,
            execute_instruction_plan,
            plan_instructions,
        )

        batch = build_global_instruction_batch(self.target_path, self.fake_home)
        sync_plan = plan_instructions(batch, self.fake_home)
        self.assertTrue(sync_plan.can_apply)
        sync_res = execute_instruction_plan(sync_plan, self.fake_home)
        self.assertTrue(sync_res.success)
        self.assertTrue((codex_dir / "AGENTS.md").is_symlink())

    def test_adopt_mcp_servers_skips_stdio(self) -> None:
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        config_json = claude_dir / "claude_desktop_config.json"
        config_json.write_text(
            json.dumps(
                {"mcpServers": {"test_server": {"command": "npx", "args": ["test"]}}}
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 0)
        execute_adoption(plan, dry_run=False)
        self.assertFalse((self.target_path / "mcps" / "test_server.toml").exists())

    def test_adopt_mcp_servers_remote(self) -> None:
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        config_json = claude_dir / "claude_desktop_config.json"
        config_json.write_text(
            json.dumps(
                {"mcpServers": {"test_server": {"url": "https://mcp.example.com/v1"}}}
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "test_server")

        execute_adoption(plan, dry_run=False)
        mcps_toml = self.target_path / "mcps" / "test_server.toml"
        self.assertTrue(mcps_toml.is_file())
        content = mcps_toml.read_text(encoding="utf-8")
        self.assertIn('url = "https://mcp.example.com/v1"', content)

    def test_adopt_mcp_servers_with_env_dict_and_escaping(self) -> None:
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        config_json = claude_dir / "claude_desktop_config.json"
        config_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "complex_server": {
                            "url": "https://mcp.example.com/v1",
                            "command": 'npx "with quotes"',
                            "args": ["arg1", "arg2"],
                            "env": {
                                "GITHUB_TOKEN": "ghp_SECRET",
                                "API_URL": "https://api.example.com",
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)

        execute_adoption(plan, dry_run=False)
        mcps_toml = self.target_path / "mcps" / "complex_server.toml"
        self.assertTrue(mcps_toml.is_file())
        content = mcps_toml.read_text(encoding="utf-8")
        self.assertIn('GITHUB_TOKEN = "${GITHUB_TOKEN}"', content)

        # Verify tomllib.loads succeeds on generated TOML
        import tomllib

        data = tomllib.loads(content)
        self.assertEqual(
            data["env"]["GITHUB_TOKEN"],
            "${GITHUB_TOKEN}",
        )

    def test_adopt_instructions_ignores_whitespace_differences(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text(
            "Same Global Instructions  \n\n", encoding="utf-8"
        )

        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "CLAUDE.md").write_text(
            "Same Global Instructions\n", encoding="utf-8"
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertFalse(plan.instructions.has_conflict)

    def test_adopt_subagent_parses_frontmatter_and_sets_source_agent_only(self) -> None:
        claude_agents_dir = self.fake_home / ".claude" / "agents"
        claude_agents_dir.mkdir(parents=True)
        sub_file = claude_agents_dir / "reviewer.md"
        sub_file.write_text(
            "---\nname: reviewer\ndescription: Code Reviewer Agent\n---\nSystem instructions for reviewer",
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.subagents), 1)
        sub = plan.subagents[0]
        self.assertEqual(sub.subagent_name, "reviewer")
        self.assertEqual(sub.description, "Code Reviewer Agent")
        self.assertEqual(sub.system_prompt, "System instructions for reviewer")
        self.assertEqual(sub.target_agents, ["claude-code"])

    def test_adopt_mcp_servers_escapes_special_key_names(self) -> None:
        claude_dir = self.fake_home / ".claude"
        claude_dir.mkdir(parents=True, exist_ok=True)
        config_json = claude_dir / "claude_desktop_config.json"
        server_key = "ev.il" if sys.platform == "win32" else 'ev"il'
        config_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        server_key: {
                            "url": "https://mcp.example.com/v1",
                            "command": "npx",
                            "args": ["test"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)

        execute_adoption(plan, dry_run=False)
        mcps_toml = self.target_path / "mcps" / f"{server_key}.toml"
        self.assertTrue(mcps_toml.is_file())
        content = mcps_toml.read_text(encoding="utf-8")
        self.assertIn('url = "https://mcp.example.com/v1"', content)

        # Verify tomllib.loads succeeds on generated TOML
        import tomllib

        data = tomllib.loads(content)
        self.assertEqual(data["command"], "npx")

    def test_adopt_pi_mcp_skips_stdio_and_retains_oauth(self) -> None:
        from aikito.mcp.loader import load_agent_specs
        from aikito.templating import load_agents_template

        write_agents(self.target_path, load_agents_template())

        pi_agent_dir = self.fake_home / ".pi" / "agent"
        pi_agent_dir.mkdir(parents=True)
        mcp_json = pi_agent_dir / "mcp.json"
        mcp_json.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local-fs": {
                            "command": "npx",
                            "args": [
                                "-y",
                                "@modelcontextprotocol/server-filesystem",
                                ".",
                            ],
                        },
                        "remote-sentry": {
                            "url": "https://mcp.sentry.dev/mcp",
                            "oauth": {
                                "clientId": "sentry-123",
                                "clientSecret": "plain_secret_value",
                                "callbackPort": 8080,
                            },
                        },
                    }
                }
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        # local-fs is skipped, only remote-sentry is adopted
        self.assertEqual(len(plan.mcp_servers), 1)
        self.assertEqual(plan.mcp_servers[0].server_name, "remote-sentry")

        execute_adoption(plan, dry_run=False)
        mcps_toml = self.target_path / "mcps" / "remote-sentry.toml"
        self.assertTrue(mcps_toml.is_file())
        content = mcps_toml.read_text(encoding="utf-8")
        self.assertIn('url = "https://mcp.sentry.dev/mcp"', content)
        self.assertIn("[overrides.pi.oauth]", content)
        self.assertIn('clientId = "sentry-123"', content)
        self.assertIn("callbackPort = 8080", content)
        # Plaintext secret was sanitized to env var reference
        self.assertIn(
            'clientSecret = "${AIKITO_REMOTE_SENTRY_OAUTH_CLIENT_SECRET}"', content
        )

        # Ensure specs load cleanly and don't fail with 'must use remote transport'
        specs = load_agent_specs(self.target_path, self.fake_home)
        pi_specs = [s for s in specs if s.agent == "pi"]
        self.assertEqual(len(pi_specs), 1)
        self.assertEqual(
            pi_specs[0].desired["oauth"],
            {
                "clientId": "sentry-123",
                "clientSecret": "${AIKITO_REMOTE_SENTRY_OAUTH_CLIENT_SECRET}",
                "callbackPort": 8080,
            },
        )

    def test_adopt_skips_warning_for_workspace_managed_stdio_mcp(self) -> None:
        write_agents(self.target_path, load_agents_template())

        mcps_dir = self.target_path / "mcps"
        mcps_dir.mkdir(parents=True, exist_ok=True)
        (mcps_dir / "mini-desktop.toml").write_text(
            'command = "ssh"\n'
            'args = ["mini", "peekaboo", "mcp", "serve"]\n'
            'agents = ["agy", "pi"]\n'
            "\n"
            "[overrides.pi]\n"
            'name = "mini_desktop_alias"\n',
            encoding="utf-8",
        )

        agy_cfg = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        agy_cfg.parent.mkdir(parents=True, exist_ok=True)
        agy_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "mini-desktop": {
                            "command": "ssh",
                            "args": ["mini", "peekaboo", "mcp", "serve"],
                        },
                        "unmanaged-local": {
                            "command": "npx",
                            "args": ["-y", "example-mcp"],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )

        pi_cfg = self.fake_home / ".pi" / "agent" / "mcp.json"
        pi_cfg.parent.mkdir(parents=True, exist_ok=True)
        pi_cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "mini_desktop_alias": {
                            "command": "ssh",
                            "args": ["mini", "peekaboo", "mcp", "serve"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        stderr_buf = io.StringIO()
        with redirect_stderr(stderr_buf):
            plan = build_adopt_plan(self.target_path, self.fake_home)

        stderr_output = stderr_buf.getvalue()
        self.assertEqual(plan.mcp_servers, [])
        self.assertNotIn("mini-desktop", stderr_output)
        self.assertNotIn("mini_desktop_alias", stderr_output)
        self.assertIn(
            "[WARN] Skipping unsupported local Antigravity CLI MCP server 'unmanaged-local'",
            stderr_output,
        )

    def test_adopt_pi_oauth_secret_references_round_trip(self) -> None:
        write_agents(self.target_path, load_agents_template())
        cases = [
            ("dollar", "$dummy-plain-secret", None),
            ("embedded", "prefix${MISSING_TOKEN}suffix", None),
            ("incomplete", "${UNTERMINATED", None),
            ("valid", "${EXISTING_SECRET}", "${EXISTING_SECRET}"),
            ("opencode", "{env:EXISTING_SECRET}", "${EXISTING_SECRET}"),
        ]
        entries = {}
        expected = {}
        for key in ("clientSecret", "client_secret"):
            for label, secret, reference in cases:
                name = f"{label}-{key.lower()}"
                entries[name] = {
                    "url": f"https://example.com/{name}",
                    "oauth": {key: secret},
                }
                expected[name] = {
                    key: reference
                    or f"${{AIKITO_{name.upper().replace('-', '_')}_OAUTH_CLIENT_SECRET}}"
                }
        pi_dir = self.fake_home / ".pi" / "agent"
        pi_dir.mkdir(parents=True)
        (pi_dir / "mcp.json").write_text(
            json.dumps({"mcpServers": entries}), encoding="utf-8"
        )

        warnings = io.StringIO()
        with redirect_stderr(warnings):
            plan = build_adopt_plan(self.target_path, self.fake_home)
            result = execute_adoption(plan, dry_run=False)
        self.assertTrue(result)
        specs = load_agent_specs(self.target_path, self.fake_home)
        self.assertEqual(len(specs), len(expected))
        for spec in specs:
            with self.subTest(server=spec.server):
                self.assertEqual(spec.desired["oauth"], expected[spec.server])
                content = (
                    self.target_path / "mcps" / f"{spec.server}.toml"
                ).read_text()
                for _, literal, reference in cases:
                    if reference is None:
                        self.assertNotIn(literal, content)
                        self.assertNotIn(literal, warnings.getvalue())

    def test_adopt_multi_agent_merges_overrides(self) -> None:
        from aikito.mcp.loader import load_agent_specs
        from aikito.templating import load_agents_template

        write_agents(self.target_path, load_agents_template())

        # Codex config (scanned first)
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "config.toml").write_text(
            """
[mcp_servers.sentry]
url = "https://example.com/shared"
""",
            encoding="utf-8",
        )

        # Pi config (scanned second, same name & url, but with oauth override)
        pi_dir = self.fake_home / ".pi" / "agent"
        pi_dir.mkdir(parents=True)
        (pi_dir / "mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "sentry": {
                            "url": "https://example.com/shared",
                            "oauth": {
                                "clientId": "pi-client-xyz",
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertEqual(len(plan.mcp_servers), 1)
        adopted_srv = plan.mcp_servers[0]
        self.assertIn("codex", adopted_srv.agents)
        self.assertIn("pi", adopted_srv.agents)

        execute_adoption(plan, dry_run=False)
        toml_file = self.target_path / "mcps" / "sentry.toml"
        self.assertTrue(toml_file.is_file())
        content = toml_file.read_text(encoding="utf-8")
        self.assertIn("[overrides.pi.oauth]", content)
        self.assertIn('clientId = "pi-client-xyz"', content)

        # Specs load cleanly and Pi has oauth while Codex does not
        specs = load_agent_specs(self.target_path, self.fake_home)
        pi_spec = next(s for s in specs if s.agent == "pi")
        codex_spec = next(s for s in specs if s.agent == "codex")
        self.assertEqual(pi_spec.desired["oauth"], {"clientId": "pi-client-xyz"})
        self.assertNotIn("oauth", codex_spec.desired)

    def test_adopt_handles_exceptions_with_friendly_error(self) -> None:
        from unittest.mock import patch

        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")
        plan = build_adopt_plan(self.target_path, self.fake_home)
        with patch(
            "aikito.adopt.create_adopt_backup",
            side_effect=RuntimeError("Simulated backup storage failure"),
        ):
            with patch("sys.stderr.write"):
                result = execute_adoption(plan, dry_run=False)
                self.assertIsInstance(result, AdoptExecutionResult)
                self.assertFalse(result.success)
                self.assertIn(
                    "Simulated backup storage failure", result.error_message or ""
                )

    def test_adopt_copilot_cli_resources(self) -> None:
        copilot_dir = self.fake_home / ".copilot"
        copilot_dir.mkdir(parents=True)

        (copilot_dir / "copilot-instructions.md").write_text(
            "Shared Copilot Instructions", encoding="utf-8"
        )
        (copilot_dir / "mcp-config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "copilot_server": {
                            "type": "http",
                            "url": "https://mcp.copilot.example.com",
                            "headers": {
                                "Accept": "application/json",
                                "Authorization": "Bearer ${COPILOT_TOKEN}",
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        agents_dir = copilot_dir / "agents"
        agents_dir.mkdir()
        (agents_dir / "formatter.agent.md").write_text(
            "---\nname: formatter\ndescription: Copilot Formatter Agent\n"
            'tools: ["read", "search"]\nuser-invocable: false\n---\nCopilot prompt',
            encoding="utf-8",
        )

        write_agents(self.target_path, load_agents_template())

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(
            any(ag == "github-copilot" for ag, _, _ in plan.instructions.sources)
        )
        self.assertTrue(
            any(s.server_name == "copilot_server" for s in plan.mcp_servers)
        )
        self.assertTrue(
            any(
                sub.subagent_name == "formatter"
                and "github-copilot" in sub.target_agents
                for sub in plan.subagents
            )
        )

        execute_adoption(plan, dry_run=False)

        specs = load_agent_specs(self.target_path, self.fake_home)
        copilot_spec = next(
            spec
            for spec in specs
            if spec.server == "copilot_server" and spec.agent == "github-copilot"
        )
        self.assertEqual(copilot_spec.desired["headers"]["Accept"], "application/json")
        self.assertEqual(
            copilot_spec.desired["headers"]["Authorization"],
            "Bearer ${COPILOT_TOKEN}",
        )

        definitions = load_subagent_definitions(self.target_path)
        formatter = definitions["formatter"]
        self.assertEqual(formatter.agents, ["github-copilot"])
        self.assertEqual(formatter.instructions, "Copilot prompt")
        self.assertEqual(
            formatter.platform_configs["github-copilot"]["tools"],
            ["read", "search"],
        )
        self.assertFalse(formatter.platform_configs["github-copilot"]["user-invocable"])

    def test_adopt_copilot_plaintext_authorization_header_is_sanitized(self) -> None:
        copilot_dir = self.fake_home / ".copilot"
        copilot_dir.mkdir(parents=True)
        (copilot_dir / "mcp-config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "private-api": {
                            "type": "http",
                            "url": "https://example.com/mcp",
                            "headers": {
                                "Authorization": "Bearer plaintext-secret",
                                "X-API-Version": "2026-08-09",
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            server = build_adopt_plan(self.target_path, self.fake_home).mcp_servers[0]

        self.assertEqual(
            server.config_data["headers"]["Authorization"],
            "${AIKITO_PRIVATE_API_AUTHORIZATION}",
        )
        self.assertEqual(server.config_data["headers"]["X-API-Version"], "2026-08-09")
        self.assertIn("[SECURITY]", stderr.getvalue())

    def test_managed_mcp_rendered_secret_does_not_warn(self) -> None:
        # agy cannot interpolate environment references, so Aikito itself
        # renders managed credentials literally into its native config.
        (self.target_path / "mcps").mkdir()
        (self.target_path / "mcps" / "private-api.toml").write_text(
            'transport = "remote"\n'
            'url = "https://example.com/mcp"\n'
            'agents = ["github-copilot"]\n\n'
            "[headers]\n"
            'Authorization = "Bearer ${PRIVATE_API_TOKEN}"\n',
            encoding="utf-8",
        )
        copilot_dir = self.fake_home / ".copilot"
        copilot_dir.mkdir(parents=True)
        (copilot_dir / "mcp-config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "private-api": {
                            "type": "http",
                            "url": "https://example.com/mcp",
                            "headers": {"Authorization": "Bearer rendered-secret"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            build_adopt_plan(self.target_path, self.fake_home)

        self.assertNotIn("[SECURITY]", stderr.getvalue())

    def test_adopt_request_and_structured_file_plans(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")

        req = AdoptRequest(workspace=self.target_path, home=self.fake_home)
        plan = build_adopt_plan(self.target_path, request=req)

        self.assertEqual(plan.request, req)
        self.assertTrue(plan.can_apply)
        self.assertGreater(len(plan.file_plans), 0)

        inst_plan = next(
            fp for fp in plan.file_plans if fp.resource_kind == "instructions"
        )
        self.assertIsInstance(inst_plan, AdoptFilePlan)
        self.assertIsNone(inst_plan.expected_pre_image)
        self.assertEqual(inst_plan.action, "CREATE")

    def test_adopt_pre_image_mismatch_prevents_writes(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(plan.can_apply)

        # Simulate workspace file created after planning
        target_file = self.target_path / "global" / "AGENTS.md"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("Interfering content", encoding="utf-8")

        # Execution must fail due to stale pre-image, zero writes made to that plan
        result = execute_adoption(plan, dry_run=False, verbose=False)
        self.assertIsInstance(result, AdoptExecutionResult)
        self.assertFalse(result.success)
        self.assertFalse(bool(result))
        self.assertIn("created after plan", result.error_message or "")
        # File content was untouched
        self.assertEqual(target_file.read_text(encoding="utf-8"), "Interfering content")

    def test_execute_adoption_returns_structured_execution_result(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)
        result = execute_adoption(plan, dry_run=False, verbose=False)

        self.assertIsInstance(result, AdoptExecutionResult)
        self.assertTrue(result.success)
        self.assertTrue(bool(result))
        self.assertEqual(len(result.instructions), 1)
        self.assertGreater(len(result.backups), 0)

    def test_adopt_source_fingerprint_mismatch_prevents_writes(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        source_file = codex_dir / "AGENTS.md"
        source_file.write_text("Original Rules\n", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(plan.can_apply)

        # Stale host state: source modified after plan generated
        source_file.write_text("Mutated Rules\n", encoding="utf-8")

        result = execute_adoption(plan, dry_run=False)
        self.assertIsInstance(result, AdoptExecutionResult)
        self.assertFalse(result.success)
        self.assertIn("modified after plan was generated", result.error_message or "")
        # Workspace should remain unwritten
        self.assertFalse((self.target_path / "global" / "AGENTS.md").exists())

    def test_adopt_backup_failure_does_not_call_sys_exit(self) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(plan.can_apply)

        with patch(
            "aikito.adopt.create_adopt_backup",
            side_effect=OSError("Disk error during backup"),
        ):
            result = execute_adoption(plan, dry_run=False)
            self.assertIsInstance(result, AdoptExecutionResult)
            self.assertFalse(result.success)
            self.assertIn("Failed during adoption backup", result.error_message or "")

    def test_adopt_partial_write_failure_tracks_written_and_unwritten_files(
        self,
    ) -> None:
        codex_dir = self.fake_home / ".codex"
        codex_dir.mkdir(parents=True)
        (codex_dir / "AGENTS.md").write_text("Shared Rules\n", encoding="utf-8")

        # Also add an MCP server to create multiple file plans
        (self.fake_home / ".claude.json").write_text(
            json.dumps({"mcpServers": {"server-a": {"url": "https://example.com/a"}}}),
            encoding="utf-8",
        )

        plan = build_adopt_plan(self.target_path, self.fake_home)
        self.assertTrue(plan.can_apply)
        self.assertGreater(len(plan.file_plans), 1)

        real_write_text_atomic = _write_text_atomic
        written_count = 0

        def failing_write(path: Path, content: str) -> None:
            nonlocal written_count
            written_count += 1
            if written_count > 1:
                raise OSError("Simulated disk error on second file")
            real_write_text_atomic(path, content)

        with patch("aikito.adopt._write_text_atomic", side_effect=failing_write):
            result = execute_adoption(plan, dry_run=False)
            self.assertIsInstance(result, AdoptExecutionResult)
            self.assertFalse(result.success)
            self.assertEqual(len(result.written_files), 1)
            self.assertGreater(len(result.unwritten_files), 0)
            self.assertNotIn(result.written_files[0], result.unwritten_files)

    def test_adopt_sanitizes_mcp_url_and_strict_headers_and_quotes_overrides(
        self,
    ) -> None:
        (self.fake_home / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "remote-sec": {
                            "url": "https://user:pass@example.com/mcp?api_key=leak&mode=fast",
                            "headers": {
                                "Authorization": "Bearer secret-${notref}",
                                "X-Api-Key": "$plaintext",
                                "X-Safe-Auth": "Bearer ${VALID_TOKEN}",
                            },
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        agy_dir = self.fake_home / ".gemini" / "config"
        agy_dir.mkdir(parents=True, exist_ok=True)
        (agy_dir / "mcp_config.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "agy-sec": {
                            "serverUrl": "https://tok:sec@api.example.com/sse?token=secret123&v=2",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        with patch("sys.stderr", new_callable=io.StringIO):
            plan = build_adopt_plan(self.target_path, self.fake_home)

        servers = {srv.server_name: srv for srv in plan.mcp_servers}
        self.assertEqual(
            servers["remote-sec"].config_data["url"],
            "https://example.com/mcp?mode=fast",
        )
        self.assertEqual(
            servers["remote-sec"].config_data["headers"]["Authorization"],
            "${AIKITO_REMOTE_SEC_AUTHORIZATION}",
        )
        self.assertEqual(
            servers["remote-sec"].config_data["headers"]["X-Api-Key"],
            "${AIKITO_REMOTE_SEC_X_API_KEY}",
        )
        self.assertEqual(
            servers["remote-sec"].config_data["headers"]["X-Safe-Auth"],
            "Bearer ${VALID_TOKEN}",
        )
        self.assertEqual(
            servers["agy-sec"].config_data["url"],
            "https://api.example.com/sse?v=2",
        )

        from aikito.adopt import MCPServerAdoption, render_mcp_server_file

        content, _msg = render_mcp_server_file(
            MCPServerAdoption(
                server_name="quoted-test",
                agents=["my.agent"],
                config_data={
                    "transport": "remote",
                    "url": "https://example.com/mcp",
                    "overrides": {
                        "my.agent": {
                            "sub key": {"client id": "abc"},
                            "custom key": 42,
                        }
                    },
                },
                source_agent="my.agent",
                source_file=self.fake_home / ".claude.json",
            )
        )
        self.assertIsNotNone(content)
        parsed = tomllib.loads(content or "")
        self.assertEqual(parsed["overrides"]["my.agent"]["custom key"], 42)
        self.assertEqual(parsed["overrides"]["my.agent"]["sub key"]["client id"], "abc")


if __name__ == "__main__":
    unittest.main()
