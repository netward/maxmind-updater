from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
import rpki_lifecycle as rl
import rpki_snapshot as rs
import test_rpki_snapshot as fixture


class LifecycleTests(unittest.TestCase):
    def test_refuses_running_daemon_without_start_or_stop(self):
        with patch.object(rl, "check_config"), patch.object(rl, "state", return_value="active"), \
             patch.object(rl, "command") as cmd:
            with self.assertRaisesRegex(ValueError, "already running"):
                with rl.managed_session(Path("/tmp")):
                    self.fail("unexpected start")
            cmd.assert_not_called()

    def test_success_and_failure_always_stop_owned_unit(self):
        for failure in (False, True):
            with patch.object(rl, "check_config"), patch.object(rl, "assert_idle") as idle, \
                 patch.object(rl, "wait_completed"), patch.object(rl, "assert_owned"), \
                 patch.object(rl, "command", return_value=Mock(returncode=0)) as cmd:
                if failure:
                    with self.assertRaisesRegex(ValueError, "export failed"):
                        with rl.managed_session(Path("/tmp")):
                            raise ValueError("export failed")
                else:
                    with rl.managed_session(Path("/tmp")) as start:
                        self.assertIsInstance(start, datetime)
                launch = cmd.call_args_list[0].args
                stop = cmd.call_args_list[-1].args
                self.assertEqual(launch[0], "systemd-run")
                unit = next(x.split("=", 1)[1] for x in launch if x.startswith("--unit="))
                self.assertEqual(stop, ("systemctl", "stop", unit))
                self.assertIn("--property=RuntimeMaxSec=2100s", launch)
                self.assertIn("--property=User=routinator", launch)
                self.assertEqual(idle.call_count, 2)

    def test_timeout_and_stop_failure_fail_closed(self):
        with patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
             patch.object(rl, "wait_completed", side_effect=ValueError("Timed out")), \
             patch.object(rl, "command", return_value=Mock(returncode=0)) as cmd:
            with self.assertRaisesRegex(ValueError, "Timed out"):
                with rl.managed_session(Path("/tmp")):
                    self.fail("unexpected capture")
            self.assertEqual(cmd.call_args.args[:2], ("systemctl", "stop"))
        with patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
             patch.object(rl, "wait_completed"), patch.object(rl, "assert_owned"), \
             patch.object(rl, "state", return_value="active"), \
             patch.object(rl, "command", side_effect=[Mock(returncode=0), Mock(returncode=1)]):
            with self.assertRaisesRegex(ValueError, "Could not stop"):
                with rl.managed_session(Path("/tmp")):
                    pass

    def test_wait_requires_new_completed_cycle(self):
        start = datetime.now(timezone.utc)
        old = {"lastUpdateStart": (start-timedelta(seconds=2)).isoformat(),
               "lastUpdateDone": (start-timedelta(seconds=1)).isoformat()}
        fresh = {"lastUpdateStart": start.isoformat(),
                 "lastUpdateDone": (start+timedelta(seconds=1)).isoformat()}
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=[old, fresh]) as status, \
             patch.object(rl.time, "sleep"):
            rl.wait_completed(Path("/tmp"), "test.service", start, 60)
            self.assertEqual(status.call_count, 2)


class ManagedCaptureTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.SnapshotTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.raw = self.fixture.raw

    def capture(self, session):
        with patch.object(rs.rh, "fetch_status", return_value=self.raw), \
             patch.object(rs, "download_vrps", side_effect=self.fixture.download):
            return rs.capture(self.root, fixture.CONFIG, session=session)

    def test_parse_only_after_shutdown(self):
        running = False

        @contextmanager
        def session(stage):
            nonlocal running
            running = True
            try:
                yield rs.rh.stamp(self.raw["lastUpdateStart"])
            finally:
                running = False

        load = rs.load_vrps
        def checked(*args, **kwargs):
            self.assertFalse(running)
            return load(*args, **kwargs)

        with patch.object(rs, "load_vrps", side_effect=checked):
            self.capture(session)
        self.assertTrue((rs.store(self.root) / "current.json").exists())

    def test_failed_shutdown_preserves_pointer(self):
        first = self.fixture.capture()
        directory = rs.store(self.root)
        pointer = (directory / "current.json").read_bytes()

        @contextmanager
        def session(stage):
            yield rs.rh.stamp(self.raw["lastUpdateStart"])
            raise ValueError("shutdown failed")

        with self.assertRaisesRegex(ValueError, "shutdown failed"):
            self.capture(session)
        self.assertEqual((directory / "current.json").read_bytes(), pointer)
        self.assertEqual(rs.current(directory, fixture.CONFIG)[1], first)

    def test_stale_cycle_rejected_before_commit(self):
        @contextmanager
        def session(stage):
            yield rs.rh.stamp(self.raw["lastUpdateStart"]) + timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "fresh validation"):
            self.capture(session)
        self.assertFalse((rs.store(self.root) / "current.json").exists())


if __name__ == "__main__":
    unittest.main()
