#!/usr/bin/env python3
"""On-demand image generation in front of stable-diffusion.cpp's sd-server.

sd-server keeps its model in VRAM while it runs, and images are rare, so this proxy starts it on the
first request and stops it after IDLE_SECONDS without one; the GPU is free the rest of the time.
Requests run one at a time (one GPU). OpenAI-shaped: POST /v1/images/generations returns
data[].b64_json. The `model` and `response_format` fields are dropped: sd-server serves the one model
it was started with (a `model` value would ask it to switch) and always answers in b64_json.

Env: PORT (default 7995), SD_SERVER (binary), SD_ARGS (model flags, shell-split), IDLE_SECONDS
(default 300), LOAD_TIMEOUT (default 300), GEN_TIMEOUT (default 600).
"""
import json
import os
import shlex
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "7995"))
SD_SERVER = os.environ.get("SD_SERVER", "/opt/gms/bin/sd-server")
SD_ARGS = shlex.split(os.environ.get("SD_ARGS", ""))
IDLE = float(os.environ.get("IDLE_SECONDS", "300"))
LOAD_TIMEOUT = float(os.environ.get("LOAD_TIMEOUT", "300"))
GEN_TIMEOUT = float(os.environ.get("GEN_TIMEOUT", "600"))
INNER_PORT = 8102
UP = f"http://127.0.0.1:{INNER_PORT}"

_proc = None
_last = time.monotonic()
_run_lock = threading.Lock()    # one generation at a time
_state_lock = threading.Lock()  # guards _proc


def log(msg):
    print(f"[image-proxy {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _alive():
    return _proc is not None and _proc.poll() is None


def _ready():
    try:
        with urllib.request.urlopen(UP + "/v1/models", timeout=3) as r:
            return b"sd-cpp-local" in r.read()
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError):
        return False


def ensure_started():
    """Start sd-server if needed and wait until its model is configured."""
    global _proc
    with _state_lock:
        if not _alive():
            cmd = [SD_SERVER, "--listen-ip", "127.0.0.1", "--listen-port", str(INNER_PORT), *SD_ARGS]
            log("starting sd-server")
            _proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + LOAD_TIMEOUT
    while time.monotonic() < deadline:
        if not _alive():
            raise RuntimeError(f"sd-server exited with code {_proc.returncode}")
        if _ready():
            return
        time.sleep(1)
    raise RuntimeError("sd-server did not become ready in time")


def stop(reason):
    global _proc
    with _state_lock:
        if _alive():
            log(f"stopping sd-server ({reason})")
            _proc.terminate()
            try:
                _proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                _proc.kill()
        _proc = None


def reaper():
    while True:
        time.sleep(15)
        if _alive() and not _run_lock.locked() and time.monotonic() - _last > IDLE:
            stop(f"idle {int(IDLE)}s")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/health", "/v1/health"):
            return self.reply(200, {"status": "ok", "sd_server": "loaded" if _alive() else "idle"})
        if self.path in ("/v1/models", "/models"):
            return self.reply(200, {"object": "list", "data": [{"id": "z-image-turbo", "object": "model"}]})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        global _last
        if self.path not in ("/v1/images/generations", "/images/generations"):
            return self.reply(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self.reply(400, {"error": {"message": "invalid JSON"}})
        if not isinstance(req.get("prompt"), str) or not req["prompt"].strip():
            return self.reply(400, {"error": {"message": "prompt is required"}})
        body = {k: v for k, v in req.items() if k not in ("model", "response_format")}
        with _run_lock:
            _last = time.monotonic()
            try:
                ensure_started()
                t = time.monotonic()
                up = urllib.request.Request(UP + "/v1/images/generations", json.dumps(body).encode(),
                                            {"Content-Type": "application/json"})
                with urllib.request.urlopen(up, timeout=GEN_TIMEOUT) as r:
                    out = json.load(r)
                log(f"generated {len(out.get('data') or [])} image(s) {body.get('size', '')} in {time.monotonic() - t:.1f}s")
                self.reply(200, out)
            except urllib.error.HTTPError as e:
                self.reply(e.code, {"error": {"message": e.read().decode(errors="replace")[:500]}})
            except Exception as e:
                self.reply(502, {"error": {"message": str(e)[:500]}})
            finally:
                _last = time.monotonic()


if __name__ == "__main__":
    threading.Thread(target=reaper, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
