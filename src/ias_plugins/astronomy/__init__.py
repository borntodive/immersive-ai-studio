"""Astronomy domain plugin: scientifically grounded celestial scenes.

Contributes reference sources and claims, procedural planetary-system templates
built from reference data, orbital motion, and validators that check the
compiled USS against the reference (dimensions, oblateness, rings, tilt, units,
scale disclosure). It uses only the public plugin contract and generic USS
primitives/patterns; the Core knows nothing about planets.
"""
from __future__ import annotations

import math
from typing import Any

from immersive_studio.core.model import Production, QualityIssue
from immersive_studio.core.plugins import BasePlugin, ProductionPreset, TemplateContext, TemplateResult
from immersive_studio.core.uss import (Annulus, AnimationChannel, Empty, Keyframe, LatitudeBands, Light, Material,
                                       Node, RadialBand, RadialBands, SceneSpec, Sphere, TextureMap, Transform)

from .data import BODIES, CLAIMS, SKY, SOURCES, TEXTURES

TOL = 0.005  # 0.5 % relative tolerance against reference values


def planetary_system(params: dict[str, Any], ctx: TemplateContext) -> TemplateResult:
    key = params.get("body", "saturn")
    if key not in BODIES:
        raise ValueError(f"astronomy: unknown body {key!r}")
    b = BODIES[key]
    rid, cid = ctx.entity_id, ctx.continuity_id
    scale = float(params.get("scale", 1.0))  # !=1 is artistic license and must be disclosed
    req = b["equatorial_radius_km"]
    nodes = [
        Node(id=rid, name=f"{key} system", kind="environment", continuity_id=cid, geometry=Empty()),
        Node(id=f"{rid}/{key}", name=key, kind="subject", continuity_id=cid, parent=rid, geometry=Empty(),
             transform=Transform(rotation_deg=(0.0, 0.0, b["obliquity_deg"]), scale=scale)),
        Node(id=f"{rid}/{key}/globe", name=f"{key} globe", kind="subject", continuity_id=cid, parent=f"{rid}/{key}",
             geometry=Sphere(radius=req, flattening=b["flattening"]),
             material=Material(base_color=b["bands"][0], roughness=0.9,
                               pattern=LatitudeBands(colors=b["bands"], frequency=7.0, turbulence=0.6))),
    ]
    if params.get("include_rings", True) and b.get("rings"):
        inner, outer = b["rings"][0][1], b["rings"][-1][2]
        bands = [RadialBand(r0=r0, r1=r1, color=col, opacity=op) for _, r0, r1, col, op in b["rings"]]
        nodes.append(Node(id=f"{rid}/{key}/rings", name=f"{key} rings", kind="subject", continuity_id=cid,
                          parent=f"{rid}/{key}", geometry=Annulus(inner_radius=inner, outer_radius=outer),
                          material=Material(base_color="#cbb991", roughness=1.0, pattern=RadialBands(bands=bands))))
    # reference imagery (licensed, tracked); procedural patterns stay as the fallback look
    assets = []
    tex = TEXTURES.get(key) if params.get("reference_textures", True) else None
    if tex:
        res = str(params.get("texture_resolution", "2k"))
        globe = tex["globe"].get(res) or tex["globe"]["2k"]
        nodes[2].material.texture = TextureMap(asset_id=globe.id, mapping="equirect")
        assets.append(globe)
        if len(nodes) > 3 and "rings" in tex:
            r0, r1 = tex["rings_extent_km"]
            nodes[3].material.texture = TextureMap(asset_id=tex["rings"].id, mapping="radial", r0=r0, r1=r1)
            assets.append(tex["rings"])
    anims = []
    for mname in params.get("moons", []):
        m = b["moons"][mname]
        phase = math.radians(float(params.get("moon_phase_deg", {}).get(mname, 40.0)))
        mid = f"{rid}/{key}/{mname}"
        pos = (m["a_km"] * math.cos(phase), 0.0, m["a_km"] * math.sin(phase))
        nodes.append(Node(id=mid, name=mname, kind="subject", continuity_id=cid, parent=f"{rid}/{key}",
                          geometry=Sphere(radius=m["radius_km"]), transform=Transform(translation=pos),
                          material=Material(base_color=m["color"])))
        mtex = TEXTURES.get(mname) if params.get("reference_textures", True) else None
        if mtex:
            nodes[-1].material.texture = TextureMap(asset_id=mtex["globe"]["2k"].id, mapping="equirect")
            assets.append(mtex["globe"]["2k"])
        anims += orbit(mid, {"a_km": m["a_km"], "period_d": m["period_d"], "phase_deg": math.degrees(phase),
                             "time_scale": params.get("time_scale", 20000.0)}, ctx)
    az, el = math.radians(params.get("sun_azimuth_deg", -60.0)), math.radians(params.get("sun_elevation_deg", 12.0))
    sun_dir = (-math.cos(el) * math.sin(az), -math.sin(el), -math.cos(el) * math.cos(az))
    extent = b["rings"][-1][2] if b.get("rings") else req
    ext = {"astronomy": {"bodies": {f"{rid}/{key}/globe": key},
                         "rings": {f"{rid}/{key}/rings": key} if params.get("include_rings", True) else {},
                         "tilt_nodes": {f"{rid}/{key}": key},
                         "scale": scale,
                         "scale_disclosure": params.get("scale_disclosure", "")}}
    sky = {"type": "starfield", "zenith": "#000000", "horizon": "#020308", "ambient": 0.02, "star_density": 0.0018}
    if params.get("reference_sky", params.get("reference_textures", True)):
        sky.update(texture=TextureMap(asset_id=SKY.id, mapping="equirect"),
                   texture_strength=float(params.get("sky_strength", 0.35)))
        assets.append(SKY)
    return TemplateResult(
        nodes=nodes, animations=anims, external_assets=assets,
        lights=[Light(id="sun", direction=sun_dir, intensity=float(params.get("exposure", 1.5)), color="#fff4e0")],
        sky=sky,
        units="km", meters_per_unit=1000.0, extensions=ext,
        claim_ids=[c.id for c in CLAIMS if c.id.startswith(key)],
        source_ids=[s.id for s in SOURCES],
        suggested_camera={"fov_deg": 40.0, "ipd": extent / 45.0,
                          "ipd_note": "hyperstereo: interaxial scaled to the subject for perceptible depth"},
    )


