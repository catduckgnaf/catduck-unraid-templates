#!/usr/bin/env python3
"""/rerank in front of llama-server running bge-reranker-v2-m3.

llama-server returns raw logits; Infinity (which this replaces) returned sigmoid probabilities in 0..1.
Clients such as OpenViking replace vector scores with rerank scores and apply a 0..1 threshold, so every
relevance_score is passed through a sigmoid here. Results keep llama-server's order and indexes.
Documents longer than the model's 8192-token window are truncated with the model's own tokenizer
(Infinity truncated silently; llama-server rejects the whole request instead).

Env: UPSTREAM (llama-server base URL), PORT (default 7996), MAX_TOKENS (default 8192).
"""
import json
import math
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UP = os.environ.get("UPSTREAM", "http://127.0.0.1:8100")
PORT = int(os.environ.get("PORT", "7996"))


MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "8192"))  # bge-reranker-v2-m3 maximum (query + document)


def call(path, payload):
    req = urllib.request.Request(UP + path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def fit(doc, budget):
    """Truncate a document to `budget` model tokens, as Infinity did; llama-server refuses longer input."""
    if not isinstance(doc, str) or len(doc) < budget:  # under budget characters means under budget tokens
        return doc
    tokens = call("/tokenize", {"content": doc})["tokens"]
    if len(tokens) <= budget:
        return doc
    return call("/detokenize", {"tokens": tokens[:budget]})["content"]


def sigmoid(x):
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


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
                return self.reply(200, {"status": "ok"})
            except Exception as e:
                return self.reply(503, {"status": "upstream down", "error": str(e)[:200]})
        if self.path in ("/v1/models", "/models"):
            return self.reply(200, {"object": "list", "data": [{"id": "BAAI/bge-reranker-v2-m3", "object": "model"}]})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/rerank", "/v1/rerank"):
            return self.reply(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            # Query plus document must fit MAX_TOKENS: the query gets at most three quarters of it
            # (as OpenViking splits it), each document what is left after the query and special tokens.
            query = fit(req.get("query", ""), MAX_TOKENS * 3 // 4)
            q_tokens = len(call("/tokenize", {"content": query})["tokens"])
            budget = MAX_TOKENS - q_tokens - 16
            body = {"query": query, "documents": [fit(d, budget) for d in req.get("documents", [])]}
            if req.get("top_n") is not None:
                body["top_n"] = req["top_n"]
            up_req = urllib.request.Request(UP + "/rerank", json.dumps(body).encode(), {"Content-Type": "application/json"})
            up = json.load(urllib.request.urlopen(up_req, timeout=120))
            results = [{"index": r["index"], "relevance_score": sigmoid(float(r["relevance_score"]))}
                       for r in up.get("results", [])]
            return self.reply(200, {"object": "list", "model": "BAAI/bge-reranker-v2-m3", "results": results})
        except Exception as e:
            return self.reply(502, {"error": {"message": str(e)[:300]}})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
