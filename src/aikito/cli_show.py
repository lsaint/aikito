"""Read-only resource queries and presentation for the show commands."""

import argparse
import sys
from pathlib import Path

from .bundled_skills import print_bundled_skill_notice
from .cli_parser import resolve_color_flags
from .compat import safe_relative_path
from .config import get_inbox_path
from .context_footprint import format_instruction_size
from .global_approval import global_approval_error
from .global_auto_apply import reconcile_local_global
from .global_skills import load_global_skills_list
from .inbox import collect_inbox_rows, resolve_inbox_target_for_command
from .mcp import MCPConfigError
from .memory import resolve_memory_target_for_command
from .project import ProjectSummary
from .render import (
    render_agent_mcp_table,
    render_agent_subagent_table,
    render_inbox_table,
    render_instruction_agent_status,
    render_key_value_fields,
    render_mcp_details,
    render_mcp_runtime_table,
    render_mcp_status_table,
    render_memory_notes_table,
    render_project_detail,
    render_projects_table,
    render_skills_table,
    render_subagent_details,
    render_subagents_status_table,
)
from .resolve import (
    ProjectContextConflictError,
    collect_global_instruction_status,
    collect_instruction_agent_status,
    collect_project_instruction_status,
    detect_current_project,
    resolve_instruction_detail,
    resolve_mcp_target_for_command,
    resolve_project_filter,
    resolve_skill_target_for_command,
    resolve_subagent_target_for_command,
)
from .status import (
    collect_mcp_details,
    collect_mcp_matrix,
    collect_mcp_runtime,
    collect_memory_notes_rows,
    collect_memory_status_rows,
    collect_skills_rows,
    collect_subagent_details,
    collect_subagents_matrix,
)
from .subagent import SubagentConfigError
from .workspace.auto_sync import load_worker_status
from .workspace.inspection import create_inspection_context
from .workspace.paths import resolve_workspace


def print_project_approval_notice(projects: list[ProjectSummary]) -> None:
    """Keep migration guidance in the CLI notification area, outside resource views."""
    if any(project.auto_apply_status == "UNAPPROVED" for project in projects):
        print(
            "[NOTICE] Automatic application is not approved for some checkouts. "
            "Run 'aikito sync' once to approve all configured local checkouts.",
            file=sys.stderr,
        )


def print_global_approval_notice(workspace: Path, home: Path) -> None:
    if global_approval_error(workspace, home, home / ".agents" / "skills"):
        print(
            "[NOTICE] Global automatic application is UNAPPROVED. "
            "Run 'aikito sync global' once to approve the local skill container.",
            file=sys.stderr,
        )


def cmd_show_global(args: argparse.Namespace) -> None:
    home = Path.home()
    workspace = resolve_workspace(home)
    result = reconcile_local_global(workspace, home, dry_run=True)
    skills = load_global_skills_list(workspace)
    print(f"Global skills: {', '.join(skills) if skills else 'None'}")
    approval = (
        "UNAPPROVED"
        if global_approval_error(workspace, home, home / ".agents" / "skills")
        else "APPROVED"
    )
    print(f"Automatic application: {approval}")
    print(f"Application result: {result.status.upper()}")
    print(f"Runtime links: {result.runtime.upper()}")
    if result.changes:
        print(f"Pending skill links: {result.changes}")
    if result.reason:
        print(result.reason)
    if result.runtime != "ok":
        print("Run 'aikito sync global' to repair runtime links.")


