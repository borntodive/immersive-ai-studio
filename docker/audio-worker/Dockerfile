# syntax=docker/dockerfile:1.7
# RunPod Serverless audio worker (endpoint ias-audio-worker): Qwen3-TTS 1.7B (voice design + clone)
# and ACE-Step 1.5 (instrumental music). Build context: repository root.
#
#   docker build -f docker/audio-worker/Dockerfile --target smoke .   # PR check: deps + imports, no weights
#   docker build -f docker/audio-worker/Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) .   # full image
#
# Two virtualenvs on one Python 3.11 (ACE-Step's upstream Docker Python):
#   /opt/ace-step/.venv  ACE-Step 1.5 exactly as its uv.lock pins it (transformers 4.57.6)
#   /opt/tts             handler + Qwen3-TTS + RunPod SDK, from requirements-tts.txt (transformers 4.57.3)
# Both pin torch 2.10.0+cu128 and the same NVIDIA wheels; installed in one RUN from one uv cache they
# are hardlinked, so the ~4 GB of CUDA libraries are stored once.
# Weights are baked at the revisions in models.json (one layer per model, before the code layers, so a
# code change does not re-push ~15 GB). At run time the Hub is offline: nothing is ever downloaded on
# paid GPU time.

FROM python:3.11-slim-bookworm AS deps
ARG ACE_STEP_COMMIT=ca1e85fe9430179831e6bc6be790c332190a3866
COPY --from=ghcr.io/astral-sh/uv:0.10.8 /uv /bin/uv
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    UV_CACHE_DIR=/opt/uv-cache \
    UV_LINK_MODE=hardlink \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_PROGRESS=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility

# ffmpeg: encoding (FLAC voice, Ogg/Opus music) and decoding the reference voice; libsndfile + sox for
# qwen-tts/soundfile
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libsndfile1 sox git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ACE-Step 1.5 source at the pinned commit (MIT). Its checkpoints come later, from models.json.
RUN git clone --filter=blob:none https://github.com/ACE-Music/ACE-Step-1.5 /opt/ace-step \
    && git -C /opt/ace-step checkout --detach "$ACE_STEP_COMMIT" \
    && rm -rf /opt/ace-step/.git

COPY docker/audio-worker/requirements-tts.txt /opt/ias/requirements-tts.txt
# build-essential only for any sdist in ACE-Step's lock (as upstream), removed in the same layer
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && cd /opt/ace-step && uv sync --frozen --no-dev --python /usr/local/bin/python3.11 \
    && uv venv /opt/tts --python /usr/local/bin/python3.11 \
    && uv pip sync --python /opt/tts/bin/python --require-hashes \
         --index https://download.pytorch.org/whl/cu128 --default-index https://pypi.org/simple \
         --index-strategy unsafe-best-match /opt/ias/requirements-tts.txt \
    && apt-get purge -y build-essential && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
    && rm -rf /opt/uv-cache /root/.cache

# ---- PR check (free, no weights): every dependency resolved and installed, every module imports ----
FROM deps AS smoke
COPY pyproject.toml README.md /app/
COPY src /app/src
COPY docker/audio-worker/models.json docker/audio-worker/fetch_models.py /opt/ias/
RUN uv pip install --python /opt/tts/bin/python --no-deps /app \
    && /opt/tts/bin/python -c "import torch, qwen_tts, runpod, soundfile; print('torch', torch.__version__, 'cuda', torch.version.cuda)" \
    && /opt/tts/bin/python -c "from immersive_studio.workers.audio_handler import handler; \
out = handler({'input': {'task': 'tts', 'contract': 2}}); assert 'contract mismatch' in out['error'], out; print('handler ok')" \
    && cd /opt/ace-step && .venv/bin/python -c "import sys; sys.path.insert(0, '/app/src/immersive_studio/workers'); \
import acestep.handler, acestep.inference, acestep.llm_inference, ace_step_server, ace_step_cli; \
p, c = ace_step_cli.generation_inputs('x', 10, 1, 8); p.use_cot_caption = p.use_cot_metas = p.use_cot_language = False; \
assert callable(getattr(acestep.handler.AceStepHandler, '_ensure_models_present', None)), 'download hook renamed'; \
print('acestep ok')" \
    && /opt/tts/bin/python /opt/ias/fetch_models.py /opt/ias/models.json --check

# ---- full image: weights at pinned revisions, then the code ----
FROM deps AS final
COPY docker/audio-worker/models.json docker/audio-worker/fetch_models.py /opt/ias/
RUN /opt/tts/bin/python /opt/ias/fetch_models.py /opt/ias/models.json voice_design
RUN /opt/tts/bin/python /opt/ias/fetch_models.py /opt/ias/models.json tts
RUN /opt/tts/bin/python /opt/ias/fetch_models.py /opt/ias/models.json music

COPY pyproject.toml README.md /app/
COPY src /app/src
RUN uv pip install --python /opt/tts/bin/python --no-deps /app && rm -rf /app /opt/uv-cache \
    && W=$(/opt/tts/bin/python -c "import immersive_studio.workers as w, os; print(os.path.dirname(w.__file__))") \
    && /opt/ace-step/.venv/bin/python -c "import sys; sys.path.insert(0, '$W'); import ace_step_server as s; \
from pathlib import Path; m = s.missing_components(Path('/opt/ace-step/checkpoints')); \
assert not m, f'baked ACE-Step checkpoints incomplete: {m}'; print('ACE-Step checkpoints ok')" \
    && for d in /opt/models/qwen3-tts-1.7b-voicedesign /opt/models/qwen3-tts-1.7b-base; do \
         test -f "$d/model.safetensors" -a -f "$d/speech_tokenizer/model.safetensors" || { echo "missing weights in $d"; exit 1; }; done

ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    TOKENIZERS_PARALLELISM=false \
    IAS_AUDIO_MODELS=/opt/ias/models.json \
    IAS_ACE_STEP_DIR=/opt/ace-step \
    IAS_ACE_PYTHON=/opt/ace-step/.venv/bin/python
# git sha of the build, reported in every job's info.worker_version (last: changes every build)
ARG GIT_SHA=unknown
ENV IAS_AUDIO_WORKER_VERSION=$GIT_SHA
WORKDIR /opt/ias
CMD ["/opt/tts/bin/python", "-u", "-m", "immersive_studio.workers.audio_handler"]
