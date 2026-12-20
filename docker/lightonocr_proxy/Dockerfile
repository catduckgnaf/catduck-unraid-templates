FROM ghcr.io/ggml-org/llama.cpp@sha256:3e25fbe3b4081283ff22b0834432c89019c013932362ce1dd5b518ec13f3c458

COPY server.py /opt/lightonocr_proxy/server.py

ENV LISTEN_HOST=0.0.0.0 \
    LISTEN_PORT=8097 \
    GPU_ADMISSION_LOCK=/run/gpu-admission.lock \
    TOKEN_FILE=/run/secrets/lightonocr-token

EXPOSE 8097

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8097/healthz', timeout=2).read()"]

ENTRYPOINT ["python3", "/opt/lightonocr_proxy/server.py"]
