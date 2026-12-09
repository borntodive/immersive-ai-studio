"""Rendering & Composition layer: backend contract and the shared frame renderer.

Scene representation (USS) is separate from engines: every backend consumes a
SceneSpec. P0 ships the preview ray-caster; Blender and Unreal backends are
adapters with the same contract (Blender generates a bpy script from USS and is
used when a ``blender`` binary is available locally or on an on-demand GPU).
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np
from PIL import Image

from ..core.uss import SceneSpec, evaluate
from .projection import generate_rays
from .quality import PROFILES
from .raycast import PreviewRaycaster, frame_digest

RUNTIME = Path(__file__).with_name("blender_runtime.py")


@runtime_checkable
class RenderBackend(Protocol):
    id: str
    paid: bool

    def available(self) -> bool: ...
    def supports(self, projection: str) -> bool: ...
    def estimate_eur(self, *, width: int, height: int, frames: int, eyes: int, quality: dict) -> float: ...
    def render_frames(self, spec: SceneSpec, *, projection: str, eyes: tuple[int, ...], width: int,
                      height: int, frames: list[int], out_dir: Path, supersample: int = 1,
                      quality: dict | None = None, textures: dict[str, str] | None = None) -> dict: ...


class PreviewBackend:
    id = "preview_raycast"
    paid = False

    def __init__(self):
        self.rc = PreviewRaycaster()

    def available(self) -> bool:
        return True

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360", "equirect180", "fisheye180")

    def render_frame(self, spec: SceneSpec, frame: int, projection: str, eye: int, width: int,
                     height: int, supersample: int = 1, textures: dict[str, str] | None = None) -> np.ndarray:
        """Render one frame; ``supersample`` > 1 renders k*k samples per pixel (ordered-grid AA)."""
        t = frame / spec.fps
        s = evaluate(spec, t)
        cam = next(c for c in s.cameras if c.id == s.active_camera)
        k = max(1, int(supersample))
        rays = generate_rays(cam, width * k, height * k, projection, eye)
        img = self.rc.render(s, rays, textures)
        if k == 1:
            return img
        lin = (img.astype(np.float32) / 255.0) ** 2.2  # average in linear light
        lin = lin.reshape(height, k, width, k, 3).mean(axis=(1, 3))
        return (np.clip(lin, 0, 1) ** (1 / 2.2) * 255 + 0.5).astype(np.uint8)

    def estimate_eur(self, **_) -> float:
        return 0.0

    def render_frames(self, spec, *, projection, eyes, width, height, frames, out_dir, supersample=1,
                      quality=None, textures=None):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        digests: dict[str, list[str]] = {}
        for eye in eyes:
            tag = {0: "mono", -1: "left", 1: "right"}[eye]
            ed = out_dir / tag
            ed.mkdir(exist_ok=True)
            digests[tag] = []
            for f in frames:
                img = self.render_frame(spec, f, projection, eye, width, height, supersample, textures)
                Image.fromarray(img).save(ed / f"{f:05d}.png", optimize=False)
                digests[tag].append(frame_digest(img))
        return {"backend": self.id, "dir": str(out_dir), "digests": digests, "cost_eur": 0.0}


class BlenderBackend:
    """USS -> Blender Cycles via ``blender_runtime.py`` (runs in Blender or a Python with ``bpy``).

    Resolution order: explicit args, ``IAS_BLENDER`` (binary), ``IAS_BLENDER_PYTHON`` (Python
    with bpy), ``blender`` on PATH, ``bpy`` importable in this interpreter.
    """
    id = "blender"
    paid = False

    def __init__(self, blender: str | None = None, python: str | None = None, timeout_s: float = 6 * 3600):
        self.blender = blender or os.environ.get("IAS_BLENDER") or shutil.which("blender")
        self.python = python or os.environ.get("IAS_BLENDER_PYTHON")
        if not self.blender and not self.python and importlib.util.find_spec("bpy") is not None:
            self.python = sys.executable
        self.timeout_s = timeout_s

    def available(self) -> bool:
        return bool(self.blender or self.python)

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360", "equirect180", "fisheye180")

    def estimate_eur(self, **_) -> float:
        return 0.0

    @staticmethod
    def job(spec: SceneSpec, *, projection, eyes, width, height, frames, out_dir, quality,
            textures: dict[str, str] | None = None) -> dict:
        """``textures``: asset id -> local image path (only ids referenced by the scene are kept)."""
        used = {n.material.texture.asset_id for n in spec.nodes if n.material.texture}
        if spec.sky.texture is not None:
            used.add(spec.sky.texture.asset_id)
        return {"uss": json.loads(spec.to_json()), "projection": projection, "eyes": list(eyes),
                "width": int(width), "height": int(height), "frames": list(frames), "fps": spec.fps,
                "out_dir": str(out_dir), "quality": quality,
                "textures": {k: str(Path(v).resolve()) for k, v in (textures or {}).items() if k in used}}

    def command(self, job_path: Path) -> list[str]:
        if self.blender:
            return [self.blender, "-b", "--factory-startup", "--python", str(RUNTIME), "--", str(job_path)]
        return [str(self.python), str(RUNTIME), "--", str(job_path)]

    def render_frames(self, spec, *, projection, eyes, width, height, frames, out_dir, supersample=1,
                      quality=None, textures=None):
        if not self.available():
            raise RuntimeError("Blender not found (set IAS_BLENDER or IAS_BLENDER_PYTHON)")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        q = quality or PROFILES["draft"].blender_settings()
        job = self.job(spec, projection=projection, eyes=eyes, width=width, height=height, frames=frames,
                       out_dir=out_dir.resolve(), quality=q, textures=textures)
        job_path = out_dir / "blender_job.json"
        job_path.write_text(json.dumps(job))
        t0 = time.time()
        r = subprocess.run(self.command(job_path), capture_output=True, text=True, timeout=self.timeout_s)
        if r.returncode != 0:
            raise RuntimeError(f"blender failed ({r.returncode}): {(r.stderr or r.stdout)[-1500:]}")
        return {"backend": self.id, "dir": str(out_dir), "digests": digest_dir(out_dir, eyes),
                "render_seconds": round(time.time() - t0, 2), "cost_eur": 0.0}


def digest_dir(out_dir: Path, eyes) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for eye in eyes:
        tag = {0: "mono", -1: "left", 1: "right"}[eye]
        out[tag] = [frame_digest(np.asarray(Image.open(f))) for f in sorted((Path(out_dir) / tag).glob("*.png"))]
    return out


class UnrealBackend:
    """Contract for Unreal Engine (Movie Render Queue via USD import). Roadmap P2."""
    id = "unreal"
    paid = False

    def available(self) -> bool:
        return False

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360")

    def estimate_eur(self, **_) -> float:
        return 0.0

    def render_frames(self, *a, **k):
        raise NotImplementedError("Unreal backend is a roadmap item (P2)")


def backends() -> dict[str, RenderBackend]:
    from .runpod import RunPodBackend
    return {b.id: b for b in (PreviewBackend(), BlenderBackend(), RunPodBackend(), UnrealBackend())}
