"""AST guards for the TOML rendering/protocol boundary.

The canonical encoder (workspace/canonical_toml.py) is a byte-frozen remote
protocol surface; local file rendering (toml_edit.py) may evolve. These guards
keep the two structurally isolated so a rendering change can never leak into
protocol bytes, and keep toml_edit a bottom-layer module.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "aikito"


def _imports(path: Path) -> list[ast.ImportFrom | ast.Import]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]


def _internal_modules(node: ast.ImportFrom | ast.Import) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names if a.name.startswith("aikito")]
    if node.level:
        return [node.module or ""]
    return [node.module] if (node.module or "").startswith("aikito") else []


def test_toml_render_does_not_import_add():
    for node in _imports(SRC / "workspace/toml_render.py"):
        assert "add" not in _internal_modules(node), (
            "workspace.toml_render must not depend on the add CLI module"
        )


def test_canonical_toml_is_structurally_isolated():
    for node in _imports(SRC / "workspace/canonical_toml.py"):
        modules = _internal_modules(node)
        assert "toml_edit" not in modules, (
            "canonical protocol encoding must not share file-rendering helpers"
        )


def test_payload_uses_canonical_surface_only():
    for node in _imports(SRC / "workspace/payload.py"):
        assert "toml_render" not in _internal_modules(node), (
            "payload protocol encoding must not depend on file rendering"
        )


def test_toml_edit_is_bottom_layer():
    for node in _imports(SRC / "toml_edit.py"):
        assert not _internal_modules(node), (
            "toml_edit must not import other aikito modules"
        )


def test_no_cross_module_private_toml_value_imports():
    violations = []
    for path in sorted(SRC.rglob("*.py")):
        for node in _imports(path):
            if isinstance(node, ast.ImportFrom) and any(
                alias.name == "_toml_value" for alias in node.names
            ):
                violations.append(str(path.relative_to(SRC)))
    assert violations == []


def test_credential_scanning_uses_canonical_surface():
    # Credential policy must track transport bytes (canonical_value), so local
    # selection and payload validation can never diverge when file rendering
    # evolves.
    tree = ast.parse((SRC / "workspace/resource_write.py").read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "canonical_value" in imported
    assert "render_value" not in imported
