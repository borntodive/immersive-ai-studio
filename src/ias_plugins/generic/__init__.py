"""Generic domain plugin: domain-neutral environments, characters, props and motion.

Enough to produce non-scientific content (fiction, animation, education) with
procedural, licence-free assets. It is the reference for plugin authors.
"""
from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np

from immersive_studio.core.model import Production, QualityIssue
from immersive_studio.core.plugins import BasePlugin, ProductionPreset, TemplateContext, TemplateResult
from immersive_studio.core.uss import (AnimationChannel, Checker, Cylinder, Empty, Keyframe, Light, Material, Node,
                                       Noise, Plane, SceneSpec, Sphere, Transform)


def _rng(ctx: TemplateContext, salt: str) -> np.random.Generator:
    h = hashlib.sha256(f"{ctx.seed}|{ctx.continuity_id}|{salt}".encode()).digest()
    return np.random.default_rng(int.from_bytes(h[:8], "little"))


SKIES = {
    "dusk": {"type": "gradient", "zenith": "#1b2a4a", "horizon": "#d98c5f", "ambient": 0.16},
    "day": {"type": "gradient", "zenith": "#3d6fb6", "horizon": "#cfe3f5", "ambient": 0.22},
    "night": {"type": "starfield", "zenith": "#05070f", "horizon": "#141c33", "ambient": 0.07,
              "star_density": 0.002},
}


# --------------------------------------------------------------------------- templates
def forest_clearing(params: dict[str, Any], ctx: TemplateContext) -> TemplateResult:
    rid, cid = ctx.entity_id, ctx.continuity_id
    rng = _rng(ctx, "forest")
    nodes = [Node(id=rid, name="forest", kind="environment", continuity_id=cid, geometry=Empty())]
    nodes.append(Node(id=f"{rid}/ground", kind="environment", continuity_id=cid, parent=rid, geometry=Plane(),
                      material=Material(base_color="#3f6b35", roughness=1.0,
                                        pattern=Noise(colors=("#2f5a2a", "#6b8f3a"), scale=1.3))))
    count = int(params.get("tree_count", 14))
    r_min, r_max = float(params.get("clearing_radius", 3.5)), float(params.get("radius", 10.0))
    for i in range(count):
        ang = 2 * math.pi * (i + rng.uniform(-0.3, 0.3)) / count
        r = rng.uniform(r_min + 0.5, r_max)
        x, z = r * math.sin(ang), r * math.cos(ang)
        h = rng.uniform(1.6, 2.8)
        tr = float(rng.uniform(0.14, 0.24))
        tid = f"{rid}/tree{i:02d}"
        nodes.append(Node(id=tid, kind="environment", continuity_id=cid, parent=rid, geometry=Empty(),
                          transform=Transform(translation=(x, 0, z))))
        nodes.append(Node(id=f"{tid}/trunk", kind="environment", continuity_id=cid, parent=tid,
                          geometry=Cylinder(radius=tr, height=h), material=Material(base_color="#5a3d2b")))
        for k in range(int(rng.integers(2, 4))):
            fr = float(rng.uniform(0.7, 1.1)) * (1 - 0.2 * k)
            nodes.append(Node(id=f"{tid}/leaves{k}", kind="environment", continuity_id=cid, parent=tid,
                              geometry=Sphere(radius=fr), transform=Transform(translation=(0, h + 0.55 * k, 0)),
                              material=Material(base_color=["#2e6b3a", "#3b7d44", "#245a31"][k % 3])))
    for i in range(int(params.get("mushrooms", 6))):
        ang = rng.uniform(0, 2 * math.pi)
        r = rng.uniform(1.5, r_min)
        mid = f"{rid}/mushroom{i:02d}"
        nodes.append(Node(id=mid, kind="environment", continuity_id=cid, parent=rid, geometry=Empty(),
                          transform=Transform(translation=(r * math.sin(ang), 0, r * math.cos(ang)))))
        nodes.append(Node(id=f"{mid}/stem", kind="environment", continuity_id=cid, parent=mid,
                          geometry=Cylinder(radius=0.04, height=0.18), material=Material(base_color="#e8e0c8")))
        nodes.append(Node(id=f"{mid}/cap", kind="environment", continuity_id=cid, parent=mid,
                          geometry=Sphere(radius=0.1, flattening=0.5), transform=Transform(translation=(0, 0.18, 0)),
                          material=Material(base_color="#7fd1ff", emissive="#7fd1ff", emissive_strength=0.9),
                          cast_shadows=False))
    sky = SKIES[params.get("sky", "dusk")]
    lights = [Light(id="key", direction=tuple(params.get("key_direction", (-0.6, -0.5, -0.4))),
                    intensity=float(params.get("key_intensity", 1.0)), color=params.get("key_color", "#ffd6a8"))]
    return TemplateResult(nodes=nodes, sky=sky, lights=lights, units="m", meters_per_unit=1.0,
                          suggested_camera={"fov_deg": 55.0})


