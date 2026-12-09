"""Universal Scene Specification (USS).

USS is the versioned, engine-independent intermediate representation between the
production layer (screenplay, storyboard, plugins) and the rendering / delivery
layers. Design decisions (see docs/adr/0003-universal-scene-specification.md):

* USS is a *production-level* description (what is in the shot, how it moves,
  which continuity identity each object carries, provenance of facts and
  assets). It does **not** reinvent geometry or material interchange.
* Geometry is either an analytic primitive (sphere, annulus, plane, cylinder:
  enough for procedural P0 scenes and mapped 1:1 onto UsdGeom prims) or an
  external asset reference in glTF 2.0 / OpenUSD.
* The schema is published as JSON Schema (``schemas/uss-<version>.schema.json``)
  so non-Python tools (Blender add-on, Unreal importer, WebXR runtime) can
  validate documents.
* Exporters to OpenUSD (``.usda``) and glTF 2.0 live in ``uss_export``.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

USS_VERSION = "0.1.0"
Vec3 = tuple[float, float, float]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- geometry
class Sphere(_M):
    type: Literal["sphere"] = "sphere"
    radius: float = Field(gt=0)
    flattening: float = Field(default=0.0, ge=0, lt=1)  # oblate spheroid (polar squash)


class Annulus(_M):
    """Flat ring in the local XZ plane (normal +Y)."""
    type: Literal["annulus"] = "annulus"
    inner_radius: float = Field(ge=0)
    outer_radius: float = Field(gt=0)

    @model_validator(mode="after")
    def _check(self):
        if self.inner_radius >= self.outer_radius:
            raise ValueError("annulus inner_radius must be < outer_radius")
        return self


class Plane(_M):
    """Infinite ground plane y = 0 in local space."""
    type: Literal["plane"] = "plane"


class Cylinder(_M):
    """Capped cylinder along local +Y, base at y = 0."""
    type: Literal["cylinder"] = "cylinder"
    radius: float = Field(gt=0)
    height: float = Field(gt=0)


class Empty(_M):
    """Transform-only group (maps to UsdGeom Xform / glTF node without mesh)."""
    type: Literal["empty"] = "empty"


class AssetRef(_M):
    type: Literal["asset"] = "asset"
    uri: str  # relative to production asset root; validated against traversal
    format: Literal["gltf", "glb", "usd", "usda", "usdz", "splat", "ply"]
    bounds_radius: float = 1.0  # proxy sphere for preview renderers

    @model_validator(mode="after")
    def _safe_uri(self):
        if self.uri.startswith(("/", "\\")) or ".." in self.uri.replace("\\", "/").split("/"):
            raise ValueError("asset uri must be relative and must not traverse upward")
        return self


Geometry = Annotated[Union[Sphere, Annulus, Plane, Cylinder, Empty, AssetRef], Field(discriminator="type")]


# --------------------------------------------------------------------------- materials
class LatitudeBands(_M):
    """Generic banded pattern by latitude (planets, striped objects, ...)."""
    type: Literal["latitude_bands"] = "latitude_bands"
    colors: list[str] = Field(min_length=2)
    frequency: float = 6.0
    turbulence: float = 0.0


class RadialBand(_M):
    r0: float
    r1: float
    color: str
    opacity: float = Field(ge=0, le=1)


class RadialBands(_M):
    """Generic radial pattern for annuli (rings, discs, targets, ...)."""
    type: Literal["radial_bands"] = "radial_bands"
    bands: list[RadialBand] = Field(min_length=1)


class Checker(_M):
    type: Literal["checker"] = "checker"
    colors: tuple[str, str]
    size: float = 1.0


class Noise(_M):
    type: Literal["noise"] = "noise"
    colors: tuple[str, str]
    scale: float = 1.0


Pattern = Annotated[Union[LatitudeBands, RadialBands, Checker, Noise], Field(discriminator="type")]


class TextureMap(_M):
    """Image texture bound to a material (resolved by the pipeline from an external asset).

    ``equirect``: longitude/latitude map on a sphere (u = longitude, v = latitude).
    ``radial``: horizontal strip mapped from radius r0 (left) to r1 (right) on an annulus,
    alpha channel = opacity.
    """
    asset_id: str
    mapping: Literal["equirect", "radial"]
    r0: float = 0.0
    r1: float = 1.0
    sha256: str = ""  # content hash of the image actually used (filled by the pipeline)


class Material(_M):
    base_color: str = "#bbbbbb"
    emissive: str = "#000000"
    emissive_strength: float = 0.0
    roughness: float = 0.8
    opacity: float = Field(default=1.0, ge=0, le=1)
    pattern: Pattern | None = None
    texture_asset: str = ""  # optional generated/acquired texture (asset id)
    texture: TextureMap | None = None  # overrides pattern colours (and alpha for radial maps)


# --------------------------------------------------------------------------- nodes
class Transform(_M):
    translation: Vec3 = (0.0, 0.0, 0.0)
    rotation_deg: Vec3 = (0.0, 0.0, 0.0)  # XYZ euler, applied X then Y then Z
    scale: float = 1.0


class Node(_M):
    id: str
    name: str = ""
    kind: Literal["environment", "character", "prop", "effect", "subject"] = "prop"
    continuity_id: str = ""  # identity across shots/scenes (characters, props, envs)
    parent: str | None = None
    geometry: Geometry
    material: Material = Field(default_factory=Material)
    transform: Transform = Field(default_factory=Transform)
    visible: bool = True
    cast_shadows: bool = True
    tags: list[str] = Field(default_factory=list)


class Light(_M):
    id: str
    type: Literal["directional", "point"] = "directional"
    color: str = "#ffffff"
    intensity: float = 1.0
    direction: Vec3 = (-1.0, -1.0, -0.5)  # directional: direction the light travels
    position: Vec3 = (0.0, 10.0, 0.0)


class Sky(_M):
    type: Literal["color", "gradient", "starfield"] = "gradient"
    zenith: str = "#203060"
    horizon: str = "#8090b0"
    star_density: float = 0.0015
    ambient: float = 0.08
    # optional equirect background image (resolved by the pipeline from a licensed external asset);
    # when bound it replaces the procedural gradient/stars. Viewed from inside, as Blender's
    # environment texture: v = latitude, u = longitude running opposite to sphere textures.
    texture: TextureMap | None = None
    texture_strength: float = Field(default=1.0, ge=0.0)


class Keyframe(_M):
    t: float = Field(ge=0)
    value: list[float]


class AnimationChannel(_M):
    target: str  # node id or camera id
    path: Literal["translation", "rotation_deg", "scale", "camera.position", "camera.target"]
    interpolation: Literal["linear", "step", "smooth"] = "linear"
    keyframes: list[Keyframe] = Field(min_length=1)

    @model_validator(mode="after")
    def _sorted(self):
        ts = [k.t for k in self.keyframes]
        if ts != sorted(ts):
            raise ValueError("keyframes must be sorted by time")
        return self


class CameraSpec(_M):
    id: str
    position: Vec3
    target: Vec3
    up: Vec3 = (0.0, 1.0, 0.0)
    fov_deg: float = Field(default=60.0, gt=1, lt=179)
    ipd: float = 0.064  # interpupillary distance, in scene units


class AudioCue(_M):
    id: str
    role: Literal["narration", "dialogue", "music", "sfx", "ambience"]
    start_s: float = 0.0
    asset: str = ""  # asset id/uri
    text: str = ""
    speaker: str = ""
    position: Vec3 | None = None  # spatial audio anchor


class Provenance(_M):
    templates: list[str] = Field(default_factory=list)  # plugin templates that produced nodes
    source_ids: list[str] = Field(default_factory=list)
    claim_ids: list[str] = Field(default_factory=list)
    generator_seed: int = 0


class SceneSpec(_M):
    uss_version: str = USS_VERSION
    id: str
    name: str = ""
    units: Literal["m", "km", "au", "cm"] = "m"
    meters_per_unit: float = 1.0
    up_axis: Literal["Y"] = "Y"
    duration_s: float = Field(gt=0)
    fps: int = Field(default=24, gt=0, le=240)
    sky: Sky = Field(default_factory=Sky)
    nodes: list[Node] = Field(default_factory=list)
    lights: list[Light] = Field(default_factory=list)
    cameras: list[CameraSpec] = Field(min_length=1)
    active_camera: str = ""
    animations: list[AnimationChannel] = Field(default_factory=list)
    audio: list[AudioCue] = Field(default_factory=list)
    provenance: Provenance = Field(default_factory=Provenance)
    extensions: dict[str, Any] = Field(default_factory=dict)  # namespaced plugin data, e.g. {"astronomy": {...}}

    @model_validator(mode="after")
    def _refs(self):
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate node ids")
        cams = {c.id for c in self.cameras}
        if not self.active_camera:
            self.active_camera = self.cameras[0].id
        if self.active_camera not in cams:
            raise ValueError(f"active_camera {self.active_camera!r} not defined")
        known = set(ids) | cams
        for n in self.nodes:
            if n.parent and n.parent not in ids:
                raise ValueError(f"node {n.id} has unknown parent {n.parent}")
        for ch in self.animations:
            if ch.target not in known:
                raise ValueError(f"animation targets unknown id {ch.target}")
        major = self.uss_version.split(".")[0]
        if major != USS_VERSION.split(".")[0]:
            raise ValueError(f"unsupported USS major version {self.uss_version}")
        return self

    @property
    def frame_count(self) -> int:
        return max(1, round(self.duration_s * self.fps))

    def node(self, nid: str) -> Node:
        return next(n for n in self.nodes if n.id == nid)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, text: str) -> "SceneSpec":
        return cls.model_validate_json(text)


def json_schema() -> dict[str, Any]:
    schema = SceneSpec.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://immersive-ai-studio.local/schemas/uss-{USS_VERSION}.schema.json"
    schema["title"] = f"Universal Scene Specification {USS_VERSION}"
    return schema


def write_json_schema(path) -> None:
    with open(path, "w") as fh:
        json.dump(json_schema(), fh, indent=2)


# --------------------------------------------------------------------------- evaluation helpers
def _ease(u: float) -> float:
    return u * u * (3 - 2 * u)


def sample_channel(ch: AnimationChannel, t: float) -> list[float]:
    ks = ch.keyframes
    if t <= ks[0].t:
        return list(ks[0].value)
    if t >= ks[-1].t:
        return list(ks[-1].value)
    for a, b in zip(ks, ks[1:]):
        if a.t <= t <= b.t:
            if ch.interpolation == "step":
                return list(a.value)
            u = (t - a.t) / (b.t - a.t) if b.t > a.t else 0.0
            if ch.interpolation == "smooth":
                u = _ease(u)
            return [x + (y - x) * u for x, y in zip(a.value, b.value)]
    return list(ks[-1].value)


def evaluate(spec: SceneSpec, t: float) -> SceneSpec:
    """Return a static copy of the scene with all animation channels applied at time t."""
    s = spec.model_copy(deep=True)
    nodes = {n.id: n for n in s.nodes}
    cams = {c.id: c for c in s.cameras}
    for ch in s.animations:
        v = sample_channel(ch, t)
        if ch.path.startswith("camera."):
            cam = cams[ch.target]
            setattr(cam, ch.path.split(".")[1], tuple(v[:3]))
        else:
            n = nodes[ch.target]
            if ch.path == "scale":
                n.transform.scale = v[0]
            else:
                setattr(n.transform, ch.path, tuple(v[:3]))
    return s
