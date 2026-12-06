# gpu-model-services: embeddings, vision, optional rerank and on-demand image generation on one NVIDIA GPU.
# docker build -t ghcr.io/catduckgnaf/gpu-model-services:latest docker/gpu-model-services
#
# Pins: llama.cpp server-cuda build LLAMA_BUILD (CUDA 12.8 runtime, Ubuntu 24.04) and stable-diffusion.cpp
# release SD_CPP_REF. sd-server is compiled for CUDA_ARCHS (Turing, Ampere, Ada, plus Ada PTX so newer
# GPUs JIT-compile it); it links the same CUDA 12.8 runtime the llama.cpp image ships.
ARG LLAMA_BUILD=b12949
ARG CUDA_VERSION=12.8.1

FROM nvidia/cuda:${CUDA_VERSION}-devel-ubuntu24.04 AS sd-build
ARG SD_CPP_REF=master-1203-da1c031
ARG CUDA_ARCHS="75;80;86;89;89-virtual"
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${SD_CPP_REF}" --recurse-submodules --shallow-submodules \
        https://github.com/leejet/stable-diffusion.cpp /src \
    && cmake -S /src -B /src/build -DSD_CUDA=ON -DSD_BUILD_SHARED_LIBS=OFF -DCMAKE_BUILD_TYPE=Release \
        "-DCMAKE_CUDA_ARCHITECTURES=${CUDA_ARCHS}" \
    && cmake --build /src/build -j"$(nproc)" --target sd-server \
    && install -D -m 0755 /src/build/bin/sd-server /out/sd-server \
    && git -C /src rev-parse HEAD > /out/sd-server.version

FROM ghcr.io/ggml-org/llama.cpp:server-cuda-${LLAMA_BUILD}
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=sd-build /out/ /opt/gms/bin/
COPY start.sh fetch.py embed_proxy.py rerank_proxy.py vlm_router.py image_proxy.py /opt/gms/
RUN chmod 0755 /opt/gms/start.sh /opt/gms/bin/sd-server
ENV MODELS=/models LLAMA_CACHE=/models/hf-cache
VOLUME /models
EXPOSE 7995 7996 7997 7998 7999
HEALTHCHECK --interval=60s --timeout=5s --start-period=30m \
    CMD curl -sf http://127.0.0.1:7998/health || curl -sf http://127.0.0.1:7999/health || curl -sf http://127.0.0.1:7995/health || exit 1
ENTRYPOINT ["/opt/gms/start.sh"]
