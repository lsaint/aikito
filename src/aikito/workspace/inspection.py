"""Build each resource snapshot and plan once for a read-only workspace inspection.

Callers share this snapshot while retaining their own presentation and error
boundaries. A failed resource plan does not prevent other resources from being
inspected.
"""

from __future__ import annotations

import errno
import os
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from ..agents import AgentRegistry, load_agent_definitions
from ..config import AikitoConfig, load_workspace_config
from ..conflict import has_any_conflict_markers
from ..global_skills import build_global_skill_batch, plan_global_skills
from ..inspection import InspectionStatus
from ..instructions import (
    build_global_instruction_batch,
    build_project_instruction_batch,
    plan_instructions,
)
from ..mcp import build_mcp_plan, evaluate_spec_status, load_agent_specs
from ..memory_runtime import build_project_memory_batch, plan_project_memory
from ..project import (
    ProjectSkillState,
    ProjectSummary,
    collect_project_skill_states,
    collect_project_summaries,
)
from ..project_config import (
    ProjectBinding,
    is_empty_project_leftover,
    resolve_project_binding,
)
from ..report_models import OrphanSubagentFile
from ..subagent import (
    SubagentDefinition,
    build_subagent_plan,
    load_subagent_definitions,
)


@dataclass(frozen=True)
class SkillsConfigSnapshot:
    """Cached parse state of workspace skills.toml."""

    path: Path
    exists: bool
    has_conflict_markers: bool
    data: dict[str, Any] | None
    error: Exception | None

    @property
    def skills(self) -> tuple[str, ...]:
        if not self.data:
            return ()
        raw = self.data.get("skills", [])
        if not isinstance(raw, list):
            return ()
        return tuple(str(item) for item in raw)


@dataclass(frozen=True)
class ProjectConfigEntry:
    """Cached parse state and resolved checkout binding for one project."""

    name: str
    project_dir: Path
    config_path: Path
    exists: bool
    has_conflict_markers: bool
    data: dict[str, Any] | None
    error: Exception | None
    binding: ProjectBinding | None

    @property
    def skills(self) -> tuple[str, ...]:
        if not self.data:
            return ()
        raw = self.data.get("skills", [])
        if not isinstance(raw, list):
            return ()
        return tuple(str(item) for item in raw)


def _load_skills_config(workspace_root: Path) -> SkillsConfigSnapshot:
    path = workspace_root / "skills.toml"
    if not path.is_file():
        return SkillsConfigSnapshot(
            path=path,
            exists=False,
            has_conflict_markers=False,
            data=None,
            error=None,
        )
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return SkillsConfigSnapshot(
            path=path,
            exists=True,
            has_conflict_markers=False,
            data=None,
            error=exc,
        )

    has_conflicts = has_any_conflict_markers(text)
    try:
        parsed = tomllib.loads(text)
        data = parsed if isinstance(parsed, dict) else None
        error: Exception | None = None
    except tomllib.TOMLDecodeError as exc:
        data = None
        error = exc

    return SkillsConfigSnapshot(
        path=path,
        exists=True,
        has_conflict_markers=has_conflicts,
        data=None if has_conflicts else data,
        error=error,
    )


def _load_project_config_entry(project_dir: Path, home: Path) -> ProjectConfigEntry:
    config_path = project_dir / "agent.toml"
    if not config_path.exists():
        return ProjectConfigEntry(
            name=project_dir.name,
            project_dir=project_dir,
            config_path=config_path,
            exists=False,
            has_conflict_markers=False,
            data=None,
            error=FileNotFoundError(
                errno.ENOENT, os.strerror(errno.ENOENT), str(config_path)
            ),
            binding=None,
        )
    try:
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ProjectConfigEntry(
            name=project_dir.name,
            project_dir=project_dir,
            config_path=config_path,
            exists=True,
            has_conflict_markers=False,
            data=None,
            error=exc,
            binding=None,
        )

    has_conflicts = has_any_conflict_markers(text)
    try:
        parsed = tomllib.loads(text)
        data = parsed if isinstance(parsed, dict) else None
        error: Exception | None = None
    except tomllib.TOMLDecodeError as exc:
        data = None
        error = exc

    effective_data = None if has_conflicts else data
    binding = (
        resolve_project_binding(effective_data, home)
        if effective_data is not None
        else None
    )
    return ProjectConfigEntry(
        name=project_dir.name,
        project_dir=project_dir,
        config_path=config_path,
        exists=True,
        has_conflict_markers=has_conflicts,
        data=effective_data,
        error=error,
        binding=binding,
    )


