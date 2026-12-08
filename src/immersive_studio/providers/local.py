"""Free, local, deterministic providers used in P0.

They make the full pipeline runnable offline at zero cost. Outputs that are
stand-ins for real AI generation are flagged ``placeholder=True`` so QA reports
them honestly.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import sys
import urllib.request
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from .base import Capability, ProviderRequest, ProviderResult

WORDS_PER_SECOND = 2.6


def _rng(seed: int, *salt: str) -> np.random.Generator:
    h = hashlib.sha256((str(seed) + "|".join(salt)).encode()).digest()
    return np.random.default_rng(int.from_bytes(h[:8], "little"))


def write_wav(path: Path, samples: np.ndarray, rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.clip(samples, -1, 1)
    if data.ndim == 1:
        data = data[:, None]
    pcm = (data * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


class _Local:
    paid = False
    local = True

    def available(self) -> bool:
        return True

    def estimate_eur(self, req: ProviderRequest) -> float:
        return 0.0


# --------------------------------------------------------------------------- LLM
class TemplateLLM(_Local):
    """Deterministic screenwriter: turns a structured brief into a screenplay.

    Stands in for a real LLM in P0 (no API key, no cost). Same JSON contract as
    real LLM providers so they are drop-in replacements.
    """
    id = "local.template_llm"
    capability = Capability.LLM

    def run(self, req: ProviderRequest) -> ProviderResult:
        task = req.params.get("task")
        if task != "screenplay":
            raise ValueError(f"TemplateLLM does not support task {task!r}")
        scene = req.params["scene"]
        rules = req.params.get("narrative_rules", [])
        lines = []
        t = 0.5
        measured = scene.get("narration_durations") or []  # real voice-over lengths when known
        for i, text in enumerate(scene.get("narration", [])):
            dur = float(measured[i]) if i < len(measured) else max(1.0, len(text.split()) / WORDS_PER_SECOND)
            lines.append({"text": text.strip(), "start_s": round(t, 2), "duration_s": round(dur, 2)})
            t += dur + 0.4
        narration_end = t
        duration = max(float(scene.get("duration_s", 6.0)), narration_end)
        beats = scene.get("shots") or [{"description": scene.get("description", ""), "weight": 1}]
        total_w = sum(b.get("weight", 1) for b in beats)
        shots, acc = [], 0.0
        for i, b in enumerate(beats):
            d = duration * b.get("weight", 1) / total_w
            shots.append({"id": f"{scene['id']}-sh{i + 1:02d}", "description": b.get("description", ""),
                          "duration_s": round(d, 3), "camera": b.get("camera", {})})
            acc += d
        return ProviderResult(data={"duration_s": round(duration, 3), "narration": lines,
                                    "shots": shots, "rules_applied": rules}, placeholder=False)


class OllamaLLM(_Local):
    """Optional local LLM via an Ollama server (free, self-hosted). Unused if not running."""
    id = "local.ollama"
    capability = Capability.LLM

    def __init__(self, model: str = "llama3.1", url: str = "http://127.0.0.1:11434"):
        self.model, self.url = model, url

    def available(self) -> bool:
        try:
            urllib.request.urlopen(self.url + "/api/tags", timeout=0.3)
            return True
        except Exception:
            return False

    def run(self, req: ProviderRequest) -> ProviderResult:
        body = json.dumps({"model": self.model, "prompt": req.prompt, "stream": False,
                           "options": {"seed": req.seed}, "format": "json"}).encode()
        r = urllib.request.urlopen(urllib.request.Request(self.url + "/api/generate", body,
                                                          {"Content-Type": "application/json"}), timeout=120)
        return ProviderResult(data=json.loads(json.loads(r.read())["response"]))


# --------------------------------------------------------------------------- TTS
class SystemTTS(_Local):
    """Uses espeak-ng / macOS `say` when installed (free, offline)."""
    id = "local.system_tts"
    capability = Capability.TTS

    def _bin(self):
        return shutil.which("espeak-ng") or shutil.which("espeak") or shutil.which("say")

    def available(self) -> bool:
        return self._bin() is not None

    def run(self, req: ProviderRequest) -> ProviderResult:
        b = self._bin()
        out = req.out_dir / f"{req.params['clip_id']}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        lang = req.params.get("language", "en")
        if b and b.endswith("say"):
            aiff = out.with_suffix(".aiff")
            subprocess.run([b, "-o", str(aiff), req.prompt], check=True)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), str(out)], check=True)
        else:
            subprocess.run([b, "-v", lang, "-w", str(out), req.prompt], check=True)
        return ProviderResult(outputs=[out], data={"voice": req.identity})


class Qwen3TTS(_Local):
    """Neural TTS with Qwen3-TTS 1.7B (Apache-2.0), chosen by Andrea after the voice audition.

    A voice is *described in words* (VoiceDesign model). For a stable voice across every line, the
    description is rendered once into a short reference clip, which the Base model then clones for
    each line (the documented design-then-clone workflow). The reference clip is kept next to the
    voice files so the same identity sounds the same in every clip.
    Identities: ``qwen:<preset>`` (see DESIGNS), ``qwen-design:<free description>``, or any other id,
    which maps deterministically onto a preset. Runs on CUDA when present, else on CPU (slow, free).
    Needs ``pip install qwen-tts soundfile``.
    """
    id = "local.qwen3_tts"
    capability = Capability.TTS
    DESIGN_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    BASE_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    LANGUAGES = {"it": "Italian", "en": "English", "es": "Spanish", "fr": "French", "de": "German",
                 "pt": "Portuguese", "ru": "Russian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese"}
    DESIGNS = {
        "narratore": "Voce maschile matura, calda e profonda, da narratore di documentari scientifici. "
                     "Ritmo calmo e misurato, tono meravigliato ma sobrio, dizione chiara.",
        "narratrice": "Voce femminile adulta, calda e avvolgente, da narratrice di documentari. "
                      "Ritmo pacato, pause naturali, tono coinvolgente e preciso, dizione chiara.",
    }
    DEFAULT_DESIGN = "narratore"
    REF_TEXT = {"it": "Benvenuti in questo viaggio tra le meraviglie del cosmo, dove ogni luce racconta una storia.",
                "en": "Welcome to this journey through the wonders of the cosmos, where every light tells a story."}
    OUT_RATE = 48000

    def __init__(self):
        self._base = None
        self._prompts: dict[str, object] = {}

    def release(self) -> None:
        """Drop the loaded model (several GB) once the voices are done."""
        import gc
        self._base, self._prompts = None, {}
        gc.collect()

    def available(self) -> bool:
        import importlib.util
        import os
        return os.environ.get("IAS_DISABLE_QWEN_TTS") != "1" and importlib.util.find_spec("qwen_tts") is not None

    @classmethod
    def design_for(cls, identity: str) -> tuple[str, str]:
        """(design key, voice description) for an identity."""
        if identity.startswith("qwen-design:"):
            desc = identity.split(":", 1)[1].strip()
            return "custom-" + hashlib.sha256(desc.encode()).hexdigest()[:10], desc
        key = identity.split(":", 1)[1] if identity.startswith("qwen:") else cls.DEFAULT_DESIGN
        if key not in cls.DESIGNS:
            raise ValueError(f"unknown Qwen3-TTS voice preset {key!r}; known: {sorted(cls.DESIGNS)}")
        return key, cls.DESIGNS[key]

    @staticmethod
    def _seed(seed: int) -> None:
        try:
            import torch
        except ImportError:  # only in tests with a fake engine
            return
        torch.manual_seed(seed)

    @staticmethod
    def _load(repo: str):
        from qwen_tts import Qwen3TTSModel  # lazy: heavy import (torch, transformers)
        try:
            import torch
        except ImportError:  # only in tests with a fake engine
            return Qwen3TTSModel.from_pretrained(repo, device_map="cpu")
        if torch.cuda.is_available():
            return Qwen3TTSModel.from_pretrained(repo, device_map="cuda:0", dtype=torch.bfloat16)
        return Qwen3TTSModel.from_pretrained(repo, device_map="cpu", dtype=torch.float32,
                                             attn_implementation="sdpa")

    def _reference(self, key: str, desc: str, language: str, seed: int, ref_dir: Path) -> tuple[Path, str]:
        ref_text = self.REF_TEXT.get(language, self.REF_TEXT["en"])
        path = ref_dir / f"{key}-{language}-{seed}.wav"
        if not path.exists():
            import gc
            self._seed(seed)
            model = self._load(self.DESIGN_MODEL)
            wavs, sr = model.generate_voice_design(text=ref_text, language=self.LANGUAGES.get(language, "Auto"),
                                                   instruct=desc)
            del model  # free memory before the Base model loads (both are 1.7B)
            gc.collect()
            sig = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
            write_wav(path, 0.9 * sig / max(1e-6, float(np.abs(sig).max())), int(sr))
        return path, ref_text

    def run(self, req: ProviderRequest) -> ProviderResult:
        lang = req.params.get("language", "en")
        key, desc = self.design_for(req.identity)
        ref, ref_text = self._reference(key, desc, lang, int(req.seed or 0), req.out_dir.parent / "voice_refs")
        if self._base is None:
            self._base = self._load(self.BASE_MODEL)
        pk = f"{ref}"
        if pk not in self._prompts:
            self._prompts[pk] = self._base.create_voice_clone_prompt(ref_audio=str(ref), ref_text=ref_text)
        self._seed(int(req.seed or 0))
        wavs, sr = self._base.generate_voice_clone(text=req.prompt, language=self.LANGUAGES.get(lang, "Auto"),
                                                   voice_clone_prompt=self._prompts[pk])
        sig = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
        if not sig.size:
            raise RuntimeError(f"qwen3-tts produced no audio for {req.params['clip_id']}")
        sig = 0.9 * sig / max(1e-6, float(np.abs(sig).max()))
        n = int(round(sig.size * self.OUT_RATE / int(sr)))
        up = np.interp(np.arange(n) * int(sr) / self.OUT_RATE, np.arange(sig.size), sig)
        out = write_wav(req.out_dir / f"{req.params['clip_id']}.wav", up, self.OUT_RATE)
        return ProviderResult(outputs=[out], data={"voice": req.identity, "qwen_design": key,
                                                   "reference": ref.name, "duration_s": round(n / self.OUT_RATE, 3)},
                              license_spdx="Apache-2.0")


class KokoroTTS(_Local):
    """Neural TTS with Kokoro-82M (Apache-2.0 weights and code), CPU-friendly, free and offline after
    the first model download. Same voice id -> same Kokoro voice everywhere (deterministic mapping),
    or pin one explicitly with an identity like ``kokoro:im_nicola``.
    Needs ``pip install kokoro soundfile`` and espeak-ng for non-English G2P.
    """
    id = "local.kokoro_tts"
    capability = Capability.TTS
    RATE = 24000
    LANG_CODES = {"en": "a", "en-gb": "b", "es": "e", "fr": "f", "hi": "h", "it": "i", "ja": "j", "pt": "p",
                  "zh": "z"}
    VOICES = {"it": ["im_nicola", "if_sara"], "en": ["am_michael", "af_heart", "bm_george", "bf_emma"],
              "es": ["em_alex", "ef_dora"], "fr": ["ff_siwis"], "pt": ["pm_alex", "pf_dora"]}

    def __init__(self):
        self._pipes: dict[str, object] = {}

    def available(self) -> bool:
        import importlib.util
        import os
        return os.environ.get("IAS_DISABLE_KOKORO") != "1" and importlib.util.find_spec("kokoro") is not None

    @classmethod
    def voice_for(cls, identity: str, language: str) -> str:
        if identity.startswith("kokoro:"):
            return identity.split(":", 1)[1]
        pool = cls.VOICES.get(language) or cls.VOICES["en"]
        return pool[int(hashlib.sha256(identity.encode()).hexdigest()[:8], 16) % len(pool)]

    def _pipeline(self, language: str):
        code = self.LANG_CODES.get(language, "a")
        if code not in self._pipes:
            from kokoro import KPipeline  # lazy: heavy import (torch)
            self._pipes[code] = KPipeline(lang_code=code, repo_id="hexgrad/Kokoro-82M")
        return self._pipes[code]

    def run(self, req: ProviderRequest) -> ProviderResult:
        lang = req.params.get("language", "en")
        voice = self.voice_for(req.identity, lang)
        chunks = [np.asarray(audio, dtype=np.float32).reshape(-1)
                  for _, _, audio in self._pipeline(lang)(req.prompt, voice=voice, speed=float(
                      req.params.get("speed", 1.0)))]
        if not chunks:
            raise RuntimeError(f"kokoro produced no audio for {req.params['clip_id']}")
        sig = np.concatenate(chunks)
        sig = 0.9 * sig / max(1e-6, float(np.abs(sig).max()))  # peak-normalise speech
        up = np.interp(np.arange(sig.size * 2) / 2.0, np.arange(sig.size), sig)  # 24 kHz -> 48 kHz
        out = write_wav(req.out_dir / f"{req.params['clip_id']}.wav", up, self.RATE * 2)
        return ProviderResult(outputs=[out], data={"voice": req.identity, "kokoro_voice": voice,
                                                   "duration_s": round(up.size / (self.RATE * 2), 3)},
                              license_spdx="Apache-2.0")


class PlaceholderTTS(_Local):
    """Deterministic voice stand-in: syllable-rate tones with a fixed per-voice timbre.

    Same voice id -> same pitch/timbre everywhere (voice consistency is testable).
    """
    id = "local.placeholder_tts"
    capability = Capability.TTS

    def run(self, req: ProviderRequest) -> ProviderResult:
        rate = 48000
        words = req.prompt.split()
        dur = max(1.0, len(words) / WORDS_PER_SECOND)
        vh = int(hashlib.sha256(req.identity.encode()).hexdigest()[:6], 16)
        f0 = 110 + (vh % 120)  # stable per voice
        t = np.arange(int(dur * rate)) / rate
        syll = 4.5
        env = np.clip(np.sin(np.pi * syll * t) ** 2, 0, 1)
        rng = _rng(req.seed, req.prompt)
        jitter = np.repeat(rng.normal(0, 12, int(dur * syll) + 2), int(rate / syll) + 1)[: t.size]
        f = f0 + jitter
        phase = 2 * np.pi * np.cumsum(f) / rate
        sig = sum(a * np.sin(k * phase) for k, a in [(1, 0.6), (2, 0.25), (3, 0.12)])
        sig = 0.35 * sig * env
        out = write_wav(req.out_dir / f"{req.params['clip_id']}.wav", sig, rate)
        return ProviderResult(outputs=[out], data={"voice": req.identity, "f0": f0, "duration_s": dur},
                              placeholder=True)


# --------------------------------------------------------------------------- music
class AceStepMusic(_Local):
    """Instrumental score with ACE-Step 1.5 (MIT), approved by Andrea after the music audition.

    ACE-Step keeps its own environment (``git clone`` + ``uv sync``), so it runs as a subprocess:
    set IAS_ACE_STEP_DIR to the checkout. CUDA when present, otherwise CPU (free, ~8x slower than
    real time on a CI runner). The brief's ``music.prompt`` wins; otherwise the mood picks a caption.
    The track is generated a little longer than the film, then trimmed with a fade-out.
    """
    id = "local.ace_step_music"
    capability = Capability.MUSIC
    CAPTIONS = {
        "epic": "cinematic orchestral score, slow evolving strings, warm french horn swells, soft choir pads, "
                "harp arpeggios, sense of awe and wonder, majestic, no drums, 70 bpm",
        "calm": "calm ambient instrumental, soft piano, warm string pads, gentle and spacious, no drums, 65 bpm",
        "mystic": "mysterious ambient score, airy synth pads, celesta, distant choir, slow and dreamy, no drums",
    }
    MIN_S, MAX_S, TAIL_S, FADE_S = 10, 600, 3, 3.0

    @staticmethod
    def _root() -> Path | None:
        import os
        d = os.environ.get("IAS_ACE_STEP_DIR")
        return Path(d) if d and Path(d).is_dir() else None

    def available(self) -> bool:
        import os
        return os.environ.get("IAS_DISABLE_ACE_STEP") != "1" and self._root() is not None and bool(shutil.which("uv"))

    def caption_for(self, params: dict) -> str:
        return params.get("prompt") or self.CAPTIONS.get(params.get("mood", "calm"), self.CAPTIONS["calm"])

    def run(self, req: ProviderRequest) -> ProviderResult:
        dur = float(req.params.get("duration_s", 10))
        gen = int(min(self.MAX_S, max(self.MIN_S, math.ceil(dur) + self.TAIL_S)))
        out_dir = req.out_dir.resolve()  # the subprocess runs inside the ACE-Step checkout: absolute paths only
        out_dir.mkdir(parents=True, exist_ok=True)
        raw = out_dir / "ace-step-raw.wav"
        caption = self.caption_for(req.params)
        job = out_dir / "ace-step-job.json"
        job.write_text(json.dumps({"root": str(self._root()), "caption": caption, "duration_s": gen,
                                   "seed": int(req.seed or 42), "out": str(raw)}))
        script = Path(__file__).resolve().parent.parent / "workers" / "ace_step_cli.py"
        # ACE-Step logs to stdout: keep it off ours, which carries the CLI's JSON result
        subprocess.run(["uv", "run", "python", str(script), str(job)], cwd=self._root(), check=True,
                       stdout=sys.stderr)
        out = out_dir / f"music-{req.params.get('mood', 'score')}.wav"
        fade_at = max(0.0, dur - self.FADE_S)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-t", f"{dur:.3f}",
                        "-af", f"afade=t=out:st={fade_at:.3f}:d={self.FADE_S}", "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", str(out)], check=True)
        return ProviderResult(outputs=[out], data={"mood": req.params.get("mood"), "caption": caption,
                                                   "generated_s": gen}, license_spdx="MIT")


class ProceduralMusic(_Local):
    id = "local.procedural_music"
    capability = Capability.MUSIC

    def run(self, req: ProviderRequest) -> ProviderResult:
        rate = 48000
        dur = float(req.params.get("duration_s", 10))
        mood = req.params.get("mood", "calm")
        roots = {"calm": 55.0, "mystic": 58.27, "epic": 49.0}
        root = roots.get(mood, 55.0)
        ratios = [1, 1.5, 2, 2.5, 3] if mood != "mystic" else [1, 1.2, 1.5, 1.8, 2.4]
        t = np.arange(int(dur * rate)) / rate
        rng = _rng(req.seed, mood)
        sig = np.zeros_like(t)
        for r in ratios:
            lfo = 0.5 + 0.5 * np.sin(2 * np.pi * rng.uniform(0.03, 0.12) * t + rng.uniform(0, 6.28))
            sig += lfo * np.sin(2 * np.pi * root * r * 2 * t)
        fade = np.minimum(1, np.minimum(t / 2.0, (dur - t) / 2.0).clip(0))
        sig = 0.08 * sig / len(ratios) * fade
        stereo = np.stack([sig, np.roll(sig, 480)], axis=1)
        out = write_wav(req.out_dir / f"music-{mood}.wav", stereo, rate)
        return ProviderResult(outputs=[out], data={"mood": mood}, placeholder=True,
                              license_spdx="LicenseRef-Generated")


# --------------------------------------------------------------------------- texture
class ProceduralTexture(_Local):
    id = "local.procedural_texture"
    capability = Capability.TEXTURE

    def run(self, req: ProviderRequest) -> ProviderResult:
        size = int(req.params.get("size", 256))
        rng = _rng(req.seed, req.prompt)
        base = rng.random((size // 16 + 1, size // 16 + 1))
        img = np.kron(base, np.ones((16, 16)))[:size, :size]
        img = (img * 255).astype(np.uint8)
        out = req.out_dir / f"tex-{hashlib.sha1(req.prompt.encode()).hexdigest()[:8]}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(img, "L").save(out)
        return ProviderResult(outputs=[out], placeholder=True)


# --------------------------------------------------------------------------- paid example (disabled)
class CloudVideoStub:
    """Shape of a commercial text-to-video provider. Never runs in P0.

    Present so that cost policy (paid provider denial) is exercised by tests.
    """
    id = "cloud.text_to_video_stub"
    capability = Capability.TEXT_TO_VIDEO
    paid = True
    local = False
    price_per_second_eur = 0.35

    def available(self) -> bool:
        return False  # no credentials configured; integrating is a P1 decision

    def estimate_eur(self, req: ProviderRequest) -> float:
        return round(self.price_per_second_eur * float(req.params.get("duration_s", 5)), 4)

    def run(self, req: ProviderRequest) -> ProviderResult:
        raise NotImplementedError("commercial providers are not integrated in P0")


def default_providers():
    return [TemplateLLM(), OllamaLLM(), Qwen3TTS(), KokoroTTS(), SystemTTS(), PlaceholderTTS(), AceStepMusic(), ProceduralMusic(),
            ProceduralTexture(), CloudVideoStub()]

