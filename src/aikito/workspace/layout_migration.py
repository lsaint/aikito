"""Explicit v1 -> v2 workspace resource layout migration.

Separated from layout.py so pure layout validation and subagent parsing stay
free of transaction execution and subagent adapter/validation dependencies.
"""

from __future__ import annotations

import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..naming import validate_resource_name
from ..subagent_adapters import SubagentConfigError
from ..subagent_validation import definitions_from_document, validate_platform_opts
from ..writer_lock import WorkspaceWriterLock
from .layout import (
    _LEGACY_FILES,
    LAYOUT_CONTENT,
    WorkspaceLayoutError,
    _marker_version,
    _parse_subagent_text,
    _read_agent_files,
    content_digest,
    parse_subagent_file,
    render_subagent_text,
)
from .transactions import (
    Change,
    PathPolicy,
    WorkspaceCoreError,
    apply,
    recover,
    version_at,
)

_AGENT_HEADER = re.compile(r"(?m)^\[agents\.([a-z0-9][a-z0-9-]*)\][ \t]*$")
_SUBAGENT_HEADER = re.compile(r"(?m)^\[subagents\.([a-z0-9][a-z0-9-]*)\][ \t]*$")


def migration_path_policy() -> PathPolicy:
    """Register migration-only files with the shared transaction engine."""
    return PathPolicy(
        resources=(
            ("legacy", "agents.toml"),
            ("legacy", "subagents.toml"),
            ("layout", "layout.toml"),
        )
    )


@dataclass(frozen=True)
class MigrationPlan:
    root: Path
    creates: tuple[tuple[str, str], ...]
    updates: tuple[tuple[str, str], ...]
    removes: tuple[str, ...]
    findings: tuple[str, ...]
    notes: tuple[str, ...] = ()
    marker_content: str = LAYOUT_CONTENT

    @property
    def blocked(self) -> bool:
        return bool(self.findings)


def _resource_sections(
    content: str, header_pattern: re.Pattern[str]
) -> list[tuple[str, str, str]]:
    """Assign each contiguous pre-table comment block to the following resource."""
    headers = list(header_pattern.finditer(content))
    starts: list[int] = []
    for match in headers:
        before = content[: match.start()].splitlines(keepends=True)
        start = match.start()
        has_comment = False
        for line in reversed(before):
            if line.lstrip().startswith("#"):
                has_comment = True
            elif line.strip() or has_comment:
                break
            start -= len(line)
        starts.append(start if has_comment else match.start())
    return [
        (
            match.group(1),
            content[start : match.start()],
            content[
                match.start() : starts[index + 1]
                if index + 1 < len(starts)
                else len(content)
            ],
        )
        for index, (match, start) in enumerate(zip(headers, starts, strict=True))
    ]


def _standalone_comments(content: str) -> str:
    return "".join(
        line
        for line in content.splitlines(keepends=True)
        if line.lstrip().startswith("#")
    )


def _split_agent_text(content: str, expected: dict[str, Any]) -> dict[str, str]:
    sections = _resource_sections(content, _AGENT_HEADER)
    fragments: dict[str, str] = {}
    if any(validate_resource_name(name, "agent") for name in expected):
        raise WorkspaceLayoutError("Unsupported Agent name in agents.toml")
    for name, comments, table_text in sections:
        if name in fragments:
            raise WorkspaceLayoutError(f"Duplicate Agent table: {name}")
        fragment = (comments + table_text).strip() + "\n"
        parsed = tomllib.loads(fragment).get("agents", {})
        if set(parsed) != {name} or parsed[name] != expected.get(name):
            raise WorkspaceLayoutError(f"Cannot preserve Agent table text: {name}")
        fragments[name] = fragment
    if set(fragments) != set(expected):
        raise WorkspaceLayoutError("Unsupported Agent table header in agents.toml")
    return fragments


