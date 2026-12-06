#!/usr/bin/env bash
# gpu-model-services: one NVIDIA GPU serving the small models an agent or memory server needs.
#   :7998 embeddings  (embed_proxy.py -> llama-server 127.0.0.1:8101)  OpenAI /v1/embeddings
#   :7999 vision      (llama-server with mmproj)                       OpenAI /v1/chat/completions
#   :7996 rerank      (rerank_proxy.py -> llama-server 127.0.0.1:8100) /rerank (off by default)
#   :7995 image       (image_proxy.py -> sd-server, on demand)          OpenAI /v1/images/generations
#   :7997 vlm router  (vlm_router.py: images -> vision, text -> TEXT_UPSTREAM; only when TEXT_UPSTREAM is set)
# Each model is a Docker variable: a file in the Models folder, or a Hugging Face reference that is
# downloaded into the Models folder on first start. "off" disables that service.
# If any service exits, the container exits so Docker restarts it.
set -u
M=${MODELS:-/models}
export MODELS=$M LLAMA_CACHE=${LLAMA_CACHE:-$M/hf-cache}
SRV=/app/llama-server
GMS=/opt/gms
pids=()

log() { echo "[gms $(date +%H:%M:%S)] $*" >&2; }
die() { log "$*"; exit 1; }

# llama.cpp model: a local .gguf (absolute or under $M) -> -m PATH; otherwise owner/repo[:QUANT] -> -hf,
# which llama-server downloads into $LLAMA_CACHE (with the matching mmproj for vision models).
llama_model() {
  local spec=$1
  if [ -f "$spec" ]; then echo "-m $spec"
  elif [ -f "$M/$spec" ]; then echo "-m $M/$spec"
  elif [[ "$spec" == *.gguf ]]; then die "model file not found: $spec (looked in $M)"
  else echo "-hf $spec"
  fi
}
fetch() { python3 "$GMS/fetch.py" "$1" || die "could not resolve $1"; }

EMBED_MODEL=${EMBED_MODEL:-Qwen/Qwen3-Embedding-4B-GGUF:Q8_0}
EMBED_SLOTS=${EMBED_SLOTS:-2}
EMBED_CTX=${EMBED_CTX:-8192}          # one cache shared by all slots (--kv-unified); fits one full chunk
VISION_MODEL=${VISION_MODEL:-Qwen/Qwen3-VL-8B-Instruct-GGUF:Q4_K_M}
VISION_MMPROJ=${VISION_MMPROJ:-}      # only for a local vision .gguf; -hf models fetch their own
VISION_CTX=${VISION_CTX:-16384}       # total, shared by VISION_SLOTS
VISION_SLOTS=${VISION_SLOTS:-2}
VISION_MODEL_ID=${VISION_MODEL_ID:-vision}
RERANK_MODEL=${RERANK_MODEL:-off}     # e.g. gpustack/bge-reranker-v2-m3-GGUF:Q8_0
RERANK_SLOTS=${RERANK_SLOTS:-2}
IMAGE_MODEL=${IMAGE_MODEL:-z-image-turbo}
TEXT_UPSTREAM=${TEXT_UPSTREAM:-}

if [ "$EMBED_MODEL" != off ]; then
  embed=$(llama_model "$EMBED_MODEL") || exit 1
  log "embed: $EMBED_MODEL, $EMBED_SLOTS slots sharing one $EMBED_CTX-token cache"
  # shellcheck disable=SC2086
  $SRV $embed --embedding --pooling last -ngl 99 -fa on \
    -c "$EMBED_CTX" --kv-unified -b 2048 -ub 2048 -np "$EMBED_SLOTS" --host 127.0.0.1 --port 8101 &
  pids+=($!)
  UPSTREAM=http://127.0.0.1:8101 PORT=7998 MODEL_ID="${EMBED_MODEL_ID:-qwen3-embedding}" \
    DIM="${EMBED_DIM:-1024}" python3 "$GMS/embed_proxy.py" &
  pids+=($!)
fi