def studio_stage(params: dict[str, Any], ctx: TemplateContext) -> TemplateResult:
    rid = ctx.entity_id
    nodes = [Node(id=rid, kind="environment", continuity_id=ctx.continuity_id, geometry=Empty()),
             Node(id=f"{rid}/floor", kind="environment", continuity_id=ctx.continuity_id, parent=rid,
                  geometry=Plane(), material=Material(pattern=Checker(colors=("#d0d0d0", "#a0a0a0"), size=1.0)))]
    return TemplateResult(nodes=nodes, sky=SKIES["day"],
                          lights=[Light(id="key", direction=(-0.5, -1.0, -0.3), intensity=1.0)])


def sprite_character(params: dict[str, Any], ctx: TemplateContext) -> TemplateResult:
    """Small stylised character rig built from primitives; look comes from Character.appearance."""
    a = {"body": "#8a5cc2", "head": "#f2d3b3", "hat": "#3a2a6b", "eyes": "#fff6c0", "lantern": "#ffcf66",
         "height": 0.9, **params.get("appearance", {})}
    s = float(a["height"]) / 0.9
    rid, cid = ctx.entity_id, ctx.continuity_id
    start = tuple(params.get("start", (0.0, 0.0, 0.0)))
    m = lambda col, **k: Material(base_color=col, **k)  # noqa: E731
    nodes = [
        Node(id=rid, name="character", kind="character", continuity_id=cid, geometry=Empty(),
             transform=Transform(translation=start), tags=["grounded"]),
        Node(id=f"{rid}/body", kind="character", continuity_id=cid, parent=rid,
             geometry=Sphere(radius=0.28 * s), transform=Transform(translation=(0, 0.3 * s, 0)), material=m(a["body"])),
        Node(id=f"{rid}/head", kind="character", continuity_id=cid, parent=rid,
             geometry=Sphere(radius=0.18 * s), transform=Transform(translation=(0, 0.68 * s, 0)), material=m(a["head"])),
        Node(id=f"{rid}/hat_brim", kind="character", continuity_id=cid, parent=rid,
             geometry=Cylinder(radius=0.22 * s, height=0.03 * s), transform=Transform(translation=(0, 0.8 * s, 0)),
             material=m(a["hat"])),
        Node(id=f"{rid}/hat_top", kind="character", continuity_id=cid, parent=rid,
             geometry=Cylinder(radius=0.11 * s, height=0.2 * s), transform=Transform(translation=(0, 0.83 * s, 0)),
             material=m(a["hat"])),
        Node(id=f"{rid}/eye_l", kind="character", continuity_id=cid, parent=rid, cast_shadows=False,
             geometry=Sphere(radius=0.03 * s), transform=Transform(translation=(-0.06 * s, 0.7 * s, 0.16 * s)),
             material=m(a["eyes"], emissive=a["eyes"], emissive_strength=1.2)),
        Node(id=f"{rid}/eye_r", kind="character", continuity_id=cid, parent=rid, cast_shadows=False,
             geometry=Sphere(radius=0.03 * s), transform=Transform(translation=(0.06 * s, 0.7 * s, 0.16 * s)),
             material=m(a["eyes"], emissive=a["eyes"], emissive_strength=1.2)),
        Node(id=f"{rid}/lantern", kind="character", continuity_id=cid, parent=rid, cast_shadows=False,
             geometry=Sphere(radius=0.07 * s), transform=Transform(translation=(0.32 * s, 0.35 * s, 0.1 * s)),
             material=m(a["lantern"], emissive=a["lantern"], emissive_strength=2.5)),
    ]
    return TemplateResult(nodes=nodes, audio_anchor=(0.0, 0.68 * s, 0.0))