def build_migration_plan(root: Path, *, home: Path | None = None) -> MigrationPlan:
    """Read the legacy layout and report all target collisions before writing."""
    root = root.expanduser().resolve()
    # Without a host home, the root only anchors field validation; no path is resolved.
    home = home if home is not None else root
    version = _marker_version(root)
    legacy_paths = tuple(
        name
        for name in _LEGACY_FILES
        if (root / name).exists() or (root / name).is_symlink()
    )
    if version == 2 and not legacy_paths:
        existing_findings = tuple(
            f"Workspace resource directory missing or unsafe: {root / name}"
            for name in ("agents", "subagents")
            if not (root / name).is_dir() or (root / name).is_symlink()
        )
        return MigrationPlan(root, (), (), (), existing_findings)
    if version is not None:
        return MigrationPlan(
            root, (), (), (), (f"Unsupported or incomplete layout marker: {version}",)
        )
    if len(legacy_paths) != 2:
        return MigrationPlan(
            root, (), (), (), ("Both legacy configuration files are required",)
        )
    findings: list[str] = []
    notes: list[str] = []
    marker_content = LAYOUT_CONTENT
    creates: list[tuple[str, str]] = []
    updates: list[tuple[str, str]] = []

    for name in legacy_paths:
        path = root / name
        if not path.is_file() or path.is_symlink():
            findings.append(f"Unsafe legacy file: {name}")
    agents_dir = root / "agents"
    if agents_dir.exists() and (not agents_dir.is_dir() or agents_dir.is_symlink()):
        findings.append("Unsafe Agent directory: agents")
    elif agents_dir.is_dir():
        for path in agents_dir.iterdir():
            if path.name not in (".DS_Store", "Thumbs.db", "desktop.ini"):
                findings.append(f"Target already exists: agents/{path.name}")
    try:
        agents_text = (root / "agents.toml").read_text(encoding="utf-8")
        agents_document = tomllib.loads(agents_text)
        agents = agents_document.get("agents")
        if set(agents_document) != {"agents"} or not isinstance(agents, dict):
            raise WorkspaceLayoutError("Invalid legacy Agent registry")
        for name, fragment in _split_agent_text(agents_text, agents).items():
            relative = f"agents/{name}.toml"
            if not (root / relative).exists() and not (root / relative).is_symlink():
                creates.append((relative, fragment))
        if not agents and "#" in agents_text:
            notes.append("Comments in empty agents.toml cannot be attached to an Agent")
    except (
        OSError,
        UnicodeDecodeError,
        tomllib.TOMLDecodeError,
        WorkspaceLayoutError,
    ) as exc:
        findings.append(f"agents.toml: {exc}")
    try:
        subagents_text = (root / "subagents.toml").read_text(encoding="utf-8")
        subagents_document = tomllib.loads(subagents_text)
        table = subagents_document.get("subagents")
        if set(subagents_document) != {"subagents"} or not isinstance(table, dict):
            raise WorkspaceLayoutError("Invalid legacy subagent registry")
        sections = _resource_sections(subagents_text, _SUBAGENT_HEADER)
        first_header = _SUBAGENT_HEADER.search(subagents_text)
        section_start = (
            first_header.start() - len(sections[0][1])
            if first_header and sections
            else len(subagents_text)
        )
        prefix_comments = _standalone_comments(subagents_text[:section_start])
        comments_by_name = {
            name: comments + _standalone_comments(table_text)
            for name, comments, table_text in sections
        }
        if len(comments_by_name) != len(sections) or set(comments_by_name) != set(
            table
        ):
            raise WorkspaceLayoutError("Unsupported subagent table header")
        if sections:
            first_name = sections[0][0]
            comments_by_name[first_name] = (
                prefix_comments + comments_by_name[first_name]
            )
        elif prefix_comments:
            marker_content += prefix_comments
            notes.append("Subagent registry comments preserved in layout.toml")
        for name, metadata in sorted(table.items()):
            if validate_resource_name(name, "subagent") or not isinstance(
                metadata, dict
            ):
                findings.append(f"Invalid legacy subagent: {name}")
                continue
            path = root / "subagents" / f"{name}.md"
            if not path.is_file() or path.is_symlink():
                findings.append(f"Missing or unsafe subagent instructions: {path}")
                continue
            with path.open("r", encoding="utf-8", newline="") as stream:
                body = stream.read()
            new_text = render_subagent_text(
                metadata, body, comments_by_name.get(name, "")
            )
            parsed, parsed_body = _parse_subagent_text(path, new_text)
            if parsed != metadata or parsed_body != body:
                findings.append(f"Subagent cannot round-trip: {name}")
            else:
                updates.append((f"subagents/{name}.md", new_text))
        definitions = definitions_from_document(agents_document, home)
        for name, metadata in table.items():
            if isinstance(metadata, dict):
                for platform, options in metadata.items():
                    if platform not in ("description", "agents"):
                        validate_platform_opts(
                            platform,
                            name,
                            options,
                            agents=definitions,
                        )
        for path in (root / "subagents").iterdir():
            if path.name not in (".DS_Store", "Thumbs.db", "desktop.ini") and (
                path.suffix != ".md" or path.stem not in table
            ):
                findings.append(f"Unregistered subagent entry: {path}")
    except (
        OSError,
        UnicodeDecodeError,
        tomllib.TOMLDecodeError,
        WorkspaceLayoutError,
        SubagentConfigError,
        ValueError,
        TypeError,
    ) as exc:
        findings.append(f"subagents.toml: {exc}")
    if (root / "layout.toml").exists() or (root / "layout.toml").is_symlink():
        findings.append("Target already exists: layout.toml")
    return MigrationPlan(
        root,
        tuple(creates),
        tuple(updates),
        legacy_paths,
        tuple(findings),
        tuple(notes),
        marker_content,
    )


