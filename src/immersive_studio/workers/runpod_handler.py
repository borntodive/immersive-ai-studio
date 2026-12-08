"""RunPod Serverless handler: renders one chunk of frames with Blender on the GPU.

Input  = BlenderBackend.job(...) dict (USS + projection, eyes, size, frames, quality).
Output = {"frames": {"mono"|"left"|"right": {"00012.png": <base64>}}, "info": {...}}

Run in the GPU image (docker/gpu-worker/Dockerfile): ``python -m immersive_studio.workers.runpod_handler``.
"""
from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path

from ..core.uss import SceneSpec
from ..render.base import BlenderBackend


def handler(job: dict) -> dict:
    inp = job["input"]
    spec = SceneSpec.model_validate(inp["uss"])
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out"
        tex_dir = Path(tmp) / "textures"
        tex_dir.mkdir()
        textures = {}
        for aid, t in (inp.get("textures_b64") or {}).items():
            path = tex_dir / f"{aid}{Path(t['name']).suffix}"
            path.write_bytes(base64.b64decode(t["b64"]))
            textures[aid] = str(path)
        res = BlenderBackend().render_frames(
            spec, projection=inp["projection"], eyes=tuple(inp["eyes"]), width=inp["width"],
            height=inp["height"], frames=inp["frames"], out_dir=out, quality=inp.get("quality"),
            textures=textures)
        frames = {}
        for eye_dir in ("mono", "left", "right"):
            d = out / eye_dir
            if d.is_dir():
                frames[eye_dir] = {f.name: base64.b64encode(f.read_bytes()).decode() for f in sorted(d.glob("*.png"))}
        info_path = out / "blender_info.json"
        info = json.loads(info_path.read_text()) if info_path.exists() else {}
    info["render_seconds"] = res.get("render_seconds")
    return {"frames": frames, "info": info}


if __name__ == "__main__":  # pragma: no cover - runs inside the GPU container
    import runpod

    runpod.serverless.start({"handler": handler})
