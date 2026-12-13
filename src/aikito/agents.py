"""Agent platform identities, registry loading, and availability inspection."""

from __future__ import annotations

import shutil
import functools
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from .compat import (
    _package_resource_dir,
    get_physical_path,
    is_directory_case_sensitive,
)
from .git_ops import is_git_tracked

# Template order is product policy, separate from host installation signals.
BUILTIN_AGENTS = (
    "codex",
    "claude-code",
    "agy",
    "opencode",
    "github-copilot",
    "dsh",
    "grok",
    "pi",
)


@dataclass(frozen=True)
class AgentAvailability:
    """Tri-state availability of an Agent platform with evidence."""

    status: str  # "installed", "not_installed", "unknown"
    evidence: str

    @property
    def is_installed(self) -> bool:
        return self.status == "installed"

    @property
    def is_not_installed(self) -> bool:
        return self.status == "not_installed"

    @property
    def is_unknown(self) -> bool:
        return self.status == "unknown"


@dataclass(frozen=True)
class DetectionCapability:
    """Portable install policy; observations remain local to the host."""

    commands: tuple[str, ...] = ()
    paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class Agent:
    """Identity and declarative resource paths for one target agent platform."""

    name: str
    display_name: str
    instruction_path: Path | None = None
    project_instruction_path: Path | None = None
    skills_path: Path | None = None
    detect: DetectionCapability | None = None


class AgentRegistryError(ValueError):
    """Raised when agents/*.toml cannot be loaded or validated."""


def load_agent_document(aikito_dir: Path) -> Mapping[str, Any]:
    """Load and validate per-Agent files in a migrated workspace."""
    if not aikito_dir.exists() or not aikito_dir.is_dir():
        raise AgentRegistryError(
            f"Aikito workspace directory not found: {aikito_dir}. "
            "Run 'aikito init workspace' to initialize."
        )
    from .workspace.layout import (
        WorkspaceLayoutError,
        load_agent_document as load_layout_agents,
    )

    try:
        document = load_layout_agents(aikito_dir)
    except WorkspaceLayoutError as exc:
        raise AgentRegistryError(str(exc)) from exc
    agents = document.get("agents")
    if not isinstance(agents, dict):
        raise AgentRegistryError("Agent definitions are invalid")
    return document


def _resolve_home_path(home: Path, value: object, field: str, agent: str) -> Path:
    if not isinstance(value, str) or not value:
        raise AgentRegistryError(f"Agent '{agent}' requires a string '{field}'")
    return home / value


def _resolve_project_path(value: object, field: str, agent: str) -> Path:
    if not isinstance(value, str) or not value:
        raise AgentRegistryError(f"Agent '{agent}' requires a string '{field}'")
    path = Path(value)
    if (
        path.is_absolute()
        or bool(path.anchor)
        or path == Path(".")
        or ".." in path.parts
    ):
        raise AgentRegistryError(
            f"Agent '{agent}' requires a safe relative '{field}', got: {value}"
        )
    return path


@functools.cache
def bundled_agent_spec(name: str) -> Mapping[str, Any]:
    """Read bundled defaults without merging workspace capability declarations."""
    if name not in BUILTIN_AGENTS:
        return {}
    path = _package_resource_dir("templates") / "agents" / f"{name}.toml"
    return tomllib.loads(path.read_text(encoding="utf-8"))["agents"][name]


def bundled_agent(name: str, home: Path) -> Agent:
    return AgentRegistry.from_document(
        {"agents": {name: bundled_agent_spec(name)}}, home
    )[name]


def _load_detection(spec: Mapping[str, Any], name: str) -> DetectionCapability | None:
    section = (
        spec.get("detect")
        if "detect" in spec
        else bundled_agent_spec(name).get("detect")
    )
    if section is None:
        return None
    if not isinstance(section, dict):
        raise AgentRegistryError(f"Agent '{name}' detect section must be a table")
    values = {}
    for key in ("commands", "paths"):
        value = section.get(key, [])
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item for item in value
        ):
            raise AgentRegistryError(
                f"Agent '{name}' detect.{key} must be a list of non-empty strings"
            )
        values[key] = tuple(value)
    paths = tuple(Path(value) for value in values["paths"])
    if any(
        path.is_absolute()
        or bool(path.anchor)
        or ".." in path.parts
        or path == Path(".")
        for path in paths
    ):
        raise AgentRegistryError(
            f"Agent '{name}' detect.paths must be safe home-relative paths"
        )
    return DetectionCapability(values["commands"], paths)


