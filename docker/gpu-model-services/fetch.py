#!/usr/bin/env python3
"""Resolve a model file spec to a local path, downloading it from Hugging Face when needed.

  fetch.py SPEC  ->  prints the absolute path of the file

SPEC is either a file that already exists (absolute, or relative to $MODELS) or a Hugging Face file
reference `owner/repo/path/in/repo` (optionally `owner/repo@revision/path`). Downloads go to
$MODELS/hf-files/<owner>--<repo>/<path>, through a .part file that is renamed only when complete, so
an interrupted download is retried on the next start instead of being used half-written.
HF_TOKEN, when set, is sent for gated or private repositories. Stdlib only.
"""
import os
import shutil
import sys
import urllib.request

MODELS = os.environ.get("MODELS", "/models")


def resolve(spec: str) -> str:
    spec = spec.strip()
    for candidate in (spec, os.path.join(MODELS, spec)):
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    parts = spec.split("/")
    if len(parts) < 3 or spec.startswith("/"):
        raise SystemExit(f"fetch: {spec!r} is neither a file under {MODELS} nor owner/repo/path on Hugging Face")
    owner, repo, path = parts[0], parts[1], "/".join(parts[2:])
    repo, _, revision = repo.partition("@")
    dest = os.path.join(MODELS, "hf-files", f"{owner}--{repo}", path)
    if os.path.isfile(dest):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    url = f"https://huggingface.co/{owner}/{repo}/resolve/{revision or 'main'}/{path}"
    headers = {"User-Agent": "gpu-model-services"}
    if os.environ.get("HF_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["HF_TOKEN"]
    print(f"fetch: downloading {owner}/{repo}/{path}", file=sys.stderr, flush=True)
    part = dest + ".part"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r, open(part, "wb") as f:
        shutil.copyfileobj(r, f, 8 << 20)
    os.replace(part, dest)
    return dest


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: fetch.py SPEC")
    print(resolve(sys.argv[1]))
