"""Render quality profiles: from fast CPU previews to cinematic path-traced frames.

A profile chooses the backend family, resolution multiplier (applied to the
delivery profile's preview size), sampling and film features. ``cinematic``
requires an approved production (spending gate) and normally runs on an
on-demand GPU backend (RunPod) rather than locally.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class QualityProfile:
    id: str
    backend: str  # preview_raycast | blender (local or remote GPU via "runpod")
    resolution_scale: float  # x delivery preview size (480x270 flat -> 1920x1080 at 4.0)
    supersample: int = 1  # preview ray-caster only
    samples: int = 0  # path-tracing samples (Cycles)
    denoise: bool = False
    motion_blur: bool = False
    adaptive_threshold: float = 0.01
    max_bounces: int = 8
    crf: int = 20  # encoder quality
    requires_approval: bool = False

    def blender_settings(self) -> dict:
        return asdict(self)


PROFILES: dict[str, QualityProfile] = {
    "preview": QualityProfile("preview", "preview_raycast", 1.0, supersample=2, crf=23),
    "draft": QualityProfile("draft", "blender", 2.0, samples=32, denoise=True, motion_blur=True, max_bounces=4,
                           crf=18),
    "cinematic": QualityProfile("cinematic", "blender", 4.0, samples=512, denoise=True, motion_blur=True,
                                adaptive_threshold=0.005, max_bounces=12, crf=16, requires_approval=True),
}


def quality(name: str) -> QualityProfile:
    try:
        return PROFILES[name]
    except KeyError:
        raise ValueError(f"unknown quality {name!r}; choose from {sorted(PROFILES)}") from None
