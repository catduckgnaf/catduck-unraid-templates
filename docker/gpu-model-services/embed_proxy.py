#!/usr/bin/env python3
"""OpenAI-style /v1/embeddings in front of llama-server running a Qwen3-Embedding model.

- input_type=query (OpenViking's query_param): each input gets Qwen3-Embedding's query instruction,
  "Instruct: <task>\\nQuery: <text>". Documents are sent as they are, as Qwen recommends.
- Every vector is cut to DIM (Matryoshka) and L2-normalized again.

Env: UPSTREAM (llama-server base URL), DIM (default 1024), TASK (the query instruction), PORT (default 7998),
MODEL_ID (name reported to clients, default qwen3-embedding).
"""
import base64
import json
import math
import struct
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UP = os.environ.get("UPSTREAM", "http://127.0.0.1:8096")
DIM = int(os.environ.get("DIM", "1024"))
TASK = os.environ.get("TASK", "Given a search query, retrieve relevant passages that answer the query")
PORT = int(os.environ.get("PORT", "7998"))
MODEL_ID = os.environ.get("MODEL_ID", "qwen3-embedding")


def cut(v):
    v = v[:DIM]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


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
            try:
                urllib.request.urlopen(UP + "/health", timeout=3).read()
                return self.reply(200, {"status": "ok", "dim": DIM})
            except Exception as e:
                return self.reply(503, {"status": "upstream down", "error": str(e)[:200]})
        if self.path in ("/v1/models", "/models"):
            return self.reply(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model"}]})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/v1/embeddings", "/embeddings"):
            return self.reply(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            inp = req.get("input", [])
            inp = [inp] if isinstance(inp, str) else list(inp)
            if not all(isinstance(x, str) for x in inp):
                return self.reply(400, {"error": {"message": "text input only"}})
            if req.get("input_type") == "query":
                inp = ["Instruct: %s\nQuery: %s" % (TASK, x) for x in inp]
            up_req = urllib.request.Request(UP + "/v1/embeddings", json.dumps({"model": "x", "input": inp}).encode(),
                                            {"Content-Type": "application/json"})
            up = json.load(urllib.request.urlopen(up_req, timeout=300))
            data = sorted(up["data"], key=lambda d: d["index"])
            b64 = req.get("encoding_format") == "base64"  # (the OpenAI SDK's default: little-endian float32, base64)
            out = [{"object": "embedding", "index": i,
                    "embedding": base64.b64encode(struct.pack("<%df" % DIM, *cut(d["embedding"]))).decode() if b64
                    else cut(d["embedding"])} for i, d in enumerate(data)]
            self.reply(200, {"object": "list", "model": req.get("model", MODEL_ID), "data": out,
                             "usage": up.get("usage", {"prompt_tokens": 0, "total_tokens": 0})})
        except urllib.error.HTTPError as e:
            self.reply(e.code, {"error": {"message": e.read().decode()[:500]}})
        except Exception as e:
            self.reply(502, {"error": {"message": str(e)[:500]}})


ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
