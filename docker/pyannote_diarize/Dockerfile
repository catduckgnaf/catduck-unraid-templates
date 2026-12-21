FROM nvcr.io/nvidia/pytorch:25.08-py3@sha256:ace9a848c0ae543317e3c4763b6b4248961c47902625abfe3c77a0fb931c50fb

ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TRANSFORMERS_OFFLINE=1 \
    GPU_ADMISSION_LOCK=/run/gpu-admission.lock \
    PYTHONUNBUFFERED=1

RUN python3 -c 'from importlib.metadata import version; open("/tmp/torch-constraints.txt", "w").write("".join(f"{package}=={version(package)}\n" for package in ("torch", "torchvision", "torchaudio")))' \
 && python3 -m pip install --pre --constraint /tmp/torch-constraints.txt --no-cache-dir --disable-pip-version-check 'pyannote.audio==4.0.1' 'soundfile==0.13.1' \
 && python3 -c 'import torch, torchvision, pyannote.audio; print(f"torch={torch.__version__} torchvision={torchvision.__version__} pyannote.audio import ok")' \
 && rm /tmp/torch-constraints.txt \
 && mkdir -p /opt/diarize /models/community-1 /input

COPY diarize.py /opt/diarize/diarize.py
RUN python3 -m py_compile /opt/diarize/diarize.py

WORKDIR /input
ENTRYPOINT ["python3", "/opt/diarize/diarize.py"]
