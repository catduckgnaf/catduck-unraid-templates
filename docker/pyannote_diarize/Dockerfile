FROM nvcr.io/nvidia/pytorch:25.02-py3@sha256:50e2ea138815ed088a60e6d642c9d0298b98a42b90666f7f19924640ccc519eb

ENV HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TRANSFORMERS_OFFLINE=1 \
    GPU_ADMISSION_LOCK=/run/gpu-admission.lock \
    PYTHONUNBUFFERED=1

RUN python3 -m pip install --no-cache-dir --disable-pip-version-check 'pyannote.audio==4.0.1' 'soundfile==0.13.1' \
 && mkdir -p /opt/diarize /models/community-1 /input

COPY diarize.py /opt/diarize/diarize.py
RUN python3 -m py_compile /opt/diarize/diarize.py

WORKDIR /input
ENTRYPOINT ["python3", "/opt/diarize/diarize.py"]
