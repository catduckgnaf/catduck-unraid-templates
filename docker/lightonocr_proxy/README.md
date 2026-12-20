# Lazy LightOnOCR sidecar

This is a host-side OpenAI-compatible proxy. It starts the digest-pinned L2 worker only for a request, holds the shared GPU admission lock for the worker's full lifetime, and terminates it after 45 seconds without traffic. The worker command, model paths, free-VRAM probe, token, lock path and LAN bind are deployment inputs; keep them in a root-readable private environment file, not this repository. The proxy never logs request bodies or authorization headers.

## Deploy

1. Confirm the L2 image digest and the worker's official server flags against the already validated L2 deployment. Use a worker command that runs the L2 image in server mode on loopback, on `{port}` (the default worker port is 18080), with the existing model and mmproj mounts. Do not point the worker at an existing L2 port.
2. Create a dedicated service account and a token file readable only by that account. Use the same host admission lock file used by pyannote. Configure `WORKER_COMMAND` and `VRAM_COMMAND` as JSON argv arrays, `GPU_ADMISSION_LOCK`, `TOKEN_FILE`, `LISTEN_HOST` (the intended LAN interface only), and `MIN_FREE_MIB=5500`. The VRAM command must print one integer: current free VRAM in MiB. Never put token content in environment values or command arguments.
3. Run `run.sh` under a supervisor with a restart-on-failure policy. Keep the service off public proxies and firewall it to trusted LAN callers. The script refuses worker commands without an image digest (`@sha256:`). Keep the private environment file and model/mount settings in the deployment record, not in git.
4. A client sends an OpenAI `POST /v1/chat/completions` with a Bearer token and a user message containing an `image_url` content item. The proxy accepts at most 12,000,000 request bytes by default, only one active request, and waits at most 90 seconds for worker readiness and response. Busy, lock contention, and failed preflight return HTTP 503. Adjust limits only in the private deployment environment after testing.
5. After one successful cold request, verify the response, worker exit after idle, released GPU lock and return of GPU memory to the pre-request baseline. Confirm other inference endpoints remain unchanged.

The service requires Linux, Python 3, and a worker command supported by the validated image. The worker's image and model-specific command are deliberately deployment values because this repository has no verified image digest or exact model mount configuration to publish. Do not infer or substitute them.

## Rollback

Stop and disable the proxy supervisor, then verify its child worker is gone and the shared lock is released. Remove only the proxy service and its private configuration. Do not restart, rebind, or alter L2 or Kokoro. Restore service access by removing the proxy route/firewall allowance; do not change any existing endpoint.
