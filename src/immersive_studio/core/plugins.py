"""Domain plugin contract and registry.

The Core depends only on this contract. Plugins (``ias_plugins.*`` or any third
party package) are discovered via the ``immersive_studio.plugins`` entry-point
group, or registered explicitly, and are loaded only if enabled in config.

A plugin may contribute, all optional:
  * reference sources and factual claims        (``sources()``, ``claims()``)
  * scene templates (environment/prop/character builders producing USS nodes)
  * procedural generators (animations, geometry)
  * validators run in QA (scientific/historical/narrative rules)
  * narrative rules and production presets
"""
from __future__ import annotations

import importlib
import importlib.metadata as md
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

from .external_assets import ExternalAsset
from .model import FactualClaim, Production, QualityIssue, ReferenceSource
from .uss import AnimationChannel, Light, Node, SceneSpec

log = logging.getLogger(__name__)
ENTRY_POINT_GROUP = "immersive_studio.plugins"


@dataclass
class TemplateResult:
    nodes: list[Node] = field(default_factory=list)
    animations: list[AnimationChannel] = field(default_factory=list)
    lights: list[Light] = field(default_factory=list)
    sky: dict[str, Any] | None = None  # partial Sky override
    units: str | None = None
    meters_per_unit: float | None = None
    extensions: dict[str, Any] = field(default_factory=dict)
    claim_ids: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    suggested_camera: dict[str, Any] | None = None  # {"fov_deg":..., "ipd":..., "ipd_note":...}
    audio_anchor: tuple[float, float, float] | None = None  # spatial audio position for this entity
    external_assets: list[ExternalAsset] = field(default_factory=list)  # licensed reference assets


@dataclass
class TemplateContext:
    production: Production
    scene_id: str
    entity_id: str  # environment/prop/character id
    continuity_id: str
    seed: int
    duration_s: float


SceneTemplate = Callable[[dict[str, Any], TemplateContext], TemplateResult]
AnimationGenerator = Callable[[str, dict[str, Any], TemplateContext], list[AnimationChannel]]
Validator = Callable[[SceneSpec, Production], list[QualityIssue]]


@dataclass
class ProductionPreset:
    id: str
    description: str
    deliveries: list[str]
    mode: str = "hybrid"
    style: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Plugin(Protocol):
    id: str
    version: str
    description: str

    def sources(self) -> list[ReferenceSource]: ...
    def claims(self) -> list[FactualClaim]: ...
    def templates(self) -> dict[str, SceneTemplate]: ...
    def generators(self) -> dict[str, AnimationGenerator]: ...
    def validators(self) -> list[Validator]: ...
    def narrative_rules(self) -> list[str]: ...
    def presets(self) -> list[ProductionPreset]: ...
    def reference_assets(self) -> list[ExternalAsset]: ...  # for `ias assets list|mirror`


class BasePlugin:
    """Convenience base: every contribution defaults to empty."""
    id = "base"
    version = "0.0.0"
    description = ""

    def sources(self): return []
    def claims(self): return []
    def templates(self): return {}
    def generators(self): return {}
    def validators(self): return []
    def narrative_rules(self): return []
    def presets(self): return []
    def reference_assets(self): return []


class PluginError(RuntimeError):
    pass


class PluginRegistry:
    def __init__(self, enabled: list[str] | None = None):
        # None = everything discoverable; [] = nothing (Core alone)
        self.enabled = None if enabled is None else list(enabled)
        self._plugins: dict[str, Plugin] = {}

    # discovery -------------------------------------------------------------
    def discover(self) -> "PluginRegistry":
        for ep in md.entry_points(group=ENTRY_POINT_GROUP):
            if self.enabled is not None and ep.name not in self.enabled:
                continue
            try:
                self.register(ep.load())
            except Exception as exc:  # a broken plugin must never break the Core
                log.warning("plugin %s failed to load: %s", ep.name, exc)
        return self

    def load_module(self, module: str, attr: str = "plugin") -> None:
        try:
            mod = importlib.import_module(module)
            self.register(getattr(mod, attr))
        except Exception as exc:
            log.warning("plugin module %s unavailable: %s", module, exc)

    def register(self, plugin: Plugin) -> None:
        if not isinstance(plugin, Plugin):
            raise PluginError(f"{plugin!r} does not implement the Plugin contract")
        if self.enabled is not None and plugin.id not in self.enabled:
            return
        self._plugins[plugin.id] = plugin

    # queries ---------------------------------------------------------------
    @property
    def ids(self) -> list[str]:
        return sorted(self._plugins)

    def get(self, pid: str) -> Plugin:
        try:
            return self._plugins[pid]
        except KeyError:
            raise PluginError(f"plugin {pid!r} is not enabled/available (enabled: {self.ids})") from None

    def template(self, qualified: str) -> SceneTemplate:
        pid, _, name = qualified.partition(".")
        tpl = self.get(pid).templates().get(name)
        if tpl is None:
            raise PluginError(f"template {qualified!r} not provided by plugin {pid!r}")
        return tpl

    def generator(self, qualified: str) -> AnimationGenerator:
        pid, _, name = qualified.partition(".")
        gen = self.get(pid).generators().get(name)
        if gen is None:
            raise PluginError(f"generator {qualified!r} not provided by plugin {pid!r}")
        return gen

    def all_validators(self, only: list[str] | None = None) -> list[tuple[str, Validator]]:
        out = []
        for pid, p in sorted(self._plugins.items()):
            if only is None or pid in only:
                out.extend((pid, v) for v in p.validators())
        return out

    def require(self, production: Production) -> None:
        missing = [p.id for p in production.plugins if p.required and p.id not in self._plugins]
        if missing:
            raise PluginError(
                f"production {production.id!r} requires disabled/missing plugin(s): {missing}"
            )
