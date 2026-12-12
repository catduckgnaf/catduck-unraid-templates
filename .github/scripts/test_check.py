import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import check

BASE = """<?xml version="1.0"?>
<Container version="2">
  <Name>x</Name>
  <Repository>ghcr.io/o/x:latest</Repository>
  {extra}
  <Support>https://example.com</Support>
</Container>"""
BRANCH = "<Branch><Tag>{t}</Tag><TagDescription>{d}</TagDescription></Branch>"


def run(extra):
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False, encoding="utf-8") as handle:
        handle.write(BASE.format(extra=extra))
    return check.check_xml(handle.name)


class ImagePickerTests(unittest.TestCase):
    def test_missing_picker_and_no_acknowledgement_fails(self):
        self.assertTrue(any("image picker" in e for e in run("")))

    def test_single_image_acknowledgement_passes(self):
        self.assertEqual(run("<!-- single-image: only one image is published -->"), [])

    def test_one_branch_still_needs_acknowledgement(self):
        self.assertTrue(run(BRANCH.format(t="latest", d="Stable")))

    def test_two_branches_pass(self):
        self.assertEqual(run(BRANCH.format(t="latest", d="Stable") + BRANCH.format(t="cpu", d="CPU only")), [])

    def test_branch_needs_description(self):
        self.assertTrue(any("TagDescription" in e for e in run(BRANCH.format(t="latest", d="Stable") + BRANCH.format(t="cpu", d=""))))

    def test_picker_with_stale_acknowledgement_fails(self):
        both = BRANCH.format(t="latest", d="a") + BRANCH.format(t="cpu", d="b") + "<!-- single-image: x -->"
        self.assertTrue(any("remove the single-image" in e for e in run(both)))


if __name__ == "__main__":
    unittest.main()
