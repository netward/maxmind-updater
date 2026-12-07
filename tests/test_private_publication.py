from pathlib import Path
import ipaddress
import json
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import private_publication as pp
import rpki_guard as rg
import managed_candidate as mc


def field(n, payload):
    return bytes([(n << 3) | 2, len(payload)]) + payload


def dat(path, prefixes, country="8.0.0.0/8"):
    def entry(tag, cidrs):
        payload = field(1, tag.encode())
        for prefix in cidrs:
            n = ipaddress.ip_network(prefix)
            payload += field(2, field(1, n.network_address.packed) + bytes([16, n.prefixlen]))
        return field(1, payload)
    path.write_bytes(entry("GOOGLE", prefixes) + entry("US", [country]) +
                     entry("CN", ["1.0.0.0/8"]) + entry("PRIVATE", ["10.0.0.0/8"]))
    return path


CONFIG = {"groups": {"google": {"names": ["Google"]}},
          "build": {"country_source": "maxmind", "min_country_tags": 2},
          "disk_guard": {"enabled": False}}


class PublicationTests(unittest.TestCase):
    def test_select_switch_and_reuse_immutable_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = dat(root / "base.dat", ["8.8.8.0/24"])
            expanded = dat(root / "expanded.dat", ["8.8.8.0/24", "8.8.9.0/24"])
            channel = root / "publication"
            first = pp.select_and_publish(baseline, CONFIG, channel, root)
            second = pp.select_and_publish(expanded, CONFIG, channel, root)
            self.assertNotEqual(first["sha256"], second["sha256"])
            self.assertEqual((channel / "geoip.dat").read_bytes(), expanded.read_bytes())
            self.assertEqual(pp.select_and_publish(expanded, CONFIG, channel, root), second)
            self.assertEqual(pp.select_and_publish(baseline, CONFIG, channel, root), first)
            self.assertEqual((channel / "geoip.dat").read_bytes(), baseline.read_bytes())
            self.assertEqual(len(list((channel / "releases").iterdir())), 2)
            self.assertEqual(channel.stat().st_mode & 0o777, 0o700)

    def test_fragmentation_regression_does_not_reject_same_or_expanded_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            channel = root / "publication"
            # Eight /27 blocks collapse to one /24, an 87.5% CIDR-count drop.
            baseline = dat(root / "fragmented.dat",
                           [f"8.8.8.{i}/27" for i in range(0, 256, 32)])
            expanded = dat(root / "expanded.dat", ["8.8.8.0/23"])
            first = pp.select_and_publish(baseline, CONFIG, channel, root)
            # Use a stricter threshold to distinguish fragmentation from
            # address loss, then restore using the normal configured limit.
            second = pp.select_and_publish(expanded, CONFIG, channel, root)
            self.assertNotEqual(first["sha256"], second["sha256"])
            self.assertEqual(second["groups"]["google"], 1)
            self.assertEqual(pp.select_and_publish(baseline, CONFIG, channel, root), first)

    def test_address_loss_gate_preserves_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            channel = root / "publication"
            baseline = dat(root / "base.dat", ["8.8.8.0/24"])
            smaller = dat(root / "small.dat", ["8.8.8.0/32"])
            first = pp.select_and_publish(baseline, CONFIG, channel, root)
            with self.assertRaisesRegex(ValueError, "address coverage shrank"):
                pp.select_and_publish(smaller, CONFIG, channel, root)
            self.assertEqual(json.loads((channel / "latest.json").read_text()), first)
            self.assertEqual((channel / "geoip.dat").read_bytes(), baseline.read_bytes())

    def test_invalid_candidate_does_not_change_active_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            channel = root / "publication"
            baseline = dat(root / "base.dat", ["8.8.8.0/24"])
            first = pp.select_and_publish(baseline, CONFIG, channel, root)
            bad = root / "bad.dat"
            bad.write_bytes(b"bad")
            with self.assertRaises((ValueError, pp.ReleaseError)):
                pp.select_and_publish(bad, CONFIG, channel, root)
            self.assertEqual(json.loads((channel / "latest.json").read_text()), first)
            self.assertEqual((channel / "geoip.dat").read_bytes(), baseline.read_bytes())

    def test_maxmind_run_no_provider_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = root / "builder"
            builder.write_text("test")
            builder.chmod(0o700)
            source = dat(root / "base.dat", ["8.8.8.0/24"])
            with patch.object(pp, "snapshot_hashes", return_value={"csv": "same"}), \
                 patch.object(pp, "baseline_build", return_value=source), \
                 patch.object(pp, "prepared_candidate") as managed:
                result = pp.run(root, root / "private", CONFIG, "maxmind", builder)
                self.assertEqual(result["sha256"], pp.sha256(source))
                managed.assert_not_called()

    def test_auto_fallback_before_publication_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = root / "builder"
            builder.write_text("test")
            builder.chmod(0o700)
            source = dat(root / "base.dat", ["8.8.8.0/24"])
            with patch.object(pp, "BUILDER", builder), \
                 patch.object(pp, "snapshot_hashes", return_value={"csv": "same"}), \
                 patch.object(pp, "candidate_gate"), \
                 patch.object(pp, "baseline_build", return_value=source) as baseline, \
                 patch.object(pp, "prepared_candidate", side_effect=ValueError("provider unavailable")):
                result = pp.run(root, root / "private", CONFIG, "auto", builder)
                self.assertEqual(result["sha256"], pp.sha256(source))
                baseline.assert_called_once()
                with self.assertRaisesRegex(ValueError, "provider unavailable"):
                    pp.run(root, root / "private", CONFIG, "candidate", builder)
                baseline.assert_called_once()

    def test_auto_does_not_mask_publication_failure(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            builder = root / "builder"
            builder.write_text("test")
            builder.chmod(0o700)
            source = dat(root / "base.dat", ["8.8.8.0/24"])
            with patch.object(pp, "BUILDER", builder), \
                 patch.object(pp, "snapshot_hashes", return_value={"csv": "same"}), \
                 patch.object(pp, "candidate_gate"), \
                 patch.object(pp, "prepared_candidate", return_value=nullcontext(root)), \
                 patch.object(pp, "current_generation", return_value=(root, {})), \
                 patch.object(pp, "verify_candidate", return_value=source), \
                 patch.object(pp, "select_and_publish", side_effect=OSError("disk write failed")), \
                 patch.object(pp, "baseline_build") as baseline:
                with self.assertRaisesRegex(OSError, "disk write failed"):
                    pp.run(root, root / "private", CONFIG, "auto", builder)
                baseline.assert_not_called()

    def test_candidate_gate_requires_rpki_and_sync(self):
        for config in ({}, {"candidate_build": {"enabled": True}},
                       {"candidate_build": {"enabled": True, "rpki_mode": "off"},
                        "provider_sync": {"enabled": True}}):
            with self.assertRaisesRegex(ValueError, "RPKI"):
                pp.candidate_gate(config)
        pp.candidate_gate({"candidate_build": {"enabled": True, "rpki_mode": "reject_invalid"},
                           "provider_sync": {"enabled": True}})

    def test_reject_production_and_symlink(self):
        with self.assertRaises(ValueError):
            pp.private_root(Path("/opt/maxmind-updater/geobase"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root / "link"
            link.symlink_to(root)
            with self.assertRaises(ValueError):
                pp.private_root(link)

    def test_verify_candidate_exact_changes_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = dat(root / "geoip-baseline.dat", ["8.8.8.0/24"])
            trial = dat(root / "geoip-candidate.dat", ["8.8.8.0/24", "8.8.9.0/24"])
            builder = root / "builder"
            builder.write_text("builder")
            config = dict(CONFIG, candidate_build={"rpki_mode": "reject_invalid"})
            generation = {"files": {"ipinfo.sqlite3": {"source": "ipinfo-lite",
                          "input_sha256": "a", "checksum_matched": True}}}
            vrps = Mock(digest="digest", generated=123)
            old, new = pp.read_dat(base), pp.read_dat(trial)
            coverage = {}
            for tag in old:
                coverage[tag] = {}
                for f in (4,6):
                    a,b = pp.count(old[tag][f]), pp.count(new[tag][f])
                    coverage[tag][str(f)] = {"baseline": str(a), "added": str(b-a),
                                              "removed": "0", "candidate": str(b)}
            report = {"schema_version": 1, "policy": "missing-maxmind-asn-dual-bgp-private",
                      "maxmind_files_sha256": {"csv": "hash"}, "builder_sha256": pp.sha256(builder),
                      "groups": config["groups"], "rpki": {"mode": "reject_invalid",
                      "vrp_sha256": "digest", "generated": 123},
                      "sources": {"ipinfo": generation["files"]["ipinfo.sqlite3"]},
                      "baseline_sha256": pp.sha256(base), "candidate_sha256": pp.sha256(trial),
                      "coverage": coverage, "selection": {"4":{"google":{"ripe-ris":"256"}},
                                                          "6":{"google":{"ripe-ris":"0"}}}}
            path = root / "candidate-report.json"
            path.write_text(json.dumps(report))
            with patch.object(pp, "load_vrps", return_value=vrps), \
                 patch.object(pp, "freshness", return_value=[]), \
                 patch.object(pp, "snapshot_hashes", return_value={"csv": "hash"}):
                self.assertEqual(pp.verify_candidate(root, root, config, builder, root/"vrps.json", generation), trial)
                report["sources"] = {}
                path.write_text(json.dumps(report))
                with self.assertRaisesRegex(ValueError, "evidence provenance"):
                    pp.verify_candidate(root, root, config, builder, root/"vrps.json", generation)
                report["sources"] = {"ipinfo": generation["files"]["ipinfo.sqlite3"]}
                dat(trial, ["8.8.8.0/24", "8.8.9.0/24"], country="9.0.0.0/8")
                report["candidate_sha256"] = pp.sha256(trial)
                path.write_text(json.dumps(report))
                with self.assertRaisesRegex(ValueError, "coverage change"):
                    pp.verify_candidate(root, root, config, builder, root/"vrps.json", generation)

    def test_loopback_vrp_refresh_preserves_previous_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "vrps.json"
            target.write_bytes(b"old")
            def download(cmd, **kwargs):
                self.assertEqual(cmd[-1], "http://127.0.0.1:8323/json")
                self.assertNotIn("--location", cmd)
                self.assertIn("--noproxy", cmd)
                self.assertNotIn("IPINFO_TOKEN", kwargs["env"])
                Path(cmd[cmd.index("--output")+1]).write_bytes(b"new")
            with patch("subprocess.run", side_effect=download), \
                 patch.object(rg, "load_vrps", side_effect=ValueError("stale")):
                with self.assertRaises(ValueError):
                    rg.refresh_local(root)
                self.assertEqual(target.read_bytes(), b"old")
            with patch("subprocess.run", side_effect=download), \
                 patch.object(rg, "load_vrps", return_value="verified"):
                self.assertEqual(rg.refresh_local(root), "verified")
                self.assertEqual(target.read_bytes(), b"new")
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_rpki_source_settings(self):
        self.assertEqual(mc.settings({"candidate_build": {"enabled": True, "rpki_source": "routinator_http"}}),
                         (True, False))
        with self.assertRaises(ValueError):
            mc.settings({"candidate_build": {"rpki_source": "https://example.com"}})


if __name__ == "__main__":
    unittest.main()
