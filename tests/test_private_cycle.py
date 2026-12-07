from contextlib import ExitStack, nullcontext
import fcntl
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
