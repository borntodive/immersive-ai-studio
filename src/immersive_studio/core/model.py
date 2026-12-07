"""Universal production data model.

`Production` (not `Documentary`) is the central entity. Every entity here is
domain-agnostic: domain knowledge (astronomy, history, ...) arrives only through
plugins, which populate these structures, never extend them with domain types.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str = ""
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------- enums
class ProductionMode(str, Enum):
    GENERATIVE = "generative"
    PROCEDURAL = "procedural"
    ASSET_BASED = "asset_based"
    HYBRID = "hybrid"  # strategic target


class ApprovalState(str, Enum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class DeliveryFormat(str, Enum):
    FLAT_2D = "flat_2d"
    STEREO_3D = "stereo_3d"  # stereoscopic cinema (side-by-side master)
    VR180 = "vr180"
    VR360 = "vr360"
    FULLDOME = "fulldome"
    SPATIAL_VIDEO = "spatial_video"
    INTERACTIVE = "interactive"  # real-time runtime package (Quest, WebXR, ...)


# --------------------------------------------------------------------------- production
class ProductionType(Entity):
    """Documentary, film, short, animation, education, historical reconstruction, ..."""
    requires_factual_sources: bool = False
    default_mode: ProductionMode = ProductionMode.HYBRID


class StyleProfile(Entity):
    palette: list[str] = Field(default_factory=list)  # hex colours
    look: str = ""  # free-form art direction text
    seed: int = 0  # reproducibility for generative providers
    reference_assets: list[str] = Field(default_factory=list)


class ContinuityProfile(Entity):
    """Which continuity dimensions must be enforced for a production."""
    character_identity: bool = True
    environment_consistency: bool = True
    prop_continuity: bool = True
    lighting_continuity: bool = True
    voice_consistency: bool = True
    style_persistence: bool = True
    temporal_continuity: bool = True
    spatial_continuity: bool = True
    stereo_consistency: bool = True
    frame_coherence: bool = True
    lighting_tolerance: float = 0.15  # relative intensity drift allowed between shots


class ReferenceSource(Entity):
    title: str
    url: str = ""
    publisher: str = ""
    accessed: str = ""  # ISO date
    license: str = ""


class FactualClaim(Entity):
    statement: str
    source_ids: list[str] = Field(default_factory=list)
    value: float | None = None
    unit: str = ""
    verified: bool = False


class AssetLicense(Entity):
    spdx: str = "LicenseRef-Generated"  # e.g. CC0-1.0, CC-BY-4.0
    attribution: str = ""
    commercial_use: bool = True
    source_url: str = ""


class Asset(Entity):
    kind: Literal["mesh", "texture", "image", "video", "audio", "scene", "splat", "other"]
    uri: str = ""
    sha256: str = ""
    license: AssetLicense = Field(default_factory=lambda: AssetLicense(id="lic-generated"))
    provider: str = ""  # which provider/plugin produced it
    version: int = 1
    approval: ApprovalState = ApprovalState.DRAFT


class Character(Entity):
    continuity_id: str  # stable identity across scenes/shots
    description: str = ""
    appearance: dict[str, Any] = Field(default_factory=dict)  # canonical look
    voice_id: str = ""
    template: str = ""  # plugin template that builds the canonical rig/look
    params: dict[str, Any] = Field(default_factory=dict)
    asset_ids: list[str] = Field(default_factory=list)


class Environment(Entity):
    continuity_id: str
    description: str = ""
    template: str = ""  # plugin template id, e.g. "generic.forest_clearing"
    params: dict[str, Any] = Field(default_factory=dict)


class Prop(Entity):
    continuity_id: str
    description: str = ""
    template: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class Camera(Entity):
    fov_deg: float = 60.0
    ipd_m: float = 0.064


class CameraKeyframe(BaseModel):
    t: float
    position: tuple[float, float, float]
    target: tuple[float, float, float]


class CameraPath(Entity):
    camera_id: str
    keyframes: list[CameraKeyframe]


class Lighting(Entity):
    key_direction: tuple[float, float, float] = (-1.0, -1.0, -0.5)
    key_intensity: float = 1.0
    key_color: str = "#ffffff"
    ambient: float = 0.08


class Animation(Entity):
    target: str  # character / prop id
    generator: str = ""  # plugin generator id
    params: dict[str, Any] = Field(default_factory=dict)


class Dialogue(Entity):
    character_id: str
    text: str
    start_s: float = 0.0


class Narration(Entity):
    text: str
    voice_id: str = "narrator"
    start_s: float = 0.0
    claim_ids: list[str] = Field(default_factory=list)


class AudioTrack(Entity):
    role: Literal["narration", "dialogue", "music", "sfx", "ambience"]
    asset_id: str = ""
    spatial: bool = False


class Shot(Entity):
    duration_s: float
    camera_path: CameraPath | None = None
    description: str = ""
    approval: ApprovalState = ApprovalState.DRAFT


class Scene(Entity):
    description: str = ""
    environment_id: str
    character_ids: list[str] = Field(default_factory=list)
    prop_ids: list[str] = Field(default_factory=list)
    lighting: Lighting = Field(default_factory=lambda: Lighting(id="light-default"))
    animations: list[Animation] = Field(default_factory=list)
    narration: list[Narration] = Field(default_factory=list)
    dialogue: list[Dialogue] = Field(default_factory=list)
    shots: list[Shot] = Field(default_factory=list)
    uss_ref: str = ""  # path of the compiled Universal Scene Specification document


class Sequence(Entity):
    scenes: list[Scene] = Field(default_factory=list)


class Episode(Entity):
    sequences: list[Sequence] = Field(default_factory=list)


class DomainPlugin(Entity):
    """Registry record of a plugin used by a production (not the plugin code)."""
    version: str = "0.0.0"
    required: bool = True


class Production(Entity):
    project_id: str
    production_type: ProductionType
    mode: ProductionMode = ProductionMode.HYBRID
    plugins: list[DomainPlugin] = Field(default_factory=list)
    style: StyleProfile = Field(default_factory=lambda: StyleProfile(id="style-default"))
    continuity: ContinuityProfile = Field(default_factory=lambda: ContinuityProfile(id="cont-default"))
    episodes: list[Episode] = Field(default_factory=list)
    characters: list[Character] = Field(default_factory=list)
    environments: list[Environment] = Field(default_factory=list)
    props: list[Prop] = Field(default_factory=list)
    sources: list[ReferenceSource] = Field(default_factory=list)
    claims: list[FactualClaim] = Field(default_factory=list)
    audio_tracks: list[AudioTrack] = Field(default_factory=list)
    deliveries: list[DeliveryFormat] = Field(default_factory=lambda: [DeliveryFormat.FLAT_2D])
    budget_eur: float = 10.0
    fps: int = 24
    approval: ApprovalState = ApprovalState.DRAFT
    version: int = 1

    # helpers ---------------------------------------------------------------
    def iter_scenes(self):
        for ep in self.episodes:
            for seq in ep.sequences:
                yield from seq.scenes

    def character(self, cid: str) -> Character:
        return next(c for c in self.characters if c.id == cid)

    def environment(self, eid: str) -> Environment:
        return next(e for e in self.environments if e.id == eid)

    def prop(self, pid: str) -> Prop:
        return next(p for p in self.props if p.id == pid)


class Project(Entity):
    owner: str = ""
    productions: list[str] = Field(default_factory=list)  # production ids
    created_at: datetime = Field(default_factory=_now)


# --------------------------------------------------------------------------- execution records
class RenderJob(Entity):
    run_id: str
    scene_id: str
    shot_id: str
    delivery: DeliveryFormat
    backend: str = "preview_raycast"
    width: int = 320
    height: int = 180
    frame_start: int = 0
    frame_end: int = 0
    status: Literal["queued", "running", "done", "failed"] = "queued"
    output_dir: str = ""
    error: str = ""


class Export(Entity):
    run_id: str
    delivery: DeliveryFormat
    uri: str
    sha256: str = ""
    sidecar: dict[str, Any] = Field(default_factory=dict)


class QualityIssue(BaseModel):
    severity: Literal["info", "warning", "error"]
    code: str
    message: str
    origin: str = "core"  # core or plugin id
    subject: str = ""


class QualityReport(Entity):
    run_id: str
    issues: list[QualityIssue] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)


class CostRecord(Entity):
    run_id: str
    production_id: str
    provider: str
    capability: str
    estimated_eur: float
    actual_eur: float = 0.0
    status: Literal["reserved", "committed", "released", "denied"] = "reserved"
    created_at: datetime = Field(default_factory=_now)
