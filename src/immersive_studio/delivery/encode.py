"""Delivery layer: pack eyes, encode, attach audio and format metadata (ffmpeg, free)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from .profiles import DeliveryProfile
from .spatial_meta import inject


class EncodeError(RuntimeError):
    pass


def pack_frames(scene_dirs: list[Path], profile: DeliveryProfile, out_dir: Path) -> int:
    """Concatenate scenes in order and pack stereo eyes into single frames."""
    out_dir.mkdir(parents=True, exist_ok=True)
    k = 0
    for sd in scene_dirs:
        if profile.packing == "mono":
            files = sorted((sd / "mono").glob("*.png"))
            for f in files:
                shutil.copyfile(f, out_dir / f"{k:06d}.png")
                k += 1
            continue
        lefts = sorted((sd / "left").glob("*.png"))
        rights = sorted((sd / "right").glob("*.png"))
        if len(lefts) != len(rights):
            raise EncodeError(f"eye frame count mismatch in {sd}")
        for lf, rf in zip(lefts, rights):
            L, R = np.asarray(Image.open(lf)), np.asarray(Image.open(rf))
            packed = np.concatenate([L, R], axis=1 if profile.packing == "sbs" else 0)
            Image.fromarray(packed).save(out_dir / f"{k:06d}.png")
            k += 1
    return k


def encode(frames_dir: Path, fps: int, out: Path, profile: DeliveryProfile, audio: Path | None = None,
           crf: int = 23) -> Path:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise EncodeError("ffmpeg not found")
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ff, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(frames_dir / "%06d.png")]
    if audio:
        cmd += ["-i", str(audio), "-c:a", "aac", "-b:a", "160k", "-shortest"]
    cmd += ["-c:v", profile.codec, "-pix_fmt", "yuv420p", "-crf", str(crf),
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart"]
    if profile.metadata.get("stereo_mode"):
        cmd += ["-metadata:s:v:0", f"stereo_mode={profile.metadata['stereo_mode']}"]
    cmd.append(str(out))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise EncodeError(r.stderr[-2000:])
    md = profile.metadata
    injected = False
    if md.get("projection") == "equirectangular":
        inject(out, md.get("stereo_mode", "mono"), int(md["fov"]))
        injected = True
    sidecar = out.with_suffix(".delivery.json")
    sidecar.write_text(json.dumps({"format": profile.format.value, "projection": profile.projection,
                                   "packing": profile.packing, "eye_size": [profile.eye_width, profile.eye_height],
                                   "fps": fps, "metadata": profile.metadata,
                                   "spherical_v2_injected": injected, "notes": profile.notes}, indent=2))
    return out


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(r.stdout)["format"]["duration"])
