#!/usr/bin/env python3
"""Compare a template here with the maintainer's own copy upstream.

Notification only: opens (or updates) one `upstream-template` issue per
template when the upstream copy differs, and closes it once they match.
It never edits a template. TemplateURL and Icon are expected to differ
(ours point at this repo) and are ignored.

Usage:
  check_upstream_template.py            # compare, print the diff, exit 1 if different
  check_upstream_template.py --report   # also open/update/close the GitHub issue
"""
import argparse
import difflib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET

# template here -> (upstream repo, path, ref)
WATCHED = {
    "templates/subgen.xml": ("McCloudS/subgen", "subgen.xml", "main"),
}
IGNORED_TAGS = {"TemplateURL", "Icon"}
LABEL = "upstream-template"


def normalize(xml_text):
    """Return a list of comparable lines, ignoring whitespace and IGNORED_TAGS."""
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    lines = []

    def walk(node, depth):
        if depth == 1 and node.tag in IGNORED_TAGS:
            return
        attrs = " ".join(f'{k}="{v}"' for k, v in sorted(node.attrib.items()))
        text = " ".join((node.text or "").split())
        lines.append(f"{'  ' * depth}<{node.tag}{(' ' + attrs) if attrs else ''}>{text}")
        for child in node:
            walk(child, depth + 1)

    walk(root, 0)
    return lines


def compare(ours_text, theirs_text):
    return list(difflib.unified_diff(
        normalize(ours_text), normalize(theirs_text), "ours", "upstream", lineterm="", n=1))


def fetch_upstream(repo, path, ref):
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/contents/{path}?ref={ref}", "--jq", ".content"],
        check=True, capture_output=True, text=True).stdout
    import base64
    return base64.b64decode(out).decode()


def gh(*args):
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def report(template, repo, ref, diff):
    title = f"Upstream template differs: {template}"
    found = json.loads(gh("issue", "list", "--label", LABEL, "--state", "open",
                          "--search", f'"{title}" in:title', "--json", "number,title"))
    number = next((i["number"] for i in found if i["title"] == title), None)
    if not diff:
        if number:
            gh("issue", "close", str(number), "--comment", "Templates match again.")
        return
    body = (f"`{repo}` `{ref}` has a different `{template.split('/')[-1]}` than this repository "
            f"(TemplateURL and Icon are ignored).\n\n```diff\n" + "\n".join(diff) + "\n```\n\n"
            "Review it and sync what should carry over. This issue closes itself once they match.")
    subprocess.run(["gh", "label", "create", LABEL, "--color", "BFD4F2",
                    "--description", "Upstream template changed"], capture_output=True)
    if number:
        gh("issue", "edit", str(number), "--body", body)
    else:
        gh("issue", "create", "--title", title, "--label", LABEL, "--body", body)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--ref", help="override the upstream ref for every watched template")
    args = parser.parse_args(argv)
    differs = False
    for template, (repo, path, ref) in WATCHED.items():
        ref = args.ref or ref
        with open(template, encoding="utf-8") as handle:
            ours = handle.read()
        diff = compare(ours, fetch_upstream(repo, path, ref))
        differs = differs or bool(diff)
        print(f"{template} vs {repo}@{ref}: {'DIFFERS' if diff else 'in sync'}")
        if diff:
            print("\n".join(diff))
        if args.report:
            report(template, repo, ref, diff)
    return 1 if differs and not args.report else 0


if __name__ == "__main__":
    sys.exit(main())
