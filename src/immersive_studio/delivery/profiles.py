"""Delivery profiles: how a delivery format maps onto projection, eyes and packing.

Pre-rendered formats share one render path (projection x eyes). INTERACTIVE is a
separate runtime pipeline (see ``delivery.interactive``) that reuses the same
USS scenes and assets but ships a real-time package instead of frames.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ..core.model import DeliveryFormat


@dataclass(frozen=True)
class DeliveryProfile:
    format: DeliveryFormat
    projection: str
    eyes: tuple[int, ...]  # (0,) mono, (-1, 1) stereo
    packing: Literal["mono", "sbs", "tb"]
    eye_width: int
    eye_height: int
    container: str = "mp4"
    codec: str = "libx264"
    prerendered: bool = True
    metadata: dict = field(default_factory=dict)
    notes: str = ""


# Preview resolutions (P0). Production resolutions live in the roadmap/config, not in the Core.
PROFILES: dict[DeliveryFormat, DeliveryProfile] = {
    DeliveryFormat.FLAT_2D: DeliveryProfile(DeliveryFormat.FLAT_2D, "perspective", (0,), "mono", 480, 270),
    DeliveryFormat.STEREO_3D: DeliveryProfile(
        DeliveryFormat.STEREO_3D, "perspective", (-1, 1), "sbs", 480, 270,
        metadata={"stereo_mode": "left_right"}),
    DeliveryFormat.VR180: DeliveryProfile(
        DeliveryFormat.VR180, "equirect180", (-1, 1), "sbs", 360, 360,
        metadata={"projection": "equirectangular", "fov": 180, "stereo_mode": "left_right"},
        notes="Spherical metadata (Google spatial-media v2) injected in P1; sidecar JSON in P0."),
    DeliveryFormat.VR360: DeliveryProfile(
        DeliveryFormat.VR360, "equirect360", (-1, 1), "tb", 640, 320,
        metadata={"projection": "equirectangular", "fov": 360, "stereo_mode": "top_bottom", "ods": True}),
    DeliveryFormat.FULLDOME: DeliveryProfile(
        DeliveryFormat.FULLDOME, "fisheye180", (0,), "mono", 512, 512,
        metadata={"projection": "domemaster", "fov": 180}),
    DeliveryFormat.SPATIAL_VIDEO: DeliveryProfile(
        DeliveryFormat.SPATIAL_VIDEO, "perspective", (-1, 1), "sbs", 480, 270,
        metadata={"target_container": "MV-HEVC", "stereo_mode": "left_right"},
        notes="P0 ships an SBS master + metadata; MV-HEVC packaging requires an Apple toolchain (P2)."),
    DeliveryFormat.INTERACTIVE: DeliveryProfile(
        DeliveryFormat.INTERACTIVE, "realtime", (), "mono", 0, 0, container="gltf", codec="",
        prerendered=False, metadata={"runtime": "webxr/openxr", "first_device": "meta_quest"}),
}


def profile(fmt: DeliveryFormat, scale: float = 1.0) -> DeliveryProfile:
    p = PROFILES[fmt]
    if scale == 1.0 or not p.prerendered:
        return p
    from dataclasses import replace
    w = max(16, int(p.eye_width * scale) // 2 * 2)
    h = max(16, int(p.eye_height * scale) // 2 * 2)
    return replace(p, eye_width=w, eye_height=h)
