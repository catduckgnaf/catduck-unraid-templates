#!/bin/sh
# On-demand host launcher: one `docker run --rm` per invocation, nothing resident.
#
#   DIARIZE_IMAGE=ghcr.io/catduckgnaf/pyannote-diarize@sha256:... \
#   DIARIZE_MODEL_DIR=/mnt/user/appdata/pyannote/models/pyannote-speaker-diarization-community-1 \
#   GPU_LOCK_FILE=/mnt/user/appdata/gpu-admission.lock \
#   NVIDIA_GPU_UUID=GPU-... \
#   run-diarize.sh --input /path/in.wav --output /path/out/result.json [-- extra diarize.py flags]
#
# The container, not this script, holds the GPU admission flock (taking it here
# too would make the container's flock fail). This script only rejects early on
# a bad image reference, bad paths or free VRAM below the floor, then runs the
# container in the foreground under a wall-clock timeout.
set -eu

usage() {
  cat <<'EOF'
usage: run-diarize.sh --input FILE --output FILE.json [-- extra diarize.py flags]

Environment (required):
  DIARIZE_IMAGE        image reference pinned by digest (repo@sha256:...)
  DIARIZE_MODEL_DIR    host directory produced by fetch_model.py (mounted read-only)
  GPU_LOCK_FILE        existing shared host GPU admission lock file
  NVIDIA_GPU_UUID      GPU the container may see (nvidia-smi -L)
Environment (optional):
  MIN_FREE_MIB         prelaunch free-VRAM floor, default 5500 (admission floor only)
  DIARIZE_TIMEOUT_SECONDS  wall-clock limit for the container, default 2400
  DIARIZE_MEMORY       container RAM limit, default 12g
  VRAM_COMMAND         command printing free MiB, default nvidia-smi query
Exit codes: 0 ok; 2 usage/config; 12 prelaunch VRAM below floor; 124 timed out;
otherwise the container's diarize.py code (10 input, 11 lock held, 12 VRAM, 13 model,
14 inference, 15 schema, 16 output).
The input is mounted read-only; only the output directory is writable.
EOF
}

die() { echo "run-diarize: $1" >&2; exit "${2:-2}"; }

input="" output=""
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --input) [ $# -ge 2 ] || die "--input needs a value"; input=$2; shift 2 ;;
    --output) [ $# -ge 2 ] || die "--output needs a value"; output=$2; shift 2 ;;
    --) shift; break ;;
    *) die "unknown argument: $1 (see --help; extra diarize.py flags go after --)" ;;
  esac
done
[ -n "$input" ] && [ -n "$output" ] || { usage >&2; exit 2; }

: "${DIARIZE_IMAGE:?set DIARIZE_IMAGE to a digest-pinned image}"
: "${DIARIZE_MODEL_DIR:?set DIARIZE_MODEL_DIR}"
: "${GPU_LOCK_FILE:?set GPU_LOCK_FILE to the shared host lock file}"
: "${NVIDIA_GPU_UUID:?set NVIDIA_GPU_UUID}"
case "$DIARIZE_IMAGE" in
  *@sha256:????????????????????????????????????????????????????????????????) ;;
  *) die "DIARIZE_IMAGE must be pinned by a full sha256 digest" ;;
esac
MIN_FREE_MIB=${MIN_FREE_MIB:-5500}
TIMEOUT=${DIARIZE_TIMEOUT_SECONDS:-2400}
MEMORY=${DIARIZE_MEMORY:-12g}
case "$MIN_FREE_MIB$TIMEOUT" in *[!0-9]*) die "MIN_FREE_MIB and DIARIZE_TIMEOUT_SECONDS must be integers" ;; esac

[ -f "$input" ] && [ ! -L "$input" ] || die "input is not a regular file: $input"
[ -d "$DIARIZE_MODEL_DIR" ] || die "model directory missing: $DIARIZE_MODEL_DIR"
[ -e "$GPU_LOCK_FILE" ] || die "GPU lock file does not exist (never created here): $GPU_LOCK_FILE"
out_dir=$(dirname -- "$output"); out_name=$(basename -- "$output")
[ -d "$out_dir" ] || die "output directory does not exist: $out_dir"
in_dir=$(cd -- "$(dirname -- "$input")" && pwd -P); in_name=$(basename -- "$input")
out_dir=$(cd -- "$out_dir" && pwd -P)
[ "$in_dir" != "$out_dir" ] || die "output directory must differ from the input directory (input stays read-only)"
case "$out_name" in *.json) ;; *) die "output must end in .json" ;; esac

if [ -n "${VRAM_COMMAND:-}" ]; then
  free=$(sh -c "$VRAM_COMMAND") || die "VRAM probe failed" 12
else
  free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits) || die "VRAM probe failed" 12
fi
case "$free" in ''|*[!0-9]*) die "VRAM probe must print exactly one integer" 12 ;; esac
[ "$free" -ge "$MIN_FREE_MIB" ] || die "free VRAM ${free} MiB is below the ${MIN_FREE_MIB} MiB admission floor; not launching" 12

name="pyannote-diarize-active"   # a fixed name also makes a second concurrent docker run fail fast
exec timeout --signal=TERM --kill-after=30 "$TIMEOUT" docker run --rm --init \
  --name "$name" \
  --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES="$NVIDIA_GPU_UUID" -e NVIDIA_DRIVER_CAPABILITIES=compute,utility \
  --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --pids-limit 256 --memory "$MEMORY" --stop-timeout 20 \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,noexec,nosuid,size=1g \
  -v "$in_dir/$in_name:/input/$in_name:ro" \
  -v "$out_dir:/output:rw" \
  -v "$DIARIZE_MODEL_DIR:/models/pyannote-speaker-diarization-community-1:ro" \
  -v "$GPU_LOCK_FILE:/run/gpu-admission.lock" \
  "$DIARIZE_IMAGE" \
  --input "/input/$in_name" --output "/output/$out_name" "$@"
