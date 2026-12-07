from contextlib import ExitStack, nullcontext
import fcntl
import json
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import private_cycle as cycle
import sync_providers as providers


class CycleTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.temp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.base = self.temp / "base"
        self.root = self.temp / "private"
        self.base.mkdir()
        self.root.mkdir(mode=0o700)
        self.lock = self.temp / "updater.lock"
        self.archive = self.root / cycle.staged.ARCHIVE
        self.archive.write_bytes(b"old")
        self.config = {"candidate_build": {"rpki_source": "routinator_snapshot"}}
        self.generation = self.root / "provider-snapshots" / ("generation-" + "a" * 32)
        self.manifest = {"checked_at": "test"}
        self.inputs = {"code": "test"}
        self.meta = {"prepared_mode": "candidate", "inputs": self.inputs,
                     "generation": self.manifest,
                     "rpki_snapshot": {"generation": "generation-" + "b" * 32},
                     "files": {cycle.staged.NAMES["candidate"]: {"sha256": "c" * 64}}}
        self.events = []
        def check_locked():
            with self.lock.open("a") as handle:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        def sync(*args):
            check_locked()
            self.events.append("sync")
            return self.generation
        def prepare(*args):
            check_locked()
            self.events.append("prepare")
            self.archive.write_bytes(b"new")
            return self.meta
        def activate(*args):
            check_locked()
            self.events.append("activate")
            return {"sha256": "c" * 64}
        stack.enter_context(patch.object(providers, "LOCK", self.lock))
        self.config_load = stack.enter_context(patch.object(cycle, "load_config", return_value=self.config))
        stack.enter_context(patch.object(cycle.staged, "require_candidate"))
        self.idle = stack.enter_context(patch.object(cycle.rl, "assert_idle"))
        stack.enter_context(patch.object(cycle.staged, "inputs", return_value=self.inputs))
        self.sync = stack.enter_context(patch.object(providers, "refresh", side_effect=sync))
        self.prepare = stack.enter_context(patch.object(cycle.pipeline, "prepare", side_effect=prepare))
        self.activate = stack.enter_context(patch.object(cycle.staged, "activate", side_effect=activate))
        stack.enter_context(patch.object(providers, "leased_evidence", return_value=nullcontext(self.generation)))
        stack.enter_context(patch.object(providers, "store", return_value=self.generation.parent))
        self.current = stack.enter_context(patch.object(providers, "current_generation", return_value=(self.generation, self.manifest)))
        self.saved = stack.enter_context(patch.object(cycle.staged, "open_archive", return_value=nullcontext((None, self.meta))))

    def test_strict_sequence_under_one_lock(self):
        result = cycle.run(self.base, self.root)
        self.assertEqual(self.events, ["sync", "prepare", "activate"])
        self.assertEqual(result["active_sha256"], "c" * 64)
        self.assertEqual(result["provider_generation"], self.generation.name)
        self.assertEqual(result["rpki_generation"], self.meta["rpki_snapshot"]["generation"])
        self.prepare.assert_called_once_with(self.base, self.root, self.config, "candidate", 1800)
        self.activate.assert_called_once_with(self.base, self.root, self.config, "candidate")
        with providers.updater_lock():
            pass

    def test_busy_lock_does_not_read_config_or_start_sync(self):
        with providers.updater_lock():
            with self.assertRaises(BlockingIOError):
                cycle.run(self.base, self.root)
        self.config_load.assert_not_called()
        self.sync.assert_not_called()
        self.prepare.assert_not_called()
        self.activate.assert_not_called()

    def test_sync_failure_or_disabled_stops_cycle(self):
        self.sync.side_effect = ValueError("sync failed")
        with self.assertRaisesRegex(ValueError, "sync failed"):
            cycle.run(self.base, self.root)
        self.sync.side_effect = None
        self.sync.return_value = None
        with self.assertRaisesRegex(ValueError, "did not commit"):
            cycle.run(self.base, self.root)
        self.prepare.assert_not_called()
        self.activate.assert_not_called()

    def test_prepare_failure_or_interrupt_never_activates_old_slot(self):
        for error in (ValueError("validation failed"), InterruptedError("cancelled")):
            self.prepare.side_effect = error
            with self.assertRaises(type(error)):
                cycle.run(self.base, self.root)
            self.assertEqual(self.archive.read_bytes(), b"old")
        self.activate.assert_not_called()

    def test_idle_failure_prevents_activation(self):
        self.idle.side_effect = [None, None, ValueError("validator remains")]
        with self.assertRaisesRegex(ValueError, "validator remains"):
            cycle.run(self.base, self.root)
        self.activate.assert_not_called()

    def test_unchanged_archive_rejected(self):
        self.prepare.side_effect = None
        self.prepare.return_value = self.meta
        with self.assertRaisesRegex(ValueError, "did not replace"):
            cycle.run(self.base, self.root)
        self.activate.assert_not_called()

    def test_changed_provider_generation_rejected(self):
        self.current.return_value = (self.generation, {"changed": True})
        with self.assertRaisesRegex(ValueError, "generation changed"):
            cycle.run(self.base, self.root)
        self.activate.assert_not_called()

    def test_changed_config_rejected(self):
        self.config_load.side_effect = [self.config, {"changed": True}]
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            cycle.run(self.base, self.root)
        self.prepare.assert_not_called()
        self.activate.assert_not_called()

    def test_activation_failure_not_retried(self):
        self.activate.side_effect = OSError("commit failed")
        with self.assertRaisesRegex(OSError, "commit failed"):
            cycle.run(self.base, self.root)
        self.activate.assert_called_once()

    def read_state(self):
        return json.loads((self.root / cycle.STATE).read_text())

    def configure_baseline(self):
        self.meta = {"prepared_mode": "maxmind", "inputs": self.inputs,
                     "files": {cycle.staged.NAMES["maxmind"]: {"sha256": "d" * 64}}}
        self.saved.return_value = nullcontext((None, self.meta))
        self.activate.side_effect = None
        self.activate.return_value = {"sha256": "d" * 64}

    def test_journal_success_and_repeated_cycle(self):
        result = cycle.run(self.base, self.root)
        self.assertEqual(self.read_state(), result)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stage"], "complete")
        self.assertEqual((self.root / cycle.STATE).stat().st_mode & 0o777, 0o600)
        # A previous completed cycle must not block a new cycle.
        self.archive.write_bytes(b"previous")
        self.saved.return_value = nullcontext((None, self.meta))
        self.assertNotEqual(cycle.run(self.base, self.root)["run_id"], result["run_id"])

    def test_auto_transport_failure_prepares_new_baseline(self):
        self.configure_baseline()
        self.sync.side_effect = cycle.ProviderUnavailable("secret")
        result = cycle.run(self.base, self.root, mode="auto")
        self.prepare.assert_called_once_with(self.base, self.root, self.config, "maxmind", 1800)
        self.activate.assert_called_once_with(self.base, self.root, self.config, "maxmind")
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["fallback_reason"], "provider_transport_unavailable")
        self.assertIsNone(result["provider_generation"])
        self.assertIsNone(result["rpki_generation"])
        self.assertEqual(self.read_state(), result)
        self.assertNotIn("secret", (self.root / cycle.STATE).read_text())

    def test_auto_rpki_or_candidate_prepare_degrades(self):
        self.configure_baseline()
        result = cycle.run(self.base, self.root, mode="auto")
        self.prepare.assert_called_once_with(self.base, self.root, self.config, "auto", 1800)
        self.activate.assert_called_once_with(self.base, self.root, self.config, "maxmind")
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["fallback_reason"], "candidate_prepare_unavailable")
        self.assertEqual(result["provider_generation"], self.generation.name)

    def test_auto_candidate_success_still_uses_strict_activation(self):
        result = cycle.run(self.base, self.root, mode="auto")
        self.prepare.assert_called_once_with(self.base, self.root, self.config, "auto", 1800)
        self.activate.assert_called_once_with(self.base, self.root, self.config, "candidate")
        self.assertEqual(result["status"], "ok")

    def test_auto_nontransport_or_cancel_never_falls_back(self):
        for error in (ValueError("checksum"), OSError("disk"), InterruptedError("cancel"),
                      subprocess.CalledProcessError(23, ["curl"]),
                      subprocess.CalledProcessError(22, ["curl"])):
            self.sync.side_effect = error
            with self.assertRaises(type(error)):
                cycle.run(self.base, self.root, mode="auto")
            self.assertEqual(self.read_state()["error_type"], type(error).__name__)
            self.assertFalse(self.read_state()["activation_started"])
        self.prepare.assert_not_called()
        self.activate.assert_not_called()

    def test_strict_transport_failure_never_falls_back(self):
        self.sync.side_effect = cycle.ProviderUnavailable("unavailable")
        with self.assertRaises(cycle.ProviderUnavailable):
            cycle.run(self.base, self.root)
        self.prepare.assert_not_called()
        self.activate.assert_not_called()

    def test_ambiguous_activation_failure_blocks_next_cycle(self):
        self.activate.side_effect = OSError("commit")
        with self.assertRaises(OSError):
            cycle.run(self.base, self.root, mode="auto")
        self.assertTrue(self.read_state()["activation_started"])
        self.assertEqual(self.read_state()["status"], "failed")
        with self.assertRaisesRegex(ValueError, "requires inspection"):
            cycle.run(self.base, self.root, mode="auto")
        self.sync.assert_called_once()
        self.activate.assert_called_once()

    def test_crashed_running_journal_blocks_before_network(self):
        cycle.write_state(self.root, {"schema_version": 1, "status": "running",
                                      "activation_started": False})
        with self.assertRaisesRegex(ValueError, "requires inspection"):
            cycle.run(self.base, self.root)
        self.sync.assert_not_called()

    def test_unsafe_journal_rejected(self):
        target = self.base / "untouched"
        target.write_text("unchanged")
        (self.root / cycle.STATE).symlink_to(target)
        with self.assertRaisesRegex(ValueError, "Unsafe cycle journal"):
            cycle.run(self.base, self.root)
        self.assertEqual(target.read_text(), "unchanged")
        self.sync.assert_not_called()

    def test_journal_write_failure_prevents_activation(self):
        original = cycle.write_state
        def fail(root, state):
            if state["stage"] == "activate":
                raise OSError("disk")
            original(root, state)
        with patch.object(cycle, "write_state", side_effect=fail):
            with self.assertRaises(OSError):
                cycle.run(self.base, self.root)
        self.activate.assert_not_called()
        self.assertEqual(self.read_state()["status"], "running")

    def test_curl_transport_classification(self):
        for code in (5, 6, 7, 18, 28, 52, 55, 56):
            self.assertTrue(cycle.provider_unavailable(subprocess.CalledProcessError(code, ["curl"])))
        self.assertTrue(cycle.provider_unavailable(subprocess.TimeoutExpired(["curl"], 70)))
        for error in (subprocess.CalledProcessError(22, ["curl"]),
                      subprocess.CalledProcessError(23, ["curl"]),
                      subprocess.CalledProcessError(60, ["curl"]),
                      subprocess.CalledProcessError(7, ["other"]),
                      subprocess.TimeoutExpired(["other"], 70)):
            self.assertFalse(cycle.provider_unavailable(error))

    def test_standalone_sync_mutating_cli_obeys_global_lock(self):
        with providers.updater_lock():
            for option in ([], ["--prune"], ["--prune-dry-run"], ["--plan"]):
                with self.subTest(option=option), patch.object(sys, "argv",
                        ["sync", "--config", str(self.base / "missing.yaml"), *option]):
                    with self.assertRaisesRegex(SystemExit, "Resource temporarily unavailable"):
                        providers.main()
        self.sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()
