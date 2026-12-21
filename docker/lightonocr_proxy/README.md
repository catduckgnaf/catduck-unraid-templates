# Lazy LightOnOCR Proxy

The DockerMan template runs the authenticated proxy and its llama-server worker in one container. The worker is a child process, so the proxy can reliably stop it after 45 seconds idle without Docker API access. The worker uses the pinned llama.cpp image, the selected NVIDIA GPU, read-only model mounts, and the shared GPU admission lock. The proxy has no Docker socket, host PID access, or privileged mode.

See [LightOnOCR Proxy deploy and rollback](../../README.md#lightonocr-proxy) for DockerMan installation steps, host mounts, token setup, health check, and rollback. Set a strong token in the masked `AUTH_TOKEN` field; there is no default secret. Do not expose the service outside the trusted LAN.

The template's default worker command expects `LightOnOCR-2-1B-Q8_0.gguf` and `mmproj-LightOnOCR-2-1B-Q8_0.gguf` under the mounted `/models/ocr` directory. Adjust the JSON argv array if the deployed filenames differ. The Docker health check runs `healthcheck.py`, which requests `/healthz` on the configured `LISTEN_HOST` and `LISTEN_PORT` (a `0.0.0.0` bind is probed on loopback). It opens no extra listener or port, so the exposed endpoint stays the single configured LAN address and port. The worker listens on loopback at its internal port; only the proxy is bound to the configured host LAN address.
