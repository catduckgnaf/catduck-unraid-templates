#!/usr/bin/env python3
"""Container health probe for the configured proxy bind address and port.

The proxy binds only LISTEN_HOST:LISTEN_PORT (a LAN address under host
networking), so loopback would never answer. Probe the same address the
service was told to bind, without adding any listener.
"""
import os
import sys
import urllib.request


def health_url(env=None):
    env = os.environ if env is None else env
    host = (env.get("LISTEN_HOST") or "").strip()
    port = int((env.get("LISTEN_PORT") or "8097").strip())
    if not host:
        raise RuntimeError("LISTEN_HOST is required")
    if host in ("0.0.0.0", "::"):
        # Wildcard binds are not valid connect targets on every platform.
        host = "127.0.0.1" if host == "0.0.0.0" else "::1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/healthz"


def main():
    try:
        with urllib.request.urlopen(health_url(), timeout=2) as response:
            if response.status != 200 or response.read() != b"ok":
                return 1
    except Exception:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
