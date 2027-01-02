"""AST guards for INV-AGENT-01: MCP must not act as an Agent-domain facade."""

from __future__ import annotations

import ast
from collections import defaultdict
import subprocess
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "aikito"

AGENT_DOMAIN_SYMBOLS = {
    "BUILTIN_AGENTS",
    "Agent",
    "AgentDefinition",
    "AgentRegistry",
    "AgentRegistryError",
    "check_agent_availability",
    "is_agent_installed",
    "load_agent_definitions",
    "load_agents",
}


def _mcp_imports(path: Path) -> list[tuple[int, str]]:
    """Return (lineno, name) for every symbol imported from aikito.mcp."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        is_mcp = (
            node.level == len(path.relative_to(SRC).parts) and node.module == "mcp"
        ) or (node.level == 0 and node.module == "aikito.mcp")
        if is_mcp:
            found.extend((node.lineno, alias.name) for alias in node.names)
    return found


def _imports_mcp_module(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == len(path.relative_to(SRC).parts) and node.module == "mcp":
                return True
            if node.level == len(path.relative_to(SRC).parts) and node.module is None:
                if any(alias.name == "mcp" for alias in node.names):
                    return True
            if node.level == 0 and node.module in ("aikito.mcp", "aikito"):
                if node.module == "aikito.mcp" or any(
                    alias.name == "mcp" for alias in node.names
                ):
                    return True
        elif isinstance(node, ast.Import):
            if any(alias.name == "aikito.mcp" for alias in node.names):
                return True
    return False


class ArchitectureDependencyTests(unittest.TestCase):
    def test_core_has_no_builtin_agent_identity_branches(self) -> None:
        from aikito.agents import BUILTIN_AGENTS

        violations = []
        paths = [
            SRC / "agents.py",
            SRC / "subagent.py",
            *sorted((SRC / "doctor").rglob("*.py")),
            SRC / "inspection.py",
            SRC / "mcp/planner.py",
            SRC / "mcp/executor.py",
        ]
        for file_path in paths:
            relative = str(file_path.relative_to(SRC))
            tree = ast.parse(file_path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Compare):
                    continue
                identity = node.left
                identity_name = (
                    identity.id
                    if isinstance(identity, ast.Name)
                    else identity.attr
                    if isinstance(identity, ast.Attribute)
                    else ""
                )
                if identity_name not in ("name", "agent", "agent_name", "ag_name"):
                    continue
                names = {
                    value.value
                    for value in ast.walk(node)
                    if isinstance(value, ast.Constant) and isinstance(value.value, str)
                } & set(BUILTIN_AGENTS)
                if not names:
                    continue
                violations.append(f"{relative}:{node.lineno}: {sorted(names)}")
        self.assertEqual(violations, [])

    def test_layout_and_frontmatter_do_not_import_subagent_core(self) -> None:
        for relative in ("workspace/layout.py", "frontmatter.py"):
            tree = ast.parse((SRC / relative).read_text())
            imports = [
                node.module
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
            ]
            self.assertNotIn("subagent", imports, relative)

    def test_agents_module_does_not_import_mcp(self) -> None:
        self.assertFalse(_imports_mcp_module(SRC / "agents.py"))

    def test_no_agent_symbols_imported_from_mcp(self) -> None:
        violations = [
            f"{path.relative_to(SRC)}:{lineno} imports {name} from mcp"
            for path in sorted(SRC.rglob("*.py"))
            for lineno, name in _mcp_imports(path)
            if name in AGENT_DOMAIN_SYMBOLS
        ]
        self.assertEqual(violations, [])

    def test_mcp_does_not_reexport_agent_symbols(self) -> None:
        mcp_dir = SRC / "mcp"
        mcp_files = (
            list(mcp_dir.rglob("*.py")) if mcp_dir.is_dir() else [SRC / "mcp.py"]
        )
        for mcp_file in mcp_files:
            tree = ast.parse(mcp_file.read_text(encoding="utf-8"))
            public_reexports = [
                alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                and (node.module or "").endswith("agents")
                for alias in node.names
                if alias.asname is not None and alias.asname == alias.name
            ]
            self.assertEqual(public_reexports, [])
            defined = {
                node.name
                for node in tree.body
                if isinstance(node, (ast.ClassDef, ast.FunctionDef))
            }
            self.assertEqual(defined & AGENT_DOMAIN_SYMBOLS, set())

    def test_mcp_reexport_surface_locked(self) -> None:
        """Gate P1-A / P2-D: Lock public re-export surface of aikito.mcp."""
        import aikito.mcp

        expected_exports = {
            "AgentSpec",
            "BasicTokenAuth",
            "LiveMCPResult",
            "MCPConfigError",
            "MCPConfigTarget",
            "MCPDesiredEntry",
            "MCPExecutionResult",
            "MCPFilePlan",
            "MCPObservedEntry",
            "MCPOperation",
            "MCPPlan",
            "MCPToolProbeResult",
            "Token",
            "BACKUP_DIR",
            "BROWSER_HELPER",
            "DEFAULT_AGENTS_CONFIG",
            "DEFAULT_MCPS_DIR",
            "LEGACY_PLACEHOLDER_TOKEN",
            "SENSITIVE_URL_PARAMETERS",
            "STATE_FILE",
            "STATE_VERSION",
            "URL_PATTERN",
            "load_agent_specs",
            "get_agy_json_server",
            "get_claude_json_server",
            "get_copilot_json_server",
            "get_dsh_cordis_server",
            "get_jsonc_server",
            "get_toml_server",
            "parse_jsonc",
            "read_all_entries",
            "read_entry",
            "remove_claude_json_server",
            "remove_dsh_cordis_server",
            "remove_jsonc_server",
            "remove_toml_server",
            "update_agy_json_server",
            "update_claude_json_server",
            "update_copilot_json_server",
            "update_dsh_cordis_server",
            "update_jsonc_server",
            "update_toml_server",
            "environment_reference",
            "is_credential_header",
            "is_sensitive_url_parameter",
            "redact_mcp_entry",
            "build_mcp_plan",
            "evaluate_spec_status",
            "mcp_operation_effect",
            "mcp_operation_finding",
            "observe_mcp_operation",
            "execute_mcp_plan",
            "sync_mcp_configs",
            "sync_remove_mcp_from_agents",
            "authenticate_mcp",
            "describe_mcp_auth",
            "probe_mcp_tools",
            "probe_mcp_tools_for_specs",
            "run_live_mcp_commands",
        }
        self.assertTrue(hasattr(aikito.mcp, "__all__"))
        self.assertEqual(set(aikito.mcp.__all__), expected_exports)

    def test_mcp_submodules_do_not_resolve_through_package(self) -> None:
        """Gate P1-A: MCP submodules must not look symbols up via sys.modules."""
        violations = [
            str(path.relative_to(SRC))
            for path in sorted((SRC / "mcp").rglob("*.py"))
            if "sys.modules" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(violations, [])

    def test_no_production_import_of_private_mcp_symbols_from_package(self) -> None:
        """Gate P1-A: private MCP helpers are imported from their owning submodule."""
        violations: list[str] = []
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if (
                    node.level == len(path.relative_to(SRC).parts)
                    and node.module == "mcp"
                ):
                    pass
                elif node.module != "aikito.mcp":
                    continue
                violations.extend(
                    f"{path.relative_to(SRC)}:{node.lineno} {alias.name}"
                    for alias in node.names
                    if alias.name.startswith("_")
                )
        self.assertEqual(violations, [])

    def test_no_cross_module_private_project_imports(self) -> None:
        """Gate P1-B: No cross-module imports of private symbols from project modules."""
        project_modules = {
            "project",
            "project_config",
            "project_runtime",
            "project_sync",
        }
        violations: list[str] = []
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                mod = (node.module or "").removeprefix("aikito.")
                if mod in project_modules:
                    for alias in node.names:
                        if alias.name.startswith("_"):
                            violations.append(
                                f"{path.relative_to(SRC)}:{node.lineno} imports private {alias.name} from {node.module}"
                            )
        self.assertEqual(violations, [])

    def test_aikito_public_exports_locked(self) -> None:
        """Gate P2-A / P2-D: Lock public re-export surface of aikito root package."""
        import aikito

        expected_exports = {
            "AmbiguousProjectPathError",
            "InvalidProjectConfigError",
            "InvalidWorkspaceError",
            "NoAvailableProjectPathError",
            "PreparedProject",
            "Project",
            "ProjectError",
            "ProjectNotFoundError",
            "ProjectPrepareConflictError",
            "UnsupportedProjectAgentError",
            "Workspace",
            "WorkspaceError",
            "WorkspaceFinding",
            "WorkspaceInspectionResult",
            "WorkspaceNotFoundError",
            "WorkspaceOperationView",
            "WorkspaceProjectView",
            "WorkspaceSyncPreview",
            "__version__",
        }
        self.assertTrue(hasattr(aikito, "__all__"))
        self.assertEqual(set(aikito.__all__), expected_exports)

    def test_status_and_doctor_do_not_access_domain_action(self) -> None:
        """Status and doctor consume shared inspection facts, not domain plans or actions."""
        target_files = [SRC / "status.py", *sorted((SRC / "doctor").rglob("*.py"))]
        violations: list[str] = []
        forbidden_builders = {
            "build_global_instruction_batch",
            "plan_instructions",
            "build_global_skill_batch",
            "plan_global_skills",
            "build_subagent_plan",
            "build_mcp_plan",
            "build_project_memory_batch",
            "plan_project_memory",
        }

        for file_path in target_files:
            tree = ast.parse(
                file_path.read_text(encoding="utf-8"), filename=str(file_path)
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in (
                    "action",
                    "domain_action",
                ):
                    violations.append(
                        f"{file_path.name}:{node.lineno} accesses attribute '.{node.attr}'"
                    )
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in forbidden_builders:
                        violations.append(
                            f"{file_path.name}:{node.lineno} builds a resource plan"
                        )
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "details"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value in ("action", "domain_action")
                ):
                    violations.append(
                        f"{file_path.name}:{node.lineno} reads action from inspection details"
                    )

        self.assertEqual(violations, [])

    def test_no_runtime_import_cycles(self) -> None:
        """Entire aikito package must remain free of runtime import cycles."""
        py_files = sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)

        def mod_name(path: Path) -> str:
            rel = path.relative_to(SRC.parent).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            return ".".join(parts)

        modules = {mod_name(p): p for p in py_files}
        adj: dict[str, set[str]] = defaultdict(set)

        def resolve_mod(imp: str) -> str | None:
            if imp in modules:
                return imp
            parts = imp.split(".")
            while len(parts) > 1:
                parts = parts[:-1]
                cand = ".".join(parts)
                if cand in modules:
                    return cand
            return None

        for m, path in modules.items():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

            def visit(node: ast.AST) -> None:
                for child in ast.iter_child_nodes(node):
                    if (
                        isinstance(child, ast.If)
                        and isinstance(child.test, ast.Name)
                        and child.test.id == "TYPE_CHECKING"
                    ):
                        continue
                    if isinstance(child, ast.Import):
                        for alias in child.names:
                            if alias.name.startswith("aikito"):
                                target = resolve_mod(alias.name)
                                if target and target != m:
                                    adj[m].add(target)
                    elif isinstance(child, ast.ImportFrom):
                        raw = None
                        if child.level > 0:
                            pkg_parts = m.split(".")
                            if path.name != "__init__.py":
                                pkg_parts = pkg_parts[:-1]
                            base = pkg_parts[: len(pkg_parts) - (child.level - 1)]
                            extra = child.module.split(".") if child.module else []
                            raw = ".".join(base + extra)
                        elif child.module and child.module.startswith("aikito"):
                            raw = child.module
                        if raw:
                            target = resolve_mod(raw)
                            if target and target != m:
                                adj[m].add(target)
                    else:
                        visit(child)

            visit(tree)

        idx = 0
        stack: list[str] = []
        on_stack: set[str] = set()
        index: dict[str, int] = {}
        low: dict[str, int] = {}
        sccs: list[list[str]] = []

        def strongconnect(v: str) -> None:
            nonlocal idx
            index[v] = low[v] = idx
            idx += 1
            stack.append(v)
            on_stack.add(v)
            for w in adj[v]:
                if w not in index:
                    strongconnect(w)
                    low[v] = min(low[v], low[w])
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
            if low[v] == index[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    sccs.append(sorted(comp))

        for v in sorted(modules):
            if v not in index:
                strongconnect(v)

        self.assertEqual(sccs, [])

    def test_package_and_cli_lazy_import_boundaries(self) -> None:
        """Importing root packages, leaves, or CLI parser must not eagerly load heavy domains."""
        script = """
