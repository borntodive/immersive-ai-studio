"""Production pipeline orchestrator (Universal Production Core).

One pipeline for every production type and every domain:

  screenplay -> scene compile (USS) -> validate/QA gate -> assets (voice, music, mix)
  -> render (jobs consumed by workers) -> deliver (video formats | interactive runtime)
  -> QA report -> reproducibility manifest

Domain behaviour comes exclusively from enabled plugins via the registry.
Every stage is checkpointed in the store and content-addressed, so a re-run
resumes and only recomputes what changed. All spending passes through CostGuard.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import jsonschema
import numpy as np
from PIL import Image

from ..delivery.audio import mix, probe_wav_s
from ..delivery.encode import encode, pack_frames, probe_duration
from ..delivery.interactive import build_package
from ..delivery.interop import to_usda
from ..delivery.profiles import profile
from ..render.base import backends
from ..render.quality import quality
from ..providers.base import Capability, ProviderRequest
from ..providers.hub import CallContext, ProviderHub
from ..providers.local import default_providers
from ..workers.worker import Worker
from . import continuity, validators
from .cinematography import node_position, plan_camera
from .external_assets import AssetFetcher, AssetUnavailable, ExternalAsset
from .costs import CostGuard, CostPolicy
from .model import (ApprovalState, DeliveryFormat, Production, QualityIssue, QualityReport, Shot)
from .plugins import PluginRegistry, TemplateContext, TemplateResult
from .speech_text import normalize_for_speech
from .store import Store, file_sha256, stable_hash
from .uss import AudioCue, CameraSpec, Light, Provenance, SceneSpec, Sky, json_schema, sample_channel

STAGE_VERSION = "0.1.0"



def _texture_ids(spec: SceneSpec) -> set[str]:
    """Asset ids of every image bound in a scene (node materials and sky)."""
    ids = {n.material.texture.asset_id for n in spec.nodes if n.material.texture}
    if spec.sky.texture is not None:
        ids.add(spec.sky.texture.asset_id)
    return ids

class PipelineBlocked(RuntimeError):
    def __init__(self, msg: str, report: QualityReport | None = None):
        super().__init__(msg)
        self.report = report


@dataclass
class StudioConfig:
    workdir: Path = Path("studio-data")
    enabled_plugins: list[str] | None = None  # None: all installed plugins; []: Core only
    monthly_cap_eur: float = 100.0
    allow_paid: bool = False
    quality: str = "preview"  # preview | draft | cinematic (cinematic requires an approved production)
    preview_scale: float = 1.0
    supersample: int = 2  # anti-aliasing: k*k samples per pixel in preview renders
    render_fps: int | None = None  # preview frame-rate override
    deliveries: list[str] | None = None  # override production deliveries
    gpu: str = "local"  # local | runpod: where Blender-family renders execute (runpod = on-demand, paid)
    worker_mode: str = "inline"  # inline | external
    render_on_errors: bool = False
    # paid spend already incurred this month outside the local ledger (e.g. RunPod billing API);
    # not part of the run fingerprint
    external_spent_month_eur: float = 0.0
    fetch_external_assets: bool = True  # download licensed reference assets (cached under workdir)
    provider_preferences: dict[str, list[str]] = field(default_factory=lambda: {
        "llm": ["local.template_llm"], "tts": ["local.qwen3_tts", "local.kokoro_tts", "local.system_tts",
                                                          "local.placeholder_tts"],
        "music": ["local.ace_step_music", "local.procedural_music"]})


@dataclass
class RunResult:
    run_id: str
    run_dir: Path
    report: QualityReport
    manifest: dict[str, Any]
    exports: dict[str, str]
    specs: dict[str, SceneSpec]
    events: list[tuple[str, str]]


class Pipeline:
    def __init__(self, config: StudioConfig, registry: PluginRegistry | None = None, store: Store | None = None,
                 hub: ProviderHub | None = None, render_backends: dict | None = None):
        self.cfg = config
        self.cfg.workdir = Path(self.cfg.workdir)
        self.store = store or Store(self.cfg.workdir / "studio.db")
        self.costs = CostGuard(self.store, CostPolicy(config.monthly_cap_eur, config.allow_paid,
                                                          external_spent_month_eur=config.external_spent_month_eur))
        self.registry = registry or PluginRegistry(config.enabled_plugins).discover()
        self.hub = hub or ProviderHub(self.costs, config.provider_preferences)
        if hub is None:
            for p in default_providers():
                self.hub.register(p)
        self.events: list[tuple[str, str]] = []
        self.render_backends = render_backends or backends()
        self.quality = quality(config.quality)

    # ------------------------------------------------------------------ helpers
    def _stage(self, run_id: str, name: str, inputs: Any, fn: Callable[[], Any],
               valid: Callable[[Any], bool] | None = None) -> Any:
        h = stable_hash({"stage": name, "v": STAGE_VERSION, "in": inputs})
        cached = self.store.cached_stage(name, h)
        if cached is not None and (valid is None or valid(cached)):
            self.store.record_stage(run_id, name, h, "done", cached)
            self.events.append((name, "cached"))
            return cached
        started = time.time()
        try:
            out = fn()
        except Exception as exc:
            self.store.record_stage(run_id, name, h, "failed", error=f"{type(exc).__name__}: {exc}", started=started)
            raise
        self.store.record_stage(run_id, name, h, "done", out, started=started)
        self.events.append((name, "computed"))
        return out

    @staticmethod
    def _files_exist(*keys: str) -> Callable[[Any], bool]:
        def ok(out):
            vals = [out[k] for k in keys] if isinstance(out, dict) else []
            flat = []
            for v in vals:
                flat += v if isinstance(v, list) else [v]
            return all(Path(x).exists() for x in flat)
        return ok

    # ------------------------------------------------------------------ run
    def _fingerprint(self, prod: Production) -> tuple[dict, str]:
        cfg_fp = {k: (str(v) if isinstance(v, Path) else v) for k, v in self.cfg.__dict__.items()
                  if k not in ("workdir", "worker_mode", "external_spent_month_eur")}
        return cfg_fp, f"{prod.id}-{stable_hash({'p': prod.model_dump(mode='json'), 'c': cfg_fp})[:10]}"

    def estimate(self, prod: Production) -> dict[str, Any]:
        """Dry run: screenplay + USS compile, then the render cost estimate per delivery.

        Nothing is rendered and nothing paid is called (the local LLM stage is free);
        use it to show the expected spend before authorising a paid run.
        """
        self.events = []
        _, run_id = self._fingerprint(prod)
        run_id += "-estimate"
        run_dir = self.cfg.workdir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self.registry.require(prod)
        specs = self._prepare(run_id, CallContext(run_id, prod.id, prod.budget_eur), prod, run_dir)
        fps = self._fps(prod)
        n_frames = sum(math.ceil(s.duration_s * fps) for s in specs.values())
        bid = self._backend_id()
        backend = self.render_backends[bid]
        out: dict[str, Any] = {"backend": bid, "paid": bool(backend.paid), "quality": self.quality.id,
                               "frames": n_frames, "fps": fps, "deliveries": {}}
        for d in (self.cfg.deliveries or [d.value for d in prod.deliveries]):
            prof = profile(DeliveryFormat(d), self.cfg.preview_scale * self.quality.resolution_scale)
            if not prof.prerendered:
                continue
            q = self.quality.blender_settings()
            kw = dict(width=prof.eye_width, height=prof.eye_height, frames=n_frames, eyes=len(prof.eyes), quality=q)
            est = {"eur": backend.estimate_eur(**kw), "width": prof.eye_width, "height": prof.eye_height,
                   "eyes": len(prof.eyes)}
            if hasattr(backend, "estimate_seconds"):
                est["gpu_seconds"] = round(backend.estimate_seconds(**kw), 1)
            out["deliveries"][d] = est
        out["total_eur"] = round(sum(v["eur"] for v in out["deliveries"].values()), 4)
        out["month_spent_eur"] = round(self.costs.spent_month(), 4)
        out["monthly_cap_eur"] = self.cfg.monthly_cap_eur
        out["production_budget_eur"] = prod.budget_eur
        out["within_caps"] = (out["month_spent_eur"] + out["total_eur"] <= self.cfg.monthly_cap_eur
                              and out["total_eur"] <= prod.budget_eur)
        return out

    def _prepare(self, run_id: str, ctx: CallContext, prod: Production, run_dir: Path) -> dict[str, SceneSpec]:
        # 1. screenplay (LLM provider + plugin narrative rules)
        rules = [r for p in prod.plugins for r in self.registry.get(p.id).narrative_rules()]
        for sc in prod.iter_scenes():
            # voice-over first: the screenplay is timed on the real length of every narration line
            durs = [round(probe_wav_s(Path(self._tts(run_id, ctx, prod, n.id, n.text, n.voice_id, run_dir))), 3)
                    for n in sc.narration]
            payload = {"id": sc.id, "description": sc.description, "duration_s": sc.metadata["duration_s"],
                       "narration": [n.text for n in sc.narration], "narration_durations": durs,
                       "shots": sc.metadata["shots"]}
            sp = self._stage(run_id, f"screenplay:{sc.id}", {"scene": payload, "rules": rules},
                             lambda payload=payload: self.hub.call(ctx, ProviderRequest(
                                 Capability.LLM, params={"task": "screenplay", "scene": payload,
                                                         "narrative_rules": rules},
                                 seed=prod.style.seed)).data)
            sc.metadata["duration_s"] = sp["duration_s"]
            for n, line in zip(sc.narration, sp["narration"]):
                n.start_s = line["start_s"]
                n.metadata["duration_s"] = line["duration_s"]
            sc.shots = [Shot(id=s["id"], name=s["id"], duration_s=s["duration_s"], description=s["description"],
                             metadata={"camera": s["camera"]}) for s in sp["shots"]]

        # 2. compile scenes to USS, then resolve licensed external assets (textures)
        specs: dict[str, SceneSpec] = {}
        uss_dir = run_dir / "uss"
        self._ext_assets: dict[str, ExternalAsset] = {}
        compiled = [(sc, self._compile_scene(prod, sc)) for sc in prod.iter_scenes()]
        self._resolve_assets([s for _, s in compiled])
        for sc, spec in compiled:
            path = uss_dir / f"{sc.id}.uss.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(spec.to_json())
            to_usda(spec, uss_dir / f"{sc.id}.usda")
            sc.uss_ref = str(path)
            specs[sc.id] = spec
        self._last_specs = specs
        return specs

    def run(self, prod: Production) -> RunResult:
        self.events = []
        cfg_fp, run_id = self._fingerprint(prod)
        run_dir = self.cfg.workdir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self.store.create_run(run_id, prod.id, cfg_fp)
        ctx = CallContext(run_id, prod.id, prod.budget_eur)
        report = QualityReport(id=f"qa-{run_id}", run_id=run_id)

        self.registry.require(prod)  # missing plugins -> explicit PluginError, Core untouched
        if self.quality.requires_approval and prod.approval != ApprovalState.APPROVED:
            raise PipelineBlocked(f"{self.quality.id} renders require an approved production "
                                  f"(set approval: approved in the brief after review)")
        specs = self._prepare(run_id, ctx, prod, run_dir)

        # 3. validation gate (schema, continuity, sources, plugin validators)
        report.issues += self.asset_issues
        report.issues += self._validate(prod, specs)
        if not report.passed and not self.cfg.render_on_errors:
            self._write_report(run_dir, report, prod)
            raise PipelineBlocked(f"validation failed with {sum(i.severity == 'error' for i in report.issues)} "
                                  f"error(s); see {run_dir / 'quality_report.md'}", report)

        # 4. assets: narration voices, music, mix
        audio = self._assets(run_id, ctx, prod, specs, run_dir)

        # 5. render (via worker queue) and 6. deliver
        deliveries = [DeliveryFormat(d) for d in (self.cfg.deliveries or [d.value for d in prod.deliveries])]
        exports: dict[str, str] = {}
        frame_digests: dict[str, Any] = {}
        for fmt in deliveries:
            prof = profile(fmt, self.cfg.preview_scale * self.quality.resolution_scale)
            if not prof.prerendered:
                man = build_package(prod.id, list(specs.values()), audio, run_dir / "deliveries" / fmt.value)
                exports[fmt.value] = str(run_dir / "deliveries" / fmt.value / "manifest.json")
                report.issues += [QualityIssue(severity="warning", code="delivery.device_budget", subject=d,
                                               message=f"scene exceeds {d} triangle budget")
                                  for d, c in man["devices"].items() if c["within_budget"] is False]
                continue
            scene_dirs, digests = self._render(run_id, ctx, prod, specs, fmt, prof, run_dir)
            frame_digests[fmt.value] = digests
            packed = run_dir / "deliveries" / fmt.value / "frames"
            pack_frames(scene_dirs, prof, packed)
            out = encode(packed, self._fps(prod), run_dir / "deliveries" / fmt.value / f"{prod.id}-{fmt.value}.mp4",
                         prof, audio=Path(audio["master"]), crf=self.quality.crf)
            exports[fmt.value] = str(out)
            # QA on rendered output
            report.issues += self._qa_render(prod, specs, fmt, prof, scene_dirs, out, audio)

        # 7. QA: placeholders, voices, audio timing, costs
        report.issues += getattr(self, "audio_issues", [])
        report.issues += continuity.check_voices(self.hub.log)
        for e in self.hub.log:
            if e["placeholder"]:
                report.issues.append(QualityIssue(severity="info", code="asset.placeholder", origin=e["provider"],
                                                  subject=e["capability"],
                                                  message="placeholder output (replace with a production provider)"))
        for fmt, path in exports.items():
            self.store.add_artifact(f"{run_id}:{fmt}", run_id, "export", path, file_sha256(path), {"format": fmt})

        cost = self.costs.summary(run_id, prod.id)
        manifest = {
            "run_id": run_id, "production": prod.id, "production_type": prod.production_type.id,
            "mode": prod.mode.value, "uss_version": next(iter(specs.values())).uss_version,
            "plugins": {p: self.registry.get(p).version for p in self.registry.ids},
            "plugins_used": [p.id for p in prod.plugins],
            "uss": {sid: file_sha256(Path(sc.uss_ref)) for sid, sc in ((s.id, s) for s in prod.iter_scenes())},
            "frame_digests": frame_digests,
            "exports": {k: {"path": v, "sha256": file_sha256(v)} for k, v in exports.items()},
            "audio": {k: file_sha256(v) for k, v in audio.items() if k in ("master", "ambix")},
            "costs": cost, "stages": self.events, "providers": self.hub.log,
            "seed": prod.style.seed, "config": cfg_fp, "credits": self.credits,
        }
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
        self._write_report(run_dir, report, prod, cost, self.credits)
        self.store.set_run_status(run_id, "done" if report.passed else "done_with_errors")
        return RunResult(run_id, run_dir, report, manifest, exports, specs, list(self.events))

    def _resolve_assets(self, specs: list[SceneSpec]) -> None:
        """Fetch declared external assets; bind them to textures or fall back to procedural looks."""
        self.asset_issues: list[QualityIssue] = []
        self.texture_paths: dict[str, str] = {}
        self.credits: list[dict[str, str]] = []
        fetcher = AssetFetcher(self.cfg.workdir / "asset_cache", allow_network=self.cfg.fetch_external_assets)
        resolved: dict[str, str] = {}  # asset id -> sha256
        for aid, asset in sorted(self._ext_assets.items()):
            try:
                path, digest = fetcher.get(asset)
            except AssetUnavailable as exc:
                self.asset_issues.append(QualityIssue(
                    severity="warning", code="asset.unavailable", subject=aid, origin="core.assets",
                    message=f"reference asset not used, procedural fallback ({exc})"))
                continue
            resolved[aid] = digest
            self.texture_paths[aid] = str(path)
            self.credits.append({"asset": aid, "credit": asset.credit, "license": asset.license,
                                 "source_url": asset.source_url or asset.url, "url": asset.url, "sha256": digest,
                                 "notes": asset.notes})
        def bind(tex, origin: str) -> bool:
            if tex.asset_id in resolved:
                tex.sha256 = resolved[tex.asset_id]
                return True
            if tex.asset_id not in self._ext_assets:  # never render an untracked image
                self.asset_issues.append(QualityIssue(
                    severity="error", code="asset.undeclared", subject=tex.asset_id, origin=origin,
                    message="texture references an asset without declared licence/provenance"))
            return False

        for spec in specs:
            for node in spec.nodes:
                if node.material.texture is not None and not bind(node.material.texture, node.id):
                    node.material.texture = None
            if spec.sky.texture is not None and not bind(spec.sky.texture, f"{spec.id}/sky"):
                spec.sky.texture = None
            spec.provenance.source_ids += [f"asset:{a}" for a in sorted(_texture_ids(spec)) if a in resolved]

    def _fps(self, prod: Production) -> int:
        return self.cfg.render_fps or prod.fps

    # ------------------------------------------------------------------ compile
    def _apply(self, spec: SceneSpec, res: TemplateResult, template: str, root_id: str) -> None:
        if root_id and not any(n.id == root_id for n in res.nodes):
            raise ValueError(f"template {template} must create a root node with id {root_id!r}")
        spec.nodes += res.nodes
        spec.animations += res.animations
        spec.lights += res.lights
        if res.sky:
            spec.sky = Sky.model_validate({**spec.sky.model_dump(), **res.sky})  # validated, nested models
        if res.units:
            spec.units = res.units
        if res.meters_per_unit:
            spec.meters_per_unit = res.meters_per_unit
        for k, v in res.extensions.items():
            spec.extensions.setdefault(k, {}).update(v)
        spec.provenance.templates.append(template)
        spec.provenance.claim_ids += [c for c in res.claim_ids if c not in spec.provenance.claim_ids]
        spec.provenance.source_ids += [s for s in res.source_ids if s not in spec.provenance.source_ids]

    def _compile_scene(self, prod: Production, sc) -> SceneSpec:
        dur = float(sc.metadata["duration_s"])
        spec = SceneSpec(id=sc.id, name=sc.name, duration_s=dur, fps=prod.fps,
                         sky=Sky(ambient=sc.lighting.ambient),
                         cameras=[CameraSpec(id="main", position=(0, 1.6, 6), target=(0, 1, 0))],
                         provenance=Provenance(generator_seed=prod.style.seed))
        suggested: dict[str, Any] = {}
        anchors: dict[str, tuple] = {}

        def build(entity_id, continuity_id, template, params):
            tctx = TemplateContext(prod, sc.id, entity_id, continuity_id, prod.style.seed, dur)
            res = self.registry.template(template)(dict(params), tctx)
            self._apply(spec, res, template, entity_id)
            for a in res.external_assets:
                self._ext_assets[a.id] = a
            if res.suggested_camera:
                suggested.update(res.suggested_camera)
            if res.audio_anchor:
                anchors[entity_id] = res.audio_anchor

        env = prod.environment(sc.environment_id)
        build(env.id, env.continuity_id, env.template, env.params)
        for pid in sc.prop_ids:
            p = prod.prop(pid)
            build(p.id, p.continuity_id, p.template, p.params)
        for cid in sc.character_ids:
            c = prod.character(cid)
            build(c.id, c.continuity_id, c.template, {**c.params, "appearance": c.appearance})
        for a in sc.animations:
            tctx = TemplateContext(prod, sc.id, a.target, "", prod.style.seed, dur)
            spec.animations += self.registry.generator(a.generator)(a.target, dict(a.params), tctx)
        if not spec.lights:
            L = sc.lighting
            spec.lights = [Light(id="key", direction=L.key_direction, intensity=L.key_intensity, color=L.key_color)]

        # camera: plan moves across shots (hard cuts between shots)
        spec = SceneSpec.model_validate(spec.model_dump())  # re-validate refs before planning
        shots = [{"duration_s": s.duration_s, "camera": s.metadata.get("camera", {})} for s in sc.shots]
        cam = spec.cameras[0]
        cam.fov_deg = float(next((s["camera"].get("fov_deg") for s in shots if s["camera"].get("fov_deg")),
                                 suggested.get("fov_deg", 55.0)))
        cam.ipd = float(suggested.get("ipd", 0.064 / spec.meters_per_unit))
        if "ipd_note" in suggested:
            spec.extensions.setdefault("stereo", {})["ipd_note"] = suggested["ipd_note"]
        spec.animations += plan_camera(spec, cam.id, shots)
        first_pos = [ch for ch in spec.animations if ch.target == cam.id and ch.path == "camera.position"][0]
        first_tgt = [ch for ch in spec.animations if ch.target == cam.id and ch.path == "camera.target"][0]
        cam.position = tuple(first_pos.keyframes[0].value)
        cam.target = tuple(first_tgt.keyframes[0].value)
        spec.extensions.setdefault("shots", {})["cuts_s"] = list(np.cumsum([s["duration_s"] for s in shots])[:-1])

        # audio cues (narration + dialogue are anchored for spatial audio when possible)
        for n in sc.narration:
            spec.audio.append(AudioCue(id=n.id, role="narration", start_s=n.start_s, text=n.text, speaker=n.voice_id))
            spec.provenance.claim_ids += [c for c in n.claim_ids if c not in spec.provenance.claim_ids]
        for d in sc.dialogue:
            pos = None
            if d.character_id in anchors:  # listener-relative position (camera = listener)
                cam_p = np.asarray(sample_channel(first_pos, d.start_s)[:3])
                pos = tuple(float(x) for x in node_position(spec, d.character_id, d.start_s)
                            + np.asarray(anchors[d.character_id]) - cam_p)
            spec.audio.append(AudioCue(id=d.id, role="dialogue", start_s=d.start_s, text=d.text,
                                       speaker=d.character_id, position=pos))
        return SceneSpec.model_validate(spec.model_dump())

    # ------------------------------------------------------------------ validate
    def _validate(self, prod: Production, specs: dict[str, SceneSpec]) -> list[QualityIssue]:
        issues: list[QualityIssue] = []
        schema = json_schema()
        for sid, spec in specs.items():
            try:
                jsonschema.validate(json.loads(spec.to_json()), schema)
            except jsonschema.ValidationError as exc:
                issues.append(QualityIssue(severity="error", code="uss.schema", subject=sid, message=exc.message))
        for spec in specs.values():
            issues += validators.camera_clearance(spec)
            issues += validators.subject_lighting(spec)
            issues += validators.subject_framing(spec)
        issues += continuity.check_identity(prod, specs)
        issues += continuity.check_lighting(prod, specs)
        issues += continuity.check_temporal(prod, specs)
        issues += self._check_sources(prod)
        used = [p.id for p in prod.plugins]
        for pid, validator in self.registry.all_validators(only=used):
            for spec in specs.values():
                for i in validator(spec, prod):
                    i.origin = pid
                    issues.append(i)
        return issues

    def _check_sources(self, prod: Production) -> list[QualityIssue]:
        issues = []
        claims = {c.id: c for c in prod.claims}
        sources = {s.id for s in prod.sources}
        for p in prod.plugins:
            pl = self.registry.get(p.id)
            claims.update({c.id: c for c in pl.claims()})
            sources |= {s.id for s in pl.sources()}
        for c in claims.values():
            missing = [s for s in c.source_ids if s not in sources]
            if missing or not c.source_ids:
                issues.append(QualityIssue(severity="error", code="sources.untraceable_claim", subject=c.id,
                                           message=f"claim has missing/unknown sources {missing or '[]'}"))
        for sc in prod.iter_scenes():
            for n in sc.narration:
                unknown = [c for c in n.claim_ids if c not in claims]
                if unknown:
                    issues.append(QualityIssue(severity="error", code="sources.unknown_claim", subject=n.id,
                                               message=f"narration cites unknown claims {unknown}"))
                if prod.production_type.requires_factual_sources and not n.claim_ids and \
                        any(ch.isdigit() for ch in n.text):
                    issues.append(QualityIssue(severity="error", code="sources.unsourced_figure", subject=n.id,
                                               message="narration states a figure without citing a FactualClaim"))
        return issues

    # ------------------------------------------------------------------ assets
    def _tts(self, run_id, ctx, prod: Production, clip_id: str, text: str, voice_id: str, run_dir: Path) -> str:
        identity = prod.metadata.get("voices", {}).get(voice_id, voice_id)
        engine = self.hub.select(Capability.TTS).id  # part of the cache key: a new voice engine re-renders
        spoken = normalize_for_speech(text, prod.metadata.get("language", "en"))  # digits read in the right language
        req = ProviderRequest(Capability.TTS, prompt=spoken, seed=prod.style.seed, identity=identity,
                              out_dir=run_dir / "audio" / "voice",
                              params={"clip_id": clip_id, "language": prod.metadata.get("language", "en")})
        return self._stage(run_id, f"tts:{clip_id}", {"text": spoken, "voice": identity, "engine": engine},
                           lambda: {"path": str(self.hub.call(ctx, req).outputs[0])},
                           valid=self._files_exist("path"))["path"]

    def _assets(self, run_id, ctx, prod: Production, specs, run_dir: Path) -> dict:
        audio_dir = run_dir / "audio"
        voices = prod.metadata.get("voices", {})
        cues, offset = [], 0.0
        tts_id = self.hub.select(Capability.TTS).id  # part of the cache key: a new voice engine re-renders
        self.audio_issues: list[QualityIssue] = []
        for sc in prod.iter_scenes():
            lines = sorted(sc.narration, key=lambda x: x.start_s)
            for k, n in enumerate(lines):
                out = {"path": self._tts(run_id, ctx, prod, n.id, n.text, n.voice_id, run_dir)}
                cues.append({"path": out["path"], "start_s": offset + n.start_s, "gain": 1.0, "role": "narration"})
                slot_end = lines[k + 1].start_s if k + 1 < len(lines) else specs[sc.id].duration_s
                dur = probe_wav_s(Path(out["path"]))
                if n.start_s + dur > slot_end + 0.05:
                    self.audio_issues.append(QualityIssue(
                        severity="warning", code="audio.narration_overrun", subject=n.id, origin=tts_id,
                        message=f"line lasts {dur:.2f}s but its slot is {slot_end - n.start_s:.2f}s "
                                f"(overlaps the next cue / scene cut)"))
            for d in sc.dialogue:
                ch = prod.character(d.character_id)
                identity = voices.get(ch.voice_id, ch.voice_id or ch.continuity_id)
                req = ProviderRequest(Capability.TTS, prompt=d.text, seed=prod.style.seed, identity=identity,
                                      out_dir=audio_dir / "voice",
                                      params={"clip_id": d.id, "language": prod.metadata.get("language", "en")})
                out = self._stage(run_id, f"tts:{d.id}", {"text": d.text, "voice": identity, "engine": tts_id},
                                  lambda req=req: {"path": str(self.hub.call(ctx, req).outputs[0])},
                                  valid=self._files_exist("path"))
                cue = next(c for c in specs[sc.id].audio if c.id == d.id)
                cues.append({"path": out["path"], "start_s": offset + d.start_s, "gain": 1.0, "role": "dialogue",
                             "position": cue.position})
            offset += specs[sc.id].duration_s
        total = offset
        music = prod.metadata.get("music") or {}
        for p in self.hub.providers(Capability.TTS):  # voices done: free model memory before the music model
            getattr(p, "release", lambda: None)()
        if music:
            req = ProviderRequest(Capability.MUSIC, seed=prod.style.seed, out_dir=audio_dir / "music",
                                  params={"mood": music.get("mood", "calm"), "duration_s": total,
                                          **({"prompt": music["prompt"]} if music.get("prompt") else {})})
            engine = self.hub.select(Capability.MUSIC).id  # part of the cache key: a new engine re-renders
            out = self._stage(run_id, "music", {"mood": music.get("mood"), "prompt": music.get("prompt"), "d": total,
                                                "seed": prod.style.seed, "engine": engine},
                              lambda: {"path": str(self.hub.call(ctx, req).outputs[0])},
                              valid=self._files_exist("path"))
            cues.append({"path": out["path"], "start_s": 0.0, "gain": float(music.get("gain", 0.6)), "role": "music"})
        return self._stage(run_id, "mix", {"cues": cues, "d": total,
                                           "sha": [file_sha256(c["path"]) for c in cues]},
                           lambda: mix(cues, total, audio_dir), valid=self._files_exist("master", "ambix"))

    # ------------------------------------------------------------------ render
    def _backend_id(self) -> str:
        if self.quality.backend == "preview_raycast":
            return "preview_raycast"
        return "runpod" if self.cfg.gpu == "runpod" else "blender"

    def _render(self, run_id, ctx, prod, specs, fmt, prof, run_dir):
        fps = self._fps(prod)
        bid = self._backend_id()
        backend = self.render_backends[bid]
        q = self.quality.blender_settings()
        job_ids, scene_dirs = [], []
        n_frames = sum(math.ceil(s.duration_s * fps) for s in specs.values())
        est = backend.estimate_eur(width=prof.eye_width, height=prof.eye_height, frames=n_frames,
                                   eyes=len(prof.eyes), quality=q)
        # a reservation still open for this run/backend belongs to a process that died mid-render:
        # its real spend is recovered below from the remote job ids, so the stale estimate goes
        for r in self.costs.records(run_id):
            if r["status"] == "reserved" and r["provider"] == f"render.{bid}":
                self.costs.release(r["id"])
        # spend is authorised BEFORE any job is queued; paid backends need allow_paid + budget
        rid = self.costs.authorize(run_id=run_id, production_id=prod.id, production_budget=prod.budget_eur,
                                   provider=f"render.{bid}", capability="render", estimate_eur=est,
                                   paid=backend.paid)
        if not backend.available():
            self.costs.release(rid)
            raise PipelineBlocked(f"render backend {bid!r} is not available on this machine/config")
        for sid, spec in specs.items():
            uss_path = Path(next(s.uss_ref for s in prod.iter_scenes() if s.id == sid))
            frames = list(range(math.ceil(spec.duration_s * fps)))
            jid = "render-" + stable_hash({"uss": file_sha256(uss_path), "fmt": fmt.value, "w": prof.eye_width,
                                           "h": prof.eye_height, "fps": fps, "proj": prof.projection,
                                           "ss": self.cfg.supersample, "q": q, "backend": bid,
                                           "out": str(run_dir)})[:16]
            out_dir = run_dir / "frames" / fmt.value / sid
            self.store.enqueue(jid, run_id, "render", {
                "uss_path": str(uss_path), "projection": prof.projection, "eyes": list(prof.eyes),
                "width": prof.eye_width, "height": prof.eye_height, "frames": frames, "fps": fps,
                "out_dir": str(out_dir), "backend": bid, "quality": q,
                "textures": {a: self.texture_paths[a] for a in sorted(_texture_ids(spec))},
                "supersample": self.cfg.supersample if bid == "preview_raycast" else 1},
                # this run is a new explicit approval: a failed job is picked up again (and resumes
                # from what was already paid); an inline job left 'running' died with its process
                requeue_failed=True, reclaim_from="inline" if self.cfg.worker_mode == "inline" else None)
            job_ids.append(jid)
            scene_dirs.append(out_dir)
        already_done = {j["id"] for j in self.store.jobs_by_ids(job_ids) if j["status"] == "done"}
        if self.cfg.worker_mode == "inline":
            Worker(self.store, name="inline", render_backends=self.render_backends).drain()
        status = {j["id"]: j for j in self.store.jobs_by_ids(job_ids)}
        pending = [j for j in job_ids if status.get(j, {}).get("status") != "done"]
        # Spend is settled per remote job id ("billed"), from done AND failed jobs: a remote job is
        # committed exactly once whichever run first sees it, so partial work of a failed job and
        # work billed by a crashed process are recorded, and resumed work is never counted twice.
        billed = [{**b, "job_id": j} for j in job_ids for b in status.get(j, {}).get("result", {}).get("billed", [])]
        # backends without remote job ids: only jobs completed now cost money now
        legacy = sum(float(status[j]["result"].get("cost_eur", 0.0)) for j in job_ids
                     if status.get(j, {}).get("status") == "done" and j not in already_done
                     and "billed" not in status[j]["result"])
        self.store.commit_billed(rid, run_id, billed, extra_eur=legacy, release_if_zero=bool(pending))
        if pending:
            errs = "; ".join(status[j]["error"] for j in pending if j in status and status[j]["error"])
            raise PipelineBlocked(f"{len(pending)} render job(s) not completed for {fmt.value}: {errs}")
        digests = {sid: status[j]["result"].get("digests", {}) for sid, j in zip(specs, job_ids)}
        return scene_dirs, digests

    def _qa_render(self, prod, specs, fmt, prof, scene_dirs, out: Path, audio) -> list[QualityIssue]:
        issues = []
        fps = self._fps(prod)
        for sid, sd in zip(specs, scene_dirs):
            spec = specs[sid]
            if len(prof.eyes) == 2 and prod.continuity.stereo_consistency:
                L = np.asarray(Image.open(sorted((sd / "left").glob("*.png"))[0]))
                R = np.asarray(Image.open(sorted((sd / "right").glob("*.png"))[0]))
                issues += continuity.check_stereo_pair(L, R, f"{fmt.value}:{sid}")
            if prof.eyes == (0,) and prod.continuity.frame_coherence:
                files = sorted((sd / "mono").glob("*.png"))
                frames = [np.asarray(Image.open(f)) for f in files]
                cuts = {int(round(c * fps)) for c in spec.extensions.get("shots", {}).get("cuts_s", [])}
                cuts |= {c + 1 for c in cuts}
                issues += continuity.check_frame_coherence(frames, f"{fmt.value}:{sid}", cuts)
        expected = sum(s.duration_s for s in specs.values())
        got = probe_duration(out)
        if abs(got - expected) > max(0.5, 2.0 / fps):
            issues.append(QualityIssue(severity="error", code="delivery.duration", subject=fmt.value,
                                       message=f"export lasts {got:.2f}s, expected {expected:.2f}s"))
        return issues

    # ------------------------------------------------------------------ report
    def _write_report(self, run_dir: Path, report: QualityReport, prod: Production, cost: dict | None = None,
                      credits: list[dict] | None = None):
        (run_dir / "quality_report.json").write_text(report.model_dump_json(indent=2))
        lines = [f"# Quality report: {prod.name}", "", f"Run: `{report.run_id}`", "",
                 f"Result: **{'PASSED' if report.passed else 'FAILED'}**", ""]
        if cost:
            lines += [f"Costs: run {cost['run_total_eur']:.2f} EUR, month {cost['month_total_eur']:.2f} / "
                      f"{cost['monthly_cap_eur']:.0f} EUR, paid providers {'on' if cost['allow_paid'] else 'off'}", ""]
        lines += ["| severity | code | subject | origin | message |", "|---|---|---|---|---|"]
        for i in report.issues:
            lines.append(f"| {i.severity} | {i.code} | {i.subject} | {i.origin} | {i.message} |")
        if credits:
            lines += ["", "## Credits (reference assets)", ""]
            lines += [f"- {c['credit']} ({c['license']}) <{c['source_url']}> sha256 `{c['sha256'][:12]}`"
                      + (f" - {c['notes']}" if c.get("notes") else "") for c in credits]
            (run_dir / "CREDITS.txt").write_text("\n".join(f"{c['credit']} - {c['license']} - {c['source_url']}"
                                                         for c in credits) + "\n")
        (run_dir / "quality_report.md").write_text("\n".join(lines) + "\n")
