#!/usr/bin/env python3
"""Download the gated pyannote Community-1 files at a pinned revision and verify them.

Standard library only. The Hugging Face token is read from stdin, never from argv,
the environment or a file, and is never printed. It is sent only to huggingface.co:
redirects to a CDN host are followed without the Authorization header.

    bw-secret huggingface.co notes | python3 fetch_model.py --token-stdin --dest DIR

Files are written to a private staging directory, checked against the sha256 and
size in model-manifest.json, made read-only, then the directory is renamed into
place. A directory that already verifies is left alone.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
HF_HOST = "huggingface.co"
TOKEN_RE = re.compile(r"hf_[A-Za-z0-9]{20,}")
MAX_REDIRECTS = 5


class FetchError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def extract_token(text):
    """Accept a bare token or a note such as 'read-only token: hf_...'."""
    match = TOKEN_RE.search(text or "")
    if not match:
        raise FetchError("stdin did not contain a Hugging Face token (hf_...)")
    return match.group(0)


def open_with_auth(url, token, opener=None):
    """GET url, sending the token only while the host is huggingface.co over https."""
    opener = opener or _opener
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https":
            raise FetchError("refusing a non-https URL")
        headers = {"User-Agent": "catduck-pyannote-fetch/1"}
        if parts.hostname == HF_HOST:
            headers["Authorization"] = f"Bearer {token}"
        try:
            return opener.open(urllib.request.Request(url, headers=headers), timeout=60)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                url = urllib.parse.urljoin(url, exc.headers["Location"])
                continue
            hint = " (token invalid, or gated conditions not accepted)" if exc.code in (401, 403) else ""
            raise FetchError(f"HTTP {exc.code} for {parts.path}{hint}") from None
    raise FetchError("too many redirects")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def file_ok(path, entry):
    return path.is_file() and not path.is_symlink() and path.stat().st_size == entry["size"] \
        and sha256_file(path) == entry["sha256"]


def dir_ok(dest, manifest):
    return dest.is_dir() and all(file_ok(dest / e["path"], e) for e in manifest["files"])


def download(manifest, entry, target, token, opener=None):
    url = f"https://{HF_HOST}/{manifest['repo_id']}/resolve/{manifest['revision']}/{urllib.parse.quote(entry['path'])}"
    target.parent.mkdir(parents=True, exist_ok=True)
    h, size = hashlib.sha256(), 0
    with open_with_auth(url, token, opener) as resp, open(target, "wb") as out:
        for block in iter(lambda: resp.read(1 << 20), b""):
            size += len(block)
            if size > entry["size"]:
                raise FetchError(f"{entry['path']} is larger than the manifest size")
            h.update(block)
            out.write(block)
    if size != entry["size"] or h.hexdigest() != entry["sha256"]:
        raise FetchError(f"{entry['path']} failed sha256/size verification")


def fetch(manifest, dest, token, opener=None):
    dest = Path(dest)
    if dir_ok(dest, manifest):
        return "already-verified"
    if dest.exists():
        raise FetchError(f"{dest} exists but does not verify; move it aside and rerun")
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.partial.", dir=dest.parent))
    os.chmod(staging, 0o700)
    try:
        for entry in manifest["files"]:
            download(manifest, entry, staging / entry["path"], token, opener)
        for path in staging.rglob("*"):
            os.chmod(path, 0o555 if path.is_dir() else 0o444)
        os.chmod(staging, 0o555)
        os.rename(staging, dest)
    except BaseException:
        for path in [staging, *staging.rglob("*")]:
            if path.exists():
                os.chmod(path, stat.S_IRWXU)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return "downloaded"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--token-stdin", action="store_true", required=True,
                   help="read the token from stdin (the only supported source)")
    p.add_argument("--dest", required=True, help="final model directory; must not exist unless it already verifies")
    p.add_argument("--manifest", default=str(HERE / "model-manifest.json"))
    args = p.parse_args(argv)
    token = None
    try:
        token = extract_token(sys.stdin.read(4096))
        manifest = json.loads(Path(args.manifest).read_text())
        status = fetch(manifest, args.dest, token)
    except (FetchError, OSError, ValueError) as exc:
        message = str(exc)
        if token:
            message = message.replace(token, "***")
        print(f"fetch_model: error: {message}", file=sys.stderr)
        return 1
    print(f"fetch_model: {status}: {args.dest} (revision {manifest['revision']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
