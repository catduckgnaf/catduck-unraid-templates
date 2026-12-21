FROM ghcr.io/ggml-org/llama.cpp@sha256:3e25fbe3b4081283ff22b0834432c89019c013932362ce1dd5b518ec13f3c458

COPY server.py healthcheck.py /opt/lightonocr_proxy/

# Fail the build, not the first start, if the pinned base image ever stops
# shipping the interpreter the proxy needs or the worker binary it launches.
RUN python3 -m py_compile /opt/lightonocr_proxy/server.py /opt/lightonocr_proxy/healthcheck.py \
 && test -x /app/llama-server

ENV LISTEN_HOST=0.0.0.0 \
    LISTEN_PORT=8097 \
    GPU_ADMISSION_LOCK=/run/gpu-admission.lock \
    TOKEN_FILE=/run/secrets/lightonocr-token

EXPOSE 8097

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python3", "/opt/lightonocr_proxy/healthcheck.py"]

ENTRYPOINT ["python3", "/opt/lightonocr_proxy/server.py"]
