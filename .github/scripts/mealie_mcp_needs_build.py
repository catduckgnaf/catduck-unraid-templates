#!/usr/bin/env python3
"""Decide whether the published mealie-mcp image is out of date.

The image records its inputs as labels: the digest of the Mealie base image and the upstream MCP ref it was
built from. The scheduled run rebuilds only when either differs from what is wanted now.

Reads the published image's config JSON on stdin (the output of
`docker buildx imagetools inspect IMAGE --format '{{json .Image}}'`; empty when the tag does not exist yet) and
prints `build=true|false` and `reason=...` lines for $GITHUB_OUTPUT.
"""
import argparse
import json
import sys

BASE_LABEL = "net.catduck.mealie-mcp.base-digest"
REF_LABEL = "net.catduck.mealie-mcp.mcp-ref"


def find_labels(document):
    """Return the label map from an image config, or from a per-platform map of image configs."""
    if not isinstance(document, dict):
        return {}
    config = document.get("config")
    if isinstance(config, dict) and isinstance(config.get("Labels"), dict):
        return config["Labels"]
    if isinstance(document.get("Labels"), dict):
        return document["Labels"]
    for value in document.values():
        labels = find_labels(value) if isinstance(value, dict) else {}
        if labels:
            return labels
    return {}


def decide(raw, base_digest, mcp_ref):
    """Return (build, reason) for the published image config text `raw`."""
    if not base_digest or not mcp_ref:
        raise ValueError("base digest and MCP ref are both required")
    raw = (raw or "").strip()
    if not raw or raw == "null":
        return True, "not published yet"
    try:
        labels = find_labels(json.loads(raw))
    except json.JSONDecodeError:
        return True, "published image config is unreadable"
    if not labels.get(BASE_LABEL) or not labels.get(REF_LABEL):
        return True, "published image has no input labels"
    changed = []
    if labels[BASE_LABEL] != base_digest:
        changed.append(f"base image digest {labels[BASE_LABEL]} -> {base_digest}")
    if labels[REF_LABEL] != mcp_ref:
        changed.append(f"MCP ref {labels[REF_LABEL]} -> {mcp_ref}")
    if changed:
        return True, "; ".join(changed)
    return False, "base image digest and MCP ref are unchanged"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-digest", required=True)
    parser.add_argument("--mcp-ref", required=True)
    args = parser.parse_args()
    build, reason = decide(sys.stdin.read(), args.base_digest, args.mcp_ref)
    print(f"build={'true' if build else 'false'}")
    print(f"reason={reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
