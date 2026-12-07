"""Interactive runtime pipeline (distinct from pre-rendered video).

Shares the USS scenes and assets with the video pipeline but outputs a runtime
package: per-scene glTF 2.0 + OpenUSD, audio stems with spatial anchors, and a
device-neutral manifest (OpenXR/WebXR). Meta Quest is the first *target
profile*, not a dependency: device profiles only add constraints.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from ..core.uss import SceneSpec
from .interop import to_gltf, to_usda

DEVICE_PROFILES = {
    "meta_quest": {"runtime": "openxr", "max_triangles": 750_000, "max_texture": 4096, "refresh_hz": 72,
                   "status": "first_target"},
    "generic_openxr": {"runtime": "openxr", "max_triangles": 1_000_000, "max_texture": 4096, "refresh_hz": 90,
                       "status": "supported"},
    "webxr": {"runtime": "webxr", "max_triangles": 500_000, "max_texture": 2048, "refresh_hz": 72,
              "status": "supported"},
    "apple_vision": {"runtime": "visionos", "status": "roadmap"},
}


def _triangles(gltf_path: Path) -> int:
    doc = json.loads(gltf_path.read_text())
    tris = 0
    for m in doc.get("meshes", []):
        for p in m["primitives"]:
            tris += doc["accessors"][p["indices"]]["count"] // 3
    return tris


def build_package(production_id: str, specs: list[SceneSpec], audio: dict, out_dir: Path,
                  devices: list[str] | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    devices = devices or ["meta_quest", "generic_openxr", "webxr"]
    scenes = []
    for spec in specs:
        g = to_gltf(spec, out_dir / "scenes" / f"{spec.id}.gltf")
        u = to_usda(spec, out_dir / "scenes" / f"{spec.id}.usda")
        scenes.append({"id": spec.id, "gltf": str(g.relative_to(out_dir)), "usd": str(u.relative_to(out_dir)),
                       "duration_s": spec.duration_s, "triangles": _triangles(g),
                       "audio_cues": [c.model_dump(mode="json") for c in spec.audio],
                       "interactions": spec.extensions.get("interactions", [])})
    stems = {}
    for k, v in audio.items():
        if k in ("master", "ambix") and v:
            dst = out_dir / "audio" / Path(v).name
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(v, dst)
            stems[k] = str(dst.relative_to(out_dir))
    compat = {}
    for d in devices:
        prof = DEVICE_PROFILES[d]
        limit = prof.get("max_triangles")
        compat[d] = {"runtime": prof["runtime"], "status": prof["status"],
                     "within_budget": all(s["triangles"] <= limit for s in scenes) if limit else None}
    manifest = {"schema": "ias.runtime/0.1", "production": production_id, "scenes": scenes,
                "audio": stems, "devices": compat}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest
