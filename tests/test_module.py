"""Offline tests for automated Russian DIRECT exports."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from generate_module import render, publish_module, run, domain_rules, registered_resources, fetch_pair


def varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(n, data):
    return varint(n * 8 + 2) + varint(len(data)) + data


def site(name, domains):
    return field(1, field(1, name.encode()) + b"".join(
        field(2, b"\x08" + varint(kind) + field(2, value.encode()))
        for kind, value in domains))


class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.country = self.root / "current/country"
        self.asn = self.root / "current/data"
        self.country.mkdir(parents=True)
        self.asn.mkdir(parents=True)
        self.geo = self.root / "dlc.dat"
        self.geo.write_bytes(site("CATEGORY-RU", [(2, "vk.com"), (2, "api.vk.com"),
             (3, "service.example.org"), (2, "example.ru"), (2, "пример.com"),
             (0, "foo"), (1, ".*")]) + site("OTHER", [(2, "foreign.example")]))
        self.ripe = self.root / "delegated-ripencc"
        self.ripe.write_text(
            "ripencc|RU|asn|64500|2|20260101|assigned|id\n"
            "ripencc|US|asn|64502|1|20260101|assigned|id\n"
            "ripencc|RU|ipv4|192.0.2.0|128|20260101|allocated|id\n"
            "ripencc|RU|ipv6|2001:db8:1::|48|20260101|allocated|id\n")
        self.locations = self.country / "GeoLite2-Country-Locations-en.csv"
        self.locations.write_text("geoname_id,country_iso_code\n1,RU\n2,US\n")
        self.v4 = self.country / "GeoLite2-Country-Blocks-IPv4.csv"
        self.v6 = self.country / "GeoLite2-Country-Blocks-IPv6.csv"
        self.header = "network,geoname_id,registered_country_geoname_id,represented_country_geoname_id\n"
        self.v4.write_text(self.header +
            "192.0.2.128/25,1,2,\n"
            "198.51.100.0/25,2,1,\n"
            "198.51.100.128/25,2,2,1\n")
        self.v6.write_text(self.header + "2001:db8:2::/48,1,2,\n")
        self.asn4 = self.asn / "GeoLite2-ASN-Blocks-IPv4.csv"
        self.asn6 = self.asn / "GeoLite2-ASN-Blocks-IPv6.csv"
        self.asn4.write_text("network,autonomous_system_number\n203.0.113.0/25,64501\n203.0.113.128/25,64502\n")
        self.asn6.write_text("network,autonomous_system_number\n2001:db8:3::/48,64500\n")

    def render(self):
        return render(self.country, self.asn, self.geo, self.ripe)

    def test_module_title(self):
        self.assertEqual(self.render().decode("utf-8").splitlines()[0],
                         "#!name=🇷🇺 Traffic Rules")

    def test_domain_types_and_exact_union(self):
        rules = [line for line in self.render().decode().splitlines()
                 if line and not line.startswith("#") and line != "[Rule]"]
        self.assertEqual(rules, [
            "DOMAIN-SUFFIX,ru,DIRECT",
            "DOMAIN-SUFFIX,su,DIRECT",
            "DOMAIN-SUFFIX,vk.com,DIRECT",
            "DOMAIN-SUFFIX,xn--e1afmkfd.com,DIRECT",
            "DOMAIN-SUFFIX,xn--p1ai,DIRECT",
            "DOMAIN,service.example.org,DIRECT",
            "IP-CIDR,192.0.2.0/24,DIRECT,no-resolve",
            "IP-CIDR,198.51.100.0/25,DIRECT,no-resolve",
            "IP-CIDR,203.0.113.0/25,DIRECT,no-resolve",
            "IP-CIDR,2001:db8:1::/48,DIRECT,no-resolve",
            "IP-CIDR,2001:db8:2::/47,DIRECT,no-resolve",
        ])

    def test_asn_range(self):
        asns, nets = registered_resources(self.ripe)
        self.assertEqual(asns, {64500, 64501})
        self.assertEqual(len(nets[4]), 1)

    def test_bad_domain_injection_rejected(self):
        self.geo.write_bytes(site("CATEGORY-RU", [(2, "bad.com,PROXY")]))
        with self.assertRaises(ValueError):
            self.render()

    def test_missing_category(self):
        self.geo.write_bytes(site("OTHER", [(2, "example.org")]))
        with self.assertRaises(ValueError):
            self.render()

    def test_empty_asn_source_fails(self):
        self.asn6.write_text("network,autonomous_system_number\n")
        with self.assertRaises(ValueError):
            self.render()

    def test_missing_ru_country_fails(self):
        self.locations.write_text("geoname_id,country_iso_code\n2,US\n")
        with self.assertRaises(ValueError):
            self.render()

    def test_wrong_family_fails(self):
        self.v4.write_text(self.header + "2001:db8::/48,1,2,\n")
        with self.assertRaises(ValueError):
            self.render()

    def test_deterministic(self):
        first = self.render()
        lines = self.v4.read_text().splitlines()
        self.v4.write_text("\n".join([lines[0], *reversed(lines[1:])]) + "\n")
        self.assertEqual(first, self.render())

    def test_disabled_module_no_network(self):
        with patch("generate_module.fetch_pair") as fetch:
            run(self.root, {})
            fetch.assert_not_called()

    def test_requires_maxmind(self):
        with self.assertRaises(ValueError):
            run(self.root, {"module": {"enabled": True}, "build": {"country_source": "none"}})

    def test_independent_release(self):
        out = self.root / "geobase"
        out.mkdir()
        (out / "latest.json").write_text("geoip manifest")
        data = self.render()
        first = publish_module(data, out)
        self.assertEqual(first, publish_module(data, out))
        self.assertEqual((out / "latest.json").read_text(), "geoip manifest")
        self.assertEqual((out / first["files"]["module"]).read_bytes(), data)
        self.assertEqual(json.loads((out / "module-latest.json").read_text()), first)

    def test_download_failure_preserves_previous(self):
        out = self.root / "geobase"
        out.mkdir()
        config = {"module": {"enabled": True}, "build": {"country_source": "maxmind"},
                  "paths": {"output_geoip_path": str(out / "geoip.dat")}}
        def fake(url, suffix, algorithm, target):
            shutil.copyfile(self.geo if algorithm == "sha256" else self.ripe, target)
        with patch("generate_module.fetch_pair", side_effect=fake):
            run(self.root, config)
        first = (out / "module-latest.json").read_bytes()
        with patch("generate_module.fetch_pair", side_effect=ValueError("bad source")):
            with self.assertRaises(ValueError):
                run(self.root, config)
        self.assertEqual((out / "module-latest.json").read_bytes(), first)

    def test_module_cache_skips_render_but_refreshes_sources(self):
        out = self.root / "geobase"
        out.mkdir()
        config = {"module": {"enabled": True}, "build": {"country_source": "maxmind"},
                  "paths": {"output_geoip_path": str(out / "geoip.dat")}}
        def fake(url, suffix, algorithm, target):
            shutil.copyfile(self.geo if algorithm == "sha256" else self.ripe, target)
        with patch("generate_module.fetch_pair", side_effect=fake) as fetch:
            with patch("generate_module.render", wraps=render) as renderer:
                run(self.root, config)
                run(self.root, config)
                self.assertEqual(fetch.call_count, 4)
                self.assertEqual(renderer.call_count, 1)
                # Change an external source, retaining valid inputs.
                with self.ripe.open("a") as stream:
                    stream.write("ripencc|RU|asn|64503|1|20260101|assigned|id\n")
                run(self.root, config)
                self.assertEqual(renderer.call_count, 2)

    def test_module_sources_stage_under_private_work(self):
        out = self.root / "geobase"
        out.mkdir()
        config = {"module": {"enabled": True}, "build": {"country_source": "maxmind"},
                  "paths": {"output_geoip_path": str(out / "geoip.dat")}}
        targets = []
        def fake(url, suffix, algorithm, target):
            targets.append(target)
            self.assertTrue(target.is_relative_to(self.root / "work"))
            shutil.copyfile(self.geo if algorithm == "sha256" else self.ripe, target)
        with patch("generate_module.fetch_pair", side_effect=fake):
            run(self.root, config)
        self.assertEqual(len(targets), 2)
        self.assertTrue(all(not path.exists() for path in targets))

    def test_source_checksum(self):
        target = self.root / "download"
        body = b"sample"
        def fake(cmd, **kwargs):
            path = Path(cmd[cmd.index("--output") + 1])
            path.write_bytes((hashlib.sha256(body).hexdigest() + "  dlc.dat\n").encode()
                             if cmd[-1].endswith(".sha256sum") else body)
        with patch("generate_module.subprocess.run", side_effect=fake):
            fetch_pair("https://example.test/dlc.dat", ".sha256sum", "sha256", target)
        def bad(cmd, **kwargs):
            path = Path(cmd[cmd.index("--output") + 1])
            path.write_bytes(b"0" * 64 if cmd[-1].endswith(".sha256sum") else body)
        with patch("generate_module.subprocess.run", side_effect=bad):
            with self.assertRaises(ValueError):
                fetch_pair("https://example.test/dlc.dat", ".sha256sum", "sha256", target)

    def test_ripe_bsd_md5_and_other_formats(self):
        target = self.root / "delegated-ripencc"
        body = b"sample RIPE data"
        digest = hashlib.md5(body).hexdigest()
        filename = "delegated-ripencc-extended-latest"
        for checksum in (f"MD5 ({filename}) = {digest}\n", f"{digest}  {filename}\n",
                         f"{digest}\n", f"MD5 ({filename}) = {digest.upper()}\r\n"):
            with self.subTest(checksum=checksum):
                def fake(cmd, **kwargs):
                    output = Path(cmd[cmd.index("--output") + 1])
                    output.write_bytes(checksum.encode("ascii") if cmd[-1].endswith(".md5") else body)
                with patch("generate_module.subprocess.run", side_effect=fake):
                    fetch_pair("https://example.test/" + filename, ".md5", "md5", target)

    def test_ripe_bsd_md5_rejects_bad_checksum(self):
        target = self.root / "delegated-ripencc"
        body = b"sample RIPE data"
        digest = hashlib.md5(body).hexdigest()
        for checksum in ("MD5 (delegated-ripencc-extended-latest) = " + "0" * 32,
                         "SHA256 (delegated-ripencc-extended-latest) = " + digest,
                         "MD5 (delegated-ripencc-extended-latest) = " + digest + "\nextra",
                         "MD5 (delegated-ripencc-extended-latest) = " + digest[:-1]):
            with self.subTest(checksum=checksum):
                def fake(cmd, **kwargs):
                    output = Path(cmd[cmd.index("--output") + 1])
                    output.write_bytes(checksum.encode("ascii") if cmd[-1].endswith(".md5") else body)
                with patch("generate_module.subprocess.run", side_effect=fake):
                    with self.assertRaises(ValueError):
                        fetch_pair("https://example.test/delegated-ripencc-extended-latest", ".md5", "md5", target)


if __name__ == "__main__":
    unittest.main()