def check_agent_availability(
    agent: str | Agent,
    home: Path,
    target_path: Path | None = None,
) -> AgentAvailability:
    """Determine whether an agent is installed, not installed, or unknown."""
    if isinstance(agent, str):
        agent = bundled_agent(agent, home)
    detection = agent.detect
    if detection is not None and (detection.commands or detection.paths):
        if any(shutil.which(command) for command in detection.commands):
            return AgentAvailability("installed", "binary_on_path")
        if any((home / path).exists() for path in detection.paths):
            return AgentAvailability("installed", "marker_directory")
        return AgentAvailability("not_installed", "marker_not_found")

    # Custom agent without install marker
    cand_parent = target_path.parent if target_path is not None else None
    if cand_parent is None and isinstance(agent, Agent):
        if agent.skills_path is not None:
            cand_parent = agent.skills_path.parent
        elif agent.instruction_path is not None:
            cand_parent = agent.instruction_path.parent
    if cand_parent is not None and cand_parent.exists():
        return AgentAvailability("installed", "target_parent_exists")
    return AgentAvailability("unknown", "cannot_determine")


def is_agent_installed(
    agent_name: str | Agent,
    home: Path,
    target_path: Path | None = None,
) -> bool | None:
    """Return the canonical install state for an agent (True/False/None)."""
    avail = check_agent_availability(agent_name, home, target_path=target_path)
    if avail.is_installed:
        return True
    if avail.is_not_installed:
        return False
    return None


@dataclass(frozen=True)
class AgentRegistry:
    """Registry of configured Agents loaded from agents/*.toml."""

    agents: dict[str, Agent]

    @classmethod
    def from_document(cls, document: Mapping[str, Any], home: Path) -> AgentRegistry:
        """Build the base Agent registry from one parsed agents/*.toml document."""
        agents_data = document.get("agents")
        if not isinstance(agents_data, dict):
            raise AgentRegistryError("'agents' must be a table")

        loaded: dict[str, Agent] = {}
        for name, spec in agents_data.items():
            if not isinstance(spec, dict):
                raise AgentRegistryError(f"Agent '{name}' must be a table")
            instruction_value = spec.get("instruction_path")
            instr_path = (
                _resolve_home_path(home, instruction_value, "instruction_path", name)
                if instruction_value is not None
                else None
            )
            project_instruction_value = spec.get("project_instruction_path")
            proj_instr_path = (
                _resolve_project_path(
                    project_instruction_value, "project_instruction_path", name
                )
                if project_instruction_value is not None
                else None
            )
            skills_value = spec.get("skills_path")
            skills_path = (
                _resolve_home_path(home, skills_value, "skills_path", name)
                if skills_value is not None
                else None
            )
            loaded[name] = Agent(
                name=name,
                display_name=str(spec.get("display_name", name)),
                instruction_path=instr_path,
                project_instruction_path=proj_instr_path,
                skills_path=skills_path,
                detect=_load_detection(spec, name),
            )
        return cls(loaded)

    @classmethod
    def load_strict(cls, aikito_dir: Path, home: Path) -> AgentRegistry:
        """Load agents/*.toml and raise AgentRegistryError on invalid input."""
        return cls.from_document(load_agent_document(aikito_dir), home)

    @classmethod
    def load(cls, aikito_dir: Path, home: Path) -> AgentRegistry:
        """Load agents/*.toml, returning an empty registry for invalid input."""
        try:
            return cls.load_strict(aikito_dir, home)
        except AgentRegistryError:
            return cls({})

    def get(self, name: str) -> Agent | None:
        return self.agents.get(name)

    def __getitem__(self, name: str) -> Agent:
        return self.agents[name]

    def __contains__(self, name: str) -> bool:
        return name in self.agents

    def __iter__(self) -> Iterator[str]:
        return iter(self.agents)

    def values(self):
        return self.agents.values()

    def items(self):
        return self.agents.items()

    def __len__(self) -> int:
        return len(self.agents)