if [ "$RERANK_MODEL" != off ]; then
  rerank=$(llama_model "$RERANK_MODEL") || exit 1
  log "rerank: $RERANK_MODEL, $RERANK_SLOTS slots"
  # shellcheck disable=SC2086
  $SRV $rerank --reranking -ngl 99 -c $((RERANK_SLOTS * 8192)) -b 8192 -ub 8192 \
    -np "$RERANK_SLOTS" --host 127.0.0.1 --port 8100 &
  pids+=($!)
  UPSTREAM=http://127.0.0.1:8100 PORT=7996 MAX_TOKENS="${RERANK_MAX_TOKENS:-512}" python3 "$GMS/rerank_proxy.py" &
  pids+=($!)
fi

if [ "$VISION_MODEL" != off ]; then
  vision=$(llama_model "$VISION_MODEL") || exit 1
  if [[ "$vision" == "-m "* ]]; then
    [ -n "$VISION_MMPROJ" ] || die "VISION_MMPROJ is required with a local vision model"
    mmproj=$(fetch "$VISION_MMPROJ") || exit 1
    vision="$vision --mmproj $mmproj"
  fi
  log "vision: $VISION_MODEL as \"$VISION_MODEL_ID\", $VISION_SLOTS slots, ctx $VISION_CTX"
  # shellcheck disable=SC2086
  $SRV $vision --alias "$VISION_MODEL_ID" --jinja -ngl 99 -fa on \
    -c "$VISION_CTX" -np "$VISION_SLOTS" --host 0.0.0.0 --port 7999 &
  pids+=($!)
fi

if [ "$IMAGE_MODEL" != off ]; then
  case "$IMAGE_MODEL" in
    z-image-turbo)
      diff=$(fetch "${IMAGE_DIFFUSION:-leejet/Z-Image-Turbo-GGUF/z_image_turbo-Q4_0.gguf}") || exit 1
      vae=$(fetch "${IMAGE_VAE:-Comfy-Org/Z-Image-Turbo/split_files/vae/ae.safetensors}") || exit 1
      te=$(fetch "${IMAGE_TEXT_ENCODER:-unsloth/Qwen3-4B-GGUF/Qwen3-4B-Q4_K_M.gguf}") || exit 1
      SD_ARGS="--diffusion-model $diff --vae $vae --llm $te --backend te=${IMAGE_TEXT_ENCODER_DEVICE:-cpu} --flash-attn on --steps ${IMAGE_STEPS:-8} --cfg-scale 1.0" ;;
    *) die "unknown IMAGE_MODEL $IMAGE_MODEL (z-image-turbo or off)" ;;
  esac
  log "image: $IMAGE_MODEL on demand at :7995, unloads after ${IMAGE_IDLE_SECONDS:-300}s idle"
  PORT=7995 SD_SERVER="$GMS/bin/sd-server" SD_ARGS="$SD_ARGS ${IMAGE_EXTRA_ARGS:-}" \
    IDLE_SECONDS="${IMAGE_IDLE_SECONDS:-300}" python3 "$GMS/image_proxy.py" &
  pids+=($!)
fi

if [ -n "$TEXT_UPSTREAM" ]; then
  VU=http://127.0.0.1:7999; [ "$VISION_MODEL" = off ] && VU=
  log "vlm router: :7997, text -> $TEXT_UPSTREAM, images -> ${VU:-off}"
  PORT=7997 TEXT_UPSTREAM="$TEXT_UPSTREAM" TEXT_MODEL_ID="${TEXT_MODEL_ID:-text}" VISION_UPSTREAM="$VU" \
    VISION_MODEL_ID="$VISION_MODEL_ID" python3 "$GMS/vlm_router.py" &
  pids+=($!)
fi

[ ${#pids[@]} -gt 0 ] || { log "every service is off; nothing to run"; exec sleep infinity; }
trap 'kill "${pids[@]}" 2>/dev/null' TERM INT
wait -n "${pids[@]}"
log "a service exited; stopping the container so Docker restarts it"
kill "${pids[@]}" 2>/dev/null
exit 1
