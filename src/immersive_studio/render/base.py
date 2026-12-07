"""Rendering & Composition layer: backend contract and the shared frame renderer.

Scene representation (USS) is separate from engines: every backend consumes a
SceneSpec. P0 ships the preview ray-caster; Blender and Unreal backends are
adapters with the same contract (Blender generates a bpy script from USS and is
used when a ``blender`` binary is available locally or on an on-demand GPU).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np
from PIL import Image

from ..core.uss import SceneSpec, evaluate
from .projection import generate_rays
from .raycast import PreviewRaycaster, frame_digest


@runtime_checkable
class RenderBackend(Protocol):
    id: str

    def available(self) -> bool: ...
    def supports(self, projection: str) -> bool: ...
    def render_frames(self, spec: SceneSpec, *, projection: str, eyes: tuple[int, ...], width: int,
                      height: int, frames: list[int], out_dir: Path, supersample: int = 1) -> dict: ...


class PreviewBackend:
    id = "preview_raycast"

    def __init__(self):
        self.rc = PreviewRaycaster()

    def available(self) -> bool:
        return True

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360", "equirect180", "fisheye180")

    def render_frame(self, spec: SceneSpec, frame: int, projection: str, eye: int, width: int,
                     height: int, supersample: int = 1) -> np.ndarray:
        """Render one frame; ``supersample`` > 1 renders k*k samples per pixel (ordered-grid AA)."""
        t = frame / spec.fps
        s = evaluate(spec, t)
        cam = next(c for c in s.cameras if c.id == s.active_camera)
        k = max(1, int(supersample))
        rays = generate_rays(cam, width * k, height * k, projection, eye)
        img = self.rc.render(s, rays)
        if k == 1:
            return img
        lin = (img.astype(np.float32) / 255.0) ** 2.2  # average in linear light
        lin = lin.reshape(height, k, width, k, 3).mean(axis=(1, 3))
        return (np.clip(lin, 0, 1) ** (1 / 2.2) * 255 + 0.5).astype(np.uint8)

    def render_frames(self, spec, *, projection, eyes, width, height, frames, out_dir, supersample=1):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        digests: dict[str, list[str]] = {}
        for eye in eyes:
            tag = {0: "mono", -1: "left", 1: "right"}[eye]
            ed = out_dir / tag
            ed.mkdir(exist_ok=True)
            digests[tag] = []
            for f in frames:
                img = self.render_frame(spec, f, projection, eye, width, height, supersample)
                Image.fromarray(img).save(ed / f"{f:05d}.png", optimize=False)
                digests[tag].append(frame_digest(img))
        return {"backend": self.id, "dir": str(out_dir), "digests": digests}


class BlenderBackend:
    """Adapter: USS -> bpy script -> Blender (Cycles/Eevee). Optional in P0."""
    id = "blender"

    def __init__(self, binary: str | None = None):
        self.binary = binary or shutil.which("blender")

    def available(self) -> bool:
        return bool(self.binary)

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360", "equirect180", "fisheye180")

    def script(self, spec: SceneSpec) -> str:
        from .blender_script import uss_to_bpy
        return uss_to_bpy(spec)

    def render_frames(self, spec, *, projection, eyes, width, height, frames, out_dir, supersample=1):
        if not self.available():
            raise RuntimeError("blender binary not found")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        script = out_dir / "scene.py"
        script.write_text(self.script(spec) + f"\nconfigure_render({projection!r}, {width}, {height}, "
                          f"{list(eyes)!r}, {frames!r}, {str(out_dir)!r})\n")
        subprocess.run([self.binary, "-b", "--factory-startup", "-P", str(script)], check=True)
        return {"backend": self.id, "dir": str(out_dir)}


class UnrealBackend:
    """Placeholder contract for Unreal Engine (Movie Render Queue via USD import). Roadmap P2."""
    id = "unreal"

    def available(self) -> bool:
        return False

    def supports(self, projection: str) -> bool:
        return projection in ("perspective", "equirect360")

    def render_frames(self, *a, **k):
        raise NotImplementedError("Unreal backend is a roadmap item (P2)")


def backends() -> dict[str, RenderBackend]:
    return {b.id: b for b in (PreviewBackend(), BlenderBackend(), UnrealBackend())}
