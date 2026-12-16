import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

import mealie_mcp_needs_build as needs_build  # noqa: E402

BASE = "sha256:" + "a" * 64
OTHER_BASE = "sha256:" + "b" * 64
REF = "35b629f473268ad02044d12e54962c33808b4e6e"
OTHER_REF = "0123456789abcdef0123456789abcdef01234567"


def config(base=BASE, ref=REF):
    return {"architecture": "amd64", "os": "linux",
            "config": {"Labels": {needs_build.BASE_LABEL: base, needs_build.REF_LABEL: ref}}}


class DecideTests(unittest.TestCase):
    def decide(self, document, base=BASE, ref=REF):
        raw = document if isinstance(document, str) else json.dumps(document)
        return needs_build.decide(raw, base, ref)

    def test_missing_image_builds(self):
        for raw in ("", "\n", "null"):
            self.assertEqual(self.decide(raw), (True, "not published yet"))

    def test_unchanged_inputs_skip(self):
        self.assertEqual(self.decide(config())[0], False)

    def test_new_base_digest_builds(self):
        build, reason = self.decide(config(), base=OTHER_BASE)
        self.assertTrue(build)
        self.assertIn(OTHER_BASE, reason)

    def test_new_mcp_ref_builds(self):
        build, reason = self.decide(config(), ref=OTHER_REF)
        self.assertTrue(build)
        self.assertIn(OTHER_REF, reason)

    def test_both_changed_names_both(self):
        _, reason = self.decide(config(), base=OTHER_BASE, ref=OTHER_REF)
        self.assertIn("base image digest", reason)
        self.assertIn("MCP ref", reason)

    def test_per_platform_map_is_read(self):
        self.assertEqual(self.decide({"linux/amd64": config()})[0], False)
        self.assertTrue(self.decide({"linux/amd64": config()}, ref=OTHER_REF)[0])

    def test_missing_labels_or_bad_json_builds(self):
        self.assertTrue(self.decide({"config": {"Labels": {}}})[0])
        self.assertTrue(self.decide({"config": {}})[0])
        self.assertTrue(self.decide("{not json")[0])

    def test_wanted_inputs_are_required(self):
        with self.assertRaises(ValueError):
            needs_build.decide("", "", REF)
        with self.assertRaises(ValueError):
            needs_build.decide("", BASE, "")


if __name__ == "__main__":
    unittest.main()
