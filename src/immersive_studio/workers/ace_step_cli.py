"""Standalone ACE-Step 1.5 runner, executed *inside an ACE-Step checkout's own environment*
(``uv run python ace_step_cli.py job.json``). It must not import immersive_studio: the two
projects keep separate dependency sets. Writes the generated WAV to job["out"].
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


def main(job_path: str) -> None:
    job = json.loads(Path(job_path).read_text())
    from acestep.handler import AceStepHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music
    from acestep.llm_inference import LLMHandler

    root = Path(job["root"])
    device = job.get("device", "auto")
    if device == "auto":
        import torch
        device = "cuda" if torch.cuda.is_available() else "cpu"
    dit = AceStepHandler()
    print(dit.initialize_service(project_root=str(root), config_path=job.get("model", "acestep-v15-turbo"),
                                 device=device))
    llm = LLMHandler()
    try:
        llm.initialize(checkpoint_dir=str(root / "checkpoints"), lm_model_path="acestep-5Hz-lm-0.6B",
                       backend="pt", device=device)
    except Exception as exc:  # the LM only plans; text2music with thinking=False runs without it
        print("LM unavailable:", exc)
    params = GenerationParams(task_type="text2music", caption=job["caption"], lyrics="[Instrumental]",
                              instrumental=True, duration=int(job["duration_s"]), seed=int(job.get("seed", 42)),
                              inference_steps=int(job.get("steps", 8)), shift=3.0, thinking=False)
    config = GenerationConfig(batch_size=1, use_random_seed=False, audio_format="wav")
    out = Path(job["out"])
    res = generate_music(dit, llm, params, config, save_dir=str(out.parent / "_ace_tmp"))
    if not res.success:
        raise SystemExit(f"ACE-Step generation failed: {res.error}")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(res.audios[0]["path"], out)
    print("ACE_STEP_WROTE", out)


if __name__ == "__main__":
    main(sys.argv[1])
