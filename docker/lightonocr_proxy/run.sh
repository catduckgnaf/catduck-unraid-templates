#!/bin/sh
set -eu
cd "$(dirname "$0")"
: "${WORKER_COMMAND:?set WORKER_COMMAND as a JSON argv array}"
: "${GPU_ADMISSION_LOCK:?set GPU_ADMISSION_LOCK to the shared host lock path}"
: "${TOKEN_FILE:?set TOKEN_FILE to a file readable only by the service account}"
: "${VRAM_COMMAND:?set VRAM_COMMAND as a JSON argv array returning free MiB on stdout}"
: "${LISTEN_HOST:?set LISTEN_HOST to the LAN bind address}"
case "$WORKER_COMMAND" in
  *@sha256:*) ;;
  *) echo "WORKER_COMMAND must reference a digest-pinned worker image" >&2; exit 2 ;;
esac
exec python3 server.py
