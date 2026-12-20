#!/usr/bin/env python3
"""Tell us when a patch carried in the mealie-mcp image has been merged upstream.

Reads docker/mealie-mcp/patches/registry.json. For each patch it asks GitHub for the state of the upstream pull
request and looks for the patch's marker text in the upstream default branch. Notification only: it opens (or
updates) one `mealie-mcp-patch` issue per patch when upstream has it, and closes the issue once the patch is
removed from the registry. It never edits the registry. The image build already skips a patch whose marker is
upstream (docker/mealie-mcp/apply_patches.py), so a merged patch is never applied twice; this only says it is time
to delete the patch file and the entry.

Usage:
  check_mealie_mcp_patches.py            # print the status of every patch, exit 1 if any can be dropped
  check_mealie_mcp_patches.py --report   # also open/close the GitHub issues
"""
import argparse
import json
import subprocess
import sys

REGISTRY = "docker/mealie-mcp/patches/registry.json"
UPSTREAM = "rldiao/mealie-mcp-server"
LABEL = "mealie-mcp-patch"


def gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def upstream_state(pr_ref):
    """(state, merged) of an `owner/repo#N` pull request."""
    repo, number = pr_ref.split("#")
    data = json.loads(gh("api", f"repos/{repo}/pulls/{number}", "--jq", "{state: .state, merged: .merged}"))
    return data["state"], bool(data["merged"])


def marker_upstream(entry):
    """True when the upstream default branch already contains the patch's marker text."""
    path = entry["marker_file"]
    out = subprocess.run(["gh", "api", f"repos/{UPSTREAM}/contents/{path}", "--jq", ".content"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return False
    import base64
    return entry["marker_text"] in base64.b64decode(out.stdout).decode("utf-8", "replace")


def classify(state, merged, marker):
    """Return (status, can_drop)."""
    if marker:
        return ("upstream has the change" + (" (PR merged)" if merged else ""), True)
    if merged:
        return ("PR merged but the marker is not on the default branch: check by hand (renamed or reworked?)", False)
    if state == "closed":
        return ("PR closed without merging: keep the patch or reopen upstream", False)
    return ("PR still open: keep the patch", False)


def report(entry, status, can_drop):
    title = f"Mealie MCP patch can be dropped: {entry['id']}"
    found = json.loads(gh("issue", "list", "--label", LABEL, "--state", "open", "--search",
                          f'"{title}" in:title', "--json", "number,title"))
    number = next((i["number"] for i in found if i["title"] == title), None)
    if not can_drop:
        if number:
            gh("issue", "close", str(number), "--comment", "The marker is no longer upstream; keeping the patch.")
        return
    body = (f"`{entry['upstream_pr']}`: {status}.\n\nThe image build skips this patch automatically, so nothing is "
            f"applied twice. To finish: delete `docker/mealie-mcp/patches/{entry['patch']}` and its entry in "
            "`docker/mealie-mcp/patches/registry.json`, update `docker/mealie-mcp/PATCHES.md`, and the "
            "instructions variables then come from upstream. This issue closes once the entry is gone.")
    subprocess.run(["gh", "label", "create", LABEL, "--color", "BFD4F2",
                    "--description", "A carried Mealie MCP patch is now upstream"], capture_output=True)
    if number:
        gh("issue", "edit", str(number), "--body", body)
    else:
        gh("issue", "create", "--title", title, "--label", LABEL, "--body", body)


def close_removed(entries):
    """Close issues for patches that are no longer in the registry."""
    live = {f"Mealie MCP patch can be dropped: {e['id']}" for e in entries}
    for issue in json.loads(gh("issue", "list", "--label", LABEL, "--state", "open", "--json", "number,title")):
        if issue["title"] not in live:
            gh("issue", "close", str(issue["number"]), "--comment", "The patch is gone from the registry.")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args(argv)
    with open(REGISTRY, encoding="utf-8") as handle:
        entries = json.load(handle)["patches"]
    droppable = False
    for entry in entries:
        state, merged = upstream_state(entry["upstream_pr"])
        status, can_drop = classify(state, merged, marker_upstream(entry))
        droppable = droppable or can_drop
        print(f"{entry['id']} ({entry['upstream_pr']}): {status}")
        if args.report:
            report(entry, status, can_drop)
    if args.report:
        close_removed(entries)
    return 1 if droppable and not args.report else 0


if __name__ == "__main__":
    sys.exit(main())
