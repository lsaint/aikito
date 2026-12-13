"""
Rendering module for aikito status reports.
Formats StatusReportData into TTY Unicode Box tables or ASCII fallback tables with status symbols.
"""

import re
import json
import shutil
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from typing import Any, Dict, List, Optional, Tuple

from .agents import Agent
from .diagnostics import Finding
from .plan_observation import OperationEffect, safe_observe_plan
from .context_footprint import format_token_estimate
from .project import (
    ProjectSummary,
    evaluate_project_health,
    format_project_path_counts,
    get_instructions_line_count_display,
)


@dataclass
class AgentStatusRow:
    agent_name: str
    display_name: str
    instructions_status: str
    skills_status: str
    skills_link_depth: Optional[int] = None
    mcp_status: str = "SKIP"
    subagent_status: str = "SKIP"
    consumer_name: str = ""


@dataclass
class MemoryStatusRow:
    name: str
    scope: str
    status: str
    notes_count: int
    updated_on: Optional[date]


@dataclass
class GlobalSummary:
    status: str
    instr: str
    skills_count: int
    memory_notes_count: int
    mcp_count: str
    subagent_count: str


@dataclass
class StatusReportData:
    agents: List[AgentStatusRow]
    memories: List[MemoryStatusRow]
    total_subagents_count: int = 0
    total_mcp_count: int = 0
    total_skills_count: int = 0
    total_memory_notes: int = 0
    issues_count: int = 0
    consumers: List[str] = field(default_factory=list)
    projects: List[ProjectSummary] = field(default_factory=list)
    global_summary: Optional[GlobalSummary] = None
    remote_status: Optional[Dict[str, Any]] = None


@dataclass
class MCPServerRow:
    server_name: str
    agent_statuses: Dict[
        str, str
    ]  # agent_display_name -> status ("OK", "OK_LIVE", "DRIFT", "MISSING", "SKIP")


@dataclass
class SubagentRow:
    subagent_name: str
    agent_statuses: Dict[
        str, str
    ]  # agent_display_name -> status ("OK", "CONFLICT", "SKIP")


@dataclass
class OrphanSubagentFile:
    agent_display_name: str
    file_path: str


@dataclass
class SkillRow:
    skill_name: str
    scope: str
    source_status: str
    description: str


@dataclass
class MemoryNoteRow:
    scope_name: str
    note_name: str
    title: str
    link_status: str  # "OK", "DANGLING", "N/A"
    updated_on: Optional[date] = None


@dataclass
class DoctorSection:
    name: str
    findings: List[Finding]


@dataclass
class DoctorReport:
    sections: List["DoctorSection"]

    @property
    def fail_count(self) -> int:
        return sum(1 for s in self.sections for f in s.findings if f.status == "FAIL")

    @property
    def warn_count(self) -> int:
        return sum(1 for s in self.sections for f in s.findings if f.status == "WARN")


# ANSI Colors
COLOR_RESET = "\033[0m"
COLOR_GREEN = "\033[32m"
COLOR_YELLOW = "\033[33m"
COLOR_RED = "\033[31m"
COLOR_CYAN = "\033[36m"
COLOR_DIM = "\033[2m"
COLOR_BOLD = "\033[1m"