def apply_migration(plan: MigrationPlan, home: Path) -> None:
    """Apply a fresh migration plan through the shared workspace journal."""
    policy = migration_path_policy()
    with WorkspaceWriterLock(home):
        if recover((plan.root,), policy=policy):
            raise WorkspaceLayoutError("Recovered an interrupted migration; run again")
        fresh = build_migration_plan(plan.root, home=home)
        if fresh != plan:
            raise WorkspaceLayoutError("Workspace changed after migration planning")
        if plan.blocked:
            raise WorkspaceLayoutError("Migration has blockers; no files changed")
        if not plan.removes:
            return
        agents_dir = plan.root / "agents"
        if agents_dir.exists() and (not agents_dir.is_dir() or agents_dir.is_symlink()):
            raise WorkspaceLayoutError(f"Unsafe Agent directory: {agents_dir}")
        agents_dir.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="aikito-layout-") as temporary:
            stage = Path(temporary)
            changes: list[Change] = []
            for relative, content in (
                *plan.creates,
                *plan.updates,
                ("layout.toml", plan.marker_content),
            ):
                source = stage / relative
                source.parent.mkdir(parents=True, exist_ok=True)
                with source.open("w", encoding="utf-8", newline="") as stream:
                    stream.write(content)
                kind = (
                    "layout"
                    if relative == "layout.toml"
                    else "agent"
                    if relative.startswith("agents/")
                    else "subagent"
                )
                before = version_at(plan.root, relative, kind, policy)
                changes.append(
                    Change(
                        0,
                        relative,
                        kind,
                        source,
                        before.fingerprint if before else None,
                        content_digest(source.read_bytes()),
                    )
                )
            marker = changes.pop()
            for relative in plan.removes:
                before = version_at(plan.root, relative, "legacy", policy)
                assert before is not None
                changes.append(
                    Change(0, relative, "legacy", None, before.fingerprint, None)
                )
            changes.append(marker)

            def verify() -> None:
                document = _read_agent_files(plan.root)
                definitions = definitions_from_document(document, home)
                for path in (plan.root / "subagents").iterdir():
                    if path.name in (".DS_Store", "Thumbs.db", "desktop.ini"):
                        continue
                    if path.suffix != ".md" or validate_resource_name(
                        path.stem, "subagent"
                    ):
                        raise WorkspaceLayoutError(
                            f"Unsupported subagent entry: {path}"
                        )
                    metadata, _ = parse_subagent_file(path)
                    for platform, options in metadata.items():
                        if platform not in ("description", "agents"):
                            validate_platform_opts(
                                platform,
                                path.stem,
                                options,
                                agents=definitions,
                            )
                if any((plan.root / name).exists() for name in _LEGACY_FILES):
                    raise WorkspaceLayoutError("Legacy files remain after migration")

            try:
                apply((plan.root,), tuple(changes), verify=verify, policy=policy)
            except WorkspaceCoreError as exc:
                raise WorkspaceLayoutError(str(exc)) from exc
