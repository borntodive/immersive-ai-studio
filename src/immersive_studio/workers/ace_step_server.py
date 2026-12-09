"""Warm ACE-Step 1.5 server for the RunPod audio worker, executed *inside ACE-Step's own env*
(``/opt/ace-step/.venv/bin/python ace_step_server.py``). Like ace_step_cli.py it must not import
immersive_studio: the two projects keep separate dependency sets.

The model is loaded once at start; then every JSON line on stdin is one generation request
``{"caption", "duration_s", "seed", "steps", "out"}`` answered by one JSON line
``{"ok": true, "path", "seconds"}`` or ``{"error": str}``. The first line written is
``{"ready": true, ...}`` or ``{"error": str}``. ACE-Step prints to stdout, so the real stdout is
reserved for the protocol and fd 1 is pointed at stderr before anything else is imported.

The image bakes only the checkpoint components this worker loads (DiT turbo, VAE, text encoder).
ACE-Step's start-up check wants its full main bundle (incl. a 3.8 GB LM this worker never uses,
thinking=False) and would download what is missing: that download is replaced by a strict local
check, so a missing file is an immediate error instead of paid GPU time.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

REQUIRED = ("acestep-v15-turbo", "vae", "Qwen3-Embedding-0.6B")
WEIGHT_FILES = ("model.safetensors", "model.safetensors.index.json", "diffusion_pytorch_model.safetensors",
                "diffusion_pytorch_model.safetensors.index.json")


def missing_components(checkpoints: Path) -> list[str]:
    return [c for c in REQUIRED if not any((checkpoints / c / f).exists() for f in WEIGHT_FILES)]


def main() -> None:
    proto = os.fdopen(os.dup(1), "w", buffering=1)  # protocol channel
    os.dup2(2, 1)  # anything printed by ACE-Step goes to stderr
    sys.stdout = sys.stderr

    def send(obj: dict) -> None:
        proto.write(json.dumps(obj) + "\n")
        proto.flush()

    root = Path(os.environ.get("IAS_ACE_STEP_DIR", Path.cwd()))
    checkpoints = root / "checkpoints"
    missing = missing_components(checkpoints)
    if missing:
        send({"error": f"ACE-Step checkpoints missing in {checkpoints}: {missing}"})
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from ace_step_cli import generation_inputs
        from acestep.handler import AceStepHandler
        from acestep.inference import generate_music
        from acestep.llm_inference import LLMHandler
        import torch

        device = "cuda" if torch.cuda.is_available() else "cpu"
        t0 = time.monotonic()
        dit = AceStepHandler()
        dit._ensure_models_present = lambda **_kw: None  # never download: checked above
        status, ok = dit.initialize_service(project_root=str(root), config_path="acestep-v15-turbo",
                                            device=device)
        if not ok:
            send({"error": f"ACE-Step init failed: {status}"})
            return
        llm = LLMHandler()  # not initialised: DiT only, as in the local provider
    except Exception as exc:  # noqa: BLE001 - reported to the parent, which fails the job
        send({"error": f"ACE-Step init failed: {exc}"})
        return
    send({"ready": True, "device": device, "load_seconds": round(time.monotonic() - t0, 2)})

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            t = time.monotonic()
            params, config = generation_inputs(req["caption"], req["duration_s"], req["seed"], req["steps"])
            params.use_cot_caption = params.use_cot_metas = params.use_cot_language = False
            out = Path(req["out"])
            tmp = out.parent / "_ace_tmp"
            res = generate_music(dit, llm, params, config, save_dir=str(tmp))
            if not res.success:
                raise RuntimeError(f"ACE-Step generation failed: {res.error}")
            shutil.move(res.audios[0]["path"], out)
            shutil.rmtree(tmp, ignore_errors=True)
            send({"ok": True, "path": str(out), "seconds": round(time.monotonic() - t, 3)})
        except Exception as exc:  # noqa: BLE001
            send({"error": str(exc)})


if __name__ == "__main__":
    main()
