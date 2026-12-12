import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import check_upstream_template as c

BASE = """<?xml version="1.0"?>
<Container version="2">
  <Name>x</Name>
  <TemplateURL>{url}</TemplateURL>
  <Icon>{url}.png</Icon>
  <Config Name="A" Target="A" Default="1">1</Config>
</Container>"""


class CompareTests(unittest.TestCase):
    def test_url_and_icon_differences_are_ignored(self):
        self.assertEqual(c.compare(BASE.format(url="a"), BASE.format(url="b")), [])

    def test_whitespace_is_ignored(self):
        self.assertEqual(c.compare(BASE.format(url="a"), BASE.format(url="a").replace("  <", "      <")), [])

    def test_changed_config_is_reported(self):
        other = BASE.format(url="a").replace('Default="1"', 'Default="2"')
        self.assertTrue(c.compare(BASE.format(url="a"), other))

    def test_added_element_is_reported(self):
        other = BASE.format(url="a").replace("</Container>", "  <Branch><Tag>cpu</Tag></Branch>\n</Container>")
        self.assertTrue(any("Branch" in line for line in c.compare(BASE.format(url="a"), other)))


if __name__ == "__main__":
    unittest.main()
