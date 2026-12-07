# GPU render worker for RunPod Serverless (Blender Cycles via the bpy module).
# Build context: repository root.  docker build -f docker/gpu-worker/Dockerfile -t ias-gpu-worker .
FROM python:3.13-slim-bookworm

# X/GL libraries bpy links against (headless rendering, no display needed)
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libegl1 libxrender1 libxi6 libxkbcommon0 libsm6 libxxf86vm1 libxfixes3 libxext6 libx11-6 \
    && rm -rf /var/lib/apt/lists/*

# Expose CUDA/OptiX from the host driver to Cycles
ENV NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=all \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN pip install --no-cache-dir "bpy==5.3.0" "runpod>=1.7,<2"
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

CMD ["python", "-u", "-m", "immersive_studio.workers.runpod_handler"]