@dataclass(frozen=True)
class MCPCapability:
    """MCP capability declared in an agent's [agents.<name>.mcp] section."""

    config_path: Path
    config_format: str = "unsupported"
    name_style: str = "verbatim"
    reason: str = ""
    live_command: tuple[str, ...] = ()
    auth_command: tuple[str, ...] = ()
    builtin_servers: tuple[str, ...] = ()
    # Semantic adapter key; differs from config_format only when one file
    # format carries different MCP semantics (e.g. Codex vs Grok TOML).
    adapter: str = ""

    def __post_init__(self) -> None:
        if not self.adapter:
            object.__setattr__(self, "adapter", self.config_format)

    @property
    def is_supported(self) -> bool:
        """False when the section declares config_format = "unsupported"."""
        return self.config_format != "unsupported"


@dataclass(frozen=True)
class SubagentCapability:
    """Native subagent target declared in an agent's subagents section."""

    config_path: Path
    config_format: str
    requires_path: Path | None = None


@dataclass(frozen=True)
class RunnerCapability:
    """Command and environment used to launch an agent for maintenance."""

    command: tuple[str, ...]
    env: dict[str, str]
    auto_approve_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class AgentDefinition(Agent):
    """Static identity, paths, and capabilities for one agent from agents/*.toml."""

    # None means the agent declares no [agents.<name>.mcp] section.
    mcp: MCPCapability | None = None
    subagents: SubagentCapability | None = None
    runner: RunnerCapability | None = None


def _load_mcp_capability(
    spec: Mapping[str, Any], name: str, home: Path
) -> MCPCapability | None:
    mcp = spec.get("mcp")
    if mcp is None:
        return None
    if not isinstance(mcp, dict):
        raise AgentRegistryError(f"Agent '{name}' mcp section must be a table")
    config_path = _resolve_home_path(
        home, mcp.get("config_path"), "mcp.config_path", name
    )
    builtin_raw = mcp.get("builtin_mcps", [])
    if not isinstance(builtin_raw, list) or not all(
        isinstance(server, str) and server for server in builtin_raw
    ):
        raise AgentRegistryError(
            f"Agent '{name}' mcp.builtin_mcps must be a list of strings"
        )
    config_format = str(mcp.get("config_format", "unsupported"))
    adapter = mcp.get("adapter")
    if adapter is None:
        # Older portable definitions lack an adapter; inherit the bundled one
        # only while the declared file format still matches the template.
        bundled = bundled_agent_spec(name).get("mcp", {})
        if bundled.get("config_format") == config_format:
            adapter = bundled.get("adapter")
    elif not isinstance(adapter, str) or not adapter:
        raise AgentRegistryError(
            f"Agent '{name}' mcp.adapter must be a non-empty string"
        )
    # Legacy coercion (str()/tuple()) is preserved from v1.50.0 on purpose.
    return MCPCapability(
        config_path=config_path,
        config_format=config_format,
        adapter=adapter or config_format,
        name_style=str(mcp.get("name_style", "verbatim")),
        reason=str(mcp.get("reason", "")),
        live_command=tuple(mcp.get("live_command", ()) or ()),
        auth_command=tuple(mcp.get("auth_command", ()) or ()),
        builtin_servers=tuple(builtin_raw),
    )


def _load_subagent_capability(
    spec: Mapping[str, Any], name: str, home: Path
) -> SubagentCapability | None:
    section = spec.get("subagents")
    if section is None:
        return None
    if not isinstance(section, dict):
        raise AgentRegistryError(f"Agent '{name}' subagents section must be a table")
    config_path = section.get("config_path")
    config_format = section.get("config_format")
    if (
        not isinstance(config_path, str)
        or not config_path
        or not isinstance(config_format, str)
        or not config_format
    ):
        raise AgentRegistryError(
            f"Agent '{name}' subagents section missing 'config_path' or 'config_format'"
        )
    requires_path = section.get("requires_path")
    if requires_path is not None and (
        not isinstance(requires_path, str) or not requires_path
    ):
        raise AgentRegistryError(
            f"Agent '{name}' subagents 'requires_path' must be a non-empty string"
        )
    return SubagentCapability(
        config_path=(home / config_path).resolve(),
        config_format=config_format,
        requires_path=(home / requires_path).resolve() if requires_path else None,
    )


