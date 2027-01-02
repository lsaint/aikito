"""Level 1 static validation checks for Aikito workspace governance.

Performs deterministic checks over workspace files, agent capabilities, scope
integrity, and instruction content duplication without LLM calls or writes.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .agents import (
    AgentDefinition,
    AgentRegistryError,
    check_agent_availability,
    load_agent_definitions,
)
from .compat import safe_relative_path
from .conflict import has_any_conflict_markers
from .diagnostics import Finding
from .instructions import (
    OVERLAY_INSTRUCTION_BLOCK_END,
    OVERLAY_INSTRUCTION_BLOCK_START,
    get_global_instruction_path,
    normalize_instructions_content,
)
from .project_config import ProjectBinding, resolve_project_binding
from .templating import BUNDLED_SKILL_NAMES, bundled_skill_path
from .workspace.layout import WorkspaceLayoutError, parse_subagent_file

if TYPE_CHECKING:
    from .workspace.inspection import WorkspaceInspectionContext

_IGNORED_FILES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
_OVERLAY_BLOCK_RE = re.compile(
    rf"{re.escape(OVERLAY_INSTRUCTION_BLOCK_START)}[\s\S]*?{re.escape(OVERLAY_INSTRUCTION_BLOCK_END)}"
)
_LIST_ITEM_LINE_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])\s")
_OPEN_FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_RESOURCE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9._:/-])@(skills|subagents|mcps|memory)/([A-Za-z0-9._/-]+)"
)


def collect_memory_note_stems(aikito_dir: Path) -> dict[str, set[str]]:
    """Collect available memory note stems keyed by scope ('global' or project name)."""
    stems_by_scope: dict[str, set[str]] = {}
    global_notes = aikito_dir / "memory" / "notes"
    stems_by_scope["global"] = (
        {p.stem for p in global_notes.glob("*.md")} if global_notes.is_dir() else set()
    )
    projects_dir = aikito_dir / "projects"
    if projects_dir.is_dir():
        for proj_dir in sorted(projects_dir.iterdir()):
            if not proj_dir.is_dir() or proj_dir.name.startswith("."):
                continue
            proj_notes = proj_dir / "memory" / "notes"
            stems_by_scope[proj_dir.name] = (
                {p.stem for p in proj_notes.glob("*.md")}
                if proj_notes.is_dir()
                else set()
            )
    return stems_by_scope


def extract_wikilink_targets(text: str) -> set[str]:
    """Extract [[target]] or [[target|alias]] link targets from Markdown text."""
    return {
        m.group(1).strip() for m in _WIKILINK_RE.finditer(text) if m.group(1).strip()
    }


def resolve_wikilink_target(
    target: str,
    own_scope: str,
    stems_by_scope: Mapping[str, set[str]],
) -> tuple[bool, str, str]:
    """Resolve a [[wikilink]] against own_scope first, then 'global'.

    Returns (found, hint_scope, resolved_name).
    """
    prefix, sep, name = target.partition("/")
    if sep and prefix in stems_by_scope:
        return name in stems_by_scope[prefix], prefix, name
    found = target in stems_by_scope.get(
        own_scope, set()
    ) or target in stems_by_scope.get("global", set())
    return found, own_scope, target


def strip_managed_instruction_blocks(text: str) -> str:
    """Remove Aikito-managed overlay blocks before comparing instruction content."""
    if OVERLAY_INSTRUCTION_BLOCK_START not in text:
        return text
    return _OVERLAY_BLOCK_RE.sub("", text)


def instruction_content_hash(text: str) -> str | None:
    """Return SHA-256 of normalized instruction content, or None when empty."""
    cleaned = strip_managed_instruction_blocks(text)
    normalized = normalize_instructions_content(cleaned)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def extract_valid_paragraphs(text: str) -> list[str]:
    """Extract normalized substantive paragraphs for duplication matching."""
    raw_paras = re.split(r"\n\s*\n", text)
    valid: list[str] = []
    for paragraph in raw_paras:
        norm = re.sub(r"\s+", " ", paragraph).strip().lower()
        if len(norm) < 80:
            continue
        lines = paragraph.strip().splitlines()
        if not lines:
            continue
        first_line = lines[0].strip()
        if first_line.startswith(("#", "---", "===", "```")):
            continue
        if (
            re.match(r"^[-*+]\s", first_line) or re.match(r"^\d+\.\s", first_line)
        ) and len(lines) == 1:
            continue
        valid.append(norm)
    return valid


def find_duplicate_paragraphs(
    source_text: str, reference_text: str
) -> tuple[int, str | None]:
    """Count duplicated substantive paragraphs from source_text present in reference_text."""
    source_valid = extract_valid_paragraphs(source_text)
    ref_valid = extract_valid_paragraphs(reference_text)
    if not source_valid or not ref_valid:
        return 0, None

    ref_set = set(ref_valid)
    matched = [p for p in source_valid if p in ref_set]
    count = len(matched)
    ratio = count / len(source_valid)
    if count >= 3 or (len(source_valid) >= 2 and ratio >= 0.5):
        return count, matched[0][:60]
    return 0, None


def _read_text_safe(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _load_toml_safe(path: Path) -> dict[str, Any] | None:
    text = _read_text_safe(path)
    if text is None or has_any_conflict_markers(text):
        return None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _load_skill_names(doc: dict[str, Any] | None) -> list[str]:
    if not doc:
        return []
    raw = doc.get("skills")
    if not isinstance(raw, list):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item]


def _check_skill_list_integrity(skills: list[str], source_rel: str) -> list[Finding]:
    findings: list[Finding] = []
    seen_exact: set[str] = set()
    reported_dup: set[str] = set()
    by_fold: dict[str, str] = {}
    reported_fold: set[tuple[str, str]] = set()

    for skill in skills:
        if skill in seen_exact:
            if skill not in reported_dup:
                reported_dup.add(skill)
                findings.append(
                    Finding(
                        status="WARN",
                        code="scope.duplicate_skill",
                        resource=f"skill/{skill}",
                        source=source_rel,
                        message=f"{source_rel}: skill '{skill}' is listed multiple times",
                        fix_hint=f"Remove duplicate '{skill}' entry from {source_rel}",
                    )
                )
        else:
            seen_exact.add(skill)

        folded = skill.casefold()
        existing = by_fold.get(folded)
        if existing is None:
            by_fold[folded] = skill
        elif existing != skill:
            pair = (existing, skill)
            if pair not in reported_fold:
                reported_fold.add(pair)
                findings.append(
                    Finding(
                        status="FAIL",
                        code="scope.case_collision",
                        resource=f"skill/{skill}",
                        source=source_rel,
                        message=f"{source_rel}: case-colliding skills '{existing}' and '{skill}'",
                        fix_hint=f"Rename or deduplicate '{existing}' / '{skill}' in {source_rel}",
                    )
                )
    return findings


def _check_mcp_compatibility(
    aikito_dir: Path, agents: dict[str, AgentDefinition]
) -> list[Finding]:
    findings: list[Finding] = []
    mcps_dir = aikito_dir / "mcps"
    if not mcps_dir.is_dir():
        return findings

    for toml_path in sorted(mcps_dir.glob("*.toml")):
        doc = _load_toml_safe(toml_path)
        if doc is None:
            continue

        servers: dict[str, dict[str, Any]] = {}
        raw_servers = doc.get("servers")
        if isinstance(raw_servers, dict):
            for s_name, s_val in raw_servers.items():
                if isinstance(s_val, dict):
                    servers[str(s_name)] = s_val
        else:
            servers[toml_path.stem] = doc

        source_rel = f"mcps/{toml_path.name}"
        for server_name, server in sorted(servers.items()):
            target_agents = server.get("agents")
            if not isinstance(target_agents, list):
                continue
            overrides = server.get("overrides", {})
            if not isinstance(overrides, dict):
                overrides = {}

            for agent_name in target_agents:
                if not isinstance(agent_name, str) or not agent_name:
                    continue
                override = overrides.get(agent_name, {})
                if isinstance(override, dict) and override.get("enabled") is False:
                    continue

                defn = agents.get(agent_name)
                if defn is None:
                    # Drift already fails via MCPConfigError on unknown agents.
                    continue

                capability = defn.mcp
                if capability is None or not capability.is_supported:
                    reason = (
                        capability.reason
                        if capability and capability.reason
                        else "Agent does not declare a supported [mcp] capability"
                    )
                    findings.append(
                        Finding(
                            status="WARN",
                            code="compat.unsupported_mcp",
                            resource=f"mcp/{server_name}",
                            source=source_rel,
                            reason=reason,
                            message=(
                                f"{defn.display_name} ({agent_name}) does not support "
                                f"MCP '{server_name}'"
                            ),
                            fix_hint=(
                                f"Remove '{agent_name}' from {source_rel} or set "
                                f"[overrides.{agent_name}] enabled = false"
                            ),
                        )
                    )
    return findings


def _check_subagent_compatibility(
    aikito_dir: Path, home: Path, agents: dict[str, AgentDefinition]
) -> list[Finding]:
    findings: list[Finding] = []
    subagents_dir = aikito_dir / "subagents"
    if not subagents_dir.is_dir() or subagents_dir.is_symlink():
        return findings

    for entry in sorted(subagents_dir.iterdir()):
        if entry.name in _IGNORED_FILES or entry.suffix != ".md" or not entry.is_file():
            continue
        try:
            metadata, _ = parse_subagent_file(entry)
        except (OSError, WorkspaceLayoutError):
            continue

        target_agents = metadata.get("agents")
        if not isinstance(target_agents, list):
            continue

        sub_name = entry.stem
        source_rel = f"subagents/{entry.name}"
        for agent_name in target_agents:
            if not isinstance(agent_name, str) or not agent_name:
                continue
            defn = agents.get(agent_name)
            if defn is None or defn.subagents is None:
                # Drift already reports SubagentConfigError (FAIL) when a subagent
                # targets an unknown agent or one lacking [agents.<name>.subagents].
                continue

            req = defn.subagents.requires_path
            if (
                req is not None
                and not req.exists()
                and check_agent_availability(defn, home).is_installed
            ):
                findings.append(
                    Finding(
                        status="WARN",
                        code="compat.missing_subagent_prerequisite",
                        resource=f"subagent/{sub_name}",
                        source=source_rel,
                        reason=f"Required path missing: {safe_relative_path(req, home)}",
                        message=(
                            f"{defn.display_name} ({agent_name}) lacks prerequisite "
                            f"for subagent '{sub_name}'"
                        ),
                    )
                )
    return findings


def _check_agent_capability_gaps(
    aikito_dir: Path,
    home: Path,
    agents: dict[str, AgentDefinition],
    global_skills: list[str],
    project_docs: list[tuple[str, Path, dict[str, Any] | None]],
) -> list[Finding]:
    findings: list[Finding] = []
    if not agents:
        return findings

    global_agents_md = get_global_instruction_path(aikito_dir)
    global_text = _read_text_safe(global_agents_md)
    has_global_instructions = bool(global_text and global_text.strip())
    projects_with_instructions = [
        proj_name
        for proj_name, proj_dir, _ in project_docs
        if (proj_text := _read_text_safe(proj_dir / "AGENTS.md")) and proj_text.strip()
    ]

    for agent_name, defn in sorted(agents.items()):
        if not check_agent_availability(defn, home).is_installed:
            continue

        missing_fields: list[str] = []
        affected_resources: list[str] = []
        if has_global_instructions and defn.instruction_path is None:
            missing_fields.append("instruction_path")
            affected_resources.append("global/AGENTS.md")
        if global_skills and defn.skills_path is None:
            missing_fields.append("skills_path")
            affected_resources.append("skills.toml")
        if projects_with_instructions and defn.project_instruction_path is None:
            missing_fields.append("project_instruction_path")
            affected_resources.append(
                "project AGENTS.md (" + ", ".join(projects_with_instructions) + ")"
            )

        if not missing_fields:
            continue

        fields_str = ", ".join(missing_fields)
        findings.append(
            Finding(
                status="WARN",
                code="compat.agent_capability_gap",
                resource=f"agent/{agent_name}",
                source=f"agents/{agent_name}.toml",
                reason="Affected resources: " + "; ".join(affected_resources),
                message=(
                    f"{defn.display_name} ({agent_name}) lacks {fields_str}; "
                    "affected workspace resources cannot be linked"
                ),
                fix_hint=(
                    f"Configure {fields_str} in agents/{agent_name}.toml "
                    f"if {defn.display_name} supports them"
                ),
            )
        )

    return findings


def _check_scope_integrity(
    aikito_dir: Path,
    home: Path,
    global_skills: list[str],
    project_docs: list[tuple[str, Path, dict[str, Any] | None]],
    *,
    project_bindings: Mapping[str, ProjectBinding | None] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(_check_skill_list_integrity(global_skills, "skills.toml"))

    global_set = set(global_skills)
    global_by_fold: dict[str, str] = {}
    for g_skill in global_skills:
        global_by_fold.setdefault(g_skill.casefold(), g_skill)

    for proj_name, _proj_dir, doc in project_docs:
        if doc is None:
            continue
        p_skills = _load_skill_names(doc)
        source_rel = f"projects/{proj_name}/agent.toml"
        findings.extend(_check_skill_list_integrity(p_skills, source_rel))

        seen_proj: set[str] = set()
        unique_proj: list[str] = []
        for s in p_skills:
            if s not in seen_proj:
                seen_proj.add(s)
                unique_proj.append(s)

        for p_skill in unique_proj:
            if p_skill in global_set:
                findings.append(
                    Finding(
                        status="WARN",
                        code="scope.skill_collision",
                        resource=f"skill/{p_skill}",
                        source=source_rel,
                        reason=(
                            "Both Global (skills.toml) and Project scopes expose this "
                            "skill to the same agent consumer namespace"
                        ),
                        message=(
                            f"Skill '{p_skill}' is enabled in both Global (skills.toml) "
                            f"and Project '{proj_name}'"
                        ),
                        fix_hint=(
                            f"Keep '{p_skill}' only in skills.toml or remove it from "
                            "skills.toml if it is project-specific"
                        ),
                    )
                )
            elif p_skill.casefold() in global_by_fold:
                g_skill = global_by_fold[p_skill.casefold()]
                findings.append(
                    Finding(
                        status="WARN",
                        code="scope.skill_case_collision",
                        resource=f"skill/{p_skill}",
                        source=source_rel,
                        reason=(
                            "Case-insensitive skill names collide on case-insensitive "
                            "filesystems and consumer namespaces"
                        ),
                        message=(
                            f"Skill '{p_skill}' in Project '{proj_name}' collides "
                            f"(case-insensitively) with Global skill '{g_skill}'"
                        ),
                    )
                )

        # Offline / unbound projects are skipped by check_projects; verify their
        # declared skills statically so CI and offline runs catch missing sources.
        cached_binding = (
            project_bindings.get(proj_name) if project_bindings is not None else None
        )
        binding = (
            cached_binding
            if cached_binding is not None
            else resolve_project_binding(doc, home)
        )
        if not binding.active_entries:
            for p_skill in unique_proj:
                if (
                    p_skill not in BUNDLED_SKILL_NAMES
                    and not (aikito_dir / "skills" / p_skill).is_dir()
                ):
                    findings.append(
                        Finding(
                            status="FAIL",
                            code="scope.missing_skill_source",
                            resource=f"skill/{p_skill}",
                            source=source_rel,
                            message=(
                                f"Project '{proj_name}' references missing skill "
                                f"'{p_skill}' (skills/{p_skill} not found)"
                            ),
                            fix_hint=(
                                f"Create skills/{p_skill} or remove '{p_skill}' from "
                                f"{source_rel}"
                            ),
                        )
                    )

    return findings


def _check_instruction_duplication(
    aikito_dir: Path,
    project_docs: list[tuple[str, Path, dict[str, Any] | None]],
) -> list[Finding]:
    findings: list[Finding] = []
    global_path = get_global_instruction_path(aikito_dir)
    global_raw = _read_text_safe(global_path)
    global_hash = (
        instruction_content_hash(global_raw) if global_raw is not None else None
    )
    global_clean = (
        strip_managed_instruction_blocks(global_raw) if global_raw is not None else ""
    )

    project_entries: list[tuple[str, str, str]] = []
    for proj_name, proj_dir, _ in project_docs:
        proj_text = _read_text_safe(proj_dir / "AGENTS.md")
        if proj_text is None:
            continue
        proj_hash = instruction_content_hash(proj_text)
        if proj_hash is None:
            continue
        project_entries.append((proj_name, proj_text, proj_hash))

    if global_hash is not None:
        for proj_name, proj_text, proj_hash in project_entries:
            proj_rel = f"projects/{proj_name}/AGENTS.md"
            if proj_hash == global_hash:
                findings.append(
                    Finding(
                        status="WARN",
                        code="duplication.identical_instruction",
                        resource=proj_rel,
                        source="global/AGENTS.md",
                        reason="Content hash: identical",
                        message=(
                            f"Duplicate instruction content: {proj_rel} is identical "
                            "to global/AGENTS.md"
                        ),
                        fix_hint=(
                            f"Remove duplicated rules from {proj_rel} since "
                            "global/AGENTS.md already applies to all projects"
                        ),
                    )
                )
            else:
                dup_count, dup_sample = find_duplicate_paragraphs(
                    proj_text, global_clean
                )
                if dup_count > 0:
                    findings.append(
                        Finding(
                            status="WARN",
                            code="duplication.overlapping_instruction",
                            resource=proj_rel,
                            source="global/AGENTS.md",
                            reason=f"{dup_count} duplicated paragraph(s) (e.g. '{dup_sample}...')",
                            message=(
                                f"Overlapping instruction content: {proj_rel} shares "
                                f"{dup_count} paragraph(s) with global/AGENTS.md"
                            ),
                            fix_hint=(
                                "Keep shared rules in global/AGENTS.md and remove "
                                f"duplicates from {proj_rel}"
                            ),
                        )
                    )

    by_hash: dict[str, list[str]] = defaultdict(list)
    for proj_name, _proj_text, proj_hash in project_entries:
        by_hash[proj_hash].append(proj_name)

    for group in by_hash.values():
        if len(group) < 2:
            continue
        canonical_proj = group[0]
        for other_proj in group[1:]:
            findings.append(
                Finding(
                    status="WARN",
                    code="duplication.identical_project_instruction",
                    resource=f"projects/{other_proj}/AGENTS.md",
                    source=f"projects/{canonical_proj}/AGENTS.md",
                    reason="Content hash: identical",
                    message=(
                        f"Duplicate instruction content: projects/{other_proj}/AGENTS.md "
                        f"is identical to projects/{canonical_proj}/AGENTS.md"
                    ),
                    fix_hint="Consider promoting shared instructions to global/AGENTS.md",
                )
            )

    return findings


def _strip_markdown_code_blocks(text: str) -> str:
    """Remove fenced (including unclosed/nested) and indented Markdown code blocks."""
    kept: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    prev_blank_or_start = True
    in_indented_code = False

    for line in text.splitlines():
        if fence_char is not None:
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            close_candidate = stripped.rstrip(" \t")
            if (
                indent <= 3
                and close_candidate
                and set(close_candidate) == {fence_char}
                and len(close_candidate) >= fence_len
            ):
                fence_char = None
                fence_len = 0
                prev_blank_or_start = True
                in_indented_code = False
            continue

        fence_match = _OPEN_FENCE_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            # CommonMark: backtick fence info strings cannot contain backticks.
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                in_indented_code = False
                continue

        if not line.strip():
            kept.append(line)
            prev_blank_or_start = True
            continue

        is_indented = line.startswith("\t") or line.startswith("    ")
        if (
            is_indented
            and (prev_blank_or_start or in_indented_code)
            and not _LIST_ITEM_LINE_RE.match(line)
        ):
            in_indented_code = True
            continue

        in_indented_code = False
        prev_blank_or_start = False
        kept.append(line)

    return "\n".join(kept)


def _strip_code_and_managed(text: str) -> str:
    cleaned = strip_managed_instruction_blocks(text)
    return _strip_markdown_code_blocks(cleaned)


def _is_safe_rel_ref(rel_path: str) -> bool:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return False
    parts = rel_path.split("/")
    return not any(part in ("", ".", "..") for part in parts)


def _validate_skill_reference(
    aikito_dir: Path,
    rel_path: str,
    scope_name: str,
    enabled_skills: set[str] | None,
    source_rel: str,
) -> Finding | None:
    skill_name, _, subpath = rel_path.partition("/")
    skill_dir = aikito_dir / "skills" / skill_name
    if not skill_dir.exists() and skill_name in BUNDLED_SKILL_NAMES:
        skill_dir = bundled_skill_path(skill_name)
    target = skill_dir / subpath if subpath else skill_dir

    if not target.exists():
        return Finding(
            status="FAIL",
            code="ref.missing_resource",
            resource=f"@skills/{rel_path}",
            source=source_rel,
            message=(
                f"{source_rel}: references missing skill resource '@skills/{rel_path}'"
            ),
            fix_hint=f"Create skills/{rel_path} or update {source_rel}",
        )

    if enabled_skills is not None and skill_name not in enabled_skills:
        scope_label = "Global" if scope_name == "global" else f"Project '{scope_name}'"
        fix_hint = (
            f"Add '{skill_name}' to skills.toml"
            if scope_name == "global"
            else f"Add '{skill_name}' to projects/{scope_name}/agent.toml or skills.toml"
        )
        return Finding(
            status="WARN",
            code="ref.unenabled_skill",
            resource=f"skill/{skill_name}",
            source=source_rel,
            reason=(
                f"Skill '{skill_name}' exists in workspace but is not enabled in "
                f"{scope_label}"
            ),
            message=(
                f"{source_rel}: references '@skills/{rel_path}', which is not "
                f"enabled for {scope_label}"
            ),
            fix_hint=fix_hint,
        )
    return None


def _validate_subagent_reference(
    aikito_dir: Path,
    rel_path: str,
    source_rel: str,
) -> Finding | None:
    subagents_dir = aikito_dir / "subagents"
    if "/" in rel_path:
        exists = (subagents_dir / rel_path).exists()
        expected_rel = f"subagents/{rel_path}"
    else:
        sub_name = rel_path[:-3] if rel_path.endswith(".md") else rel_path
        exists = (subagents_dir / f"{sub_name}.md").is_file()
        expected_rel = f"subagents/{sub_name}.md"
    if not exists:
        return Finding(
            status="FAIL",
            code="ref.missing_resource",
            resource=f"@subagents/{rel_path}",
            source=source_rel,
            message=(
                f"{source_rel}: references missing subagent '@subagents/{rel_path}'"
            ),
            fix_hint=f"Create {expected_rel} or update {source_rel}",
        )
    return None


def _validate_mcp_reference(
    aikito_dir: Path,
    rel_path: str,
    source_rel: str,
) -> Finding | None:
    mcps_dir = aikito_dir / "mcps"
    if "/" in rel_path:
        exists = (mcps_dir / rel_path).exists()
        expected_rel = f"mcps/{rel_path}"
    else:
        mcp_name = rel_path[:-5] if rel_path.endswith(".toml") else rel_path
        exists = (mcps_dir / f"{mcp_name}.toml").is_file()
        expected_rel = f"mcps/{mcp_name}.toml"
    if not exists:
        return Finding(
            status="FAIL",
            code="ref.missing_resource",
            resource=f"@mcps/{rel_path}",
            source=source_rel,
            message=f"{source_rel}: references missing MCP '@mcps/{rel_path}'",
            fix_hint=f"Create {expected_rel} or update {source_rel}",
        )
    return None


def _validate_memory_reference(
    aikito_dir: Path,
    rel_path: str,
    scope_name: str,
    source_rel: str,
) -> Finding | None:
    memory_roots: list[Path] = []
    if scope_name != "global":
        memory_roots.append(aikito_dir / "projects" / scope_name / "memory")
    memory_roots.append(aikito_dir / "memory")

    for root in memory_roots:
        candidates = [root / rel_path, root / "notes" / rel_path]
        if not rel_path.endswith(".md"):
            candidates.extend(
                [root / f"{rel_path}.md", root / "notes" / f"{rel_path}.md"]
            )
        if any(cand.exists() for cand in candidates):
            return None

    return Finding(
        status="FAIL",
        code="ref.missing_resource",
        resource=f"@memory/{rel_path}",
        source=source_rel,
        message=(
            f"{source_rel}: references missing memory resource '@memory/{rel_path}'"
        ),
        fix_hint=f"Create the memory note or update {source_rel}",
    )


def _check_instruction_references(
    aikito_dir: Path,
    skills_doc: dict[str, Any] | None,
    global_skills: list[str],
    project_docs: list[tuple[str, Path, dict[str, Any] | None]],
    *,
    stems_by_scope: Mapping[str, set[str]] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    if stems_by_scope is None:
        stems_by_scope = collect_memory_note_stems(aikito_dir)

    instruction_files: list[tuple[str, str, Path, set[str] | None]] = []
    global_path = get_global_instruction_path(aikito_dir)
    if global_path.is_file():
        global_enabled = set(global_skills) if skills_doc is not None else None
        instruction_files.append(
            ("global", "global/AGENTS.md", global_path, global_enabled)
        )

    for proj_name, proj_dir, proj_doc in project_docs:
        proj_agents = proj_dir / "AGENTS.md"
        if not proj_agents.is_file():
            continue
        if skills_doc is not None and proj_doc is not None:
            proj_enabled: set[str] | None = set(global_skills) | set(
                _load_skill_names(proj_doc)
            )
        else:
            proj_enabled = None
        instruction_files.append(
            (proj_name, f"projects/{proj_name}/AGENTS.md", proj_agents, proj_enabled)
        )

    for scope_name, source_rel, path, enabled_skills in instruction_files:
        raw_text = _read_text_safe(path)
        if raw_text is None:
            continue
        cleaned = _strip_code_and_managed(raw_text)

        seen_refs: set[tuple[str, str]] = set()
        for match in _RESOURCE_REF_RE.finditer(cleaned):
            namespace = match.group(1)
            rel_path = match.group(2).rstrip(".,:;").rstrip("/")
            if not _is_safe_rel_ref(rel_path):
                continue
            ref_key = (namespace, rel_path)
            if ref_key in seen_refs:
                continue
            seen_refs.add(ref_key)

            finding: Finding | None = None
            if namespace == "skills":
                finding = _validate_skill_reference(
                    aikito_dir, rel_path, scope_name, enabled_skills, source_rel
                )
            elif namespace == "subagents":
                finding = _validate_subagent_reference(aikito_dir, rel_path, source_rel)
            elif namespace == "mcps":
                finding = _validate_mcp_reference(aikito_dir, rel_path, source_rel)
            elif namespace == "memory":
                finding = _validate_memory_reference(
                    aikito_dir, rel_path, scope_name, source_rel
                )
            if finding is not None:
                findings.append(finding)

        for raw_target in sorted(extract_wikilink_targets(cleaned)):
            base_target = raw_target.split("#", 1)[0].strip()
            if not base_target or any(ch in base_target for ch in "<>{}"):
                continue
            found, hint_scope, resolved_name = resolve_wikilink_target(
                base_target, scope_name, stems_by_scope
            )
            if not found:
                findings.append(
                    Finding(
                        status="FAIL",
                        code="ref.missing_memory_note",
                        resource=f"[[{raw_target}]]",
                        source=source_rel,
                        message=(
                            f"{source_rel}: links to [[{raw_target}]] but that "
                            "memory note does not exist"
                        ),
                        fix_hint=(
                            f"Write the '{hint_scope}' note '{resolved_name}' or "
                            f"update {source_rel}"
                        ),
                    )
                )

    return findings


def collect_static_validation_findings(
    aikito_dir: Path,
    home: Path,
    *,
    agents: dict[str, AgentDefinition] | None = None,
    inspection: WorkspaceInspectionContext | None = None,
) -> list[Finding]:
    """Run all Level 1 Phase 1 static validation checks and return Findings."""
    findings: list[Finding] = []

    if agents is None:
        try:
            agents = (
                inspection.agents
                if inspection is not None
                else load_agent_definitions(aikito_dir, home)
            )
        except AgentRegistryError:
            agents = None

    if inspection is not None:
        skills_doc = inspection.skills_config.data
        project_docs: list[tuple[str, Path, dict[str, Any] | None]] = [
            (entry.name, entry.project_dir, entry.data)
            for entry in inspection.project_configs
        ]
        project_bindings: dict[str, ProjectBinding | None] | None = {
            entry.name: entry.binding for entry in inspection.project_configs
        }
        stems_by_scope: Mapping[str, set[str]] | None = inspection.memory_note_stems
    else:
        skills_doc = _load_toml_safe(aikito_dir / "skills.toml")
        project_docs = []
        projects_dir = aikito_dir / "projects"
        if projects_dir.is_dir():
            for proj_dir in sorted(projects_dir.iterdir()):
                if not proj_dir.is_dir() or proj_dir.name.startswith("."):
                    continue
                agent_toml = proj_dir / "agent.toml"
                doc = _load_toml_safe(agent_toml) if agent_toml.is_file() else None
                project_docs.append((proj_dir.name, proj_dir, doc))
        project_bindings = None
        stems_by_scope = None

    global_skills = _load_skill_names(skills_doc)

    if agents is not None:
        findings.extend(_check_mcp_compatibility(aikito_dir, agents))
        findings.extend(_check_subagent_compatibility(aikito_dir, home, agents))
        findings.extend(
            _check_agent_capability_gaps(
                aikito_dir, home, agents, global_skills, project_docs
            )
        )

    findings.extend(
        _check_scope_integrity(
            aikito_dir,
            home,
            global_skills,
            project_docs,
            project_bindings=project_bindings,
        )
    )
    findings.extend(_check_instruction_duplication(aikito_dir, project_docs))
    findings.extend(
        _check_instruction_references(
            aikito_dir,
            skills_doc,
            global_skills,
            project_docs,
            stems_by_scope=stems_by_scope,
        )
    )

    return findings
