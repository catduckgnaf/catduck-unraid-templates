# Base: pytorch/pytorch:2.8.0-cuda12.6-cudnn9-runtime (linux/amd64), pinned by digest.
# It supplies Python, torch 2.8.0, torchaudio 2.8.0 and the CUDA 12.6 runtime.
FROM pytorch/pytorch@sha256:dab81780fd94483b67b4b5679cc0024939b08e48540d39476d284cb29002ed69

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    MPLCONFIGDIR=/tmp/.mpl \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PYANNOTE_METRICS_ENABLED=false \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility

WORKDIR /opt/pyannote_diarize
COPY requirements.lock.txt torch-constraints.txt ./

# Every other wheel is pinned with hashes. torch and torchaudio come from the pinned base;
# the build fails if the base drifts. torchcodec is intentionally absent: audio is decoded
# with pinned PyAV and handed to the pipeline as a waveform.
RUN python -c "import sys, torch, torchaudio; assert sys.version_info[:2] == (3, 11), sys.version; assert torch.__version__.startswith('2.8.0'), torch.__version__; assert torchaudio.__version__.startswith('2.8.0'), torchaudio.__version__" \
 && pip install --no-cache-dir --require-hashes --only-binary=:all: --no-deps -r requirements.lock.txt

COPY diarize.py schema.json model-manifest.json ./

ENTRYPOINT ["python", "/opt/pyannote_diarize/diarize.py"]
