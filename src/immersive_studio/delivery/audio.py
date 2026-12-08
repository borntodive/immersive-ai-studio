"""Audio composition: timeline mix to stereo master + first-order ambisonics (AmbiX)."""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from ..providers.local import write_wav

RATE = 48000


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        rate, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        data = np.frombuffer(w.readframes(n), "<i2").astype(np.float32) / 32767
    data = data.reshape(-1, ch)
    if rate != RATE:  # naive resample (P0); proper SRC in P1
        idx = np.linspace(0, len(data) - 1, int(len(data) * RATE / rate))
        data = np.stack([np.interp(idx, np.arange(len(data)), data[:, c]) for c in range(ch)], axis=1)
    return data


def probe_wav_s(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def mix(cues: list[dict], duration_s: float, out_dir: Path) -> dict:
    """cues: {path, start_s, gain, role, position?}. Writes master.wav (stereo) and ambix.wav (4ch FOA)."""
    n = int(math.ceil(duration_s * RATE))
    stereo = np.zeros((n, 2), np.float32)
    foa = np.zeros((n, 4), np.float32)  # ACN order W Y Z X, SN3D
    for c in cues:
        s = read_wav(Path(c["path"]))
        mono = s.mean(axis=1)
        st = s if s.shape[1] == 2 else np.repeat(mono[:, None], 2, axis=1)
        a = int(c.get("start_s", 0) * RATE)
        b = min(n, a + len(mono))
        if b <= a:
            continue
        g = float(c.get("gain", 1.0))
        stereo[a:b] += g * st[: b - a]
        pos = c.get("position")
        if pos is None:  # non-diegetic (narration/music): omni only
            foa[a:b, 0] += g * mono[: b - a]
        else:
            x, y, z = pos
            r = math.sqrt(x * x + y * y + z * z) or 1.0
            az = math.atan2(-x, -z)  # listener faces -Z
            el = math.asin(y / r)
            enc = [1.0, math.sin(az) * math.cos(el), math.sin(el), math.cos(az) * math.cos(el)]
            for k in range(4):
                foa[a:b, k] += g * enc[k] * mono[: b - a]
    peak = max(1.0, float(np.abs(stereo).max()) / 0.9)
    out_dir.mkdir(parents=True, exist_ok=True)
    master = write_wav(out_dir / "master.wav", stereo / peak, RATE)
    ambix = write_wav(out_dir / "ambix.wav", foa / max(1.0, float(np.abs(foa).max()) / 0.9), RATE)
    return {"master": str(master), "ambix": str(ambix), "duration_s": duration_s}