def _colorize(text: str, color_code: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"{color_code}{text}{COLOR_RESET}"


def _format_badge_text(status_str: str, use_unicode: bool) -> Tuple[str, str]:
    """
    Returns (display_text, status_type) where status_type in ("ok", "issue", "skip").
    """
    ok_sym = "✓" if use_unicode else "v"
    skip_sym = "–" if use_unicode else "-"
    warn_sym = "⚠" if use_unicode else "!"

    if status_str == "OK":
        return f"{ok_sym}", "ok"
    if status_str == "OK_LIVE":
        return f"{ok_sym} (live)", "ok"
    if status_str.startswith("OK ("):
        count_part = status_str[4:-1]
        return count_part, "ok"
    if status_str in ("SKIP", "N/A", "NOT_TARGETED", "OFFLINE"):
        return f"{skip_sym}", "skip"
    if status_str == "PRESENT":
        return "P", "skip"

    prefix_map = {
        "CONFLICT": "C",
        "MISSING": "M",
        "DRIFT": "D",
        "UPDATE": "D",
        "ERROR": "E",
    }

    for key, code in prefix_map.items():
        if status_str == key:
            return f"{warn_sym} {code}", "issue"
        if status_str.startswith(f"{key} ("):
            parts = status_str.split(" (", 1)
            count_part = parts[1][:-1]
            return f"{warn_sym} {code} {count_part}", "issue"

    return status_str, "ok"


def _format_status_badge(status_str: str, use_unicode: bool, use_color: bool) -> str:
    text, status_type = _format_badge_text(status_str, use_unicode)
    if status_type == "ok":
        return _colorize(text, COLOR_GREEN, use_color)
    elif status_type == "issue":
        return _colorize(text, COLOR_RED, use_color)
    elif status_type == "skip":
        return _colorize(text, COLOR_DIM, use_color)
    return text


def render_legend(use_unicode: bool, use_color: bool) -> str:
    dot = "·" if use_unicode else "*"
    ok_sym = "✓" if use_unicode else "v"
    skip_sym = "–" if use_unicode else "-"
    warn_sym = "⚠" if use_unicode else "!"

    legend_text = (
        f"Legend: {ok_sym} synced {dot} {skip_sym} n/a {dot} 0 none {dot} "
        f"{warn_sym} M missing {dot} {warn_sym} C conflict {dot} {warn_sym} D drift {dot} {warn_sym} E error"
    )
    if use_color:
        legend_text = _colorize(legend_text, COLOR_DIM, True)
    return legend_text


def _get_terminal_width() -> Optional[int]:
    if not sys.stdout.isatty():
        return None
    try:
        cols = shutil.get_terminal_size().columns
        return cols if cols >= 40 else 40
    except Exception:
        return None


def _get_display_width(text: Any) -> int:
    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
    clean_text = ansi_escape.sub("", str(text))
    width = 0
    for char in clean_text:
        w = unicodedata.east_asian_width(char)
        if w in ("F", "W"):
            width += 2
        else:
            width += 1
    return width


def _truncate_display_text(text: Any, max_width: int) -> str:
    s = str(text)
    if max_width <= 0:
        return ""
    if _get_display_width(s) <= max_width:
        return s

    ansi_escape = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
    plain_text = ansi_escape.sub("", s)

    current_w = 0
    truncated_chars = []
    target_w = max_width - 1  # Save 1 column for '…'

    for ch in plain_text:
        ch_w = 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if current_w + ch_w > target_w:
            break
        current_w += ch_w
        truncated_chars.append(ch)

    res = "".join(truncated_chars) + "…"
    # Re-apply color styling if original text had ANSI codes
    if "\x1b" in text:
        if "\x1b[32m" in text:
            return f"\033[32m{res}\033[0m"
        elif "\x1b[31m" in text:
            return f"\033[31m{res}\033[0m"
        elif "\x1b[33m" in text:
            return f"\033[33m{res}\033[0m"
        elif "\x1b[2m" in text:
            return f"\033[2m{res}\033[0m"
    return res


def _build_generic_table(
    headers: List[str],
    formatted_rows: List[Any],
    use_unicode: bool,
    use_color: bool,
    truncatable_cols: Optional[List[int]] = None,
) -> str:
    col_widths = [_get_display_width(h) for h in headers]
    for row in formatted_rows:
        if isinstance(row, list):
            for i, val in enumerate(row):
                col_widths[i] = max(col_widths[i], _get_display_width(val))

    num_cols = len(headers)
    term_width = _get_terminal_width()

    if term_width is not None:
        border_overhead = 3 * num_cols + 1
        max_content_width = term_width - border_overhead
        current_content_width = sum(col_widths)

        if current_content_width > max_content_width and max_content_width > 0:
            excess = current_content_width - max_content_width

            if truncatable_cols is None:
                # Default truncatable columns: from right to left (excluding col 0)
                truncatable_cols = list(range(num_cols - 1, 0, -1))

            min_widths = {
                c_idx: max(_get_display_width(headers[c_idx]), 6)
                for c_idx in truncatable_cols
            }
            while excess > 0:
                reducible_cols = [
                    c_idx
                    for c_idx in truncatable_cols
                    if col_widths[c_idx] > min_widths[c_idx]
                ]
                if not reducible_cols:
                    break

                widest_col = max(reducible_cols, key=lambda c_idx: col_widths[c_idx])
                col_widths[widest_col] -= 1
                excess -= 1

    if use_unicode:
        top_l, top_m, top_r = "┌", "┬", "┐"
        mid_l, mid_m, mid_r = "├", "┼", "┤"
        bot_l, bot_m, bot_r = "└", "┴", "┘"
        horiz, vert = "─", "│"
    else:
        top_l = top_m = top_r = "+"
        mid_l = mid_m = mid_r = "+"
        bot_l = bot_m = bot_r = "+"
        horiz = "-"
        vert = "|"

    lines = []

    # Top border
    top_parts = [horiz * (w + 2) for w in col_widths]
    lines.append(f"{top_l}{top_m.join(top_parts)}{top_r}")

    # Header row
    header_cells = []
    for i, h in enumerate(headers):
        visible_len = _get_display_width(h)
        if visible_len > col_widths[i]:
            h = _truncate_display_text(h, col_widths[i])
            visible_len = _get_display_width(h)
        padding = " " * (col_widths[i] - visible_len)
        header_cells.append(f" {h}{padding} ")
    header_line = f"{vert}{vert.join(header_cells)}{vert}"
    lines.append(_colorize(header_line, COLOR_BOLD, use_color))

    # Header separator
    mid_parts = [horiz * (w + 2) for w in col_widths]
    mid_sep_line = f"{mid_l}{mid_m.join(mid_parts)}{mid_r}"
    lines.append(mid_sep_line)

    # Data rows
    for row in formatted_rows:
        if row == "---SEPARATOR---":
            lines.append(mid_sep_line)
            continue

        cells = []
        for i, val in enumerate(row):
            visible_len = _get_display_width(val)
            if visible_len > col_widths[i]:
                val = _truncate_display_text(val, col_widths[i])
                visible_len = _get_display_width(val)
            padding = " " * (col_widths[i] - visible_len)
            cells.append(f" {val}{padding} ")
        lines.append(f"{vert}{vert.join(cells)}{vert}")

    # Bottom border
    bot_parts = [horiz * (w + 2) for w in col_widths]
    lines.append(f"{bot_l}{bot_m.join(bot_parts)}{bot_r}")

    return "\n".join(lines)


def _format_skills_badge(
    status_str: str,
    link_depth: Optional[int],
    use_unicode: bool,
    use_color: bool,
) -> str:
    if link_depth is None or status_str in ("SKIP", "N/A"):
        return _format_status_badge("SKIP", use_unicode, use_color)

    if status_str.startswith("OK"):
        m = re.search(r"\((\d+)\)", status_str)
        count_str = m.group(1) if m else "0"
        if link_depth == 1:
            sym = "›" if use_unicode else ">"
        elif link_depth == 2:
            sym = "»" if use_unicode else ">>"
        else:
            sym = ""
        text = f"{count_str} {sym}".strip() if sym else count_str
        return _colorize(text, COLOR_GREEN, use_color)

    return _format_status_badge(status_str, use_unicode, use_color)


def render_agents_table(
    rows: List[AgentStatusRow],
    use_unicode: bool,
    use_color: bool,
    include_legend: bool = False,
) -> str:
    headers = ["Agent", "Instructions", "Skills", "MCP Config", "Subagents"]

    formatted_rows = []
    for r in rows:
        formatted_rows.append(
            [
                r.display_name,
                _format_status_badge(r.instructions_status, use_unicode, use_color),
                _format_skills_badge(
                    r.skills_status, r.skills_link_depth, use_unicode, use_color
                ),
                _format_status_badge(r.mcp_status, use_unicode, use_color),
                _format_status_badge(r.subagent_status, use_unicode, use_color),
            ]
        )
    table = _build_generic_table(headers, formatted_rows, use_unicode, use_color)
    if include_legend:
        has_issue = any(
            _format_badge_text(r.instructions_status, use_unicode)[1] == "issue"
            or _format_badge_text(r.skills_status, use_unicode)[1] == "issue"
            or _format_badge_text(r.mcp_status, use_unicode)[1] == "issue"
            or _format_badge_text(r.subagent_status, use_unicode)[1] == "issue"
            for r in rows
        )
        if has_issue:
            return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def render_memory_table(
    rows: List[MemoryStatusRow],
    use_unicode: bool,
    use_color: bool,
    include_legend: bool = False,
) -> str:
    headers = ["Memory Scope", "Status", "Notes", "Updated"]

    formatted_rows = []
    for r in rows:
        updated_display = _format_memory_updated_date(r.updated_on)
        formatted_rows.append(
            [
                r.name,
                _format_status_badge(r.status, use_unicode, use_color),
                str(r.notes_count),
                updated_display,
            ]
        )
    table = _build_generic_table(headers, formatted_rows, use_unicode, use_color)
    if include_legend:
        has_issue = any(
            _format_badge_text(r.status, use_unicode)[1] == "issue" for r in rows
        )
        if has_issue:
            return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def _format_memory_updated_date(updated_on: Optional[date]) -> str:
    if updated_on is None:
        return "-"

    current = date.today()
    if updated_on == current:
        return "today"
    if updated_on == current.fromordinal(current.toordinal() - 1):
        return "yesterday"
    if updated_on.year == current.year:
        return f"{updated_on:%b} {updated_on.day}"
    return updated_on.isoformat()


def render_mcp_status_table(
    server_rows: List[MCPServerRow],
    agent_names: List[str],
    use_unicode: bool,
    use_color: bool,
) -> str:
    headers = ["MCP Server"] + agent_names
    formatted_rows = []
    for s in server_rows:
        row_data = [s.server_name]
        for ag in agent_names:
            st = s.agent_statuses.get(ag, "SKIP")
            row_data.append(_format_status_badge(st, use_unicode, use_color))
        formatted_rows.append(row_data)
    table = _build_generic_table(headers, formatted_rows, use_unicode, use_color)
    has_issue = any(
        _format_badge_text(s.agent_statuses.get(ag, "SKIP"), use_unicode)[1] == "issue"
        for s in server_rows
        for ag in agent_names
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def render_mcp_runtime_table(
    rows: List[Any], use_unicode: bool, use_color: bool
) -> str:
    formatted_rows = []
    for row in rows:
        unavailable = "–" if use_unicode else "-"
        tools = str(len(row.tool_names)) if row.connect_status == "OK" else unavailable
        formatted_rows.append(
            [
                row.agent_display_name,
                _format_status_badge(row.connect_status, use_unicode, use_color),
                row.auth_method,
                tools,
            ]
        )
    table = _build_generic_table(
        ["Agent", "Connect", "Auth method", "Tools"],
        formatted_rows,
        use_unicode,
        use_color,
    )
    has_issue = any(
        _format_badge_text(row.connect_status, use_unicode)[1] == "issue"
        for row in rows
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def render_agent_mcp_table(rows: List[Any], use_unicode: bool, use_color: bool) -> str:
    formatted_rows = [
        [
            row.server_name,
            row.source.capitalize(),
            _format_status_badge(row.status, use_unicode, use_color),
        ]
        for row in rows
    ]
    table = _build_generic_table(
        ["MCP Server", "Source", "Status"],
        formatted_rows,
        use_unicode,
        use_color,
    )
    has_issue = any(
        _format_badge_text(row.status, use_unicode)[1] == "issue" for row in rows
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def _render_title_box(
    title: str, *, use_unicode: bool, use_color: bool, inner_width: int | None = None
) -> str:
    if use_unicode:
        tl, tr, bl, br, horiz, vert = "╭", "╮", "╰", "╯", "─", "│"
    else:
        tl = tr = bl = br = "+"
        horiz, vert = "-", "|"
    title_text = f" {title} "
    width = inner_width or _get_display_width(title_text) + 3
    padding = " " * max(0, width - _get_display_width(title_text))
    return "\n".join(
        [
            f"{tl}{horiz * width}{tr}",
            f"{vert}{_colorize(title_text, COLOR_BOLD, use_color)}{padding}{vert}",
            f"{bl}{horiz * width}{br}",
        ]
    )


def render_mcp_details(
    rows: List[Any], canonical_path: str, use_unicode: bool, use_color: bool
) -> str:
    overview = render_key_value_fields(
        [
            ("MCP Server:", rows[0].server_name),
            ("Canonical source:", canonical_path),
        ]
    )
    blocks = []
    for row in rows:
        entry = (
            json.dumps(row.entry, ensure_ascii=False, indent=2)
            if row.entry is not None
            else "<missing>"
        )
        blocks.append(
            "\n".join(
                [
                    _render_title_box(
                        row.agent_display_name,
                        use_unicode=use_unicode,
                        use_color=use_color,
                    ),
                    render_key_value_fields(
                        [
                            ("Agent key:", row.agent_name),
                            (
                                "Status:",
                                "synced" if row.status == "OK" else row.status.lower(),
                            ),
                            ("Config:", str(row.config_path)),
                            ("Format:", row.config_format),
                        ]
                    ),
                    "",
                    "Managed entry:",
                    entry,
                ]
            )
        )
    return overview + "\n\n" + "\n\n".join(blocks)


def render_agent_subagent_table(
    rows: List[Any], use_unicode: bool, use_color: bool
) -> str:
    formatted_rows = []
    for row in rows:
        if row.platform_options:
            opts = ", ".join(
                f"{k}: {v}" for k, v in sorted(row.platform_options.items())
            )
        else:
            opts = "(defaults)"
        formatted_rows.append(
            [
                row.subagent_name,
                _format_status_badge(row.status, use_unicode, use_color),
                opts,
                row.description,
            ]
        )
    table = _build_generic_table(
        ["Subagent", "Status", "Overrides", "Description"],
        formatted_rows,
        use_unicode,
        use_color,
    )
    has_issue = any(
        _format_badge_text(row.status, use_unicode)[1] == "issue" for row in rows
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def render_subagent_details(
    rows: List[Any], canonical_path: str, use_unicode: bool, use_color: bool
) -> str:
    first = rows[0]
    overview = render_key_value_fields(
        [
            ("Subagent:", first.subagent_name),
            ("Description:", first.description),
            ("Canonical source:", canonical_path),
        ]
    )
    blocks = []
    for row in rows:
        if row.status == "NOT_TARGETED":
            status_text = "not targeted by this subagent"
            opts_str = "n/a (not targeted by this subagent)"
        else:
            status_text = "synced" if row.status == "OK" else row.status.lower()
            if row.platform_options:
                opts_str = render_key_value_fields(
                    [
                        (f"{key}:", str(value))
                        for key, value in sorted(row.platform_options.items())
                    ]
                )
            else:
                opts_str = "(defaults)"
        blocks.append(
            "\n".join(
                [
                    _render_title_box(
                        row.agent_display_name,
                        use_unicode=use_unicode,
                        use_color=use_color,
                    ),
                    render_key_value_fields(
                        [
                            ("Agent key:", row.agent_name),
                            ("Status:", status_text),
                            ("Target:", str(row.target_path)),
                            ("Format:", row.config_format),
                        ]
                    ),
                    "",
                    "Platform options:",
                    opts_str,
                ]
            )
        )
    return overview + "\n\n" + "\n\n".join(blocks)


def render_instruction_agent_status(
    global_status: Any,
    agent_rows: Optional[List[Tuple[str, str, str]]],
    project_rows: List[Any],
    use_unicode: bool,
    use_color: bool,
) -> str:
    # 1. Global block
    canon_display = global_status.canonical_display
    ok_sym = "✓" if use_unicode else "v"

    agents_field = None
    if agent_rows:
        linked = [r for r in agent_rows if r[2] == "linked"]
        issues = [r for r in agent_rows if r[2] in ("missing", "conflict")]
        skipped = [r for r in agent_rows if r[2] == "skipped"]
        applicable = [r for r in agent_rows if r[2] != "skipped"]
        total = len(applicable)
        skip_suffix = f" ({len(skipped)} skipped)" if skipped else ""
        if not issues:
            agents_val = f"{len(linked)}/{total} linked {_colorize(ok_sym, COLOR_GREEN, use_color)}{skip_suffix}"
        else:
            issue_summary = ", ".join(f"{r[0]}: {r[2]}" for r in issues)
            badge = _colorize(f"(! {issue_summary})", COLOR_RED, use_color)
            agents_val = f"{len(linked)}/{total} linked {badge}{skip_suffix}"
        agents_field = ("Agents:", agents_val)

    has_overlay_projects = any(
        getattr(r, "mode", "-") == "overlay" for r in project_rows
    )
    overlay_status = global_status.overlay_status
    if overlay_status == "CORRUPTED":
        overlay_display = f"corrupted {_colorize('!', COLOR_RED, use_color)}"
    elif overlay_status == "OK":
        overlay_display = f"detected {_colorize(ok_sym, COLOR_GREEN, use_color)}"
    elif has_overlay_projects:
        overlay_display = f"missing {_colorize('!', COLOR_YELLOW, use_color)}"
    else:
        overlay_display = _colorize("- (no overlay projects)", COLOR_DIM, use_color)

    global_fields = [("Canonical:", canon_display)]
    if agents_field:
        global_fields.append(agents_field)
    global_fields.append(("Overlay prompt:", overlay_display))
    global_block = "Global Instructions\n" + render_key_value_fields(global_fields)

    # 2. Projects block
    if project_rows:
        table_rows = []
        for r in project_rows:
            mode = getattr(r, "mode", "-")
            if mode == "overlay":
                mode_str = _colorize("overlay", COLOR_CYAN, use_color)
            elif mode == "direct":
                mode_str = "direct"
            else:
                mode_str = _colorize("-", COLOR_DIM, use_color)

            status = getattr(r, "status", "-")
            if status == "OK":
                status_badge = _colorize(ok_sym, COLOR_GREEN, use_color)
            elif status == "-":
                status_badge = _colorize("-", COLOR_DIM, use_color)
            elif status == "CONFLICT":
                status_badge = _colorize("! conf", COLOR_RED, use_color)
            elif status == "MISSING":
                status_badge = _colorize("! miss", COLOR_YELLOW, use_color)
            else:
                status_badge = _colorize(str(status).lower(), COLOR_RED, use_color)

            pub_val = getattr(r, "public", "-")
            priv_val = getattr(r, "private", "-")
            pub_str = _colorize(
                pub_val, COLOR_RESET if pub_val != "-" else COLOR_DIM, use_color
            )
            priv_str = _colorize(
                priv_val, COLOR_RESET if priv_val != "-" else COLOR_DIM, use_color
            )

            proj_name = getattr(r, "project", str(r))
            table_rows.append(
                [
                    proj_name,
                    mode_str,
                    pub_str,
                    priv_str,
                    status_badge,
                ]
            )
        projects_block = "Projects\n" + _build_generic_table(
            ["Project", "Mode", "Public", "Private", "Status"],
            table_rows,
            use_unicode,
            use_color,
        )
    else:
        projects_block = "Projects\n  (no projects configured)"

    return global_block + "\n\n" + projects_block


def render_subagents_status_table(
    subagent_rows: List[SubagentRow],
    orphan_files: List[OrphanSubagentFile],
    agent_names: List[str],
    use_unicode: bool,
    use_color: bool,
) -> str:
    headers = ["Subagent"] + agent_names
    formatted_rows = []
    for sub in subagent_rows:
        row_data = [sub.subagent_name]
        for ag in agent_names:
            st = sub.agent_statuses.get(ag, "SKIP")
            row_data.append(_format_status_badge(st, use_unicode, use_color))
        formatted_rows.append(row_data)

    output = [_build_generic_table(headers, formatted_rows, use_unicode, use_color)]

    if orphan_files:
        output.append("")
        orphan_title = "Orphan Subagent Files (Managed files no longer defined):"
        if use_color:
            orphan_title = _colorize(orphan_title, COLOR_YELLOW, True)
        output.append(orphan_title)

        o_headers = ["Agent", "Orphan File Path"]
        o_rows = [[o.agent_display_name, o.file_path] for o in orphan_files]
        output.append(_build_generic_table(o_headers, o_rows, use_unicode, use_color))

    has_issue = bool(orphan_files) or any(
        _format_badge_text(sub.agent_statuses.get(ag, "SKIP"), use_unicode)[1]
        == "issue"
        for sub in subagent_rows
        for ag in agent_names
    )
    if has_issue:
        output.append("")
        output.append(render_legend(use_unicode, use_color))

    return "\n".join(output)


def render_memory_notes_table(
    notes: List[MemoryNoteRow],
    use_unicode: bool,
    use_color: bool,
) -> str:
    headers = ["Scope", "Note File", "Title", "Link", "Updated"]

    formatted_rows: List[Any] = []
    last_scope = None

    for n in notes:
        if last_scope is not None and n.scope_name != last_scope:
            formatted_rows.append("---SEPARATOR---")
        last_scope = n.scope_name

        link_badge = _format_status_badge(n.link_status, use_unicode, use_color)
        updated_display = _format_memory_updated_date(getattr(n, "updated_on", None))

        formatted_rows.append(
            [
                n.scope_name,
                n.note_name,
                n.title if n.title else "-",
                link_badge,
                updated_display,
            ]
        )

    table = _build_generic_table(
        headers, formatted_rows, use_unicode, use_color, truncatable_cols=[2, 1]
    )
    has_issue = any(
        _format_badge_text(n.link_status, use_unicode)[1] == "issue" for n in notes
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def render_inbox_table(
    rows: List[Any],
    use_unicode: bool,
    use_color: bool,
) -> str:
    headers = ["Name", "Modified"]
    formatted_rows = [[r.name, r.modified] for r in rows]
    return _build_generic_table(
        headers, formatted_rows, use_unicode, use_color, truncatable_cols=[0]
    )


def render_skills_table(
    skills: List[SkillRow],
    use_unicode: bool,
    use_color: bool,
) -> str:
    headers = ["Skill", "Scope", "Source", "Description"]

    formatted_rows: List[Any] = []
    last_scope = None

    for s in skills:
        if last_scope is not None and s.scope != last_scope:
            formatted_rows.append("---SEPARATOR---")
        last_scope = s.scope

        source_badge = _format_status_badge(s.source_status, use_unicode, use_color)

        formatted_rows.append(
            [
                s.skill_name,
                s.scope,
                source_badge,
                s.description if s.description else "-",
            ]
        )

    table = _build_generic_table(
        headers, formatted_rows, use_unicode, use_color, truncatable_cols=[3]
    )
    has_issue = any(
        _format_badge_text(s.source_status, use_unicode)[1] == "issue" for s in skills
    )
    if has_issue:
        return f"{table}\n\n{render_legend(use_unicode, use_color)}"
    return table


def format_project_paths(project: ProjectSummary, use_unicode: bool) -> str:
    """Render candidate project paths with present/absent markers."""
    if not project.candidate_paths:
        return str(project.path)
    present = "✓" if use_unicode else "v"
    missing = "-"
    parts: List[str] = []
    for label, path, exists in project.candidate_paths:
        mark = present if exists else missing
        if label != "default":
            parts.append(f"[{label}]{mark} {path}")
        else:
            parts.append(f"{mark} {path}")
    return ", ".join(parts)


def _format_scope_status_badge(
    status_str: str, use_unicode: bool, use_color: bool
) -> str:
    ok_sym = "✓" if use_unicode else "v"
    if status_str == "OK":
        return _colorize(ok_sym, COLOR_GREEN, use_color)
    if status_str in ("-", "OFFLINE"):
        return _colorize("-", COLOR_DIM, use_color)
    if status_str.startswith("!"):
        return _colorize(status_str, COLOR_RED, use_color)
    return _colorize(f"! {status_str.lower()}", COLOR_RED, use_color)


def render_projects_table(
    projects: List[ProjectSummary],
    use_unicode: bool,
    use_color: bool,
    memory_rows: Optional[List[MemoryStatusRow]] = None,
) -> str:
    rows = []
    for project in projects:
        mem_status = None
        if memory_rows:
            mem_row = next((m for m in memory_rows if m.name == project.name), None)
            if mem_row:
                mem_status = mem_row.status

        health = evaluate_project_health(project, mem_status)
        status_badge = _format_scope_status_badge(health, use_unicode, use_color)

        config_dir = getattr(project, "config_path", None)
        agents_md = config_dir.parent / "AGENTS.md" if config_dir else None
        instr_display = (
            get_instructions_line_count_display(agents_md) if agents_md else "-"
        )
        paths_display = format_project_path_counts(project)
        context_display = format_token_estimate(project.context_tokens)

        rows.append(
            [
                project.name,
                instr_display,
                str(project.skills_count),
                str(project.memory_notes_count),
                context_display,
                paths_display,
                project.sync_mode,
                status_badge,
            ]
        )

    return _build_generic_table(
        [
            "Project",
            "Instr",
            "Skills",
            "Memory",
            "Context",
            "Paths",
            "Mode",
            "Status",
        ],
        rows,
        use_unicode,
        use_color,
        truncatable_cols=[0],
    )


def render_project_detail(
    project: ProjectSummary, use_unicode: bool, use_color: bool
) -> str:
    separator = " · " if use_unicode else " | "

    skills = ", ".join(project.skill_names) if project.skill_names else "0 selected"
    memory = f"{project.memory_notes_count} notes"
    if project.memory_refs:
        memory += f"{separator}{len(project.memory_refs)} references"
    else:
        memory += f"{separator}0 references"

    fields = [
        ("Project:", project.name),
        ("Description:", project.description or "-"),
        ("Canonical path:", str(project.config_path.parent)),
        ("Project paths:", format_project_paths(project, use_unicode)),
        ("Sync mode:", project.sync_mode),
        ("Sync trigger:", project.sync_trigger),
        ("Auto apply:", project.auto_apply_status or "-"),
        (
            "Instructions:",
            "configured" if project.instructions_status == "OK" else "not configured",
        ),
        ("Selected skills:", skills),
        ("Memory:", memory),
        ("Context:", f"{format_token_estimate(project.context_tokens)} tokens"),
        ("Sync:", project.runtime_status),
    ]
    if project.error:
        fields.append(("Error:", project.error))
    if project.instructions_notice:
        for notice in project.instructions_notice.splitlines():
            if notice.strip():
                fields.append(("Notice:", notice.strip()))
    if project.skills_notice:
        for notice in project.skills_notice.splitlines():
            if notice.strip():
                fields.append(("Notice:", f"{notice.strip()} (not managed by Aikito)"))
    for detail in project.details:
        if detail.status == "UNAPPROVED":
            fields.append(
                ("Notice:", f"{detail.resource} [UNAPPROVED]: {detail.detail}")
            )
    issues = [
        detail
        for detail in project.details
        if detail.status not in ("OK", "UNAPPROVED")
    ]
    if issues:
        for detail in issues:
            messages = detail.detail.split("; ") if detail.detail else [""]
            fields.extend(
                ("Issue:", f"{detail.resource} [{detail.status}]: {message}")
                for message in messages
            )
        if project.fix_hint:
            fields.append(("Fix:", project.fix_hint))
    elif project.runtime_status == "OFFLINE":
        candidates_disp = ", ".join(
            f"[{label}] {p}" if label != "default" else p
            for label, p in project.offline_paths
        ) or str(project.path)
        fields.append(
            (
                "Notice:",
                f"Project is offline on this host (candidates: {candidates_disp})",
            )
        )
    elif project.runtime_status == "UNBOUND":
        fields.append(("Issue:", "Project: no directory is registered"))
    return render_key_value_fields(fields)


def render_key_value_fields(fields: List[Tuple[str, str]]) -> str:
    label_width = max(_get_display_width(label) for label, _ in fields)
    return "\n".join(
        " " * (label_width - _get_display_width(label)) + f"{label}  {value}"
        for label, value in fields
    )


def get_consumer_display_name(agent: Agent) -> str:
    """Use the loaded definition's primary CLI command as its consumer label."""
    return (
        agent.detect.commands[0]
        if agent.detect and agent.detect.commands
        else agent.name
    )


def format_global_summary_line(
    summary: GlobalSummary,
    use_unicode: bool,
    use_color: bool,
) -> str:
    status_badge = _format_scope_status_badge(summary.status, use_unicode, use_color)
    return (
        f"Global: {status_badge} · Instr {summary.instr} · Skills {summary.skills_count} "
        f"· Memory {summary.memory_notes_count} · MCP {summary.mcp_count} · Sub {summary.subagent_count}"
    )


def _format_workspace_path(workspace: str, home: Optional[Path] = None) -> str:
    if workspace.startswith("~"):
        return workspace
    h = home or Path.home()
    for h_cand in (h, h.resolve()):
        for p_cand in (Path(workspace), Path(workspace).resolve()):
            try:
                rel = p_cand.relative_to(h_cand)
                if str(rel) == ".":
                    return "~"
                return f"~/{rel}"
            except (ValueError, RuntimeError):
                pass
    return str(workspace)


def _build_fallback_global_summary(data: StatusReportData) -> GlobalSummary:
    if data.issues_count == 0:
        status = "OK"
    elif data.issues_count == 1:
        status = "! 1 issue"
    else:
        status = f"! {data.issues_count} issues"
    global_notes = (
        data.memories[0].notes_count
        if data.memories and data.memories[0].scope.lower() == "global"
        else 0
    )
    return GlobalSummary(
        status=status,
        instr="-",
        skills_count=data.total_skills_count,
        memory_notes_count=global_notes,
        mcp_count=str(data.total_mcp_count) if data.total_mcp_count > 0 else "-",
        subagent_count=str(data.total_subagents_count)
        if data.total_subagents_count > 0
        else "-",
    )


def render_status_report(
    data: StatusReportData,
    *,
    is_tty: bool = True,
    no_color: bool = False,
    workspace: Optional[str] = None,
    workspace_source: Optional[str] = None,
    home: Optional[Path] = None,
) -> str:
    use_unicode = is_tty
    use_color = is_tty and not no_color

    output_sections = []

    # 1. Project Table (identical to show projects)
    projects_table = render_projects_table(
        data.projects,
        use_unicode=use_unicode,
        use_color=use_color,
        memory_rows=data.memories,
    )
    output_sections.append(projects_table)

    # 2. Status summaries follow the project table
    output_sections.append("")

    # Global
    global_summary = data.global_summary
    if global_summary is None:
        global_summary = _build_fallback_global_summary(data)
    output_sections.append(
        format_global_summary_line(global_summary, use_unicode, use_color)
    )

    # Synchronization summary is shown only when connected.
    if data.remote_status and data.remote_status.get("binding"):
        svc = data.remote_status.get("service", {})
        running = svc.get("running", False)
        pid = svc.get("pid")
        last_rev = data.remote_status.get("last_revision")
        pending = data.remote_status.get("pending", 0)
        conflicts = data.remote_status.get("conflicts", 0)
        last_err = data.remote_status.get("last_error")

        if conflicts > 0:
            icon = "!"
            tag = f"Conflicts: {conflicts}"
            if use_color:
                icon = _colorize(icon, COLOR_RED, True)
        elif pending > 0:
            icon = "!"
            tag = f"{pending} pending"
            if use_color:
                icon = _colorize(icon, COLOR_YELLOW, True)
        elif last_err:
            icon = "!"
            tag = "Sync error"
            if use_color:
                icon = _colorize(icon, COLOR_RED, True)
        else:
            icon = "✓" if use_unicode else "v"
            tag = ""
            if use_color:
                icon = _colorize(icon, COLOR_GREEN, True)

        svc_state = (
            f"running (PID {pid})"
            if (running and pid)
            else ("running" if running else "stopped")
        )
        remote_parts = [f"Remote: {icon}"]
        if tag:
            remote_parts.append(tag)
        remote_parts.append(f"Service: {svc_state}")
        if last_rev is not None:
            remote_parts.append(f"Rev {last_rev}")
        remote_parts.append(f"Pending: {pending}")
        output_sections.append(" · ".join(remote_parts))

    # Consumers
    consumers = data.consumers
    if not consumers and data.agents:
        consumers = sorted(
            dict.fromkeys((a.consumer_name or a.agent_name) for a in data.agents)
        )
    consumer_str = " · ".join(consumers) if consumers else "-"
    output_sections.append(f"Consumers ({len(consumers)}): {consumer_str}")

    # Workspace
    if workspace:
        ws_display = _format_workspace_path(workspace, home)
        ws_prefix = f"All in one workspace: {ws_display}"
        if use_color:
            ws_line = _colorize(ws_prefix, COLOR_BOLD, True)
        else:
            ws_line = ws_prefix
        if workspace_source:
            ws_line += f" ({workspace_source})"
        output_sections.append(ws_line)

    if data.remote_status:
        project_apply = data.remote_status.get("project_apply") or {}
        last_apply_error = project_apply.get("last_error")
        if last_apply_error:
            checkouts = project_apply.get("checkouts") or []
            failing_reasons = [
                str(item.get("reason", ""))
                for item in checkouts
                if item.get("status") in ("failed", "blocked")
            ]
            is_drift_only = (
                bool(failing_reasons)
                and all("drifted" in reason.lower() for reason in failing_reasons)
            ) or (not failing_reasons and "drifted" in str(last_apply_error).lower())
            if not is_drift_only:
                output_sections.append(f"Project apply: ! {last_apply_error}")

    drifted_projects = [p.name for p in data.projects if p.has_copied_skill_drift]
    if len(drifted_projects) == 1:
        proj_name = drifted_projects[0]
        output_sections.append(
            f"Hint: 1 project has copied-skill drift ({proj_name}). "
            f"Run 'aikito sync project {proj_name} --on-drift=ask' to resolve."
        )
    elif len(drifted_projects) > 1:
        names = ", ".join(drifted_projects)
        output_sections.append(
            f"Hint: {len(drifted_projects)} projects have copied-skill drift ({names}). "
            "Run 'aikito diff' or 'aikito sync project <name> --on-drift=ask' to resolve."
        )

    return "\n".join(output_sections)


def render_doctor_report(
    report: "DoctorReport",
    *,
    is_tty: bool = True,
    no_color: bool = False,
    use_unicode: Optional[bool] = None,
) -> str:
    """Render a DoctorReport as grouped sections with box-drawing borders.

    Each section is wrapped in a titled box. Findings are rendered as
    individual lines with status symbols and right borders.
    """
    resolved_unicode = is_tty if use_unicode is None else use_unicode
    use_color = is_tty and not no_color

    ok_sym = "✓" if resolved_unicode else "[OK]"
    fail_sym = "✗" if resolved_unicode else "[FAIL]"
    warn_sym = "⚠" if resolved_unicode else "[WARN]"

    output_blocks: List[str] = []
    max_title_w = max((_get_display_width(s.name) for s in report.sections), default=10)
    box_inner_width = (
        max_title_w + 3
    )  # Dynamically fitted to longest section title + 3 chars

    for section in report.sections:
        lines: List[str] = []

        # 1. Title box (uniform length across all section titles)
        lines.append(
            _render_title_box(
                section.name,
                use_unicode=resolved_unicode,
                use_color=use_color,
                inner_width=box_inner_width,
            )
        )

        # 2. Findings lines underneath title box
        for finding in section.findings:
            if finding.status == "OK":
                sym_colored = _colorize(ok_sym, COLOR_GREEN, use_color)
            elif finding.status == "FAIL":
                sym_colored = _colorize(fail_sym, COLOR_RED, use_color)
            else:
                sym_colored = _colorize(warn_sym, COLOR_YELLOW, use_color)

            lines.extend(
                render_finding_lines(
                    finding,
                    symbol=sym_colored,
                    use_unicode=resolved_unicode,
                    use_color=use_color,
                )
            )

        output_blocks.append("\n".join(lines))

    output_blocks.append("")

    fail_count = report.fail_count
    warn_count = report.warn_count

    if fail_count == 0 and warn_count == 0:
        summary = _colorize(f"{ok_sym} All checks passed.", COLOR_GREEN, use_color)
    else:
        parts = []
        if fail_count:
            issue_word = "issue" if fail_count == 1 else "issues"
            parts.append(_colorize(f"{fail_count} {issue_word}", COLOR_RED, use_color))
        if warn_count:
            warn_word = "warning" if warn_count == 1 else "warnings"
            parts.append(
                _colorize(f"{warn_count} {warn_word}", COLOR_YELLOW, use_color)
            )
        summary = "Found " + ", ".join(parts) + "."

    output_blocks.append(summary)
    return "\n".join(output_blocks)


def render_finding_lines(
    finding: Finding,
    *,
    symbol: str | None = None,
    use_unicode: bool = False,
    use_color: bool = False,
) -> list[str]:
    """Render one structured finding consistently across commands."""
    if symbol is None:
        symbol = {
            "OK": "[OK]",
            "FAIL": "[FAIL]",
            "WARN": "[WARN]",
        }.get(finding.status, f"[{finding.status}]")
    lines = [f"  {symbol} {finding.message}"]
    detail_rows = (
        ("Resource", finding.resource),
        ("Source", finding.source),
        ("Reason", finding.reason),
    )
    for label, value in detail_rows:
        if value:
            lines.append(f"      {label}: {value}")
    if finding.fix_hint:
        hint_prefix = "    → " if use_unicode else "    -> "
        hint_colored = _colorize(finding.fix_hint, COLOR_DIM, use_color)
        lines.append(f"{hint_prefix}{hint_colored}")
    for action in finding.actions:
        command = _colorize(action.command, COLOR_DIM, use_color)
        lines.append(f"      {action.label}: {command}")
    return lines


def render_workspace_sync_plan(plan: Any, *, verbose: bool = False) -> str:
    """Render a concise or verbose textual summary of a WorkspaceSyncPlan.

    Consumes observation, findings, and operation views without embedding presentation
    formatting inside the plan domain model.
    """
    lines = [
        "Sync plan",
        "",
        f"  Changes:   {plan.changes}",
        f"  Unchanged: {plan.unchanged}",
        f"  Offline:   {plan.offline}",
        f"  Warnings:  {len(plan.warnings)}",
        f"  Conflicts: {len(plan.conflicts)}",
        f"  Errors:    {len(plan.errors)}",
    ]
    important = (*plan.warnings, *plan.conflicts, *plan.errors)
    if important:
        lines.extend(("", "Needs attention:"))
        lines.extend(f"  {line}" for line in important)
    lines.extend(
        (
            "",
            "Safe to apply" if plan.can_apply else "Blocked; no changes were made",
        )
    )
    if verbose:
        details: list[str] = []
        global_plan = plan.global_plan
        detail_sources = (
            (
                global_plan.bundled_refresh_plan,
                "  [{a}] bundled skill '{v.resource_name}'",
            ),
            (global_plan.skill_plan, "  [{a}] {v.source} -> {v.target}"),
            (global_plan.instruction_plan, "  [{a}] {v.source} -> {v.target}"),
            (plan.subagent_plan, "  [{a}] {v.agent}/{v.resource_name} -> {v.target}"),
            (plan.mcp_plan, "  [{a}] {v.agent}/{v.resource_name} ({v.reason})"),
        )
        for child, template in detail_sources:
            child_obs = safe_observe_plan(child) if child is not None else None
            if child_obs is None:
                continue
            details.extend(
                template.format(a=view.domain_action, v=view)
                for view in child_obs.operations
                if view.effect != OperationEffect.NOOP
            )
        for entry in plan.project_entries:
            if entry.binding_status == "offline":
                candidates_str = ", ".join(entry.offline_paths) or "-"
                details.append(
                    f"  Project '{entry.project_name}': offline on this host ({candidates_str}), skipping."
                )
            elif entry.binding_status == "unbound":
                details.append(
                    f"  Project '{entry.project_name}': no configured paths (unbound), skipping."
                )
            elif entry.binding_status == "active" and entry.batch:
                p_skill_obs = safe_observe_plan(entry.batch.skill_plan)
                if p_skill_obs is not None:
                    for view in p_skill_obs.operations:
                        if view.effect != OperationEffect.NOOP:
                            details.append(
                                f"  [{view.domain_action}] {view.project}/{view.resource_name} -> {view.target}"
                            )
        if details:
            lines.extend(("", "Details", "", *details))
    return "\n".join(lines)


def render_remote_sync_plan(
    plan: Any, *, dry_run: bool = False, verbose: bool = False
) -> str:
    """Render a concise or verbose textual summary of a remote ReconcilePlan."""
    revision = plan.revision
    changes_count = len(plan.changes)
    conflicts_count = len(plan.conflicts)
    blocked_items = tuple(item for item in plan.items if item.action == "BLOCKED")
    blocked_count = len(plan.findings) + len(blocked_items)
    deferred_count = len(plan.deferred)
    applied_count = len(plan.applied_items)

    lines = [
        f"Remote sync plan (revision: {revision}) [preview]"
        if dry_run
        else f"Remote sync result (revision: {revision})",
        "",
    ]

    if dry_run:
        lines.append(f"  Planned:   {changes_count}")
    else:
        lines.append(f"  Applied:   {applied_count}")

    lines.extend(
        [
            f"  Conflicts: {conflicts_count}",
            f"  Blocked:   {blocked_count}",
            f"  Deferred:  {deferred_count}",
        ]
    )

    if not dry_run:
        lines.append(f"  Rounds:    {plan.rounds}")

    pairing_backups = (
        getattr(plan, "pairing_backups", ())
        if dry_run
        else getattr(plan, "applied_pairing_backups", ())
    )
    if pairing_backups:
        lines.extend(("", "First connection uses the remote workspace:"))
        if dry_run:
            lines.extend(f"  [LOCAL BACKUP] {item.id}" for item in pairing_backups)
        else:
            for index in getattr(plan, "backup_indexes", ()):
                lines.extend(
                    (
                        "  Backup directory:",
                        f"    {index.parent}",
                        "  Backup index:",
                        f"    {index}",
                    )
                )
            for identity, path in getattr(plan, "backup_paths", ()):
                lines.extend((f"  [LOCAL BACKUP] {identity}", f"    {path}"))
        lines.append(
            "  These local differences will be saved in .local/sync-join/ instead of uploaded."
            if dry_run
            else "  Local differences saved in .local/sync-join/. Review and copy back selected files to import them."
        )

    attention: list[str] = []
    if plan.conflicts:
        attention.extend(
            f"[CONFLICT] {item.id} ({item.reason})" for item in plan.conflicts
        )
    if plan.findings:
        attention.extend(f"[BLOCKED] {finding}" for finding in plan.findings)
    if blocked_items:
        attention.extend(
            f"[BLOCKED] {item.id} ({item.reason})" for item in blocked_items
        )
    if plan.deferred:
        attention.extend(
            f"[DEFERRED] {item.id} ({item.reason})" for item in plan.deferred
        )

    if attention:
        lines.extend(("", "Needs attention:"))
        lines.extend(f"  {line}" for line in attention)

    has_blockers = bool(plan.findings)
    has_conflicts = bool(plan.conflicts)
    has_blocked_items = bool(blocked_items)
    has_deferred = bool(plan.deferred)
    has_stop_reason = bool(plan.stop_reason and plan.stop_reason != "Blocking findings")

    if has_blockers:
        lines.extend(("", "Blocked by safety checks; synchronization stopped"))
    elif has_stop_reason:
        lines.extend(("", f"Synchronization stopped: {plan.stop_reason}"))
    elif dry_run:
        if has_conflicts or has_blocked_items:
            lines.extend(
                ("", "Conflicts or blocked resources detected; cannot apply cleanly")
            )
        elif changes_count == 0:
            lines.extend(("", "Up to date; no changes to apply"))
        else:
            lines.extend(
                ("", "Safe to apply. Run 'aikito remote sync --apply' to proceed")
            )
    else:
        if has_conflicts and has_blocked_items:
            lines.extend(
                ("", "Completed with conflicts and blocked resources remaining")
            )
        elif has_conflicts:
            lines.extend(("", "Completed with conflicts remaining"))
        elif has_blocked_items:
            lines.extend(("", "Completed with blocked resources remaining"))
        elif has_deferred:
            lines.extend(("", "Completed with deferred items remaining"))
        elif applied_count == 0 and not plan.changes:
            lines.extend(("", "Up to date; no changes were needed"))
        else:
            lines.extend(("", "Applied successfully"))

    if verbose:
        details: list[str] = []
        if not dry_run and plan.applied_items:
            for item in plan.applied_items:
                target_str = f" -> {item.target}" if item.target else ""
                details.append(f"  [APPLIED] [{item.action}] {item.id}{target_str}")
        for item in plan.items:
            if dry_run and item.action != "NOOP":
                target_str = f" -> {item.target}" if item.target else ""
                details.append(f"  [PLANNED] [{item.action}] {item.id}{target_str}")
            elif not dry_run and item.action in {"CONFLICT", "BLOCKED", "DEFERRED"}:
                target_str = f" -> {item.target}" if item.target else ""
                details.append(f"  [{item.action}] {item.id}{target_str}")
        if details:
            lines.extend(("", "Details:", *details))

    return "\n".join(lines)
