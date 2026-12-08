"""Voice audition: render the same Italian documentary lines with candidate open-weight TTS engines.

Free (CPU, GitHub Actions). Only engines whose weights allow commercial use are listed:
  qwen-design  Qwen3-TTS 1.7B VoiceDesign (Apache-2.0), voice described in words, Italian supported
  chatterbox   Chatterbox Multilingual V3 (MIT), Italian, default voice
Usage: python tools/voice_audition.py <engine> <out_dir>
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np

LINES = [
    "Saturno, il gioiello del Sistema Solare. Un gigante di gas, quasi dieci volte più largo della Terra.",
    "I suoi anelli si estendono per centinaia di migliaia di chilometri, ma sono spessi appena una decina "
    "di metri: ghiaccio e roccia, in un equilibrio perfetto.",
]
QWEN_VOICES = {
    "narratore": "Voce maschile matura, calda e profonda, da narratore di documentari scientifici. "
                 "Ritmo calmo e misurato, tono meravigliato ma sobrio, dizione italiana chiara.",
    "narratrice": "Voce femminile adulta, calda e avvolgente, da narratrice di documentari. "
                  "Ritmo pacato, pause naturali, tono coinvolgente e preciso, dizione italiana chiara.",
}


def _save(sig: np.ndarray, sr: int, path: Path) -> Path:
    import soundfile as sf
    sig = np.asarray(sig, dtype=np.float32).reshape(-1)
    sig = 0.9 * sig / max(1e-6, float(np.abs(sig).max()))
    wav = path.with_suffix(".wav")
    sf.write(wav, sig, sr)
    mp3 = path.with_suffix(".mp3")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ar", "48000", "-b:a", "160k",
                    str(mp3)], check=True)
    return mp3


def _join(parts: list[np.ndarray], sr: int, gap_s: float = 0.6) -> np.ndarray:
    gap = np.zeros(int(sr * gap_s), dtype=np.float32)
    out: list[np.ndarray] = []
    for p in parts:
        out += [np.asarray(p, dtype=np.float32).reshape(-1), gap]
    return np.concatenate(out)


def qwen_design(out: Path) -> list[Path]:
    import torch
    from qwen_tts import Qwen3TTSModel
    model = Qwen3TTSModel.from_pretrained("Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", device_map="cpu",
                                          dtype=torch.float32, attn_implementation="sdpa")
    files = []
    for name, desc in QWEN_VOICES.items():
        torch.manual_seed(7)
        wavs, sr = model.generate_voice_design(text=LINES, language=["Italian"] * len(LINES),
                                               instruct=[desc] * len(LINES))
        files.append(_save(_join(wavs, sr), sr, out / f"qwen3-{name}"))
    return files


def chatterbox(out: Path) -> list[Path]:
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS
    torch.manual_seed(7)
    try:  # V3 checkpoint (repo master); older PyPI releases only ship the V2 loader
        model = ChatterboxMultilingualTTS.from_pretrained(device="cpu", t3_model="v3")
    except TypeError:
        model = ChatterboxMultilingualTTS.from_pretrained(device="cpu")
    parts = [model.generate(t, language_id="it").squeeze(0).cpu().numpy() for t in LINES]
    return [_save(_join(parts, model.sr), model.sr, out / "chatterbox-default")]


if __name__ == "__main__":
    engine, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for f in {"qwen-design": qwen_design, "chatterbox": chatterbox}[engine](out):
        print(f"WROTE {f}")
