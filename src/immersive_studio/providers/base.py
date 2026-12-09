"""AI Generation Layer: interchangeable provider contracts.

Each capability has a stable request/response contract; concrete providers
(local, self-hosted GPU, commercial API) plug in behind it. The pipeline never
calls a provider directly: it goes through ``ProviderHub.call`` which applies
cost authorization, records provenance and enforces determinism (seed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class Capability(str, Enum):
    LLM = "llm"
    TEXT_TO_IMAGE = "text_to_image"
    IMAGE_TO_VIDEO = "image_to_video"
    TEXT_TO_VIDEO = "text_to_video"
    TEXT_TO_3D = "text_to_3d"
    IMAGE_TO_3D = "image_to_3d"
    PANORAMA = "panorama"
    GAUSSIAN_SPLATTING = "gaussian_splatting"
    TEXTURE = "texture"
    CHARACTER = "character"
    ANIMATION = "animation"
    MOTION = "motion"
    LIP_SYNC = "lip_sync"
    TTS = "tts"
    MUSIC = "music"
    SFX = "sfx"


@dataclass
class ProviderRequest:
    capability: Capability
    prompt: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    seed: int = 0
    out_dir: Path = Path(".")
    # continuity hints: stable identities the output must stay coherent with
    identity: str = ""  # e.g. voice id, character continuity id
    style: dict[str, Any] = field(default_factory=dict)


@dataclass
class ProviderResult:
    outputs: list[Path] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    actual_cost_eur: float = 0.0
    placeholder: bool = False  # True when output is a stand-in (QA flags it)
    license_spdx: str = "LicenseRef-Generated"
    # remote paid work: every remote job billed for this result, ``{"id", "cost_eur", "billed_ms"}``
    # with a globally unique ``id``; the hub settles the reservation with it by remote job id
    billed: list[dict] | None = None


@runtime_checkable
class Provider(Protocol):
    id: str
    capability: Capability
    paid: bool
    local: bool

    def available(self) -> bool: ...
    def estimate_eur(self, req: ProviderRequest) -> float: ...
    def run(self, req: ProviderRequest) -> ProviderResult: ...


class ProviderError(RuntimeError):
    pass
