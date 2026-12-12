#!/usr/bin/env python3
# Copyright (c) 2019 Selfhosters
# SPDX-License-Identifier: MIT
"""Minimal template checks adapted from the Selfhosters checker."""
import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET


SINGLE_IMAGE_MARK = "single-image:"


def check_image_picker(filename, root):
    """A template needs an image picker, or an explicit single-image acknowledgement.

    Two or more <Branch> entries make Apps ask which image to install. A template
    with only one image says so with an XML comment containing `single-image:`,
    so a missing picker is a decision, never an oversight.
    """
    branches = root.findall("Branch")
    with open(filename, encoding="utf-8") as handle:
        acknowledged = SINGLE_IMAGE_MARK in handle.read()
    errors = []
    if len(branches) >= 2:
        if acknowledged:
            errors.append("Has an image picker; remove the single-image comment")
        for branch in branches:
            if not (branch.findtext("TagDescription") or "").strip():
                errors.append(f"Branch {(branch.findtext('Tag') or '').strip()} needs a TagDescription")
    elif not acknowledged:
        errors.append(
            "Add an image picker (two or more <Branch> entries with a TagDescription each), "
            "or, if only one image exists, add <!-- single-image: why there is only one -->")
    return errors


def check_xml(filename):
    root = ET.parse(filename).getroot()
    errors = []
    if not any((root.findtext(tag) or "").strip() for tag in ("Support", "Project")):
        errors.append("Missing Support or Project link")
    for tag in ("Support", "Project"):
        value = root.findtext(tag)
        if value and not value.startswith(("https://", "http://")):
            errors.append(f"{tag} must be an HTTP(S) URL")
    if root.find("WebUI") is not None:
        match = re.search(r"\[PORT:(\d+)\]", root.findtext("WebUI") or "", re.I)
        if match and match.group(1) not in [c.get("Target") for c in root.findall("Config") if c.get("Type") == "Port"]:
            errors.append(f"WebUI port {match.group(1)} is not a configured target")
    for tag in ("Support", "Project", "Registry", "Icon", "TemplateURL"):
        value = root.findtext(tag)
        if value and not value.startswith(("https://", "http://")):
            errors.append(f"{tag} must be an HTTP(S) URL")
    repository = (root.findtext("Repository") or "").strip()
    tag = repository.rsplit("/", 1)[-1].partition(":")[2]
    if "@sha256:" in repository or re.fullmatch(r"v?\d+(\.\d+)*([-.+].*)?", tag):
        errors.append(f"Repository must not pin a version or digest: {repository}")
    for branch in root.findall("Branch"):
        branch_tag = (branch.findtext("Tag") or "").strip()
        if re.fullmatch(r"v?\d+(\.\d+)*([-.+].*)?", branch_tag):
            errors.append(f"Branch tag must not pin a version: {branch_tag}")
    errors.extend(check_image_picker(filename, root))
    for config in root.findall("Config"):
        if config.get("Name") == "SMTP_PASSWORD":
            if config.get("Mask") != "true" or (config.text or "").strip():
                errors.append("SMTP_PASSWORD must be masked and have no prefilled value")
    for error in errors:
        print(f"::error file={filename}::{error}")
    return errors


def main():
    parser = argparse.ArgumentParser(description="Unraid template checker")
    parser.add_argument("--files", nargs="+", default=None)
    args = parser.parse_args()
    files = args.files or [os.path.join("templates", f) for f in os.listdir("templates") if f.endswith(".xml")]
    errors = 0
    for filename in files:
        errors += len(check_xml(filename))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