class WorkspaceInspectionContext:
    """Shared context that lazily builds and caches workspace snapshots for one request."""

    def __init__(self, workspace_root: Path, home: Path) -> None:
        self.workspace_root = workspace_root
        self.home = home
        self._skill_plans: dict[tuple[tuple[str, ...], bool], Any] = {}
        self._memory_plans: dict[tuple[str, Path], Any] = {}
        self._project_instruction_plans: dict[tuple[str, Path], Any] = {}

    @cached_property
    def agents(self) -> Any:
        return load_agent_definitions(self.workspace_root, self.home)

    @cached_property
    def workspace_config(self) -> AikitoConfig:
        return load_workspace_config(self.workspace_root)

    @cached_property
    def skills_config(self) -> SkillsConfigSnapshot:
        return _load_skills_config(self.workspace_root)

    @property
    def global_skills(self) -> tuple[str, ...]:
        return self.skills_config.skills

    @cached_property
    def project_configs(self) -> tuple[ProjectConfigEntry, ...]:
        projects_dir = self.workspace_root / "projects"
        if not projects_dir.is_dir():
            return ()
        return tuple(
            _load_project_config_entry(project_dir, self.home)
            for project_dir in sorted(projects_dir.iterdir())
            if project_dir.is_dir()
            and not project_dir.name.startswith(".")
            and not is_empty_project_leftover(project_dir)
        )

    @cached_property
    def memory_note_stems(self) -> dict[str, set[str]]:
        stems_by_scope: dict[str, set[str]] = {}
        global_notes = self.workspace_root / "memory" / "notes"
        stems_by_scope["global"] = (
            {p.stem for p in global_notes.glob("*.md")}
            if global_notes.is_dir()
            else set()
        )
        for entry in self.project_configs:
            proj_notes = entry.project_dir / "memory" / "notes"
            stems_by_scope[entry.name] = (
                {p.stem for p in proj_notes.glob("*.md")}
                if proj_notes.is_dir()
                else set()
            )
        return stems_by_scope

    @cached_property
    def instruction_plan(self) -> Any:
        registry = AgentRegistry(self.agents)
        batch = build_global_instruction_batch(
            self.workspace_root, self.home, registry=registry
        )
        return plan_instructions(batch, self.home)

    @cached_property
    def instruction_views(self) -> tuple[Any, ...]:
        return self.instruction_plan.inspect()

    @property
    def instruction_targets(self) -> tuple[Any, ...]:
        return self.instruction_plan.batch.targets

    def project_instruction_plan(self, project_name: str, checkout: Path) -> Any:
        key = (project_name, checkout)
        if key not in self._project_instruction_plans:
            registry = AgentRegistry(self.agents)
            batch = build_project_instruction_batch(
                self.workspace_root,
                project_name,
                checkout=checkout,
                home=self.home,
                registry=registry,
            )
            self._project_instruction_plans[key] = plan_instructions(batch, self.home)
        return self._project_instruction_plans[key]

    def skill_plan(
        self,
        skills: Sequence[str],
        *,
        registry: AgentRegistry | None = None,
        use_registered_agents: bool = True,
    ) -> Any:
        key = (tuple(sorted(skills)), use_registered_agents)
        if key not in self._skill_plans:
            effective_registry = (
                registry or AgentRegistry(self.agents)
                if use_registered_agents
                else registry
            )
            batch = build_global_skill_batch(
                self.workspace_root,
                self.home,
                skills=skills,
                registry=effective_registry,
                container_path=self.home / ".agents" / "skills",
            )
            self._skill_plans[key] = plan_global_skills(batch, self.home, dry_run=True)
        return self._skill_plans[key]

    def skill_views(
        self,
        skills: Sequence[str],
        *,
        registry: AgentRegistry | None = None,
        use_registered_agents: bool = True,
    ) -> tuple[Any, ...]:
        return self.skill_plan(
            skills,
            registry=registry,
            use_registered_agents=use_registered_agents,
        ).inspect()

    def skill_consumers(self, skills: Sequence[str]) -> tuple[Any, ...]:
        return self.skill_plan(skills).batch.consumers

    @cached_property
    def subagent_definitions(self) -> dict[str, SubagentDefinition]:
        try:
            agents = self.agents
        except Exception:
            agents = None
        return load_subagent_definitions(
            self.workspace_root,
            allow_empty=True,
            home=self.home,
            agents=agents,
        )

    @cached_property
    def subagent_plan(self) -> Any:
        try:
            agents = self.agents
        except Exception:
            agents = None
        try:
            definitions = self.subagent_definitions
        except Exception:
            definitions = None
        if agents is not None and definitions is not None:
            return build_subagent_plan(
                self.workspace_root,
                self.home,
                allow_empty=True,
                agents=agents,
                definitions=definitions,
            )
        if agents is not None:
            return build_subagent_plan(
                self.workspace_root,
                self.home,
                allow_empty=True,
                agents=agents,
            )
        return build_subagent_plan(self.workspace_root, self.home, allow_empty=True)

    @cached_property
    def subagent_views(self) -> tuple[Any, ...]:
        return self.subagent_plan.inspect()

    @property
    def subagent_configs(self) -> Any:
        return self.subagent_plan.agent_configs

    @cached_property
    def orphan_subagent_files(self) -> tuple[OrphanSubagentFile, ...]:
        views = self.subagent_views
        agents_dict = self.agents
        orphans: list[OrphanSubagentFile] = []
        for view in views:
            if view.status != InspectionStatus.ORPHAN:
                continue
            ag_def = agents_dict.get(view.agent) if view.agent else None
            ag_display = ag_def.display_name if ag_def else (view.agent or "")
            rel_path = str(view.target_path)
            if view.target_path:
                try:
                    rel_path = f"~/{view.target_path.relative_to(self.home)}"
                except ValueError:
                    pass
            orphans.append(
                OrphanSubagentFile(agent_display_name=ag_display, file_path=rel_path)
            )
        return tuple(orphans)

    @cached_property
    def mcp_specs(self) -> Any:
        try:
            agents = self.agents
        except Exception:
            return load_agent_specs(self.workspace_root, self.home)
        return load_agent_specs(self.workspace_root, self.home, agents=agents)

    @cached_property
    def mcp_plan(self) -> Any:
        return build_mcp_plan(self.workspace_root, home=self.home, specs=self.mcp_specs)

    @cached_property
    def mcp_views(self) -> tuple[Any, ...]:
        return self.mcp_plan.inspect()

    def ensure_mcp_plan(self) -> None:
        """Expose plan construction failures without leaking the plan to callers."""
        _ = self.mcp_plan

    def mcp_status(self, spec: Any) -> str:
        """Return the domain's inspection status, preserving per-spec fallback."""
        try:
            plan = self.mcp_plan
        except Exception:
            return evaluate_spec_status(spec, home=self.home)
        for view in self.mcp_views:
            if view.agent == spec.agent and view.resource_name == spec.server:
                return view.status.value
        return evaluate_spec_status(spec, home=self.home, plan=plan)

    def project_memory_plan(
        self, project_name: str, config: Mapping[str, Any], checkout: Path
    ) -> Any:
        key = (project_name, checkout)
        if key not in self._memory_plans:
            batch = build_project_memory_batch(
                self.workspace_root,
                project_name,
                config,
                active_checkouts=[checkout],
            )
            self._memory_plans[key] = plan_project_memory(batch)
        return self._memory_plans[key]

    def project_memory_views(
        self, project_name: str, config: Mapping[str, Any], checkout: Path
    ) -> tuple[Any, ...]:
        return self.project_memory_plan(project_name, config, checkout).inspect()

    @cached_property
    def project_skill_states(self) -> tuple[ProjectSkillState, ...]:
        return tuple(
            collect_project_skill_states(
                self.workspace_root, self.home, inspection=self
            )
        )

    @cached_property
    def project_summaries(self) -> tuple[ProjectSummary, ...]:
        return tuple(
            collect_project_summaries(self.workspace_root, self.home, inspection=self)
        )

    @cached_property
    def remote_status(self) -> dict[str, Any]:
        # Lazy import: avoid loading remote sync stack during local-only inspections.
        from ..remote_service import get_workspace_remote_status

        return get_workspace_remote_status(self.workspace_root, home=self.home)


def create_inspection_context(
    workspace_root: Path, home: Path
) -> WorkspaceInspectionContext:
    """Start a shared read-only inspection context for one command request."""
    return WorkspaceInspectionContext(workspace_root, home)
