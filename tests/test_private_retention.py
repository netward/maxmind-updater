from pathlib import Path
import fcntl
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import private_retention as pr
import private_publication as pp
from test_private_publication import dat, CONFIG

NOW = time.time_ns()
HOUR = 3600 * 10**9
CONFIG_RET = {"candidate_retention": {"enabled": True, "keep_last": 1},
              "private_release_retention": {"enabled": True, "keep_last": 1}}


def age_tree(path, hours):
    stamp = NOW - hours * HOUR
    for p in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        os.utime(p, ns=(stamp, stamp))
    os.utime(path, ns=(stamp, stamp))


def bundle(root, name, hours):
    path = root / ("run-" + name)
    path.mkdir()
    (path / ".candidate.lock").touch()
    b = path / "candidate"
    b.mkdir()
    for n in ("geoip-baseline.dat", "geoip-candidate.dat"):
        (b / n).write_bytes((name + n).encode())
    (b / "candidate-report.json").write_text(json.dumps({
        "schema_version": 1, "policy": "missing-maxmind-asn-dual-bgp-private",
        "baseline_sha256": pr.sha256(b / "geoip-baseline.dat"),
        "candidate_sha256": pr.sha256(b / "geoip-candidate.dat")}))
    age_tree(path, hours)
    return path


def cache(root, path):
    (root / "candidate-cache.json").write_text(json.dumps({
        "schema_version": 1, "run": path.name, "files": pr.candidate_record(path)[1]}))


class PrivateRetentionTests(unittest.TestCase):
    def test_default_disabled_and_strict_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle(root, "a", 100)
            self.assertEqual(pr.run(root, {}, False), [])
            for bad in ({"enabled": "true"}, {"keep_last": True}, {"min_age_hours": 47}):
                with self.assertRaises(ValueError):
                    pr.options({"candidate_retention": bad}, "candidate_retention", 3)

    def test_candidate_keep_cache_current_and_recent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stale = bundle(root, "stale", 100)
            cached = bundle(root, "cache", 99)
            current = bundle(root, "current", 98)
            latest = bundle(root, "latest", 50)
            recent = bundle(root, "recent", 1)
            unknown = root / "manual"
            unknown.mkdir()
            cache(root, cached)
            expected = {stale, latest}
            self.assertEqual(set(pr.run(root, CONFIG_RET, current=current, now_ns=NOW)), expected)
            self.assertTrue(stale.exists())
            self.assertEqual(set(pr.run(root, CONFIG_RET, False, current=current, now_ns=NOW)), expected)
            self.assertFalse(stale.exists())
            self.assertTrue(all(p.exists() for p in (cached, current, recent, unknown)))

    def test_corrupt_cache_or_bundle_prevents_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = bundle(root, "old", 100)
            recent = bundle(root, "recent", 1)
            cache(root, recent)
            (recent / "candidate" / "geoip-candidate.dat").write_text("corrupt")
            with self.assertRaises(ValueError):
                pr.run(root, CONFIG_RET, False, now_ns=NOW)
            self.assertTrue(old.exists())

    def test_busy_run_prevents_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = bundle(root, "old", 100)
            bundle(root, "new", 1)
            with (old / ".candidate.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    pr.run(root, CONFIG_RET, False, now_ns=NOW)
            self.assertTrue(old.exists())

    def test_release_pin_active_backup_and_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            channel = root / "publication"
            names = []
            for i in range(5):
                source = dat(root / f"{i}.dat", ["8.8.8.0/24", f"8.8.{10+i}.0/24"])
                m = pp.select_and_publish(source, CONFIG, channel, root)
                names.append(channel / "releases" / m["sha256"])
            for i, path in enumerate(names):
                age_tree(path, 100-i)
            with self.assertRaisesRegex(ValueError, "No baseline pin"):
                pr.run(root, CONFIG_RET, False, now_ns=NOW)
            pr.pin_baseline(root, names[0].name)
            self.assertEqual(set(pr.run(root, CONFIG_RET, now_ns=NOW)), {names[1], names[2]})
            pr.run(root, CONFIG_RET, False, now_ns=NOW)
            self.assertTrue(all(p.exists() for p in (names[0], names[3], names[4])))
            self.assertFalse(names[1].exists())

    def test_both_stores_validated_before_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = bundle(root, "old", 100)
            bundle(root, "new", 1)
            channel = root / "publication"
            source = dat(root / "base.dat", ["8.8.8.0/24"])
            pp.select_and_publish(source, CONFIG, channel, root)
            with self.assertRaisesRegex(ValueError, "No baseline pin"):
                pr.run(root, CONFIG_RET, False, now_ns=NOW)
            self.assertTrue(old.exists())

    def test_symlink_run_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = bundle(root, "old", 100)
            (root / "run-link").symlink_to(old, target_is_directory=True)
            with self.assertRaises(ValueError):
                pr.run(root, CONFIG_RET, False, now_ns=NOW)
            self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()
