import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(ROOT / "docker" / "mealie-mcp"))
import apply_patches as a  # noqa: E402
import check_mealie_mcp_patches as c  # noqa: E402

ENTRY = {"id": "x", "patch": "x.patch", "upstream_pr": "o/r#1", "marker_file": "src/server.py", "marker_text": "MARK"}


class PlanTests(unittest.TestCase):
    def tree(self, text):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        (Path(d.name) / "src").mkdir()
        (Path(d.name) / "src" / "server.py").write_text(text, encoding="utf-8")
        return d.name

    def test_applies_when_marker_missing(self):
        self.assertEqual(a.plan(self.tree("nothing"), [ENTRY])[0][1], "apply")

    def test_skips_when_upstream_already_has_marker(self):
        self.assertEqual(a.plan(self.tree("x MARK y"), [ENTRY])[0][1], "skip")

    def test_missing_marker_file_means_apply(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(a.plan(d, [ENTRY])[0][1], "apply")


class RegistryTests(unittest.TestCase):
    def test_every_registered_patch_file_exists_and_has_its_marker(self):
        base = ROOT / "docker" / "mealie-mcp" / "patches"
        for entry in json.loads((base / "registry.json").read_text())["patches"]:
            self.assertTrue((base / entry["patch"]).is_file(), entry["patch"])
            self.assertIn(entry["marker_text"], (base / entry["patch"]).read_text())
            self.assertRegex(entry["upstream_pr"], r"^[\w.-]+/[\w.-]+#\d+$")


class ClassifyTests(unittest.TestCase):
    def test_marker_upstream_can_drop(self):
        self.assertTrue(c.classify("closed", True, True)[1])

    def test_open_pr_keeps_patch(self):
        self.assertFalse(c.classify("open", False, False)[1])

    def test_merged_without_marker_needs_a_human(self):
        status, drop = c.classify("closed", True, False)
        self.assertFalse(drop)
        self.assertIn("by hand", status)

    def test_closed_unmerged_keeps_patch(self):
        self.assertFalse(c.classify("closed", False, False)[1])


if __name__ == "__main__":
    unittest.main()
