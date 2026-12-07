"""Hermetic smoke tests for the self-contained curl|bash role entrypoints.

The tests rewrite only installation paths and the privilege check in memory.
They never access /opt or systemd on the test host.
"""

import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ManagementEntrypointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mmu-manager-tests-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.dest = self.base / 'installation'
        self.units = self.base / 'units'
        self.units.mkdir()
        self.fakebin = self.base / 'fakebin'
        self.fakebin.mkdir()
        self.systemctl_log = self.base / 'systemctl.log'
        (self.fakebin / 'systemctl').write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$MMU_TEST_SYSTEMCTL_LOG"\n'
        )
        (self.fakebin / 'systemctl').chmod(0o755)

    def script(self, role):
        source = (ROOT / 'deploy' / f'{role}.sh').read_text()
        # Keep actual scripts root-only; make tests runnable in unprivileged CI.
        source = source.replace('if (( EUID != 0 )); then', 'if false; then')
        source = source.replace(
            f"DEST='/opt/{'maxmind-updater' if role == 'server' else 'mmu-client'}'",
            f"DEST='{self.dest}'"
        )
        source = source.replace("UNIT_DIR='/etc/systemd/system'", f"UNIT_DIR='{self.units}'")
        return source

    def invoke(self, role, action, *, extra_env=None):
        env = dict(os.environ)
        env['PATH'] = f'{self.fakebin}:{env.get("PATH", "")}'
        env['MMU_TEST_SYSTEMCTL_LOG'] = str(self.systemctl_log)
        env.update(extra_env or {})
        return subprocess.run(
            ['bash', '-c', self.script(role), '@', action],
            env=env, capture_output=True, text=True, timeout=20
        )

    def mock_archive(self, role):
        archive = self.base / f'{role}-repo.tar.gz'
        installer = f'deploy/install-{role}.sh'
        body = b'#!/bin/sh\nprintf "%s\\n" "ran installer" >> "$MMU_TEST_INSTALL_LOG"\n'
        with tarfile.open(archive, mode='w:gz') as tar:
            item = tarfile.TarInfo('random-github-checkout/' + installer)
            item.mode = 0o755
            item.size = len(body)
            tar.addfile(item, io.BytesIO(body))
        # Fake curl only copies local fixture and records the Github URL; no network.
        (self.fakebin / 'curl').write_text(
            '#!/bin/sh\n'
            'out=""\nurl=""\n'
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "--output" ]; then shift; out="$1"; '
            'else url="$1"; fi\n'
            '  shift\n'
            'done\n'
            'printf "%s\\n" "$url" >> "$MMU_TEST_CURL_LOG"\n'
            'cp "$MMU_TEST_ARCHIVE" "$out"\n'
        )
        (self.fakebin / 'curl').chmod(0o755)
        install_log = self.base / 'install.log'
        curl_log = self.base / 'curl.log'
        env = {
            'MMU_TEST_ARCHIVE': str(archive),
            'MMU_TEST_INSTALL_LOG': str(install_log),
            'MMU_TEST_CURL_LOG': str(curl_log),
        }
        return env, install_log, curl_log

    def test_rejects_unrecognized_command(self):
        for role in ('server', 'client'):
            with self.subTest(role=role):
                result = self.invoke(role, 'destroy')
                self.assertEqual(result.returncode, 2)
                self.assertIn('Usage:', result.stderr)

    def test_install_downloads_role_archive_and_invokes_installer(self):
        for role in ('server', 'client'):
            with self.subTest(role=role):
                env, install_log, curl_log = self.mock_archive(role)
                result = self.invoke(role, 'install', extra_env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran installer', install_log.read_text())
                self.assertIn('/repos/netward/maxmind-updater/tarball/main', curl_log.read_text())

    def test_update_requires_existing_install(self):
        for role in ('server', 'client'):
            with self.subTest(role=role):
                result = self.invoke(role, 'update')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('use install', result.stderr)
                self.dest.mkdir(parents=True, exist_ok=True)
                marker = ('bin/update-all.sh' if role == 'server' else 'pull-geobase.sh')
                (self.dest / marker).parent.mkdir(parents=True, exist_ok=True)
                (self.dest / marker).write_text('installed')
                env, install_log, _ = self.mock_archive(role)
                result = self.invoke(role, 'update', extra_env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('ran installer', install_log.read_text())
                self.dest.joinpath(marker).unlink()

    def test_remove_preserves_data_and_units_and_programs_are_gone(self):
        for role in ('server', 'client'):
            with self.subTest(role=role):
                self.dest.mkdir(parents=True, exist_ok=True)
                marker = ('bin/update-all.sh' if role == 'server' else 'pull-geobase.sh')
                (self.dest / marker).parent.mkdir(parents=True, exist_ok=True)
                (self.dest / marker).write_text('program')
                (self.dest / '.env').write_text('secret')
                if role == 'server':
                    (self.dest / 'config.yaml').write_text('settings')
                    (self.dest / 'geobase').mkdir(exist_ok=True)
                    (self.dest / 'geobase' / 'geoip.dat').write_bytes(b'data')
                unit_name = 'maxmind-updater' if role == 'server' else 'mmu-client'
                for suffix in ('.service', '.timer'):
                    (self.units / (unit_name + suffix)).write_text('unit')
                # Curl must NOT be invoked for removal.
                (self.fakebin / 'curl').write_text('#!/bin/sh\nexit 99\n')
                (self.fakebin / 'curl').chmod(0o755)
                result = self.invoke(role, 'remove')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((self.dest / marker).exists())
                self.assertEqual((self.dest / '.env').read_text(), 'secret')
                self.assertFalse((self.units / (unit_name + '.timer')).exists())
                self.assertFalse((self.units / (unit_name + '.service')).exists())
                self.assertIn('disable --now', self.systemctl_log.read_text())
                self.assertIn('daemon-reload', self.systemctl_log.read_text())
                if role == 'server':
                    self.assertTrue((self.dest / 'geobase' / 'geoip.dat').exists())
                    (self.dest / 'config.yaml').unlink()
                    (self.dest / 'geobase' / 'geoip.dat').unlink()
                    (self.dest / 'geobase').rmdir()
                (self.dest / '.env').unlink()

    def test_remove_private_cycle_lifecycle(self):
        self.dest.mkdir()
        (self.dest / "bin").mkdir()
        (self.dest / "providers").mkdir()
        wrapper = self.dest / "bin/private-cycle.sh"
        coordinator = self.dest / "providers/private_cycle.py"
        for path in (wrapper, coordinator):
            path.write_text("program")
        for suffix in (".service", ".timer"):
            (self.units / ("mmu-private-cycle" + suffix)).write_text("unit")
        private = self.dest / "private-evidence"
        private.mkdir()
        (private / "cycle-state.json").write_text("preserved")
        result = self.invoke("server", "remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(wrapper.exists())
        self.assertFalse(coordinator.exists())
        for suffix in (".service", ".timer"):
            self.assertFalse((self.units / ("mmu-private-cycle" + suffix)).exists())
        self.assertEqual((private / "cycle-state.json").read_text(), "preserved")
        commands = self.systemctl_log.read_text()
        self.assertIn("disable --now mmu-private-cycle.timer", commands)
        self.assertIn("stop mmu-private-cycle.service", commands)

    def test_remove_rpki_retention_units_preserves_snapshot_data(self):
        self.dest.mkdir()
        evidence = self.base / "private-evidence"
        evidence.mkdir()
        (evidence / "current.json").write_text("preserved")
        for suffix in (".service", ".timer"):
            (self.units / ("mmu-rpki-retention" + suffix)).write_text("unit")
        result = self.invoke("server", "remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        for suffix in (".service", ".timer"):
            self.assertFalse((self.units / ("mmu-rpki-retention" + suffix)).exists())
        self.assertEqual((evidence / "current.json").read_text(), "preserved")
        commands = self.systemctl_log.read_text()
        self.assertIn("disable --now mmu-rpki-retention.timer", commands)
        self.assertIn("stop mmu-rpki-retention.service", commands)

    def test_purge_removes_full_role_directory(self):
        for role in ('server', 'client'):
            with self.subTest(role=role):
                self.dest.mkdir(parents=True, exist_ok=True)
                (self.dest / '.env').write_text('secret')
                result = self.invoke(role, 'remove', extra_env={'MMU_PURGE': '1'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.dest.exists())

    def test_invalid_ref_is_rejected_before_network(self):
        for role in ('server', 'client'):
            result = self.invoke(role, 'install', extra_env={'MMU_REF': '../malicious'})
            self.assertEqual(result.returncode, 2)
            self.assertIn('Invalid MMU_REF', result.stderr)


if __name__ == '__main__':
    unittest.main()
