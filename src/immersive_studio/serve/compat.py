"""The only place where ``serve`` touches non-public pipeline internals.

Each helper documents the public hook that would replace it. Keeping them here
means a pipeline refactor breaks one small module (and its tests), not the bridge.
"""
from __future__ import annotations

from types import SimpleNamespace

from ..core.model import Production, QualityIssue
from ..core.pipeline import Pipeline
from ..core.plugins import PluginRegistry


def run_id(pipe: Pipeline, prod: Production) -> str:
    """Deterministic run id the pipeline will use (wanted: a public ``Pipeline.run_id(prod)``).

    The run child reports the run id it really used; the server checks they match.
    """
    return pipe._fingerprint(prod)[1]


def backend_id(pipe: Pipeline) -> str:
    """Render backend the configuration selects (wanted: a public ``Pipeline.backend_id``)."""
    return pipe._backend_id()


def render_is_paid(pipe: Pipeline) -> bool:
    return bool(getattr(pipe.render_backends[backend_id(pipe)], "paid", False))


def paid_components(pipe: Pipeline, prod: Production) -> list[str]:
    """Paid parts of the run (``voice``, ``music``, ``render``), from configuration only (public API)."""
    return pipe.paid_components(prod)


def source_issues(registry: PluginRegistry, prod: Production) -> list[QualityIssue]:
    """Claim/source traceability part of the validation gate, without a store or providers.

    ``Pipeline._check_sources`` only reads ``self.registry`` (wanted: a module-level function).
    """
    return Pipeline._check_sources(SimpleNamespace(registry=registry), prod)
