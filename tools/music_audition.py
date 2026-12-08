"""Music audition: an instrumental score for the Saturn documentary with ACE-Step 1.5 (MIT).

Free run on a CPU GitHub runner: it is slow, but it costs nothing. Usage:
    python tools/music_audition.py <ace-step checkout> <out_dir> [duration_s]
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

CAPTION = ("cinematic orchestral score for a space documentary, slow evolving strings, warm french horn swells, "
           "soft choir pads, harp arpeggios, sense of awe and wonder, majestic, no drums, 70 bpm, D minor")


def main(root: Path, out: Path, duration: int) -> None:
    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music
    from acestep.llm_inference import LLMHandler

    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    dit = AceStepHandler()
    print(dit.initialize_service(project_root=str(root), config_path="acestep-v15-turbo", device="cpu"))
    llm = LLMHandler()
    try:
        print(llm.initialize(checkpoint_dir=str(root / "checkpoints"), lm_model_path="acestep-5Hz-lm-0.6B",
                             backend="pt", device="cpu"))
    except Exception as exc:  # the LM only plans; text2music with thinking=False can run without it
        print("LM unavailable:", exc)
    params = GenerationParams(task_type="text2music", caption=CAPTION, lyrics="[Instrumental]", instrumental=True,
                              duration=duration, seed=42, inference_steps=8, shift=3.0, thinking=False)
    config = GenerationConfig(batch_size=1, use_random_seed=False, audio_format="wav")
    res = generate_music(dit, llm, params, config, save_dir=str(out))
    if not res.success:
        raise SystemExit(f"generation failed: {res.error}")
    wav = Path(res.audios[0]["path"])
    mp3 = out / "saturno-musica-ace-step.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-b:a", "192k", str(mp3)], check=True)
    print(f"WROTE {mp3} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 40)