def orbit(target: str, params: dict[str, Any], ctx: TemplateContext) -> list[AnimationChannel]:
    a = float(params["a_km"])
    w = 2 * math.pi / (float(params["period_d"]) * 86400.0) * float(params.get("time_scale", 1.0))
    ph = math.radians(float(params.get("phase_deg", 0.0)))
    n = 24
    keys = []
    for k in range(n + 1):
        t = ctx.duration_s * k / n
        keys.append(Keyframe(t=t, value=[a * math.cos(ph + w * t), 0.0, a * math.sin(ph + w * t)]))
    return [AnimationChannel(target=target, path="translation", keyframes=keys)]


# --------------------------------------------------------------------------- validators
def _rel(a: float, b: float) -> float:
    return abs(a - b) / abs(b)


def reference_fidelity(spec: SceneSpec, prod: Production) -> list[QualityIssue]:
    ext = spec.extensions.get("astronomy")
    if not ext:
        return []
    issues = []
    if spec.units != "km":
        issues.append(QualityIssue(severity="error", code="astronomy.units", subject=spec.id,
                                   message=f"celestial scenes must use km units (got {spec.units})"))
    for nid, key in ext.get("bodies", {}).items():
        b, g = BODIES[key], spec.node(nid).geometry
        if _rel(g.radius, b["equatorial_radius_km"]) > TOL:
            issues.append(QualityIssue(severity="error", code="astronomy.radius", subject=nid,
                                       message=f"radius {g.radius:.0f} km vs reference {b['equatorial_radius_km']:.0f}"))
        if abs(g.flattening - b["flattening"]) > TOL:
            issues.append(QualityIssue(severity="error", code="astronomy.flattening", subject=nid,
                                       message=f"flattening {g.flattening:.4f} vs reference {b['flattening']:.4f}"))
    for nid, key in ext.get("rings", {}).items():
        b, g = BODIES[key], spec.node(nid).geometry
        ref_in, ref_out = b["rings"][0][1], b["rings"][-1][2]
        if _rel(g.inner_radius, ref_in) > TOL or _rel(g.outer_radius, ref_out) > TOL:
            issues.append(QualityIssue(severity="error", code="astronomy.rings", subject=nid,
                                       message=f"rings {g.inner_radius:.0f}-{g.outer_radius:.0f} km vs reference "
                                               f"{ref_in:.0f}-{ref_out:.0f}"))
        if g.inner_radius <= BODIES[key]["equatorial_radius_km"]:
            issues.append(QualityIssue(severity="error", code="astronomy.rings_inside_body", subject=nid,
                                       message="ring inner edge lies inside the planet"))
    for nid, key in ext.get("tilt_nodes", {}).items():
        tilt = spec.node(nid).transform.rotation_deg[2]
        if abs(tilt - BODIES[key]["obliquity_deg"]) > 0.05:
            issues.append(QualityIssue(severity="error", code="astronomy.obliquity", subject=nid,
                                       message=f"axial tilt {tilt:.2f} deg vs reference {BODIES[key]['obliquity_deg']}"))
    if abs(ext.get("scale", 1.0) - 1.0) > 1e-9 and not ext.get("scale_disclosure"):
        issues.append(QualityIssue(severity="error", code="astronomy.undisclosed_scale", subject=spec.id,
                                   message="objects are rescaled without a scale_disclosure note"))
    return issues


class AstronomyPlugin(BasePlugin):
    id = "astronomy"
    version = "0.1.0"
    description = "Celestial bodies from reference data with sourced claims and fidelity validators."

    def sources(self):
        return list(SOURCES)

    def claims(self):
        return list(CLAIMS)

    def templates(self):
        return {"planetary_system": planetary_system}

    def generators(self):
        return {"orbit": orbit}

    def validators(self):
        return [reference_fidelity]

    def narrative_rules(self):
        return ["Every numeric statement must cite a FactualClaim backed by a ReferenceSource.",
                "Disclose any time-lapse or scale exaggeration on screen or in narration."]

    def reference_assets(self):
        out = []
        for tex in TEXTURES.values():
            out += list(tex["globe"].values()) + ([tex["rings"]] if "rings" in tex else [])
        return out + [SKY]

    def presets(self):
        return [ProductionPreset("planetarium_fulldome", "Fulldome planetarium show", ["fulldome", "flat_2d"]),
                ProductionPreset("vr_documentary", "Stereo VR documentary", ["vr360", "vr180", "flat_2d"])]


plugin = AstronomyPlugin()
