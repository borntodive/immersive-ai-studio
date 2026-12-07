"""Acceptance: the Core has no dependency on Astronomy (or any plugin) and works without it."""
from __future__ import annotations

import ast
import subprocess
import sys
import textwrap

import pytest

from immersive_studio.core.brief import load_brief
from immersive_studio.core.pipeline import Pipeline
from immersive_studio.core.plugins import PluginError, PluginRegistry

from conftest import FOREST, ROOT, SATURN, make_config

CORE = ROOT / "src" / "immersive_studio"
DOMAIN_WORDS = ("astronomy", "saturn", "planet", "celestial", "forest", "ias_plugins")


def _python_files():
    return sorted(CORE.rglob("*.py"))


def test_core_never_imports_plugins():
    for f in _python_files():
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any(n.startswith("ias_plugins") for n in names), f"{f} imports a plugin: {names}"


def test_core_code_has_no_domain_literals():
    """No domain identifiers in Core code (docstrings/comments may mention examples)."""
    for f in _python_files():
        tree = ast.parse(f.read_text())
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    docstrings.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                low = node.value.lower()
                assert not any(w in low for w in DOMAIN_WORDS), f"{f}: domain literal {node.value!r}"
            if isinstance(node, ast.Name):
                assert not any(w in node.id.lower() for w in DOMAIN_WORDS), f"{f}: domain identifier {node.id}"


def test_core_alone_loads_and_rejects_plugin_production_cleanly(tmp_path):
    reg = PluginRegistry(enabled=[]).discover()
    assert reg.ids == []
    with pytest.raises(PluginError, match="astronomy"):
        Pipeline(make_config(tmp_path, enabled_plugins=[]), registry=reg).run(load_brief(SATURN))


def test_disable_astronomy_generic_production_still_runs(tmp_path):
    pipe = Pipeline(make_config(tmp_path, enabled_plugins=["generic"], deliveries=["flat_2d"]))
    assert pipe.registry.ids == ["generic"]
    res = pipe.run(load_brief(FOREST))
    assert res.report.passed
    with pytest.raises(PluginError, match="astronomy"):
        pipe.run(load_brief(SATURN))


def test_astronomy_package_absent_from_interpreter(tmp_path):
    """Even if the astronomy package cannot be imported at all, discovery and the pipeline survive."""
    script = textwrap.dedent(f"""
        import sys, importlib.abc
        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.startswith("ias_plugins.astronomy"):
                    raise ImportError("astronomy removed for this test")
        sys.meta_path.insert(0, Block())
        from pathlib import Path
        from immersive_studio.core.brief import load_brief
        from immersive_studio.core.pipeline import Pipeline, StudioConfig
        p = Pipeline(StudioConfig(workdir=Path({str(tmp_path)!r}), preview_scale=0.1, render_fps=1,
                                  deliveries=["flat_2d"]))
        assert p.registry.ids == ["generic"], p.registry.ids
        r = p.run(load_brief({str(FOREST)!r}))
        assert r.report.passed
        assert not any(m.startswith("ias_plugins.astronomy") for m in sys.modules)
        print("OK")
    """)
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "OK" in out.stdout
