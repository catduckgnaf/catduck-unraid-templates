FROM nvcr.io/nvidia/pytorch:25.03-py3@sha256:64887d431df52013f766878a546fad94716cbe0b39d991c3ea5c63a1a7d14c61

ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TRANSFORMERS_OFFLINE=1 \
    GPU_ADMISSION_LOCK=/run/gpu-admission.lock \
    PYTHONUNBUFFERED=1

RUN python3 -m pip install --no-cache-dir --disable-pip-version-check 'pyannote.audio==4.0.1' 'soundfile==0.13.1' \
 && python3 -c 'import torch, torchvision, pyannote.audio; print(f"torch={torch.__version__} torchvision={torchvision.__version__} pyannote.audio import ok")' \
 && mkdir -p /opt/diarize /models/community-1 /input

COPY diarize.py /opt/diarize/diarize.py
RUN python3 -m py_compile /opt/diarize/diarize.py

WORKDIR /input
ENTRYPOINT ["python3", "/opt/diarize/diarize.py"]
