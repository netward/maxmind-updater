"""Offline tests for the independent Shadowrocket artifact."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from generate_module import MARKER, render, publish_module


class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.template = self.root / "template.txt"
        self.original = (
            "#!name=Traffic Rules\n#!desc=Test\n[Rule]\n"
            "DOMAIN-SUFFIX,example.org,PROXY\n"
            "DOMAIN-SUFFIX,example.ru,DIRECT\n"
            "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve\n"
            + MARKER + "\n"
            "IP-CIDR,192.0.2.1/32,DIRECT,no-resolve\n"
            "GEOIP,RU,DIRECT\n"
        )
        self.template.write_text(self.original)
        self.groups = self.root / "text"
        self.groups.mkdir()

    def test_static_template_unchanged(self):
        self.assertEqual(render(self.template, self.groups, []), self.original.encode())

    def test_dynamic_dual_stack_order_and_deduplication(self):
        (self.groups / "telegram.txt").write_text("198.51.100.0/25\n198.51.100.128/25\n2001:db8::/32\n")
        output = render(self.template, self.groups, ["telegram"]).decode()
        rule = "IP-CIDR,198.51.100.0/24,PROXY,no-resolve"
        self.assertIn(rule, output)
        self.assertIn("IP-CIDR6,2001:db8::/32,PROXY,no-resolve", output)
        self.assertLess(output.index("10.0.0.0/8"), output.index(rule))
        self.assertLess(output.index(rule), output.index(MARKER))
        self.assertTrue(output.endswith("GEOIP,RU,DIRECT\n"))

    def test_missing_group_fails(self):
        with self.assertRaises(ValueError):
            render(self.template, self.groups, ["missing"])

    def test_invalid_template_fails(self):
        self.template.write_text(self.original.replace("GEOIP,RU,DIRECT", "FINAL,PROXY"))
        with self.assertRaises(ValueError):
            render(self.template, self.groups, [])

    def test_module_release_is_independent_and_reusable(self):
        output = self.root / "geobase"
        output.mkdir()
        (output / "latest.json").write_text("geoip manifest")
        data = render(self.template, self.groups, [])
        first = publish_module(data, output)
        second = publish_module(data, output)
        self.assertEqual(first, second)
        self.assertEqual((output / "latest.json").read_text(), "geoip manifest")
        self.assertEqual((output / first["files"]["module"]).read_bytes(), data)
        self.assertEqual(json.loads((output / "module-latest.json").read_text()), first)
        third = publish_module(data + b"# comment\n", output)
        self.assertNotEqual(first["sha256"], third["sha256"])
        self.assertEqual((output / first["files"]["module"]).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
