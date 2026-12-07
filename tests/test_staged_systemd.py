from pathlib import Path
import fcntl
import tempfile
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class StagedSystemdTests(unittest.TestCase):
    def test_units_manual_private_and_bounded(self):
        for action, timeout in (("prepare", "90min"), ("activate", "10min")):
            with self.subTest(action=action):
                unit = (ROOT / f"deploy/systemd/mmu-geodb-{action}.service").read_text()
                self.assertIn("Type=oneshot", unit)
                self.assertIn("Environment=MMU_GEODB_MODE=maxmind", unit)
                self.assertIn("EnvironmentFile=-/opt/maxmind-updater/geodb-stage.env", unit)
                entry = "rpki_pipeline.py" if action == "prepare" else "staged_publication.py activate"
                self.assertIn(f"{entry} --mode ${{MMU_GEODB_MODE}}", unit)
                self.assertIn(f"TimeoutStartSec={timeout}", unit)
                self.assertIn("UMask=0077", unit)
                for forbidden in ("[Install]", "OnSuccess=", "Wants=", "Requires=", "OnCalendar="):
                    self.assertNotIn(forbidden, unit)
                self.assertFalse((ROOT / f"deploy/systemd/mmu-geodb-{action}.timer").exists())

    def test_install_remove_lifecycle_and_shell_syntax(self):
        install = (ROOT / "deploy/install-server.sh").read_text()
        remove = (ROOT / "deploy/server.sh").read_text()
        for name in ("mmu-geodb-prepare.service", "mmu-geodb-activate.service",
                     "geodb-stage.env.example"):
            self.assertIn(name, install)
            self.assertIn(name, remove)
        for path in ("deploy/install-server.sh", "deploy/server.sh", "server/bin/update-all.sh"):
            subprocess.run(["bash", "-n", str(ROOT / path)], check=True)

    def test_offline_systemd_rehearsal_is_isolated(self):
        path = ROOT / "scripts/test-staged-systemd.sh"
        subprocess.run(["bash", "-n", str(path)], check=True)
        script = path.read_text()
        for required in ("PrivateNetwork=yes", "--service-type=oneshot",
                         "TimeoutStartSec=10min", "UMask=0077",
                         '--base "$BASE" --root "$ROOT" --mode candidate',
                         'Not an isolated snapshot root',
                         'Not an already accepted candidate',
                         'Systemd offline activation rehearsal: PASS'):
            self.assertIn(required, script)
        for forbidden in ("systemctl enable", "systemctl start", "daemon-reload",
                          "install-server.sh", "rpki_pipeline.py"):
            self.assertNotIn(forbidden, script)

    def test_server_installer_refuses_busy_global_lock(self):
        # Run the actual installer preflight only, without apt or file writes.
        source = (ROOT / "deploy/install-server.sh").read_text()
        preflight = source.split("if ! command -v apt-get", 1)[0]
        self.assertIn("flock -n 9", preflight)
        preflight = preflight.replace("if (( EUID != 0 )); then", "if false; then")
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "update.lock"
            script = Path(tmp) / "preflight.sh"
            preflight = preflight.replace(
                'SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"',
                f'SCRIPT_DIR="{ROOT / "deploy"}"')
            preflight = preflight.replace("/run/lock/maxmind-updater.lock", str(lock))
            script.write_text(preflight + "\necho preflight-complete\n")
            with lock.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(["bash", str(script)], capture_output=True,
                                        text=True, timeout=10)
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertIn("installation refused", result.stderr)
                self.assertNotIn("preflight-complete", result.stdout)
            result = subprocess.run(["bash", str(script)], capture_output=True,
                                    text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("preflight-complete", result.stdout)

    def test_inline_stage_default_is_preserved(self):
        script = (ROOT / "server/bin/update-all.sh").read_text()
        self.assertIn('if [[ "\u0024{MMU_GEODB_SEPARATE_STAGE:-false}" == false ]]; then', script)
        self.assertIn("python3 ./providers/managed_candidate.py --lock-held", script)
        self.assertLess(script.index("./generate_module.py"), script.index("then\n  python3 ./providers/managed_candidate.py"))
        self.assertIn("MMU_GEODB_MODE=maxmind", (ROOT / "server/geodb-stage.env.example").read_text())

    def test_private_cycle_units_opt_in_and_bounded(self):
        service = (ROOT / "deploy/systemd/mmu-private-cycle.service").read_text()
        timer = (ROOT / "deploy/systemd/mmu-private-cycle.timer").read_text()
        for value in ("Type=oneshot", "ExecStart=/opt/maxmind-updater/bin/private-cycle.sh",
                      "TimeoutStartSec=120min", "TimeoutStopSec=90s", "UMask=0077",
                      "StateDirectory=mmu-private-cycle", "StateDirectoryMode=0700",
                      "After=network-online.target maxmind-updater.service"):
            self.assertIn(value, service)
        for value in ("[Install]", "OnSuccess=", "Requires=", "Conflicts="):
            self.assertNotIn(value, service)
        self.assertIn("OnCalendar=*-*-* 05:40:00 UTC", timer)
        self.assertIn("Persistent=false", timer)
        self.assertIn("Unit=mmu-private-cycle.service", timer)
        self.assertIn("WantedBy=timers.target", timer)
        install = (ROOT / "deploy/install-server.sh").read_text()
        remove = (ROOT / "deploy/server.sh").read_text()
        for name in ("mmu-private-cycle.service", "mmu-private-cycle.timer", "bin/private-cycle.sh"):
            self.assertIn(name, install)
            self.assertIn(name, remove)
        self.assertIn("providers/private_cycle.py", remove)
        self.assertNotIn("systemctl enable --now mmu-private-cycle", install)
        self.assertIn("systemctl disable --now mmu-private-cycle.timer", remove)
        self.assertIn("systemctl stop mmu-private-cycle.service", remove)

    def test_private_cycle_wrapper_gates_and_environment(self):
        script = ROOT / "server/bin/private-cycle.sh"
        subprocess.run(["bash", "-n", str(script)], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            envfile = root / ".env"
            fakebin = root / "bin"
            fakebin.mkdir()
            systemctl = fakebin / "systemctl"
            systemctl.write_text('#!/bin/sh\n[ "$1" = "$TEST_TIMER_STATE" ]\n')
            systemctl.chmod(0o755)
            fake_python = fakebin / "python3"
            fake_python.write_text('#!/bin/sh\n'
                                   'test "$IPINFO_TOKEN" = dummy || exit 9\n'
                                   'test "$TMPDIR" = /var/lib/mmu-private-cycle || exit 9\n'
                                   'printf "%s\\n" "$@"\n')
            fake_python.chmod(0o755)
            body = script.read_text().replace("/opt/maxmind-updater", str(root))
            body = body.replace("/usr/bin/python3", str(fake_python))
            for separate, timer_state, expected in (
                ("false", "none", 2), ("true", "is-active", 2),
                ("true", "is-enabled", 2), ("true", "none", 0)
            ):
                with self.subTest(separate=separate, timer_state=timer_state):
                    envfile.write_text(f"MMU_GEODB_SEPARATE_STAGE={separate}\nIPINFO_TOKEN=dummy\n")
                    import os
                    env = dict(os.environ, PATH=str(fakebin)+":"+os.environ["PATH"],
                               TEST_TIMER_STATE=timer_state)
                    result = subprocess.run(["bash", "-c", body], env=env,
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, expected, result.stderr)
                    if expected == 0:
                        self.assertIn("--mode\nauto\n", result.stdout)
                        self.assertIn("--root\n/root/mmu-private-candidates\n", result.stdout)
                    else:
                        self.assertEqual(result.stdout, "")

    def test_rpki_retention_units_opt_in_offline_and_bounded(self):
        service = (ROOT / "deploy/systemd/mmu-rpki-retention.service").read_text()
        timer = (ROOT / "deploy/systemd/mmu-rpki-retention.timer").read_text()
        command = next(line for line in service.splitlines() if line.startswith("ExecStart="))
        self.assertEqual(command, "ExecStart=/usr/bin/python3 -u /opt/maxmind-updater/providers/rpki_snapshot.py prune "
                         "--root /root/mmu-private-candidates --config /opt/maxmind-updater/config.yaml "
                         "--keep-last 3 --min-age-hours 48 --apply")
        for value in ("Type=oneshot", "TimeoutStartSec=30min", "TimeoutStopSec=90s",
                      "UMask=0077", "PrivateNetwork=yes", "StateDirectory=mmu-rpki-retention",
                      "StateDirectoryMode=0700", "Environment=TMPDIR=/var/lib/mmu-rpki-retention",
                      "After=maxmind-updater.service mmu-private-cycle.service"):
            self.assertIn(value, service)
        for value in ("[Install]", "OnSuccess=", "Wants=", "Requires=", "Conflicts=",
                      "--resume-prune", "ExecStartPre=", "ExecStartPost=", "Restart="):
            self.assertNotIn(value, service)
        for value in ("OnCalendar=*-*-* 08:15:00 UTC", "Persistent=false",
                      "Unit=mmu-rpki-retention.service", "WantedBy=timers.target"):
            self.assertIn(value, timer)
        install = (ROOT / "deploy/install-server.sh").read_text()
        remove = (ROOT / "deploy/server.sh").read_text()
        for name in ("mmu-rpki-retention.service", "mmu-rpki-retention.timer"):
            self.assertEqual(install.count(name), 2)
            self.assertIn(name, remove)
        self.assertNotIn("systemctl enable --now mmu-rpki-retention", install)
        self.assertNotIn("systemctl start mmu-rpki-retention", install)
        self.assertIn("systemctl disable --now mmu-rpki-retention.timer", remove)
        self.assertIn("systemctl stop mmu-rpki-retention.service", remove)
