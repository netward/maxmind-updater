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
            script.write_text(preflight + '\\necho preflight-complete\\n'.replace('\\\\n', '\\n'))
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