def _load_runner_capability(
    spec: Mapping[str, Any], name: str, config_path: Path
) -> RunnerCapability | None:
    runner = spec.get("runner")
    if runner is None:
        return None
    if not isinstance(runner, dict):
        raise AgentRegistryError(
            f"Agent '{name}' has no runner configuration in {config_path}"
        )
    command = runner.get("command")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) and part for part in command)
    ):
        raise AgentRegistryError(
            f"Agent '{name}' has invalid runner.command in {config_path}"
        )
    configured_env = runner.get("env", {})
    if not isinstance(configured_env, dict) or not all(
        isinstance(key, str) and key and isinstance(value, str)
        for key, value in configured_env.items()
    ):
        raise AgentRegistryError(
            f"Agent '{name}' has invalid runner.env in {config_path}"
        )
    # Existing workspaces inherit defaults only for the bundled executable.
    # A custom launcher must declare its own supported approval arguments.
    bundled_runner = bundled_agent_spec(name).get("runner", {})
    bundled_command = bundled_runner.get("command", [])
    default_args = (
        bundled_runner.get("auto_approve_args", [])
        if bundled_command and command[0] == bundled_command[0]
        else []
    )
    auto_approve_args = runner.get("auto_approve_args", default_args)
    if not isinstance(auto_approve_args, list) or not all(
        isinstance(arg, str) and arg for arg in auto_approve_args
    ):
        raise AgentRegistryError(
            f"Agent '{name}' has invalid runner.auto_approve_args in {config_path}"
        )
    return RunnerCapability(tuple(command), configured_env, tuple(auto_approve_args))


def _build_agent_definition(
    base_agent: Agent, spec: Mapping[str, Any], home: Path, config_path: Path
) -> AgentDefinition:
    name = base_agent.name
    return AgentDefinition(
        name=name,
        display_name=base_agent.display_name,
        instruction_path=base_agent.instruction_path,
        project_instruction_path=base_agent.project_instruction_path,
        skills_path=base_agent.skills_path,
        detect=base_agent.detect,
        mcp=_load_mcp_capability(spec, name, home),
        subagents=_load_subagent_capability(spec, name, home),
        runner=_load_runner_capability(spec, name, config_path),
    )


def bundled_agent_definition(name: str, home: Path) -> AgentDefinition:
    """Build a built-in definition from its bundled template only."""
    spec = bundled_agent_spec(name)
    if not spec:
        raise AgentRegistryError(f"Agent '{name}' has no bundled definition")
    registry = AgentRegistry.from_document({"agents": {name: spec}}, home)
    config_path = _package_resource_dir("templates") / "agents" / f"{name}.toml"
    return _build_agent_definition(registry[name], spec, home, config_path)


def load_agent_definition(aikito_dir: Path, home: Path, name: str) -> AgentDefinition:
    """Load one agent without validating unrelated agent declarations."""
    document = load_agent_document(aikito_dir)
    config_path = aikito_dir / "agents" / f"{name}.toml"
    agents = document["agents"]
    if name not in agents:
        raise AgentRegistryError(f"Agent '{name}' not found in {config_path}")
    spec = agents[name]
    registry = AgentRegistry.from_document({"agents": {name: spec}}, home)
    return _build_agent_definition(registry[name], spec, home, config_path)


def load_agent_definitions(aikito_dir: Path, home: Path) -> dict[str, AgentDefinition]:
    """Strictly load agents/*.toml; raise AgentRegistryError on invalid input."""
    document = load_agent_document(aikito_dir)
    registry = AgentRegistry.from_document(document, home)
    return {
        name: _build_agent_definition(
            registry[name], spec, home, aikito_dir / "agents" / f"{name}.toml"
        )
        for name, spec in document["agents"].items()
    }


