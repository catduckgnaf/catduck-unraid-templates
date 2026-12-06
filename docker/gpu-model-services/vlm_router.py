#!/usr/bin/env python3
"""VLM router on :7997: one OpenAI chat endpoint that sends images to vision and text to a text model.

Made for clients with a single VLM slot (for example OpenViking) whose text model cannot read images:
  - requests with an image part -> the vision server here (VISION_UPSTREAM, model VISION_MODEL_ID)
  - everything else             -> TEXT_UPSTREAM (any OpenAI-compatible server), unchanged
If the chosen upstream is unreachable or times out, it answers 503 so the client can fail over to its
next credential. Upstream HTTP errors pass through unchanged.

Env: PORT (7997), TEXT_UPSTREAM (required, OpenAI base URL without /v1), TEXT_MODEL_ID (listed in
/v1/models), VISION_UPSTREAM (http://127.0.0.1:7999; empty = images get 503), VISION_MODEL_ID (vision),
VISION_MAX_TOKENS (4096), TIMEOUT (175).
"""
import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "7997"))
TEXT = os.environ.get("TEXT_UPSTREAM", "").rstrip("/")
TEXT_ID = os.environ.get("TEXT_MODEL_ID", "text")
VISION_ID = os.environ.get("VISION_MODEL_ID", "vision")
VISION = os.environ.get("VISION_UPSTREAM", "http://127.0.0.1:7999").rstrip("/")
VISION_MAX = int(os.environ.get("VISION_MAX_TOKENS", "4096"))
TIMEOUT = float(os.environ.get("TIMEOUT", "175"))


def has_image(req):
    for m in req.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") in ("image_url", "image", "input_image") for p in c):
            return True
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def unavailable(self, route, why):
        print(f"[vlm-router] {route} upstream unavailable: {why}", flush=True)
        self.send(503, {"error": {"message": f"{route} upstream unavailable: {why}"[:300], "type": "service_unavailable"}})

    def do_GET(self):
        if self.path in ("/health", "/v1/health"):
            return self.send(200, {"status": "ok", "text": TEXT, "vision": VISION or "off"})
        if self.path in ("/v1/models", "/models"):
            data = [{"id": TEXT_ID, "object": "model"}] + ([{"id": VISION_ID, "object": "model"}] if VISION else [])
            return self.send(200, {"object": "list", "data": data})
        self.send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        if self.path not in ("/v1/chat/completions", "/chat/completions"):
            return self.send(404, {"error": {"message": "not found"}})
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            req = json.loads(raw or b"{}")
        except ValueError:
            return self.send(400, {"error": {"message": "invalid JSON", "type": "invalid_request_error"}})
        if has_image(req):
            if not VISION:
                return self.unavailable("vision", "vision route is off")
            route, base = "vision", VISION
            req["model"] = VISION_ID
            req["max_tokens"] = min(int(req.get("max_tokens") or VISION_MAX), VISION_MAX)
            req.pop("stream", None)
            body = json.dumps(req).encode()
        else:
            if not TEXT:
                return self.unavailable("text", "TEXT_UPSTREAM is not set")
            route, base, body = "text", TEXT, raw
        headers = {"Content-Type": "application/json"}
        if self.headers.get("Authorization"):
            headers["Authorization"] = self.headers["Authorization"]
        try:
            with urllib.request.urlopen(urllib.request.Request(base + "/v1/chat/completions", body, headers), timeout=TIMEOUT) as r:
                return self.send(r.status, r.read(), r.headers.get("Content-Type", "application/json"))
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                return self.unavailable(route, f"HTTP {e.code}")
            return self.send(e.code, e.read(), e.headers.get("Content-Type", "application/json"))
        except Exception as e:  # connection refused, reset, timeout
            return self.unavailable(route, f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    print(f"[vlm-router] :{PORT} text -> {TEXT}, images -> {VISION or 'off'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
