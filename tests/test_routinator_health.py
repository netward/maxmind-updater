from datetime import datetime, timezone, timedelta
from pathlib import Path
import copy
import json
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import routinator_health as rh
import rpki_guard as rg

NOW = datetime(2026, 12, 7, 0, 9, tzinfo=timezone.utc)
START = NOW - timedelta(minutes=18)
DONE = NOW - timedelta(minutes=9)
OPTIONS = rh.settings({"rpki_health": {"enabled": True}})


def status():
    return {"version": "routinator/0.16.2", "serial": 0, "now": NOW.isoformat(),
            "lastUpdateStart": START.isoformat(), "lastUpdateDone": DONE.isoformat(),
            "payload": {"routeOriginsIPv4": {"final": 804051},
                        "routeOriginsIPv6": {"final": 239734}},
            "tals": {tal: {"vrpsFinal": n, "validPublicationPoints": 1000,
                           "rejectedPublicationPoints": 2}
                     for tal, n in zip(rh.TALS, (32448, 303882, 280028, 46662, 380765))}}


class HealthTests(unittest.TestCase):
    def check(self, raw=None, previous=None):
        return rh.check_status(status() if raw is None else raw, OPTIONS, 24, previous, NOW)

    def test_strict_settings(self):
        self.assertFalse(rh.settings({})["enabled"])
        for bad in (None, True, {"enabled": 1}, {"max_drop_percent": True},
                    {"max_rejected_percent": -1}, {"max_drop_percent": 51}, {"extra": 0}):
            with self.assertRaises(ValueError):
                rh.settings({"rpki_health": bad})

    def test_all_five_tals_and_serial_zero(self):
        result = self.check()
        self.assertTrue(result["bootstrap"])
        self.assertEqual(result["serial"], 0)
        self.assertEqual(result["counts"]["ipv4"], 804051)
        self.assertEqual(set(result["tals"]), set(rh.TALS))
        self.assertFalse(self.check(previous=result["counts"])["bootstrap"])

    def test_missing_and_empty_tal(self):
        raw = status()
        del raw["tals"]["arin"]
        with self.assertRaisesRegex(ValueError, "Missing.*arin"):
            self.check(raw)
        raw = status()
        raw["tals"]["ripe"]["vrpsFinal"] = 0
        with self.assertRaisesRegex(ValueError, "Empty.*ripe"):
            self.check(raw)

    def test_rejected_publication_ratio(self):
        raw = status()
        raw["tals"]["apnic"].update(validPublicationPoints=95, rejectedPublicationPoints=5)
        self.check(raw)
        raw["tals"]["apnic"].update(validPublicationPoints=94, rejectedPublicationPoints=6)
        with self.assertRaisesRegex(ValueError, "Excess.*apnic"):
            self.check(raw)

    def test_freshness_clock_and_incomplete(self):
        for key, value in (("lastUpdateStart", (NOW-timedelta(days=2)).isoformat()),
                           ("lastUpdateDone", (NOW+timedelta(seconds=1)).isoformat()),
                           ("lastUpdateStart", NOW.isoformat()),
                           ("now", (NOW-timedelta(minutes=3)).isoformat())):
            raw = status()
            raw[key] = value
            with self.assertRaises(ValueError):
                self.check(raw)

    def test_running_cycle_uses_previous_completed_validation(self):
        raw = status()
        raw["lastUpdateStart"] = (NOW - timedelta(minutes=2)).isoformat()
        raw["lastUpdateDuration"] = (DONE - START).total_seconds()
        completed = self.check()
        running = self.check(raw)
        self.assertEqual(running["validation_state"], "updating")
        self.assertEqual(running["validation_done"], DONE.isoformat())
        self.assertEqual(running["current_update_start"], raw["lastUpdateStart"])
        self.assertTrue(rh.same_completed_validation(completed, running))
        vrps = Mock(generated=int(START.timestamp()), row_counts={4: 804051, 6: 239734})
        rh.check_export(completed, running, vrps)
        rh.check_export(running, running, vrps)
        vrps.generated = int((START - timedelta(seconds=2)).timestamp())
        with self.assertRaisesRegex(ValueError, "timestamp"):
            rh.check_export(running, running, vrps)

    def test_running_cycle_does_not_bypass_freshness_or_health(self):
        raw = status()
        raw["lastUpdateStart"] = (NOW - timedelta(minutes=1)).isoformat()
        raw["lastUpdateDuration"] = 540
        raw["lastUpdateDone"] = (NOW - timedelta(hours=25)).isoformat()
        with self.assertRaisesRegex(ValueError, "stale"):
            self.check(raw)
        raw["lastUpdateDone"] = DONE.isoformat()
        for bad in (None, True, -1, float("inf"), 90000):
            raw["lastUpdateDuration"] = bad
            with self.assertRaisesRegex(ValueError, "duration"):
                self.check(raw)
        raw["lastUpdateDuration"] = 540
        raw["lastUpdateStart"] = (NOW + timedelta(seconds=1)).isoformat()
        with self.assertRaisesRegex(ValueError, "future"):
            self.check(raw)
        raw["lastUpdateStart"] = (NOW - timedelta(minutes=1)).isoformat()
        del raw["tals"]["arin"]
        with self.assertRaisesRegex(ValueError, "Missing"):
            self.check(raw)

    def test_new_completion_during_download_rejected_even_same_serial(self):
        before = self.check()
        raw = status()
        raw["lastUpdateStart"] = (DONE + timedelta(minutes=1)).isoformat()
        raw["lastUpdateDone"] = (NOW - timedelta(seconds=1)).isoformat()
        after = self.check(raw)
        self.assertEqual(before["serial"], after["serial"])
        with self.assertRaisesRegex(ValueError, "changed"):
            rh.check_export(before, after, Mock())

    def test_regression_per_family_and_tal(self):
        previous = self.check()["counts"]
        raw = status()
        raw["payload"]["routeOriginsIPv6"]["final"] = 200000
        with self.assertRaisesRegex(ValueError, "regression: ipv6"):
            self.check(raw, previous)
        raw = status()
        raw["tals"]["afrinic"]["vrpsFinal"] = 20000
        with self.assertRaisesRegex(ValueError, "regression: afrinic"):
            self.check(raw, previous)
        raw = status()
        raw["tals"]["lacnic"]["vrpsFinal"] = 90
        previous["lacnic"] = 100
        self.check(raw, previous)
        raw["tals"]["lacnic"]["vrpsFinal"] = 89
        with self.assertRaises(ValueError):
            self.check(raw, previous)

    def test_export_matches_same_completed_validation(self):
        result = self.check()
        vrps = Mock(generated=int(START.timestamp()), row_counts={4: 804051, 6: 239734})
        rh.check_export(result, copy.deepcopy(result), vrps)
        changed = dict(result, serial=1)
        with self.assertRaisesRegex(ValueError, "changed"):
            rh.check_export(result, changed, vrps)
        vrps.row_counts[6] -= 1
        with self.assertRaisesRegex(ValueError, "counts differ"):
            rh.check_export(result, result, vrps)
        vrps.row_counts[6] += 1
        vrps.generated = int((DONE+timedelta(seconds=1)).timestamp())
        with self.assertRaisesRegex(ValueError, "timestamp"):
            rh.check_export(result, result, vrps)

    def test_state_atomic_and_corrupt_history_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(rh.previous_counts(root))
            result = self.check()
            rh.save_accepted(root, result, "a"*64)
            path = root / "rpki-health.json"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(rh.previous_counts(root), result["counts"])
            path.write_text("{}")
            with self.assertRaises(ValueError):
                rh.save_accepted(root, result, "b"*64)
            self.assertEqual(path.read_text(), "{}")

    def test_refresh_rejection_preserves_export_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "vrps.json"
            target.write_bytes(b"old")
            rh.save_accepted(root, self.check(), "a"*64)
            state = root / "rpki-health.json"
            previous = state.read_bytes()
            vrps = Mock(generated=int(START.timestamp()), digest="b"*64,
                        row_counts={4: 804051, 6: 239734})
            def download(cmd, **kwargs):
                Path(cmd[cmd.index("--output")+1]).write_bytes(b"new")
            checked = self.check(previous=self.check()["counts"])
            with patch.object(rh, "fetch_status"), \
                 patch.object(rh, "check_status", side_effect=[checked, dict(checked, serial=1)]), \
                 patch.object(rg, "load_vrps", return_value=vrps), \
                 patch("subprocess.run", side_effect=download):
                with self.assertRaisesRegex(ValueError, "changed"):
                    rg.refresh_local(root, health=OPTIONS)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertEqual(state.read_bytes(), previous)
            with patch.object(rh, "fetch_status"), \
                 patch.object(rh, "check_status", return_value=checked), \
                 patch.object(rg, "load_vrps", return_value=vrps), \
                 patch("subprocess.run", side_effect=download):
                self.assertIs(rg.refresh_local(root, health=OPTIONS), vrps)
            self.assertEqual(target.read_bytes(), b"new")
            self.assertEqual(json.loads(state.read_text())["vrp_sha256"], "b"*64)

    def test_status_uses_only_loopback_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            def download(cmd, **kwargs):
                self.assertEqual(cmd[-1], "http://127.0.0.1:8323/api/v1/status")
                self.assertIn("--noproxy", cmd)
                self.assertNotIn("--location", cmd)
                self.assertNotIn("IPINFO_TOKEN", kwargs["env"])
                Path(cmd[cmd.index("--output")+1]).write_text(json.dumps(status()))
            with patch("subprocess.run", side_effect=download):
                self.assertEqual(rh.fetch_status(Path(tmp)), status())


if __name__ == "__main__":
    unittest.main()