@dataclass(frozen=True)
class Target:
    """A resolved physical target for a resource with associated agent consumers.

    Kinds:
    - managed_entry: Single managed directory item (e.g. ~/.agents/skills/<name>).
    - managed_container: Managed container whose children are individually managed (e.g. ~/.agents/skills).
    - consumer_link: Agent consumer link pointing to a container or file (e.g. ~/.claude/skills).
    """

    kind: str  # "managed_entry", "managed_container", "consumer_link"
    scope: str  # "global", "project"
    path: Path
    canonical_source: Path | None = None
    consumers: tuple[str, ...] = ()  # Agent names that consume this target
    consumer_display_names: tuple[str, ...] = ()
    consumer_agents: tuple[Agent, ...] = ()

    @property
    def is_same_object(self) -> bool:
        """Return True if target path and canonical source resolve to the exact same filesystem object."""
        if self.canonical_source is None:
            return False

        try:
            return _normalized_physical_path(self.path) == _normalized_physical_path(
                self.canonical_source
            )
        except Exception:
            try:
                return self.path.resolve(strict=False) == self.canonical_source.resolve(
                    strict=False
                )
            except Exception:
                return False


def _normalized_physical_path(path: Path) -> str:
    """Return the normalized identity of the filesystem object at path."""
    physical = get_physical_path(path)
    probe = physical if physical.is_dir() else physical.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    normalized = str(physical)
    if probe.exists() and not is_directory_case_sensitive(probe):
        return normalized.casefold()
    return normalized


def _physical_target_key(path: Path) -> str:
    """Identify a managed directory entry without following its final symlink."""
    physical_parent = get_physical_path(path.parent)
    probe = physical_parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    entry_name = path.name
    if probe.exists() and not is_directory_case_sensitive(probe):
        return str(physical_parent).casefold() + "/" + entry_name.casefold()
    return str(physical_parent) + "/" + entry_name


def _group_agent_paths(
    entries: Iterator[tuple[Path, str, str]],
) -> list[tuple[Path, list[tuple[str, str]]]]:
    """Group configured paths by physical filesystem identity."""
    grouped: dict[str, tuple[Path, list[tuple[str, str]]]] = {}
    for path, name, display_name in entries:
        key = _physical_target_key(path)
        if key not in grouped:
            grouped[key] = (path, [])
        grouped[key][1].append((name, display_name))
    return sorted(grouped.values(), key=lambda item: str(item[0]))


def check_target_availability(
    target: Target,
    home: Path,
) -> AgentAvailability:
    """Check availability across all consumers of a Target."""
    statuses = [
        check_agent_availability(consumer, home, target_path=target.path)
        for consumer in (target.consumer_agents or target.consumers)
    ]
    if any(s.is_installed for s in statuses):
        installed_ev = next(s.evidence for s in statuses if s.is_installed)
        return AgentAvailability("installed", installed_ev)
    if statuses and all(s.is_not_installed for s in statuses):
        return AgentAvailability("not_installed", "all_consumers_not_installed")
    return AgentAvailability("unknown", "cannot_determine")


def is_outdated_claude_code_config(claude_toml_path: Path) -> bool:
    """Return True if claude-code.toml uses legacy .claude/CLAUDE.md project instruction path."""
    if not claude_toml_path.is_file():
        return False
    try:
        doc = tomllib.loads(claude_toml_path.read_text(encoding="utf-8"))
        spec = doc.get("agents", {}).get("claude-code", {})
        return spec.get("project_instruction_path") == ".claude/CLAUDE.md"
    except (OSError, tomllib.TOMLDecodeError):
        return False


def detect_team_instruction(
    project_path: Path,
    canonical_source: Path | None = None,
    registry: AgentRegistry | None = None,
) -> tuple[bool, Path | None]:
    """Detect if project repository has a Git-tracked public/team instruction file.

    Returns:
        (is_overlay, public_file_path)
    """
    if not project_path.exists():
        return False, None

    team_candidates: set[str] = {"AGENTS.md", "CLAUDE.md", ".claude/CLAUDE.md"}
    if registry is not None:
        for agent in registry.values():
            if agent.project_instruction_path is not None:
                team_candidates.add(agent.project_instruction_path.as_posix())

    for rel_cand in sorted(team_candidates):
        cand_path = project_path / rel_cand
        if cand_path.is_symlink() and canonical_source is not None:
            try:
                if cand_path.resolve(strict=False) == canonical_source.resolve(
                    strict=False
                ):
                    continue
            except OSError:
                pass
        if is_git_tracked(cand_path, project_path):
            return True, cand_path

    return False, None


