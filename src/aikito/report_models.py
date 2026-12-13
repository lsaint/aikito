"""Structured report data models for status and doctor diagnostics.

Kept free of terminal rendering or heavy domain dependencies so collection,
diagnostics, CLI JSON output, and Web Console handlers share a single schema.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .diagnostics import Finding

if TYPE_CHECKING:
    from .project import ProjectSummary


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
    sections: List[DoctorSection]

    @property
    def fail_count(self) -> int:
        return sum(1 for s in self.sections for f in s.findings if f.status == "FAIL")

    @property
    def warn_count(self) -> int:
        return sum(1 for s in self.sections for f in s.findings if f.status == "WARN")

    def to_dict(self, *, fixes: Sequence[str] | None = None) -> dict[str, Any]:
        """Serialize report into the canonical JSON payload shared by CLI and Web Console."""
        payload: dict[str, Any] = {
            "sections": [
                {
                    "name": section.name,
                    "findings": [
                        {
                            "status": finding.status,
                            "message": finding.message,
                            "fix_hint": finding.fix_hint,
                            "code": finding.code,
                            "resource": finding.resource,
                            "source": finding.source,
                            "reason": finding.reason,
                            "actions": [
                                {"label": action.label, "command": action.command}
                                for action in finding.actions
                            ],
                        }
                        for finding in section.findings
                    ],
                }
                for section in self.sections
            ],
            "fail_count": self.fail_count,
            "warn_count": self.warn_count,
        }
        if fixes is not None:
            payload["fixes"] = list(fixes)
        return payload