import sys

def loaded():
    return sorted(m for m in sys.modules if m == "aikito" or m.startswith("aikito."))

import aikito
assert loaded() == ["aikito"], loaded()
assert "Project" in dir(aikito) and "Workspace" in dir(aikito)
try:
    getattr(aikito, "_nonexistent_symbol")
except AttributeError:
    pass
else:
    raise AssertionError("Expected AttributeError for unknown aikito attribute")

import aikito.compat
assert loaded() == ["aikito", "aikito.compat"], loaded()

import aikito.workspace
assert loaded() == ["aikito", "aikito.compat", "aikito.workspace"], loaded()
assert "Workspace" in dir(aikito.workspace)
try:
    getattr(aikito.workspace, "_nonexistent_symbol")
except AttributeError:
    pass
else:
    raise AssertionError("Expected AttributeError for unknown aikito.workspace attribute")

import aikito.cli
parser = aikito.cli.build_parser()
args = parser.parse_args(["path", "workspace"])
assert callable(args.func)
heavy = {
    "aikito.doctor",
    "aikito.adopt",
    "aikito.add",
    "aikito.web_console",
    "aikito.status",
    "aikito.mcp",
    "aikito.remote_cli",
    "aikito.workspace.api",
    "aikito.workspace.sync",
    "aikito.workspace.reconcile",
}
eager = sorted(heavy & set(sys.modules))
assert not eager, f"Heavy modules eagerly loaded on CLI parse: {eager}"

