"""Offline tests for strict RU-only Shadowrocket exports."""
import ipaddress
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from generate_module import render, publish_module, run, domain_suffixes


class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.country = self.root / "current/country"
        self.country.mkdir(parents=True)
        self.domains = self.root / "base/ru-domains.txt"
        self.domains.parent.mkdir()
        self.domains.write_text("# comments\nVK.COM\nvk.com.\nexample.ru\nпример.рф\nyandex.com\n")
        self.locations = self.country / "GeoLite2-Country-Locations-en.csv"
        self.locations.write_text("geoname_id,country_iso_code\n1,RU\n2,US\n3,RU\n")
        self.v4 = self.country / "GeoLite2-Country-Blocks-IPv4.csv"
        self.v6 = self.country / "GeoLite2-Country-Blocks-IPv6.csv"
        self.header = "network,geoname_id,registered_country_geoname_id,represented_country_geoname_id\n"
        self.v4.write_text(self.header +
            "192.0.2.0/25,1,2,\n"
            "192.0.2.128/25,3,2,\n"
            "198.51.100.0/24,2,1,1\n"
            "203.0.113.0/24,,1,\n"
            "192.0.2.0/25,1,2,\n")
        self.v6.write_text(self.header + "2001:db8::/48,1,2,\n2001:db8:1::/48,2,1,\n")

    def test_only_ru_domain_and_exact_geolocated_networks(self):
        rules = [line for line in render(self.country, self.domains).decode().splitlines()
                 if line and not line.startswith("#") and line != "[Rule]"]
        self.assertEqual(rules, [
            "DOMAIN-SUFFIX,ru,DIRECT",
            "DOMAIN-SUFFIX,xn--p1ai,DIRECT",
            "DOMAIN-SUFFIX,su,DIRECT",
            "DOMAIN-SUFFIX,vk.com,DIRECT",
            "DOMAIN-SUFFIX,yandex.com,DIRECT",
            "IP-CIDR,192.0.2.0/24,DIRECT,no-resolve",
            "IP-CIDR6,2001:db8::/48,DIRECT,no-resolve",
        ])

    def test_order_independent_deterministic_output(self):
        first = render(self.country, self.domains)
        lines = self.v4.read_text().splitlines()
        self.v4.write_text("\n".join([lines[0], *reversed(lines[1:])]) + "\n")
        self.assertEqual(first, render(self.country, self.domains))

    def test_invalid_domains_fail(self):
        for value in ("evil.com,PROXY", "*.example.com", "https://example.com", "a..b", "192.0.2.1"):
            with self.subTest(value=value):
                self.domains.write_text(value + "\n")
                with self.assertRaises(ValueError):
                    domain_suffixes(self.domains)

    def test_idn_normalization_and_order(self):
        self.domains.write_text("пример.com\nVK.COM\nvk.com.\n")
        self.assertEqual(domain_suffixes(self.domains),
                         ["ru", "xn--p1ai", "su", "vk.com", "xn--e1afmkfd.com"])

    def test_missing_domain_file_fails(self):
        self.domains.unlink()
        with self.assertRaises(ValueError):
            render(self.country, self.domains)

    def test_only_builtin_domains_rejected(self):
        self.domains.write_text("# empty extra list\nexample.ru\n")
        with self.assertRaises(ValueError):
            render(self.country, self.domains)

    def test_missing_ru_location_fails(self):
        self.locations.write_text("geoname_id,country_iso_code\n2,US\n")
        with self.assertRaises(ValueError):
            render(self.country, self.domains)

    def test_empty_family_fails(self):
        self.v6.write_text(self.header + "2001:db8:1::/48,2,1,\n")
        with self.assertRaises(ValueError):
            render(self.country, self.domains)

    def test_wrong_family_and_invalid_cidr_fail(self):
        for net in ("2001:db8::/48", "192.0.2.1/24", "0.0.0.0/0"):
            with self.subTest(net=net):
                self.v4.write_text(self.header + f"{net},1,2,\n")
                with self.assertRaises(ValueError):
                    render(self.country, self.domains)

    def test_missing_csv_columns_fail(self):
        self.v4.write_text("network,registered_country_geoname_id\n192.0.2.0/24,1\n")
        with self.assertRaises(ValueError):
            render(self.country, self.domains)

    def test_no_expansion_over_gap(self):
        self.v4.write_text(self.header + "192.0.2.0/26,1,2,\n192.0.2.128/26,1,2,\n")
        result = render(self.country, self.domains).decode()
        self.assertIn("IP-CIDR,192.0.2.0/26,DIRECT,no-resolve", result)
        self.assertIn("IP-CIDR,192.0.2.128/26,DIRECT,no-resolve", result)
        self.assertNotIn("192.0.2.0/24", result)

    def test_disabled_module_does_nothing(self):
        run(self.root, {})
        self.assertFalse((self.root / "geobase").exists())

    def test_stale_country_source_rejected(self):
        with self.assertRaises(ValueError):
            run(self.root, {"module": {"enabled": True}, "build": {"country_source": "none"}})

    def test_module_release_is_independent_and_reusable(self):
        output = self.root / "geobase"
        output.mkdir()
        (output / "latest.json").write_text("geoip manifest")
        data = render(self.country, self.domains)
        first = publish_module(data, output)
        second = publish_module(data, output)
        self.assertEqual(first, second)
        self.assertEqual((output / "latest.json").read_text(), "geoip manifest")
        self.assertEqual((output / first["files"]["module"]).read_bytes(), data)
        self.assertEqual(json.loads((output / "module-latest.json").read_text()), first)
        third = publish_module(data + b"# comment\n", output)
        self.assertNotEqual(first["sha256"], third["sha256"])
        self.assertEqual((output / first["files"]["module"]).read_bytes(), data)

    def test_generation_failure_does_not_replace_manifest(self):
        root = self.root / "geobase"
        root.mkdir()
        config = {"module": {"enabled": True}, "build": {"country_source": "maxmind"},
                  "paths": {"output_geoip_path": str(root / "geoip.dat")}}
        run(self.root, config)
        first = (root / "module-latest.json").read_bytes()
        self.v6.write_text(self.header)
        with self.assertRaises(ValueError):
            run(self.root, config)
        self.assertEqual((root / "module-latest.json").read_bytes(), first)


if __name__ == "__main__":
    unittest.main()