def fireflies(params: dict[str, Any], ctx: TemplateContext) -> TemplateResult:
    rid, cid = ctx.entity_id, ctx.continuity_id
    rng = _rng(ctx, "fireflies")
    n = int(params.get("count", 10))
    area = float(params.get("radius", 3.0))
    col = params.get("color", "#d9ff7a")
    nodes = [Node(id=rid, kind="effect", continuity_id=cid, geometry=Empty())]
    anims = []
    for i in range(n):
        fid = f"{rid}/fly{i:02d}"
        p0 = (rng.uniform(-area, area), rng.uniform(0.4, 1.8), rng.uniform(-area, area))
        nodes.append(Node(id=fid, kind="effect", continuity_id=cid, parent=rid, cast_shadows=False,
                          geometry=Sphere(radius=0.035), transform=Transform(translation=p0),
                          material=Material(base_color=col, emissive=col, emissive_strength=3.0)))
        keys, steps = [], 6
        for k in range(steps + 1):
            t = ctx.duration_s * k / steps
            keys.append(Keyframe(t=t, value=[p0[0] + 0.5 * math.sin(k + i), p0[1] + 0.25 * math.sin(2.1 * k + i),
                                             p0[2] + 0.5 * math.cos(1.3 * k + i)]))
        anims.append(AnimationChannel(target=fid, path="translation", interpolation="smooth", keyframes=keys))
    return TemplateResult(nodes=nodes, animations=anims)


# --------------------------------------------------------------------------- generators
def walk_path(target: str, params: dict[str, Any], ctx: TemplateContext) -> list[AnimationChannel]:
    pts = np.asarray(params["points"], float)  # [[x, z], ...]
    t0 = float(params.get("start_s", 0.0))
    t1 = float(params.get("end_s", ctx.duration_s))
    bob = float(params.get("bob", 0.04))
    steps_per_s = float(params.get("steps_per_s", 2.0))
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    cum = np.concatenate([[0], np.cumsum(seg)])
    n = max(2, int((t1 - t0) * steps_per_s * 2) + 1)
    pos, rot = [], []
    for k in range(n):
        u = k / (n - 1)
        d = u * cum[-1]
        i = min(int(np.searchsorted(cum, d, side="right")) - 1, len(seg) - 1)
        f = (d - cum[i]) / seg[i] if seg[i] else 0.0
        x, z = pts[i] + f * (pts[i + 1] - pts[i])
        t = t0 + u * (t1 - t0)
        y = bob * abs(math.sin(math.pi * steps_per_s * (t - t0)))
        pos.append(Keyframe(t=round(t, 4), value=[float(x), y, float(z)]))
        dx, dz = pts[i + 1] - pts[i]
        rot.append(Keyframe(t=round(t, 4), value=[0.0, math.degrees(math.atan2(dx, dz)), 0.0]))
    return [AnimationChannel(target=target, path="translation", keyframes=pos),
            AnimationChannel(target=target, path="rotation_deg", interpolation="step", keyframes=rot)]


def hover(target: str, params: dict[str, Any], ctx: TemplateContext) -> list[AnimationChannel]:
    base = params.get("base", [0, 1, 0])
    amp, period = float(params.get("amplitude", 0.1)), float(params.get("period_s", 2.0))
    n = max(2, int(ctx.duration_s / period * 8) + 1)
    keys = [Keyframe(t=ctx.duration_s * k / (n - 1), value=[base[0], base[1] + amp * math.sin(
        2 * math.pi * (ctx.duration_s * k / (n - 1)) / period), base[2]]) for k in range(n)]
    return [AnimationChannel(target=target, path="translation", interpolation="smooth", keyframes=keys)]


# --------------------------------------------------------------------------- validators
def characters_grounded(spec: SceneSpec, prod: Production) -> list[QualityIssue]:
    issues = []
    grounded = {n.id for n in spec.nodes if "grounded" in n.tags}
    for ch in spec.animations:
        if ch.target in grounded and ch.path == "translation":
            low = min(k.value[1] for k in ch.keyframes)
            if low < -0.01:
                issues.append(QualityIssue(severity="error", code="generic.character_below_ground", subject=ch.target,
                                           message=f"character sinks below ground (y={low:.2f})"))
    return issues


class GenericPlugin(BasePlugin):
    id = "generic"
    version = "0.1.0"
    description = "Domain-neutral environments, characters, effects and motion (procedural, licence-free)."

    def templates(self):
        return {"forest_clearing": forest_clearing, "studio_stage": studio_stage,
                "sprite_character": sprite_character, "fireflies": fireflies}

    def generators(self):
        return {"walk_path": walk_path, "hover": hover}

    def validators(self):
        return [characters_grounded]

    def narrative_rules(self):
        return ["Narration pace at most 2.6 words per second.",
                "Open each scene with an establishing shot before close-ups."]

    def presets(self):
        return [ProductionPreset("short_film_vr", "Short fiction for VR headsets", ["flat_2d", "vr180", "interactive"]),
                ProductionPreset("educational_flat", "Classroom explainer", ["flat_2d"], mode="procedural")]


plugin = GenericPlugin()
