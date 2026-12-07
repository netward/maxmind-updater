from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import json
import signal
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
            with patch.object(rl, "report_usage"), patch.object(rl, "check_config"), patch.object(rl, "assert_idle") as idle, \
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

    def test_thread_override_is_transient_and_bounded(self):
        for value in (0, 3, True, "2"):
            with patch.object(rl, "command") as cmd:
                with self.assertRaisesRegex(ValueError, "thread override"):
                    with rl.managed_session(Path("/tmp"), validation_threads=value):
                        self.fail("unexpected start")
                cmd.assert_not_called()
        for value in (None, 1, 2):
            with patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
                 patch.object(rl, "wait_completed"), patch.object(rl, "assert_owned"), \
                 patch.object(rl, "report_usage"), patch.object(rl, "command", return_value=Mock(returncode=0)) as cmd:
                with rl.managed_session(Path("/tmp"), validation_threads=value):
                    pass
                launch = cmd.call_args_list[0].args
                flags = [x for x in launch if x.startswith("--validation-threads=")]
                self.assertEqual(flags, [] if value is None else [f"--validation-threads={value}"])
                self.assertEqual(launch[-1], "server")

    def test_timeout_and_stop_failure_fail_closed(self):
        with patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
             patch.object(rl, "wait_completed", side_effect=ValueError("Timed out")), \
             patch.object(rl, "command", return_value=Mock(returncode=0)) as cmd:
            with self.assertRaisesRegex(ValueError, "Timed out"):
                with rl.managed_session(Path("/tmp")):
                    self.fail("unexpected capture")
            self.assertEqual(cmd.call_args.args[:2], ("systemctl", "stop"))
        with patch.object(rl, "report_usage"), patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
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
        fresh = {"rrdp": {"https://example.net/notification.xml": {"status": 304}}, "rsync": {},
                 "lastUpdateStart": start.isoformat(),
                 "lastUpdateDone": (start+timedelta(seconds=1)).isoformat()}
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=[old, fresh]) as status, \
             patch.object(rl.time, "sleep"):
            rl.wait_completed(Path("/tmp"), "test.service", start, 60)
            self.assertEqual(status.call_count, 2)

    def test_completed_payload_when_next_cycle_already_started(self):
        start = datetime.now(timezone.utc)
        raw = {"rrdp": {"https://example.net/notification.xml": {"status": 304}}, "rsync": {},
               "lastUpdateStart": (start+timedelta(seconds=2)).isoformat(),
               "lastUpdateDone": (start+timedelta(seconds=1)).isoformat()}
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", return_value=raw):
            rl.wait_completed(Path("/tmp"), "test.service", start, 60)

    def test_startup_503_retried_but_unexpected_http_fails(self):
        start = datetime.now(timezone.utc)
        fresh = {"rrdp": {"https://example.net/notification.xml": {"status": 304}}, "rsync": {},
                 "lastUpdateStart": start.isoformat(),
                 "lastUpdateDone": (start+timedelta(seconds=1)).isoformat()}
        unavailable = subprocess.CalledProcessError(22, "curl", output="503", stderr="not ready")
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=[unavailable, fresh]) as status, \
             patch.object(rl.time, "sleep"), patch.object(rl, "progress") as log:
            rl.wait_completed(Path("/tmp"), "test.service", start, 60)
            self.assertEqual(status.call_count, 2)
            self.assertEqual(status.call_args.kwargs, {"startup": True})
            self.assertTrue(any("HTTP 503" in c.args[0] for c in log.call_args_list))
        for code in ("403", "404", "500"):
            error = subprocess.CalledProcessError(22, "curl", output=code, stderr="error")
            with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=error):
                with self.assertRaisesRegex(ValueError, "HTTP=" + code):
                    rl.wait_completed(Path("/tmp"), "test.service", start, 60)

    def test_cached_initial_cycle_is_not_network_refresh(self):
        start = datetime.now(timezone.utc)
        cached = {"lastUpdateStart": start.isoformat(),
                  "lastUpdateDone": (start+timedelta(seconds=1)).isoformat(),
                  "rrdp": {}, "rsync": {}}
        fresh = dict(cached, rrdp={"https://example.net/notify": {"status": 304}})
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=[cached, fresh]) as status, \
             patch.object(rl.time, "sleep"), patch.object(rl, "progress") as log:
            rl.wait_completed(Path("/tmp"), "test.service", start, 60)
            self.assertEqual(status.call_count, 2)
            self.assertTrue(any("cached initial validation complete" in c.args[0] for c in log.call_args_list))

    def test_long_503_wait_rate_limited_with_telemetry(self):
        start = datetime.now(timezone.utc)
        unavailable = subprocess.CalledProcessError(22, "curl", output="503")
        clock = [0]
        def monotonic():
            return clock[0]
        def sleep(seconds):
            clock[0] += seconds
        with patch.object(rl, "assert_owned"), patch.object(rl.rh, "fetch_status", side_effect=unavailable) as fetch, \
             patch.object(rl.time, "monotonic", side_effect=monotonic), patch.object(rl.time, "sleep", side_effect=sleep), \
             patch.object(rl, "progress") as log, patch.object(rl, "report_usage") as usage:
            with self.assertRaisesRegex(ValueError, "Timed out"):
                rl.wait_completed(Path("/tmp"), "test.service", start, 600)
            self.assertLessEqual(sum("HTTP 503" in c.args[0] for c in log.call_args_list), 5)
            self.assertLess(fetch.call_count, 80)
            self.assertEqual(usage.call_count, 2)

    def test_repository_summary_omits_credentials_and_reports_slowest(self):
        raw = {"rrdp": {"https://user:secret@example.net/notify?token=secret": {"status": 500, "duration": 12.5}},
               "rsync": {"rsync://other.net/repo": {"status": 0, "duration": 2}}}
        summary = rs.repository_summary(raw)
        self.assertEqual(summary["rrdp"], {"repositories": 1, "failed": 1})
        self.assertEqual(summary["slowest"][0]["host"], "example.net")
        self.assertNotIn("secret", json.dumps(summary))
        self.assertFalse(rs.network_cycle({"rrdp": {}, "rsync": {}}))
        with self.assertRaises(ValueError):
            rs.network_cycle({})

    def test_interrupt_still_stops_owned_unit(self):
        with patch.object(rl, "check_config"), patch.object(rl, "assert_idle"), \
             patch.object(rl, "wait_completed", side_effect=InterruptedError("SIGINT")), \
             patch.object(rl, "command", return_value=Mock(returncode=0)) as cmd:
            with self.assertRaises(InterruptedError):
                with rl.managed_session(Path("/tmp")):
                    self.fail("unexpected capture")
            self.assertEqual(cmd.call_args.args[:2], ("systemctl", "stop"))

    def test_resource_counters_omit_unavailable_and_do_not_block_shutdown(self):
        raw = "MemoryPeak=1048576\nMemorySwapPeak=[not set]\nCPUUsageNSec=123\nIOReadBytes=18446744073709551615\n"
        with patch.object(rl, "command", return_value=Mock(stdout=raw)), \
             patch.object(rl, "progress") as log:
            rl.report_usage("test.service")
            self.assertIn('"MemoryPeak": 1048576', log.call_args.args[0])
            self.assertIn('"CPUUsageNSec": 123', log.call_args.args[0])
            self.assertNotIn("MemorySwapPeak", log.call_args.args[0])
            self.assertNotIn("IOReadBytes", log.call_args.args[0])
        with patch.object(rl, "command", side_effect=subprocess.TimeoutExpired("systemctl", 5)), \
             patch.object(rl, "progress") as log:
            rl.report_usage("test.service")
            self.assertIn("unavailable", log.call_args.args[0])

    def test_telemetry_does_not_swallow_interrupt(self):
        with patch.object(rl, "command", side_effect=InterruptedError("SIGTERM")):
            with self.assertRaises(InterruptedError):
                rl.report_usage("test.service")

    def test_deferred_signals_restore_mask(self):
        initial = signal.pthread_sigmask(signal.SIG_BLOCK, set())
        with rl.defer_interrupts():
            current = signal.pthread_sigmask(signal.SIG_BLOCK, set())
            self.assertTrue({signal.SIGINT, signal.SIGTERM} <= current)
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()), initial)


class ManagedCaptureTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.SnapshotTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.raw = self.fixture.raw
        self.raw.update(rrdp={"https://example.net/notification.xml": {"status": 304}}, rsync={})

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

        load = rs.build_index
        def checked(*args, **kwargs):
            self.assertFalse(running)
            return load(*args, **kwargs)

        with patch.object(rs, "build_index", side_effect=checked):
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
        with rs.leased_snapshot(self.root, fixture.CONFIG) as (_, current, _, _):
            self.assertEqual(current, first)

    def test_cache_only_capture_rejected(self):
        self.raw.update(rrdp={}, rsync={})
        @contextmanager
        def session(stage):
            yield rs.rh.stamp(self.raw["lastUpdateStart"])
        with self.assertRaisesRegex(ValueError, "cache-only"):
            self.capture(session)
        self.assertFalse((rs.store(self.root) / "current.json").exists())

    def test_stale_cycle_rejected_before_commit(self):
        @contextmanager
        def session(stage):
            yield rs.rh.stamp(self.raw["lastUpdateStart"]) + timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, "fresh validation"):
            self.capture(session)
        self.assertFalse((rs.store(self.root) / "current.json").exists())


if __name__ == "__main__":
    unittest.main()
