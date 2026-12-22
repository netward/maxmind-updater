"""Exercise the enrolled coordinator and real export, stubbing the converter only."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_publication_writer as fixtures
import publication_emergency as emergency
import publication_writer as writer
import publication_export as delivery
from geobase_release import sha256


class EmergencyTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.WriterTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.args = (f.config, f.destination, f.pin)
        self.root = f.destination / "geobase"
        self.pointer = f.edge / "current"

    def plan(self, **kwargs):
        return emergency.plan(*self.args, export=self.f.edge, **kwargs)

    def apply(self, selection, **kwargs):
        return emergency.apply(*self.args, export=self.f.edge,
                               selection_sha256=selection["selection_sha256"], **kwargs)

    def interrupted(self):
        f = self.f
        f.write()
        f.octet = 9
        f.fixture.converter.write_bytes(b"changed test converter")
        f.kill("export-before-switch")
        with self.assertRaisesRegex(ValueError, "workspace"):
            self.plan()
        self.assertFalse(f.recover()["export_invoked"])
        proposal = self.plan()
        self.assertTrue(proposal["changed"])
        return proposal

    @staticmethod
    def hashes(root):
        return {p.relative_to(root): sha256(p) for p in root.rglob("*") if p.is_file()}

    def test_hot_switch_after_writer_sigkill_keeps_module_cache_and_old_urls(self):
        proposal = self.interrupted()
        f = self.f
        old = delivery.inspect(f.edge)
        urls = {p: sha256(p) for folder in ("releases", "module-releases", "snapshots")
                for p in (f.edge / folder).rglob("*") if p.is_file()}
        module = {p.name: sha256(p) for p in self.pointer.glob("module*")}
        private = self.hashes(f.destination)
        self.assertEqual(self.plan(), proposal)
        self.assertEqual(private, self.hashes(f.destination))
        with patch.object(writer.life, "run_independent_geoip", side_effect=AssertionError), \
                patch.object(writer.life.retention, "run", side_effect=AssertionError), \
                patch.object(writer.r, "fetch_sources", side_effect=AssertionError):
            result = self.apply(proposal)
        now = delivery.inspect(f.edge)
        self.assertNotEqual(now["geoip_sha256"], old["geoip_sha256"])
        self.assertEqual(now["geoip_sha256"], proposal["target_geoip_sha256"])
        self.assertEqual(now["snapshot"], proposal["target_snapshot"])
        self.assertEqual(module, {p.name: sha256(p) for p in self.pointer.glob("module*")})
        self.assertEqual(urls, {p: sha256(p) for p in urls})
        self.assertEqual(f.snapshot(), f.original)
        final = self.hashes(f.destination)
        generation = Path("coordination/generation.json")
        self.assertNotEqual(private.pop(generation), final.pop(generation))
        self.assertEqual(private, final)
        self.assertFalse(result["promotion_authorized"])
        self.assertEqual(result["generation_after"], proposal["generation"] + 1)
        self.assertGreater(result["elapsed_ns"], 0)
        self.assertEqual(result["switch_within_budget"], result["within_budget"])
        with self.assertRaises(emergency.StalePreparation):
            self.apply(proposal)
        previous = self.pointer.lstat().st_ino
        repeat = self.apply(self.plan())
        self.assertFalse(repeat["changed"])
        self.assertIsNone(repeat["switch_within_budget"])
        self.assertEqual(self.pointer.lstat().st_ino, previous)

    def test_noop_fence_invalidates_preparation_without_waiting_for_prepare(self):
        self.f.write()
        locks = writer.Coordinator(*self.args)
        with locks.lock("prepare"):
            token = locks.capture()
            result = self.apply(self.plan(), timeout=0)
            self.assertFalse(result["changed"])
            self.assertEqual(result["generation_after"], token["generation"] + 1)
            with self.assertRaises(emergency.StalePreparation):
                locks.commit(token, lambda: self.fail("Executed stale callback"))

    def test_lock_wait_timeout_and_invalid_limits_do_not_consume_a_fence(self):
        self.f.write()
        before = self.plan()
        for bad in (-1, 31, float("nan"), float("inf"), True, "0"):
            with self.subTest(timeout=bad), self.assertRaises(ValueError):
                self.apply(before, timeout=bad)
        with writer.Coordinator(*self.args).lock("publication"):
            with self.assertRaises(emergency.LockTimeout):
                self.apply(before, timeout=0.01)
        self.assertEqual(before, self.plan())

    def test_successful_contended_apply_reports_wait(self):
        self.f.write()
        proposal = self.plan()
        acquire = writer.Coordinator.lock
        with (self.f.coord / "publication.lock").open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            events = []

            def release():
                events.append("wait")
                fcntl.flock(held, fcntl.LOCK_UN)

            def contended(locks, name, **options):
                return acquire(locks, name, on_contended=release, **options)

            with patch.object(writer.Coordinator, "lock", contended):
                result = self.apply(proposal)
        self.assertEqual(events, ["wait"])
        self.assertGreater(result["lock_wait_seconds"], 0)
        self.assertGreater(result["elapsed_ns"], result["lock_wait_seconds"] * 1e9)

    def test_over_budget_successful_switch_is_not_a_latency_pass(self):
        proposal = self.interrupted()
        with patch.object(emergency, "monotonic_ns", side_effect=[100, 30_000_000_101]):
            result = self.apply(proposal)
        self.assertTrue(result["changed"])
        self.assertFalse(result["within_budget"])
        self.assertFalse(result["switch_within_budget"])
        with patch.object(emergency, "monotonic_ns", side_effect=[100, 30_000_000_100]):
            repeat = self.apply(self.plan())
        self.assertTrue(repeat["within_budget"])
        self.assertIsNone(repeat["switch_within_budget"])

    def test_rejects_missing_export_bad_installation_pin_and_bad_selection(self):
        with self.assertRaisesRegex(ValueError, "existing"):
            self.plan()
        self.assertFalse(self.f.edge.exists())
        self.f.write()
        before = self.plan()
        for invalid in ("", "0" * 64, None):
            with self.assertRaises(ValueError):
                self.apply(dict(before, selection_sha256=invalid))
        with self.assertRaises(ValueError):
            emergency.plan(*self.args[:2], "0" * 64, export=self.f.edge)
        self.assertEqual(before, self.plan())
        path = self.f.coord / "publication.lock"
        path.unlink()
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.apply(before)
        self.assertFalse(path.exists())

    def test_blocks_lower_journals_outer_intents_and_uncommitted_scratch(self):
        self.f.write()
        before = self.plan()
        for blocker in (self.root / ".publication-txn", self.root / ".module-intent.json",
                        self.root / ".retention-delete.json", self.f.coord / ".integrated-cycle.json",
                        self.f.coord / ".safe-replan.preparing", self.f.coord / ".generation-stage",
                        self.f.coord / "retired.json"):
            with self.subTest(blocker=blocker):
                blocker.touch(mode=0o600)
                with self.assertRaises(ValueError):
                    self.apply(before)
                self.assertEqual(blocker.read_bytes(), b"")
                blocker.unlink()
        self.assertEqual(before, self.plan())

    def test_corrupt_hot_cold_and_http_bytes_fail_closed(self):
        before = self.interrupted()
        target = before["target_geoip_sha256"]
        pointer = os.readlink(self.pointer)
        for file in (self.root / "releases" / target / "geoip.dat",
                     self.f.destination / "baseline-store/releases" / target / "report.json",
                     self.pointer / "module.txt", self.pointer / "geoip.dat"):
            with self.subTest(path=file):
                old = file.read_bytes()
                mode = file.stat().st_mode & 0o777
                file.chmod(mode | 0o200)
                file.write_bytes(b"corrupt")
                file.chmod(mode)
                with self.assertRaises(ValueError):
                    self.apply(before)
                self.assertEqual(os.readlink(self.pointer), pointer)
                file.chmod(mode | 0o200)
                file.write_bytes(old)
                file.chmod(mode)
        self.assertEqual(self.plan(), before)

    def test_different_module_cannot_be_exposed(self):
        token = writer.Coordinator(*self.args)
        with token.lock("publication"):
            state = token.state()
            delivery.publish(self.root, self.f.edge, state["geoip"]["geoip.dat"],
                             state["module"]["module.txt"], config=self.f.config)
        previous = delivery.inspect(self.f.edge)
        self.f.kill("export-before-switch")
        self.f.recover()
        with self.assertRaisesRegex(ValueError, "module"):
            self.plan()
        self.assertEqual(delivery.inspect(self.f.edge), previous)

    def test_equal_module_payload_with_changed_timestamp_refused(self):
        self.f.write()
        current = delivery.inspect(self.f.edge)
        for path in (self.root / "module-latest.json",
                     self.root / "module-releases" / current["module_sha256"] / "manifest.json"):
            manifest = json.loads(path.read_bytes())
            manifest["published_at"] = "2024-01-01T00:00:00+00:00"
            path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "module"):
            self.plan()

    def test_checkpoint_drift_invalidates_switch(self):
        proposal = self.interrupted()

        def change(point):
            if point == "export-before-switch":
                (self.f.coord / ".integrated-cycle.json").touch()

        with self.assertRaises(ValueError):
            self.apply(proposal, checkpoint=change)
        self.assertEqual(delivery.inspect(self.f.edge)["snapshot"], proposal["from_snapshot"])

    def test_sigkill_either_side_of_switch_requires_fresh_selection(self):
        proposal = self.interrupted()
        for point in ("emergency-fenced", "export-before-switch", "export-switched"):
            with self.subTest(point=point):
                pid = os.fork()
                if not pid:
                    def kill(name):
                        if name == point:
                            os.kill(os.getpid(), signal.SIGKILL)
                    try:
                        self.apply(proposal, checkpoint=kill)
                    finally:
                        os._exit(100)
                status = os.waitpid(pid, 0)[1]
                self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                expected = "target_snapshot" if point == "export-switched" else "from_snapshot"
                self.assertEqual(delivery.inspect(self.f.edge)["snapshot"], proposal[expected])
                with self.assertRaises(emergency.StalePreparation):
                    self.apply(proposal)
                fresh = self.plan()
                self.assertEqual(fresh["generation"], proposal["generation"] + 1)
                proposal = fresh
        self.assertFalse(self.apply(proposal)["changed"])

    def test_isolated_cli_plan_and_apply_requires_explicit_selection(self):
        self.f.write()
        config = self.f.base / "config.yaml"
        config.write_text(json.dumps(self.f.config))
        cmd = [sys.executable, "-I", "-B", emergency.__file__, "--destination", self.f.destination,
               "--config", config, "--plan-sha256", self.f.pin, "--export", self.f.edge]
        result = subprocess.run(cmd + ["apply"], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        proposal = json.loads(subprocess.check_output(cmd + ["plan"], timeout=10))
        self.assertEqual(proposal, self.plan())
        result = json.loads(subprocess.check_output(
            cmd + ["apply", "--selection-sha256", proposal["selection_sha256"]], timeout=10))
        self.assertFalse(result["changed"])
        self.assertEqual(result["generation_after"], proposal["generation"] + 1)
