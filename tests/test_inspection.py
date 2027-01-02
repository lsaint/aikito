"""Unit tests for ResourceInspectionView and inspection contract."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import patch

from layout_helpers import write_agents

from aikito.agents import load_agent_definitions as real_load_agent_definitions
from aikito.diagnostics import Finding
from aikito.inspection import (
    InspectionStatus,
    ResourceInspectionView,
    WorkspaceResourceInspection,
)
from aikito.mcp import MCPConfigTarget, MCPOperation, MCPPlan
from aikito.project import collect_project_summaries as real_collect_project_summaries
from aikito.remote_service import (
    get_workspace_remote_status as real_get_workspace_remote_status,
)
from aikito.subagent import (
    load_subagent_definitions as real_load_subagent_definitions,
)
from aikito.workspace.inspection import create_inspection_context


class InspectionContractTests(unittest.TestCase):
    def test_inspection_status_enum_values_and_str_compatibility(self) -> None:
        self.assertEqual(InspectionStatus.OK, "OK")
        self.assertEqual(InspectionStatus.MISSING, "MISSING")
        self.assertEqual(InspectionStatus.UPDATE, "UPDATE")
        self.assertEqual(InspectionStatus.REMOVE, "REMOVE")
        self.assertEqual(InspectionStatus.DRIFT, "DRIFT")
        self.assertEqual(InspectionStatus.CONFLICT, "CONFLICT")
        self.assertEqual(InspectionStatus.SKIP, "SKIP")
        self.assertEqual(InspectionStatus.ERROR, "ERROR")
        self.assertEqual(InspectionStatus.ORPHAN, "ORPHAN")

        # Test string comparison
        status: InspectionStatus = InspectionStatus.OK
        self.assertEqual(status, "OK")
        self.assertIn(status, {"OK", "NOOP"})

    def test_resource_inspection_view_immutability(self) -> None:
        view = ResourceInspectionView(
            resource_type="instruction",
            resource_name="AGENTS.md",
            status=InspectionStatus.OK,
            agent="claude-code",
            target_path=Path("/tmp/AGENTS.md"),
            reason="Linked correctly",
        )
        self.assertEqual(view.resource_type, "instruction")
        self.assertEqual(view.resource_name, "AGENTS.md")
        self.assertEqual(view.status, InspectionStatus.OK)
        self.assertEqual(view.agent, "claude-code")

        with self.assertRaises(FrozenInstanceError):
            # Frozen dataclass should reject mutations
            view.status = InspectionStatus.DRIFT  # type: ignore[misc]

    def test_workspace_resource_inspection_queries_and_counts(self) -> None:
        r1 = ResourceInspectionView(
            resource_type="instruction",
            resource_name="AGENTS.md",
            status=InspectionStatus.OK,
            agent="claude-code",
        )
        r2 = ResourceInspectionView(
            resource_type="mcp",
            resource_name="github",
            status=InspectionStatus.DRIFT,
            agent="claude-code",
            reason="External config modification detected",
        )
        r3 = ResourceInspectionView(
            resource_type="subagent",
            resource_name="verifier",
            status=InspectionStatus.UPDATE,
            agent="codex",
            reason="Canonical definition changed",
        )
        r4 = ResourceInspectionView(
            resource_type="project_skill",
            resource_name="my-skill",
            status=InspectionStatus.CONFLICT,
            project="proj-alpha",
            finding=Finding(status="FAIL", message="Symlink points elsewhere"),
        )

        inspection = WorkspaceResourceInspection(
            resources=(r1, r2, r3, r4),
            findings=(Finding(status="FAIL", message="Workspace conflict detected"),),
        )

        # for_agent
        claude_resources = inspection.for_agent("claude-code")
        self.assertEqual(len(claude_resources), 2)
        self.assertEqual(
            {r.resource_name for r in claude_resources}, {"AGENTS.md", "github"}
        )

        # for_resource_type
        mcp_resources = inspection.for_resource_type("mcp")
        self.assertEqual(len(mcp_resources), 1)
        self.assertEqual(mcp_resources[0].resource_name, "github")

        # for_project
        proj_resources = inspection.for_project("proj-alpha")
        self.assertEqual(len(proj_resources), 1)
        self.assertEqual(proj_resources[0].resource_name, "my-skill")

        # status_counts
        counts = inspection.status_counts()
        self.assertEqual(counts[InspectionStatus.OK], 1)
        self.assertEqual(counts[InspectionStatus.DRIFT], 1)
        self.assertEqual(counts[InspectionStatus.UPDATE], 1)
        self.assertEqual(counts[InspectionStatus.CONFLICT], 1)
        self.assertEqual(counts[InspectionStatus.MISSING], 0)

        # has_failures
        self.assertTrue(inspection.has_failures)

    def test_workspace_resource_inspection_clean_passes_has_failures(self) -> None:
        r1 = ResourceInspectionView(
            resource_type="instruction",
            resource_name="AGENTS.md",
            status=InspectionStatus.OK,
        )
        inspection = WorkspaceResourceInspection(resources=(r1,))
        self.assertFalse(inspection.has_failures)

    def test_mcp_remove_has_inspection_status(self) -> None:
        target = MCPConfigTarget(
            path=Path("/tmp/agent.json"), logical_identity="old-server", agent="test"
        )
        plan = MCPPlan(
            operations=(MCPOperation(target=target, action="REMOVE"),),
            file_plans=(),
            state_snapshot_hash="",
        )

        (view,) = plan.inspect()
        self.assertEqual(view.status, InspectionStatus.REMOVE)

    def test_workspace_inspection_reuses_subagent_plan(self) -> None:
        class Plan:
            def inspect(self) -> tuple[ResourceInspectionView, ...]:
                return (
                    ResourceInspectionView(
                        resource_type="subagent",
                        resource_name="test",
                        status=InspectionStatus.OK,
                    ),
                )

        inspection = create_inspection_context(Path("/tmp/ws"), Path("/tmp/home"))
        with patch(
            "aikito.workspace.inspection.build_subagent_plan", return_value=Plan()
        ) as build:
            first = inspection.subagent_views
            second = inspection.subagent_views

        self.assertIs(first, second)
        build.assert_called_once()

    def test_workspace_inspection_caches_configs_summaries_and_remote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            home = root / "home"
            home.mkdir()
            (ws / "global").mkdir(parents=True)
            (ws / "global" / "AGENTS.md").write_text("# Global\n", encoding="utf-8")
            (ws / "skills" / "demo-skill").mkdir(parents=True)
            (ws / "skills" / "demo-skill" / "SKILL.md").write_text(
                "# Demo\n", encoding="utf-8"
            )
            (ws / "skills.toml").write_text(
                'skills = ["demo-skill"]\n', encoding="utf-8"
            )
            (ws / "mcps").mkdir()
            (ws / "subagents").mkdir()
            (ws / "memory" / "notes").mkdir(parents=True)
            (ws / "memory" / "notes" / "alpha.md").write_text(
                "# Alpha\n", encoding="utf-8"
            )
            write_agents(
                ws,
                '[agents.test]\ndisplay_name = "Test"\ninstruction_path = ".test/AGENTS.md"\n',
            )
            proj_dir = ws / "projects" / "demo"
            proj_dir.mkdir(parents=True)
            (proj_dir / "AGENTS.md").write_text("# Demo\n", encoding="utf-8")
            (proj_dir / "agent.toml").write_text(
                'path = "~/nonexistent-demo"\nskills = ["demo-skill"]\n',
                encoding="utf-8",
            )

            inspection = create_inspection_context(ws, home)
            with (
                patch(
                    "aikito.workspace.inspection.load_agent_definitions",
                    wraps=real_load_agent_definitions,
                ) as spy_agents,
                patch(
                    "aikito.workspace.inspection.load_subagent_definitions",
                    wraps=real_load_subagent_definitions,
                ) as spy_subagents,
                patch(
                    "aikito.workspace.inspection.collect_project_summaries",
                    wraps=real_collect_project_summaries,
                ) as spy_summaries,
                patch(
                    "aikito.remote_service.get_workspace_remote_status",
                    wraps=real_get_workspace_remote_status,
                ) as spy_remote,
            ):
                self.assertEqual(inspection.global_skills, ("demo-skill",))
                self.assertEqual([p.name for p in inspection.project_configs], ["demo"])
                self.assertEqual(inspection.memory_note_stems["global"], {"alpha"})
                _ = inspection.agents
                _ = inspection.mcp_specs
                _ = inspection.subagent_definitions
                _ = inspection.subagent_views
                _ = inspection.orphan_subagent_files
                summaries1 = inspection.project_summaries
                summaries2 = inspection.project_summaries
                remote1 = inspection.remote_status
                remote2 = inspection.remote_status

            self.assertIs(summaries1, summaries2)
            self.assertIs(remote1, remote2)
            self.assertEqual(spy_agents.call_count, 1)
            self.assertEqual(spy_subagents.call_count, 1)
            self.assertEqual(spy_summaries.call_count, 1)
            self.assertEqual(spy_remote.call_count, 1)


if __name__ == "__main__":
    unittest.main()