def cmd_show_project(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    home = Path.home()
    inspection = create_inspection_context(aikito_dir, home)
    projects = list(inspection.project_summaries)
    target = getattr(args, "target", None)
    show_target = getattr(args, "show_target", "project")
    use_unicode, use_color = resolve_color_flags(args)

    if target == ".":
        try:
            detected = detect_current_project(aikito_dir, Path.cwd(), home)
        except ProjectContextConflictError as exc:
            names = ", ".join(exc.projects)
            print(
                f"[CONFLICT] Multiple projects match current directory '{exc.path}': {names}",
                file=sys.stderr,
            )
            sys.exit(1)
        if detected is None:
            print(
                f"[ERROR] Current directory is not inside a registered project: {Path.cwd().resolve()}",
                file=sys.stderr,
            )
            sys.exit(1)
        target = detected

    if not target:
        if show_target != "projects":
            try:
                detected = detect_current_project(aikito_dir, Path.cwd(), home)
            except ProjectContextConflictError as exc:
                names = ", ".join(exc.projects)
                print(
                    f"[CONFLICT] Multiple projects match current directory '{exc.path}': {names}",
                    file=sys.stderr,
                )
                sys.exit(1)
            if detected:
                print(f"[aikito] Target project: '{detected}' (detected from cwd)")
                target = detected

    if not target:
        memory_rows, _, _ = collect_memory_status_rows(
            aikito_dir, home, inspection=inspection
        )
        print(
            render_projects_table(
                projects, use_unicode, use_color, memory_rows=memory_rows
            )
        )
        print_bundled_skill_notice(aikito_dir)
        print_project_approval_notice(projects)
        return

    exact = [project for project in projects if project.name == target]
    matches = exact or [
        project for project in projects if project.name.startswith(target)
    ]
    if len(matches) == 1:
        print(render_project_detail(matches[0], use_unicode, use_color))
        worker = load_worker_status(aikito_dir) or {}
        project_apply = worker.get("project_apply") or {}
        for item in project_apply.get("checkouts", []):
            if item.get("project") == matches[0].name and item.get("status") in (
                "failed",
                "blocked",
            ):
                reason = str(item.get("reason", ""))
                print(
                    f"Last auto apply ({project_apply.get('last_checked', 'unknown')}): {item.get('checkout', '')}: {reason}"
                )
                reason_lower = reason.lower()
                if "drifted" in reason_lower:
                    print(
                        f"Run 'aikito sync project {matches[0].name} --on-drift=ask' "
                        "(or --on-drift=project|workspace|detach) to resolve."
                    )
                elif "permission" in reason_lower or "denied" in reason_lower:
                    print(
                        "Run manual project sync or grant filesystem access if permission was denied."
                    )
                else:
                    print(
                        f"Run 'aikito sync project {matches[0].name}' to inspect and reconcile."
                    )
        print_bundled_skill_notice(aikito_dir)
        print_project_approval_notice(matches)
        return
    if not matches:
        print(f"[ERROR] Project '{target}' not found.", file=sys.stderr)
    else:
        names = ", ".join(project.name for project in matches)
        print(
            f"[CONFLICT] Multiple projects match '{target}': {names}", file=sys.stderr
        )
    sys.exit(1)


def cmd_show_skill(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    target = getattr(args, "target", None)

    if not target:
        use_unicode, use_color = resolve_color_flags(args)
        skill_rows = collect_skills_rows(aikito_dir=aikito_dir)
        table_str = render_skills_table(skill_rows, use_unicode, use_color)
        print(table_str)
        print_bundled_skill_notice(aikito_dir)
        return

    skill_file = resolve_skill_target_for_command(aikito_dir, target, operation="show")

    try:
        print(skill_file.read_text(encoding="utf-8"), end="")
    except Exception as e:
        print(
            f"[ERROR] Failed to read skill file {skill_file}: {e}",
            file=sys.stderr,
        )
        sys.exit(1)

    print_bundled_skill_notice(aikito_dir, names=(skill_file.parent.name,))


def cmd_show_instructions(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    target = getattr(args, "target", None)
    home = Path.home()
    if not target:
        use_unicode, use_color = resolve_color_flags(args)
        global_status = collect_global_instruction_status(aikito_dir, home)
        agent_rows = collect_instruction_agent_status(aikito_dir, home)
        project_rows = collect_project_instruction_status(aikito_dir, home)
        print(
            render_instruction_agent_status(
                global_status, agent_rows, project_rows, use_unicode, use_color
            )
        )
        return

    detail = resolve_instruction_detail(aikito_dir, home, target, Path.cwd())
    if detail.name == "global":
        if not detail.private_path.is_file():
            print(
                f"[ERROR] Instructions file not found: {detail.private_path}",
                file=sys.stderr,
            )
            sys.exit(1)
        print(detail.private_path.read_text(encoding="utf-8"), end="")
        print_global_approval_notice(aikito_dir, home)
        return

    if detail.is_overlay:
        if detail.public_path and detail.public_path.is_file():
            pub_text = detail.public_path.read_text(encoding="utf-8", errors="replace")
            pub_size = format_instruction_size(pub_text)
            pub_name = detail.public_path.name
        else:
            pub_text = ""
            pub_size = "-"
            pub_name = detail.public_path.name if detail.public_path else "AGENTS.md"

        priv_text = (
            detail.private_path.read_text(encoding="utf-8")
            if detail.private_path.is_file()
            else ""
        )
        priv_size = format_instruction_size(priv_text)

        repo_str = (
            safe_relative_path(detail.project_path, home) if detail.project_path else ""
        )
        repo_display = f"\nRepository:  {repo_str}" if repo_str else ""
        status_sym = "linked" if detail.status == "OK" else detail.status.lower()
        status_display = (
            f"\nStatus:      {status_sym}"
            if detail.status and detail.status != "-"
            else ""
        )
        print(
            f"Project:     {detail.name} [Mode: overlay]{repo_display}{status_display}\n"
        )
        print("=" * 60)
        print(f"[1. Public Instructions] ({pub_name}, {pub_size})")
        print("=" * 60)
        if pub_text:
            print(pub_text.rstrip())
        else:
            print("(missing from working tree)")
        print("\n" + "=" * 60)
        priv_display = (
            f".agents/AGENTS.md -> {safe_relative_path(detail.private_path, home)}"
        )
        print(f"[2. Private Instructions] ({priv_display}, {priv_size})")
        print("=" * 60)
        if priv_text:
            print(priv_text.rstrip())
        else:
            print("(empty)")
    else:
        if not detail.private_path.is_file():
            print(
                f"[ERROR] Instructions file not found: {detail.private_path}",
                file=sys.stderr,
            )
            sys.exit(1)
        print(detail.private_path.read_text(encoding="utf-8"), end="")

    if target == "." and detail.name != "global":
        print("\nAlso active: global instructions", file=sys.stderr)
        print("View with: aikito show instructions global", file=sys.stderr)


def cmd_show_mcp(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    home = Path.home()
    use_unicode, use_color = resolve_color_flags(args)

    try:
        target = getattr(args, "target", None)
        raw_agent = getattr(args, "agent", None)
        agent_flag_passed = raw_agent is not None
        agent_target = None if raw_agent is True else raw_agent

        if getattr(args, "live", False) and not target and agent_flag_passed:
            print(
                "[ERROR] --agent with --live requires an MCP server target",
                file=sys.stderr,
            )
            sys.exit(2)

        if getattr(args, "live", False) and target:
            try:
                server_name, rows = collect_mcp_runtime(
                    aikito_dir=aikito_dir,
                    home=home,
                    server_target=target,
                    agent_target=agent_target,
                )
            except ValueError as exc:
                raise MCPConfigError(str(exc)) from exc
            print(
                render_key_value_fields(
                    [
                        ("MCP Server:", server_name),
                        (
                            "Canonical source:",
                            str(aikito_dir / "mcps" / f"{server_name}.toml"),
                        ),
                    ]
                )
            )
            print()
            print(render_mcp_runtime_table(rows, use_unicode, use_color))

            errors = [row for row in rows if row.error]
            if errors:
                print()
                for row in errors:
                    print(
                        f"[{row.connect_status}] {row.agent_display_name}: {row.error}"
                    )

            if agent_target is not None and len(rows) == 1 and rows[0].tool_names:
                print()
                print(f"Tools ({len(rows[0].tool_names)}):")
                for tool_name in rows[0].tool_names:
                    print(f"- {tool_name}")
            return

        # 1. Detail / Agent view across agents when --agent is passed
        # - show mcp <target> --agent: detail view of <target> across all agents
        # - show mcp <target> --agent <agent>: detail view of <target> for specific agent
        # - show mcp --agent <agent>: list of MCP servers on specific agent
        if (agent_target is not None) or (target and agent_flag_passed):
            try:
                detail_rows = collect_mcp_details(
                    aikito_dir=aikito_dir,
                    home=home,
                    server_target=target,
                    agent_target=agent_target,
                )
            except ValueError as exc:
                raise MCPConfigError(str(exc)) from exc
            if not detail_rows:
                selection = "/".join(value for value in (agent_target, target) if value)
                raise MCPConfigError(f"No MCP configuration found for '{selection}'")
            if agent_target and not target:
                first = detail_rows[0]
                managed = [row for row in detail_rows if row.source == "managed"]
                synced = sum(row.status == "OK" for row in managed)
                drifted = sum(row.status == "DRIFT" for row in managed)
                unmanaged = sum(row.source == "unmanaged" for row in detail_rows)
                print(
                    render_key_value_fields(
                        [
                            ("Agent:", first.agent_display_name),
                            ("Agent key:", first.agent_name),
                            ("Config:", str(first.config_path)),
                            ("Format:", first.config_format),
                            (
                                "MCP Servers:",
                                f"{len(managed)} managed, {synced} synced, "
                                f"{drifted} drifted, {unmanaged} unmanaged",
                            ),
                        ]
                    )
                )
                print()
                print(render_agent_mcp_table(detail_rows, use_unicode, use_color))
            else:
                print(
                    render_mcp_details(
                        detail_rows,
                        str(aikito_dir / "mcps" / f"{detail_rows[0].server_name}.toml"),
                        use_unicode,
                        use_color,
                    )
                )
            return

        # 2. Raw file view when target is specified without --agent
        if target:
            mcp_file = resolve_mcp_target_for_command(
                aikito_dir, target, operation="show"
            )
            try:
                print(mcp_file.read_text(encoding="utf-8"), end="")
            except Exception as e:
                print(
                    f"[ERROR] Failed to read MCP config file {mcp_file}: {e}",
                    file=sys.stderr,
                )
                sys.exit(1)
            return

        # 3. Default matrix view
        server_rows, agent_names = collect_mcp_matrix(
            aikito_dir=aikito_dir,
            home=home,
            live=getattr(args, "live", False),
        )
        table_str = render_mcp_status_table(
            server_rows, agent_names, use_unicode, use_color
        )
        print(table_str)
    except MCPConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_show_subagents(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    home = Path.home()
    target = getattr(args, "target", None)
    agent_flag_passed = getattr(args, "agent", None) is not None
    agent_target = args.agent if isinstance(getattr(args, "agent", None), str) else None
    use_unicode, use_color = resolve_color_flags(args)

    try:
        # 1. Detail / Agent view across agents when --agent is passed
        if (agent_target is not None) or (target and agent_flag_passed):
            try:
                rows = collect_subagent_details(
                    aikito_dir=aikito_dir,
                    home=home,
                    subagent_target=target,
                    agent_target=agent_target,
                )
            except ValueError as exc:
                raise SubagentConfigError(str(exc)) from exc

            if not rows:
                selection = "/".join(value for value in (agent_target, target) if value)
                raise SubagentConfigError(
                    f"No subagent configuration found for '{selection}'"
                )

            if agent_target and not target:
                first = rows[0]
                synced = sum(row.status == "OK" for row in rows)
                drifted = sum(row.status == "DRIFT" for row in rows)
                missing = sum(row.status == "MISSING" for row in rows)
                print(
                    render_key_value_fields(
                        [
                            ("Agent:", first.agent_display_name),
                            ("Agent key:", first.agent_name),
                            ("Target dir:", str(first.target_path.parent)),
                            ("Format:", first.config_format),
                            (
                                "Subagents:",
                                f"{len(rows)} managed, {synced} synced, "
                                f"{drifted} drifted, {missing} missing",
                            ),
                        ]
                    )
                )
                print()
                print(render_agent_subagent_table(rows, use_unicode, use_color))
            else:
                print(
                    render_subagent_details(
                        rows,
                        str(aikito_dir / "subagents" / f"{rows[0].subagent_name}.md"),
                        use_unicode,
                        use_color,
                    )
                )
            return

        # 2. Raw file view when target is specified without --agent
        if target:
            subagent_file = resolve_subagent_target_for_command(
                aikito_dir, target, operation="show"
            )
            try:
                print(subagent_file.read_text(encoding="utf-8"), end="")
            except Exception as e:
                print(
                    f"[ERROR] Failed to read subagent file {subagent_file}: {e}",
                    file=sys.stderr,
                )
                sys.exit(1)
            return

        # 3. Default matrix view
        subagent_rows, orphan_files, agent_names = collect_subagents_matrix(
            aikito_dir=aikito_dir,
            home=home,
        )
        table_str = render_subagents_status_table(
            subagent_rows, orphan_files, agent_names, use_unicode, use_color
        )
        print(table_str)
    except SubagentConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_show_inbox(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    inbox_dir = get_inbox_path(aikito_dir)
    target = getattr(args, "target", None)

    if not target:
        if not inbox_dir.is_dir():
            print(f"Inbox directory does not exist: {inbox_dir}")
            return
        use_unicode, use_color = resolve_color_flags(args)
        rows = collect_inbox_rows(inbox_dir)
        if not rows:
            print(f"Inbox is empty ({inbox_dir}).")
            return
        table_str = render_inbox_table(rows, use_unicode, use_color)
        print(table_str)
        return

    target_file = resolve_inbox_target_for_command(inbox_dir, target, operation="show")

    try:
        print(target_file.read_text(encoding="utf-8"), end="")
    except Exception as e:
        print(
            f"[ERROR] Failed to read inbox note {target_file}: {e}",
            file=sys.stderr,
        )
        sys.exit(1)


def cmd_show_memory(args: argparse.Namespace) -> None:
    aikito_dir = resolve_workspace(Path.home())
    home = Path.home()
    target = getattr(args, "target", None)
    project_arg = getattr(args, "project", None)
    show_all = getattr(args, "all", False)

    if project_arg is not None and show_all:
        print("[ERROR] Cannot specify both --project and --all.", file=sys.stderr)
        sys.exit(1)

    resolved_project = None
    if project_arg is not None:
        resolved_project = resolve_project_filter(
            aikito_dir=aikito_dir,
            project_target=project_arg,
            cwd=Path.cwd(),
            home=home,
        )

    if not target:
        use_unicode, use_color = resolve_color_flags(args)
        include_global = False
        scoped_project = resolved_project
        if resolved_project is None and not show_all:
            try:
                detected = detect_current_project(aikito_dir, Path.cwd(), home)
            except ProjectContextConflictError as exc:
                names = ", ".join(exc.projects)
                print(
                    f"[CONFLICT] Multiple projects match current directory '{exc.path}': {names}",
                    file=sys.stderr,
                )
                sys.exit(1)
            if detected:
                print(f"[aikito] Target project: '{detected}' (detected from cwd)")
                scoped_project = detected
                include_global = True

        note_rows = collect_memory_notes_rows(
            aikito_dir=aikito_dir,
            home=home,
            project=scoped_project,
            include_global=include_global,
        )
        table_str = render_memory_notes_table(note_rows, use_unicode, use_color)
        print(table_str)
        return

    target_file = resolve_memory_target_for_command(
        aikito_dir, target, operation="show", project=resolved_project
    )

    try:
        print(target_file.read_text(encoding="utf-8"), end="")
    except Exception as e:
        print(
            f"[ERROR] Failed to read memory note {target_file}: {e}",
            file=sys.stderr,
        )
        sys.exit(1)