# Verify lazy public exports still resolve cleanly
for name in aikito.__all__:
    assert hasattr(aikito, name), f"Missing aikito.{name}"
for name in aikito.workspace.__all__:
    assert hasattr(aikito.workspace, name), f"Missing aikito.workspace.{name}"
"""
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Lazy import boundary check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_core_leaf_modules_do_not_import_heavy_domains(self) -> None:
        """Low-level naming, writer lock, and layout/resource leaves stay free of domain/CLI imports."""
        forbidden = {
            "add",
            "init",
            "skill_state",
            "subagent",
            "memory",
            "cli",
            "doctor",
            "status",
        }
        leaf_paths = (
            "naming.py",
            "writer_lock.py",
            "workspace/tx_state.py",
            "workspace/layout.py",
            "workspace/resources.py",
        )
        violations: list[str] = []
        for relative in leaf_paths:
            tree = ast.parse(
                (SRC / relative).read_text(encoding="utf-8"),
                filename=str(SRC / relative),
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.removeprefix("aikito.").split(".")[0]
                    if top in forbidden:
                        violations.append(
                            f"{relative}:{node.lineno} imports {node.module}"
                        )
        self.assertEqual(violations, [])

    def test_doctor_and_status_are_peers(self) -> None:
        """doctor and status are peers; neither may import the other."""
        pairs = [
            *((path, "status") for path in sorted((SRC / "doctor").rglob("*.py"))),
            (SRC / "status.py", "doctor"),
        ]
        violations: list[str] = []
        for file_path, forbidden in pairs:
            relative = str(file_path.relative_to(SRC))
            tree = ast.parse(
                file_path.read_text(encoding="utf-8"),
                filename=str(file_path),
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.removeprefix("aikito.").split(".")[0]
                    if top == forbidden:
                        violations.append(
                            f"{relative}:{node.lineno} imports {node.module}"
                        )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.removeprefix("aikito.").split(".")[0]
                        if top == forbidden:
                            violations.append(
                                f"{relative}:{node.lineno} imports {alias.name}"
                            )
        self.assertEqual(violations, [])

    def test_doctor_reexport_surface_and_isolation_locked(self) -> None:
        """Lock public re-export surface of aikito.doctor and forbid sys.modules lookups."""
        import aikito.doctor

        expected_exports = {
            "check_adoption",
            "check_config_syntax",
            "check_conflict_markers",
            "check_drift",
            "check_environment",
            "check_local_state",
            "check_memory_integrity",
            "check_orphans",
            "check_projects",
            "check_security",
            "check_symlinks",
            "check_validation",
            "run_doctor",
            "run_doctor_fixes",
        }
        self.assertTrue(hasattr(aikito.doctor, "__all__"))
        self.assertEqual(set(aikito.doctor.__all__), expected_exports)

        sys_modules_violations = [
            str(path.relative_to(SRC))
            for path in sorted((SRC / "doctor").rglob("*.py"))
            if "sys.modules" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(sys_modules_violations, [])

    def test_domain_collection_modules_do_not_import_render(self) -> None:
        """Diagnostics and status collectors import models from report_models, not render."""
        target_files = [
            *sorted((SRC / "doctor").rglob("*.py")),
            SRC / "status.py",
            SRC / "resolve.py",
            SRC / "report_models.py",
            SRC / "adopt.py",
        ]
        violations: list[str] = []
        for file_path in target_files:
            relative = str(file_path.relative_to(SRC))
            tree = ast.parse(
                file_path.read_text(encoding="utf-8"),
                filename=str(file_path),
            )
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.removeprefix("aikito.").split(".")[0]
                    if top == "render":
                        violations.append(
                            f"{relative}:{node.lineno} imports {node.module}"
                        )
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.removeprefix("aikito.").split(".")[0]
                        if top == "render":
                            violations.append(
                                f"{relative}:{node.lineno} imports {alias.name}"
                            )
        self.assertEqual(violations, [])

    def test_domain_modules_do_not_import_cli_or_presentation(self) -> None:
        """Core domain and workspace modules must not import CLI, web, completion, or render modules."""
        presentation_modules = {
            "cli",
            "cli_parser",
            "cli_show",
            "completion",
            "completion_powershell",
            "completion_schema",
            "remote_claim_cli",
            "remote_cli",
            "remote_key_cli",
            "render",
            "web_console",
        }
        # Only WorkspaceSyncPlan.render() lazily delegates to aikito.render for backwards compatibility.
        allowed_render_callers = {("workspace/sync.py", "render")}
        violations: list[str] = []

        for path in sorted(
            p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts
        ):
            relative = path.relative_to(SRC).as_posix()
            top_name = path.relative_to(SRC).parts[0].removesuffix(".py")
            if top_name in presentation_modules or top_name == "__main__":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                imported_top: str | None = None
                if isinstance(node, ast.ImportFrom) and node.module:
                    imported_top = node.module.removeprefix("aikito.").split(".")[0]
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        cand = alias.name.removeprefix("aikito.").split(".")[0]
                        if cand in presentation_modules:
                            imported_top = cand
                            break
                if imported_top not in presentation_modules:
                    continue
                if (relative, imported_top) in allowed_render_callers:
                    continue
                violations.append(
                    f"{relative}:{node.lineno} imports presentation module '{imported_top}'"
                )

        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
