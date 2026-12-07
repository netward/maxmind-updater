from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import importlib.util
import shutil
from copy import deepcopy
import ipaddress
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import staged_publication as sp
from test_private_publication import CONFIG, dat
from rpki_guard import VRPs

INPUTS = {"maxmind": {"csv": "same"}, "config": "same", "code": {}, "policy": "same"}


class StagedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.builder = self.root / "builder"
        self.builder.write_text("test")
        self.builder.chmod(0o700)
        self.base = dat(self.root / "base.dat", ["8.8.8.0/24"])
        self.trial = dat(self.root / "trial.dat", ["8.8.8.0/24", "8.8.9.0/24"])
        self.report = self.root / "report.json"
        self.report.write_text('{"rpki":{"vrp_sha256":"test"}}')
        self.patches = [
            patch.object(sp, "inputs", return_value=INPUTS),
            patch.object(sp.pp, "baseline_build", return_value=self.base),
            patch.object(sp.shutil, "disk_usage", return_value=type("Disk", (), {"free": 8 * 1024**3})())
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def prepare_base(self):
        return sp.prepare(self.root, self.root, CONFIG, "maxmind", self.builder)

    def candidate_archive(self):
        files = {sp.NAMES["maxmind"]: self.base, sp.NAMES["candidate"]: self.trial,
                 "candidate-report.json": self.report}
        meta = {"schema_version": 1, "prepared_mode": "candidate",
                "prepared_at": datetime.now(timezone.utc).isoformat(),
                "inputs": INPUTS, "builder_sha256": sp.pp.sha256(self.builder),
                "files": {k: sp.record(p, sp.MAX_DAT) for k, p in files.items()},
                "generation": {}, "rpki_health": {}}
        sp.save_archive(self.root, meta, files)
        return meta

    def test_prepare_does_not_publish_and_activation_does_not_build(self):
        meta = self.prepare_base()
        self.assertEqual(meta["prepared_mode"], "maxmind")
        self.assertFalse((self.root / "publication").exists())
        self.assertEqual((self.root / sp.ARCHIVE).stat().st_mode & 0o777, 0o600)
        with patch.object(sp.pp, "baseline_build", side_effect=AssertionError("unexpected build")):
            result = sp.activate(self.root, self.root, CONFIG, "maxmind")
        self.assertEqual(result["sha256"], sp.pp.sha256(self.base))
        self.assertEqual(json.loads((self.root / "publication/baseline-pin.json").read_text())["sha256"],
                         result["sha256"])

    def test_auto_prepare_fallback_and_strict_preserves_previous_slot(self):
        self.prepare_base()
        previous = (self.root / sp.ARCHIVE).read_bytes()
        with patch.object(sp, "require_candidate", side_effect=ValueError("not ready")):
            with self.assertRaisesRegex(ValueError, "not ready"):
                sp.prepare(self.root, self.root, CONFIG, "candidate", self.builder)
            self.assertEqual((self.root / sp.ARCHIVE).read_bytes(), previous)
            self.assertEqual(sp.prepare(self.root, self.root, CONFIG, "auto", self.builder)["prepared_mode"], "maxmind")

    def test_cancelled_auto_prepare_does_not_build_baseline(self):
        self.prepare_base()
        before = (self.root / sp.ARCHIVE).read_bytes()
        with patch.object(sp, "require_candidate", side_effect=InterruptedError("cancelled")), \
             patch.object(sp.pp, "baseline_build") as build:
            with self.assertRaises(InterruptedError):
                sp.prepare(self.root, self.root, CONFIG, "auto", self.builder)
            build.assert_not_called()
        self.assertEqual((self.root / sp.ARCHIVE).read_bytes(), before)

    def test_cancelled_auto_activation_does_not_publish_baseline(self):
        self.candidate_archive()
        with patch.object(sp, "candidate_lease", side_effect=InterruptedError("cancelled")), \
             patch.object(sp.pp, "select_and_publish") as publish:
            with self.assertRaises(InterruptedError):
                sp.activate(self.root, self.root, CONFIG, "auto")
            publish.assert_not_called()

    def test_candidate_preparation_saves_both_verified_files(self):
        bundle = self.root / "bundle"
        bundle.mkdir()
        (bundle / sp.NAMES["maxmind"]).write_bytes(self.base.read_bytes())
        (bundle / sp.NAMES["candidate"]).write_bytes(self.trial.read_bytes())
        (bundle / "candidate-report.json").write_bytes(self.report.read_bytes())
        with patch.object(sp, "require_candidate"), \
             patch.object(sp.pp, "BUILDER", self.builder), \
             patch.object(sp.pp, "prepared_candidate", return_value=nullcontext(bundle)), \
             patch.object(sp, "current_generation", return_value=(self.root, {"generation": 1})), \
             patch.object(sp.pp, "verify_candidate", return_value=bundle / sp.NAMES["candidate"]) as verify, \
             patch.object(sp, "accepted_health", return_value={"vrp_sha256": "test"}), \
             patch.object(sp, "check_live_health"):
            meta = sp.prepare(self.root, self.root, CONFIG, "candidate", self.builder)
            verify.assert_called_once()
        self.assertEqual(meta["prepared_mode"], "candidate")
        self.assertEqual(set(meta["files"]), {sp.NAMES["maxmind"], sp.NAMES["candidate"], "candidate-report.json"})
        self.assertFalse((self.root / "publication").exists())

    def test_activation_switch_and_fallback_without_build(self):
        self.candidate_archive()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()), \
             patch.object(sp.pp, "baseline_build", side_effect=AssertionError("unexpected build")):
            result = sp.activate(self.root, self.root, CONFIG, "candidate")
        self.assertEqual(result["sha256"], sp.pp.sha256(self.trial))
        with patch.object(sp, "candidate_lease", side_effect=ValueError("expired provider")), \
             patch.object(sp.pp, "baseline_build", side_effect=AssertionError("unexpected build")):
            with self.assertRaisesRegex(ValueError, "expired provider"):
                sp.activate(self.root, self.root, CONFIG, "candidate")
            self.assertEqual(json.loads((self.root / "publication/latest.json").read_text()), result)
            fallback = sp.activate(self.root, self.root, CONFIG, "auto")
        self.assertEqual(fallback["sha256"], sp.pp.sha256(self.base))

    def test_offline_acceptance_runner_switches_isolated_channel(self):
        spec = importlib.util.spec_from_file_location(
            "offline_acceptance", Path(__file__).resolve().parents[1] /
            "scripts/test-offline-activation.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        config = deepcopy(CONFIG)
        config.setdefault("candidate_build", {})["rpki_source"] = "routinator_snapshot"
        self.report.write_text(json.dumps({"rpki": {"vrp_sha256": "test"},
                                          "coverage": {tag: {} for tag in config["groups"]}}))
        self.candidate_archive()
        root = self.root / "acceptance"
        root.mkdir(mode=0o700)
        shutil.copy2(self.root / sp.ARCHIVE, root / sp.ARCHIVE)
        original = sp.candidate_lease

        def lease(path, *args, **kwargs):
            if path == root:
                return nullcontext()
            return original(path, *args, **kwargs)

        with patch.object(runner.rl, "assert_idle"), \
             patch.object(sp, "require_candidate"), \
             patch.object(sp, "candidate_lease", side_effect=lease), \
             patch.object(sp.pp, "baseline_build", side_effect=AssertionError("unexpected build")), \
             patch.object(sp.rh, "fetch_status", side_effect=AssertionError("unexpected network")):
            fallback = runner.run(self.root, root, config)
        self.assertEqual(runner.verify_active(root, sp.pp.sha256(self.trial))["sha256"],
                         sp.pp.sha256(self.trial))
        self.assertEqual(runner.verify_active(fallback, sp.pp.sha256(self.base))["sha256"],
                         sp.pp.sha256(self.base))

    def test_already_active_acceptance_never_reactivates_original(self):
        spec = importlib.util.spec_from_file_location(
            "offline_acceptance_existing", Path(__file__).resolve().parents[1] /
            "scripts/test-offline-activation.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        config = deepcopy(CONFIG)
        config.setdefault("candidate_build", {})["rpki_source"] = "routinator_snapshot"
        self.report.write_text(json.dumps({"rpki": {"vrp_sha256": "test"},
                                          "coverage": {tag: {} for tag in config["groups"]}}))
        self.candidate_archive()
        root = self.root / "installed"
        root.mkdir(mode=0o700)
        shutil.copy2(self.root / sp.ARCHIVE, root / sp.ARCHIVE)
        with patch.object(sp, "candidate_lease", return_value=nullcontext()):
            sp.activate(self.root, root, config, "candidate")
        archive_sha = sp.pp.sha256(root / sp.ARCHIVE)
        before = (root / "publication/latest.json").read_bytes()
        original = sp.activate

        def activate(base, path, *args, **kwargs):
            if path == root:
                raise AssertionError("Original channel must not be activated")
            return original(base, path, *args, **kwargs)

        with patch.object(runner.rl, "assert_idle"), \
             patch.object(sp, "require_candidate"), \
             patch.object(sp, "activate", side_effect=activate):
            with self.assertRaisesRegex(ValueError, "requires reviewed archive"):
                runner.run(self.root, root, config, already_active=True)
            with self.assertRaisesRegex(ValueError, "archive changed"):
                runner.run(self.root, root, config, already_active=True, expected_archive="0" * 64)
            fallback = runner.run(self.root, root, config, already_active=True,
                                  expected_archive=archive_sha)
        self.assertEqual((root / "publication/latest.json").read_bytes(), before)
        self.assertEqual(runner.verify_active(fallback, sp.pp.sha256(self.base))["sha256"],
                         sp.pp.sha256(self.base))

    def test_changed_or_expired_inputs_fail_even_in_auto(self):
        self.prepare_base()
        with patch.object(sp, "inputs", return_value={"config": "different"}):
            with self.assertRaisesRegex(ValueError, "changed"):
                sp.activate(self.root, self.root, CONFIG, "auto")
        meta = self.candidate_archive()
        meta["prepared_at"] = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
        sp.save_archive(self.root, meta, {sp.NAMES["maxmind"]: self.base,
                    sp.NAMES["candidate"]: self.trial, "candidate-report.json": self.report})
        with self.assertRaisesRegex(ValueError, "expired"):
            sp.activate(self.root, self.root, CONFIG, "auto")
        self.assertFalse((self.root / "publication").exists())

    def test_corrupt_baseline_rejected_before_publication(self):
        meta = self.prepare_base()
        with zipfile.ZipFile(self.root / sp.ARCHIVE, "w") as z:
            z.writestr("metadata.json", json.dumps(meta))
            z.writestr(sp.NAMES["maxmind"], b"x" * meta["files"][sp.NAMES["maxmind"]]["size"])
        with self.assertRaisesRegex(ValueError, "checksum"):
            sp.activate(self.root, self.root, CONFIG, "auto")
        self.assertFalse((self.root / "publication").exists())

    def test_candidate_pins_verified_baseline_without_selecting_it(self):
        meta = self.candidate_archive()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()):
            result = sp.activate(self.root, self.root, CONFIG, "candidate")
        channel = self.root / "publication"
        baseline = meta["files"][sp.NAMES["maxmind"]]["sha256"]
        self.assertEqual(result["sha256"], sp.pp.sha256(self.trial))
        self.assertEqual(json.loads((channel / "baseline-pin.json").read_text())["sha256"], baseline)
        self.assertEqual(sp.pp.sha256(channel / "releases" / baseline / "geoip.dat"), baseline)
        self.assertEqual(sp.pp.sha256(channel / "geoip.dat"), result["sha256"])
        self.assertFalse((channel / "geoip.dat.bak").exists())
        before = (channel / "latest.json").read_bytes()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()), \
             patch.object(sp.pp, "select_and_publish", wraps=sp.pp.select_and_publish) as publish:
            sp.activate(self.root, self.root, CONFIG, "candidate")
            publish.assert_called_once()
        self.assertEqual((channel / "latest.json").read_bytes(), before)

    def test_corrupt_pinned_baseline_blocks_candidate_without_fallback(self):
        meta = self.candidate_archive()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()):
            sp.activate(self.root, self.root, CONFIG, "candidate")
        channel = self.root / "publication"
        baseline = meta["files"][sp.NAMES["maxmind"]]["sha256"]
        (channel / "releases" / baseline / "geoip.dat").write_bytes(b"damaged")
        before = (channel / "latest.json").read_bytes()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()), \
             patch.object(sp.pp, "select_and_publish", wraps=sp.pp.select_and_publish) as publish:
            with self.assertRaisesRegex(ValueError, "Invalid private release"):
                sp.activate(self.root, self.root, CONFIG, "auto")
            publish.assert_not_called()
        self.assertEqual((channel / "latest.json").read_bytes(), before)

    def test_auto_does_not_retry_commit_failure(self):
        self.candidate_archive()
        with patch.object(sp, "candidate_lease", return_value=nullcontext()), \
             patch.object(sp, "pin_prepared_baseline"), \
             patch.object(sp.pp, "select_and_publish", side_effect=OSError("disk failure")) as publish:
            with self.assertRaisesRegex(OSError, "disk failure"):
                sp.activate(self.root, self.root, CONFIG, "auto")
            publish.assert_called_once()

    def test_running_cycle_does_not_invalidate_prepared_health(self):
        accepted = {"version": "routinator/0.16.2", "serial": 4,
                    "validation_start": "previous-start",
                    "validation_done": "previous-done", "counts": {}, "tals": {},
                    "vrp_sha256": "test"}
        live = dict(accepted, validation_start="estimated-start",
                    validation_state="updating")
        (self.root / "vrps.json").write_text("test")
        config = {"candidate_build": {"rpki_max_age_hours": 24}}
        with patch.object(sp, "accepted_health", return_value=accepted), \
             patch.object(sp.pp, "sha256", return_value="test"), \
             patch.object(sp.rh, "fetch_status"), \
             patch.object(sp.rh, "check_status", return_value=live):
            sp.check_live_health(self.root, config, accepted, self.root)
            live["validation_done"] = "new-done"
            with self.assertRaisesRegex(ValueError, "completed validation changed"):
                sp.check_live_health(self.root, config, accepted, self.root)

    def test_new_completed_cycle_revalidates_without_overwriting_accepted_state(self):
        now = datetime.now(timezone.utc).isoformat()
        old = {"version": "routinator/0.16.2", "serial": 4,
               "validation_start": now, "validation_done": now,
               "counts": {}, "tals": {}, "vrp_sha256": "old"}
        new = dict(old, serial=5, vrp_sha256="new")
        (self.root / "vrps.json").write_text("old export")
        config = {"candidate_build": {"rpki_max_age_hours": 24, "rpki_mode": "require_valid",
                                      "allow_unverified_bgp": True}}
        vrps = VRPs([], 0, "new")

        def refresh(root, age, health):
            self.assertNotEqual(root, self.root)
            self.assertEqual(json.loads((root / "rpki-health.json").read_text()), old)
            return vrps

        with patch.object(sp, "accepted_health", side_effect=[old, new]), \
             patch.object(sp.pp, "sha256", return_value="old"), \
             patch.object(sp.rh, "fetch_status"), \
             patch.object(sp.rh, "check_status", return_value=new), \
             patch.object(sp, "refresh_local", side_effect=refresh), \
             patch.object(sp, "check_added_routes") as check:
            sp.check_live_health(self.root, config, old, self.root,
                                 self.root, self.base, self.trial)
            check.assert_called_once_with(self.root, self.base, self.trial, vrps, "require_valid",
                                          allow_unverified=True)
        self.assertEqual((self.root / "vrps.json").read_text(), "old export")
        self.assertFalse(list(self.root.glob(".live-rpki-*")))

    def test_new_cycle_race_rejects_before_publication(self):
        now = datetime.now(timezone.utc).isoformat()
        old = {"version": "routinator/0.16.2", "serial": 4,
               "validation_start": now, "validation_done": now,
               "counts": {}, "tals": {}, "vrp_sha256": "old"}
        new = dict(old, serial=5, vrp_sha256="new")
        config = {"candidate_build": {"rpki_max_age_hours": 24, "rpki_mode": "require_valid"}}
        (self.root / "vrps.json").write_text("old")
        with patch.object(sp, "accepted_health", side_effect=[old, new]), \
             patch.object(sp.pp, "sha256", return_value="old"), \
             patch.object(sp.rh, "fetch_status"), \
             patch.object(sp.rh, "check_status", side_effect=[new, dict(new, serial=6)]), \
             patch.object(sp, "refresh_local", return_value=VRPs([], 0, "new")), \
             patch.object(sp, "check_added_routes"):
            with self.assertRaisesRegex(ValueError, "changed during revalidation"):
                sp.check_live_health(self.root, config, old, self.root,
                                     self.root, self.base, self.trial)

    def make_bgp_evidence(self, verified):
        for source in ("caida-pfx2as", "ripe-ris"):
            path = self.root / (source + "-v4.sqlite3")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE dataset (source, input_sha256, checksum_matched)")
                db.execute("INSERT INTO dataset VALUES (?, ?, ?)", (source, "hash", int(verified)))
                db.execute("CREATE TABLE evidence (family, ip_start, ip_end, prefix_length, origin_groups)")
                prefixes = ["8.8.9.0/24"]
                if source == "ripe-ris":
                    prefixes.append("8.8.9.128/25")
                for prefix in prefixes:
                    net = ipaddress.ip_network(prefix)
                    db.execute("INSERT INTO evidence VALUES (4, ?, ?, ?, ?)",
                               (net.network_address.packed, net.broadcast_address.packed,
                                net.prefixlen, "[[15169]]"))
    def test_live_rpki_revalidates_both_bgp_sources_and_masks_invalid_specifics(self):
        self.make_bgp_evidence(True)
        valid = VRPs([{"prefix": "8.8.9.0/24", "asn": 15169, "maxLength": 25}], 0, "valid")
        restricted = VRPs([{"prefix": "8.8.9.0/24", "asn": 15169, "maxLength": 24}], 0, "restricted")
        absent = VRPs([], 0, "absent")
        sp.check_added_routes(self.root, self.base, self.trial, valid, "require_valid")
        for mode in ("reject_invalid", "require_valid"):
            with self.assertRaisesRegex(ValueError, "ripe-ris-v4"):
                sp.check_added_routes(self.root, self.base, self.trial, restricted, mode)
        sp.check_added_routes(self.root, self.base, self.trial, absent, "reject_invalid")
        with self.assertRaisesRegex(ValueError, "caida-pfx2as-v4"):
            sp.check_added_routes(self.root, self.base, self.trial, absent, "require_valid")

    def test_https_only_bgp_requires_explicit_opt_in_and_still_enforces_rpki(self):
        self.make_bgp_evidence(False)
        valid = VRPs([{"prefix": "8.8.9.0/24", "asn": 15169, "maxLength": 25}], 0, "valid")
        invalid = VRPs([{"prefix": "8.8.9.0/24", "asn": 12345, "maxLength": 25}], 0, "invalid")
        with self.assertRaisesRegex(ValueError, "Unexpected evidence metadata for caida-pfx2as"):
            sp.check_added_routes(self.root, self.base, self.trial, valid, "require_valid")
        with self.assertRaisesRegex(ValueError, "Invalid staged BGP verification policy"):
            sp.check_added_routes(self.root, self.base, self.trial, valid, "require_valid",
                                  allow_unverified="true")
        sp.check_added_routes(self.root, self.base, self.trial, valid, "require_valid",
                              allow_unverified=True)
        for mode in ("reject_invalid", "require_valid"):
            with self.assertRaisesRegex(ValueError, "Prepared addition no longer passes RPKI"):
                sp.check_added_routes(self.root, self.base, self.trial, invalid, mode,
                                      allow_unverified=True)
        # Opt-in does not permit a different source identity.
        with closing(sqlite3.connect(self.root / "ripe-ris-v4.sqlite3")) as db, db:
            db.execute("UPDATE dataset SET source = 'other'")
        with self.assertRaisesRegex(ValueError, "Unexpected evidence metadata for ripe-ris"):
            sp.check_added_routes(self.root, self.base, self.trial, valid, "require_valid",
                                  allow_unverified=True)

    def test_offline_snapshot_activation_uses_semantic_digest_and_revalidates(self):
        import rpki_snapshot as rs
        now = datetime.now(timezone.utc)
        counts = {key: 100 for key in sp.rh.KEYS}
        accepted = {"validation_start": (now-timedelta(minutes=2)).isoformat(),
                    "validation_done": (now-timedelta(minutes=1)).isoformat(),
                    "counts": counts, "vrp_sha256": "old"}
        snapshot = {"vrp_sha256": "old", "expires_at": (now+timedelta(hours=1)).isoformat(),
                    "vrp_content_sha256": "same"}
        meta = {"prepared_mode": "candidate", "generation": {},
                "rpki_health": accepted, "rpki_snapshot": snapshot}
        config = {"candidate_build": {"rpki_source": "routinator_snapshot", "rpki_mode": "require_valid",
                                      "rpki_max_age_hours": 24, "allow_unverified_bgp": True}}
        health = dict(accepted, vrp_sha256="new", validation_done=now.isoformat())
        current = dict(snapshot, vrp_sha256="new")
        with patch.object(sp, "require_candidate"), \
             patch.object(sp, "generation_lock", return_value=nullcontext()), \
             patch.object(sp, "current_generation", return_value=(self.root, {})), \
             patch.object(sp, "freshness", return_value=[]), \
             patch.object(sp, "check_live_health", side_effect=AssertionError("unexpected network")), \
             patch.object(sp, "check_added_routes") as check:
            with patch.object(rs, "leased_snapshot", return_value=nullcontext((self.root, current, None, health))):
                with sp.candidate_lease(self.root, config, meta, self.root, self.base, self.trial):
                    pass
                check.assert_not_called()
            current["vrp_content_sha256"] = "different"
            with patch.object(rs, "leased_snapshot", return_value=nullcontext((self.root, current, None, health))):
                with sp.candidate_lease(self.root, config, meta, self.root, self.base, self.trial):
                    pass
                check.assert_called_once()
                check.side_effect = ValueError("changed authorization")
                with self.assertRaisesRegex(ValueError, "changed authorization"):
                    with sp.candidate_lease(self.root, config, meta, self.root, self.base, self.trial):
                        self.fail("unexpected acceptance")

    def test_generation_changed_and_health_failure_reject_candidate(self):
        meta = self.candidate_archive()
        with patch.object(sp, "require_candidate"), \
             patch.object(sp, "generation_lock", return_value=nullcontext()), \
             patch.object(sp, "current_generation", return_value=(self.root, {"new": True})):
            with self.assertRaisesRegex(ValueError, "changed or expired"):
                with sp.candidate_lease(self.root, CONFIG, meta, self.root):
                    self.fail("unexpected acceptance")
        with patch.object(sp, "require_candidate"), \
             patch.object(sp, "generation_lock", return_value=nullcontext()), \
             patch.object(sp, "current_generation", return_value=(self.root, {})), \
             patch.object(sp, "freshness", return_value=[]), \
             patch.object(sp, "check_live_health", side_effect=ValueError("validator changed")):
            with self.assertRaisesRegex(ValueError, "validator changed"):
                with sp.candidate_lease(self.root, CONFIG, meta, self.root):
                    self.fail("unexpected acceptance")


if __name__ == "__main__":
    unittest.main()
