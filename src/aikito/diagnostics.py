"""Shared structured diagnostics for commands and health reports."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class FindingAction:
    """One explicit user action that can resolve or bypass a finding."""

    label: str
    command: str


@dataclass(frozen=True)
class Finding:
    """A diagnostic with stable identity and optional actionable context."""

    status: str
    message: str
    fix_hint: str = ""
    code: str = ""
    resource: str = ""
    source: str = ""
    reason: str = ""
    actions: tuple[FindingAction, ...] = ()


def normalized_finding_status(finding: Finding) -> str:
    """Normalize finding status strings to canonical lower-case categories."""
    status = finding.status.strip().upper()
    if status in {"ERROR", "FAIL"}:
        return "error"
    if status in {"WARNING", "WARN"}:
        return "warning"
    if status == "CONFLICT":
        return "conflict"
    return status.lower()


def is_error_finding(finding: Finding) -> bool:
    """True if the finding represents an error or failure condition."""
    return normalized_finding_status(finding) == "error"


def is_warning_finding(finding: Finding) -> bool:
    """True if the finding represents a warning condition."""
    return normalized_finding_status(finding) == "warning"


def is_conflict_finding(finding: Finding) -> bool:
    """True if the finding represents a resource conflict."""
    return normalized_finding_status(finding) == "conflict"


def format_finding_lines(
    finding: Finding,
    *,
    symbol: str | None = None,
    use_unicode: bool = False,
    format_dim: Callable[[str], str] | None = None,
) -> list[str]:
    """Format one structured finding consistently without coupling to CLI rendering."""
    if symbol is None:
        symbol = {
            "OK": "[OK]",
            "FAIL": "[FAIL]",
            "WARN": "[WARN]",
        }.get(finding.status, f"[{finding.status}]")
    dim = format_dim or (lambda text: text)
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
        lines.append(f"{hint_prefix}{dim(finding.fix_hint)}")
    for action in finding.actions:
        lines.append(f"      {action.label}: {dim(action.command)}")
    return lines
