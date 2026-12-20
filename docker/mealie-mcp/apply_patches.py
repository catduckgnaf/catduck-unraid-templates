#!/usr/bin/env python3
"""Apply the registered patches to an upstream mealie-mcp-server source tree.

Usage: apply_patches.py SRC_DIR PATCH_DIR [REPORT_FILE]

For each entry in PATCH_DIR/registry.json: when marker_text is already in SRC_DIR/marker_file, upstream has the
change, so the patch is skipped (never applied twice). Otherwise it is applied with `patch -p1`, and the marker
must be present afterwards. Any failure exits non-zero so the image build fails instead of shipping a half patch.
"""
import json
import subprocess
import sys
from pathlib import Path


def has_marker(src, entry):
    target = Path(src) / entry["marker_file"]
    return target.is_file() and entry["marker_text"] in target.read_text(encoding="utf-8")


def plan(src, entries):
    """Return [(entry, 'apply' | 'skip')] for the current source tree."""
    return [(entry, "skip" if has_marker(src, entry) else "apply") for entry in entries]


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__)
        return 2
    src, patch_dir = Path(argv[1]), Path(argv[2])
    report = Path(argv[3]) if len(argv) == 4 else None
    entries = json.loads((patch_dir / "registry.json").read_text(encoding="utf-8"))["patches"]
    lines = []
    for entry, action in plan(src, entries):
        label = f"{entry['id']} ({entry['upstream_pr']})"
        if action == "skip":
            print(f"skip  {label}: upstream already has it")
            lines.append(f"skipped {entry['id']} upstream_pr={entry['upstream_pr']}")
            continue
        result = subprocess.run(
            ["patch", "-p1", "--forward", "--no-backup-if-mismatch", "-d", str(src),
             "-i", str((patch_dir / entry["patch"]).resolve())],
            capture_output=True, text=True)
        print(result.stdout + result.stderr, end="")
        if result.returncode != 0:
            print(f"FAILED to apply {label}. If upstream changed the same code, refresh the patch or drop it "
                  "(docker/mealie-mcp/PATCHES.md).", file=sys.stderr)
            return 1
        if not has_marker(src, entry):
            print(f"FAILED: {label} applied but {entry['marker_text']!r} is not in {entry['marker_file']}",
                  file=sys.stderr)
            return 1
        print(f"apply {label}")
        lines.append(f"applied {entry['id']} upstream_pr={entry['upstream_pr']}")
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