def resolve_targets(
    resource_kind: str,
    aikito_dir: Path,
    home: Path,
    *,
    project_path: Path | None = None,
    project_name: str | None = None,
    active_only: bool = False,
    registry: AgentRegistry | None = None,
) -> tuple[Target, ...]:
    """Resolve physical targets and deduplicate shared agent consumers.

    Supported resource kinds:
    - 'global_skills': Returns Target for agent consumer links (consumer_link).
      Deduplicates 8 bundled agents into 3 physical targets.
    - 'global_instructions': Returns Target for each agent's global AGENTS.md link (consumer_link).
    - 'project_instructions': Returns Target for project AGENTS.md links (consumer_link).
    """
    if registry is None:
        registry = AgentRegistry.load(aikito_dir, home)

    if resource_kind == "global_skills":
        canonical_source = home / ".agents" / "skills"
        grouped = _group_agent_paths(
            (
                (agent.skills_path, agent.name, agent.display_name)
                for agent in registry.values()
                if agent.skills_path is not None
            )
        )

        targets: list[Target] = []
        for path, consumers in grouped:
            names = tuple(c[0] for c in consumers)
            display_names = tuple(c[1] for c in consumers)
            t = Target(
                kind="consumer_link",
                scope="global",
                path=path,
                canonical_source=canonical_source,
                consumers=names,
                consumer_display_names=display_names,
                consumer_agents=tuple(registry[name] for name in names),
            )
            if active_only:
                avail = check_target_availability(t, home)
                if not avail.is_installed and not path.parent.exists():
                    continue
            targets.append(t)
        return tuple(targets)

    elif resource_kind == "global_instructions":
        canonical_source = aikito_dir / "global" / "AGENTS.md"
        grouped = _group_agent_paths(
            (
                (agent.instruction_path, agent.name, agent.display_name)
                for agent in registry.values()
                if agent.instruction_path is not None
            )
        )

        targets = []
        for path, consumers in grouped:
            names = tuple(c[0] for c in consumers)
            display_names = tuple(c[1] for c in consumers)
            t = Target(
                kind="consumer_link",
                scope="global",
                path=path,
                canonical_source=canonical_source,
                consumers=names,
                consumer_display_names=display_names,
                consumer_agents=tuple(registry[name] for name in names),
            )
            if active_only:
                avail = check_target_availability(t, home)
                if not avail.is_installed and not path.parent.exists():
                    continue
            targets.append(t)
        return tuple(targets)

    elif resource_kind == "project_instructions":
        if project_path is None:
            return ()
        canonical_source = (
            aikito_dir / "projects" / project_name / "AGENTS.md"
            if project_name
            else None
        )

        is_project_overlay, _ = detect_team_instruction(
            project_path, canonical_source, registry
        )

        def _resolve_agent_instruction_path(agent_obj: Agent) -> Path:
            if is_project_overlay:
                return project_path / ".agents" / "AGENTS.md"
            if agent_obj.project_instruction_path is None:
                return project_path / "AGENTS.md"
            return project_path / agent_obj.project_instruction_path

        grouped = _group_agent_paths(
            (
                (
                    _resolve_agent_instruction_path(agent),
                    agent.name,
                    agent.display_name,
                )
                for agent in registry.values()
                if agent.project_instruction_path is not None
            )
        )

        targets = []
        for path, consumers in grouped:
            names = tuple(c[0] for c in consumers)
            display_names = tuple(c[1] for c in consumers)
            t = Target(
                kind="consumer_link",
                scope="project",
                path=path,
                canonical_source=canonical_source,
                consumers=names,
                consumer_display_names=display_names,
                consumer_agents=tuple(registry[name] for name in names),
            )
            if active_only and not path.parent.exists():
                avail = check_target_availability(t, home)
                if not avail.is_installed:
                    continue
            targets.append(t)
        return tuple(targets)

    else:
        raise ValueError(
            f"Unknown resource kind for target resolution: {resource_kind}"
        )


def get_consumer_display_name(agent: Agent) -> str:
    """Use the loaded definition's primary CLI command as its consumer label."""
    return (
        agent.detect.commands[0]
        if agent.detect and agent.detect.commands
        else agent.name
    )
