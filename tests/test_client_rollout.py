"""Offline smoke tests for the transactional client rollout."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "client/pull-geobase.sh"


class ClientRolloutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.dat = self.root / "remote.dat"
        self.dat.write_bytes(b"new-geodata")
        self.sha = self.root / "remote.sha256"
        self.sha.write_text(hashlib.sha256(self.dat.read_bytes()).hexdigest() + "\n")
        self.manifest = self.root / "remote-latest.json"
        self.make_manifest()
        self.module = self.root / "remote-module.txt"
        self.module.write_bytes(b"#!name=Test\n[Rule]\nGEOIP,RU,DIRECT\n")
        self.module_sha = self.root / "remote-module.sha256"
        self.module_manifest = self.root / "remote-module.json"
        digest = hashlib.sha256(self.module.read_bytes()).hexdigest()
        self.module_sha.write_text(digest + "\n")
        self.module_manifest.write_text(json.dumps({
            "schema_version": 1, "version": digest, "sha256": digest,
            "size_bytes": self.module.stat().st_size,
            "files": {"module": f"module-releases/{digest}/module.txt",
                      "sha256": f"module-releases/{digest}/module.txt.sha256"},
        }))
        self.module_dst = self.root / "module.txt"
        self.xray = self.root / "xray/geoip.dat"
        self.hysteria = self.root / "hysteria/geoip.dat"
        self.config = self.root / "config.env"
        self.lock = self.root / "lock"
        self.log = self.root / "systemctl.log"
        self.curl_log = self.root / "curl.log"
        self.preflight_log = self.root / "preflight.log"
        self.fake("curl", """#!/usr/bin/env bash
set -euo pipefail
while (( $# > 0 )); do
  case "$1" in
    --output) output="$2"; shift 2;;
    --config|--retry|--connect-timeout|--max-time|--max-filesize|--proto|--proto-redir) shift 2;;
    *) url="$1"; shift;;
  esac
done
printf '%s\\n' "$url" >> "$TEST_CURL_LOG"
case "$url" in
  */module-latest.json) cp "$TEST_MODULE_MANIFEST" "$output";;
  */module-releases/*/module.txt) cp "$TEST_MODULE" "$output";;
  */module-releases/*/module.txt.sha256) cp "$TEST_MODULE_SHA" "$output";;
  */latest.json) cp "$TEST_MANIFEST" "$output";;
  */releases/*/geoip.dat) cp "$TEST_REMOTE_DAT" "$output";;
  */releases/*/geoip.dat.sha256) cp "$TEST_REMOTE_SHA" "$output";;
  */geoip.dat) cp "${TEST_LEGACY_DAT:-$TEST_REMOTE_DAT}" "$output";;
  */geoip.dat.sha256) cp "$TEST_REMOTE_SHA" "$output";;
  *) exit 55;;
esac
""")
        self.fake("systemctl", """#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == show ]]; then
  unit="${@: -1}"
  printf '%s\\n' "$unit" >> "$TEST_PREFLIGHT_LOG"
  if [[ "${TEST_SHOW_FAIL:-}" == "$unit" ]]; then exit 1; fi
  if [[ "${TEST_MISSING_SERVICE:-}" == "$unit" ]]; then
    echo not-found
  elif [[ "${TEST_MASKED_SERVICE:-}" == "$unit" ]]; then
    echo masked
  else
    echo loaded
  fi
  exit 0
fi
printf '%s\\n' "$*" >> "$TEST_SYSTEMCTL_LOG"
if [[ "$1" == restart && "${TEST_FAIL_SERVICE:-}" == "$2" ]]; then exit 1; fi
""")
        self.configure()

    def make_manifest(self, **overrides):
        checksum = hashlib.sha256(self.dat.read_bytes()).hexdigest()
        manifest = {
            "schema_version": 1,
            "version": checksum,
            "sha256": checksum,
            "size_bytes": len(self.dat.read_bytes()),
            "files": {
                "geoip": f"releases/{checksum}/geoip.dat",
                "sha256": f"releases/{checksum}/geoip.dat.sha256",
            },
        }
        manifest.update(overrides)
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")

    def manifest_config(self, shared=True):
        self.configure(shared=shared, extra='GEODATA_MODE="manifest"\n')

    def fake(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o755)

    def configure(self, shared=False, xray=True, hysteria=True, extra=""):
        target = self.xray if shared else self.hysteria
        self.config.write_text(
            'GEODATA_URL="https://example.test"\n'
            'GEODATA_USER="test"\nGEODATA_PASS="secret"\n'
            f'XRAY_GEOIP_PATH="{self.xray}"\nXRAY_SERVICE="xray"\n'
            f'RESTART_XRAY="{str(xray).lower()}"\n'
            f'HYSTERIA_GEOIP_PATH="{target}"\nHYSTERIA_SERVICE="hysteria-server"\n'
            f'RESTART_HYSTERIA="{str(hysteria).lower()}"\n' + extra
        )

    def run_client(self, env_override=None):
        env = dict(os.environ)
        env.update(PATH=f"{self.bin}:{os.environ['PATH']}", MMU_CONFIG_FILE=str(self.config),
                   MMU_LOCK_FILE=str(self.lock), TEST_REMOTE_DAT=str(self.dat),
                   TEST_REMOTE_SHA=str(self.sha), TEST_SYSTEMCTL_LOG=str(self.log),
                   TEST_MANIFEST=str(self.manifest), TEST_CURL_LOG=str(self.curl_log),
                   TEST_PREFLIGHT_LOG=str(self.preflight_log))
        env.update(TEST_MODULE=str(self.module), TEST_MODULE_SHA=str(self.module_sha),
                   TEST_MODULE_MANIFEST=str(self.module_manifest))
        env.update(env_override or {})
        return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True,
                              text=True, timeout=10)

    def logged(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_shared_geoip_restarts_both(self):
        self.configure(shared=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old")
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"new-geodata")
        self.assertEqual(self.xray.with_suffix(".dat.bak").read_bytes(), b"old")
        self.assertEqual(self.logged(), ["restart xray", "is-active --quiet xray",
                                         "restart hysteria-server",
                                         "is-active --quiet hysteria-server"])

    def test_unchanged_causes_no_restarts(self):
        self.configure(shared=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"new-geodata")
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.logged(), [])

    def test_restart_failure_rolls_back_both_files(self):
        self.configure()
        for target, content in [(self.xray, b"old-x"), (self.hysteria, b"old-h")]:
            target.parent.mkdir()
            target.write_bytes(content)
        result = self.run_client({"TEST_FAIL_SERVICE": "hysteria-server"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.xray.read_bytes(), b"old-x")
        self.assertEqual(self.hysteria.read_bytes(), b"old-h")
        self.assertIn("rolling back", result.stderr)

    def test_checksum_failure_does_not_modify_geoip(self):
        self.sha.write_text("0" * 64 + "\n")
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old-x")
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.xray.read_bytes(), b"old-x")
        self.assertEqual(self.logged(), [])

    def test_separate_destinations_both_update(self):
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"new-geodata")
        self.assertEqual(self.hysteria.read_bytes(), b"new-geodata")

    def test_install_without_restart(self):
        self.configure(xray=False, hysteria=False, extra='INSTALL_XRAY="true"\n')
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"new-geodata")
        self.assertFalse(self.hysteria.exists())
        self.assertEqual(self.logged(), [])

    def test_concurrent_execution_rejected(self):
        with self.lock.open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_client()
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.logged(), [])

    def test_symlink_destination_rejected(self):
        self.configure(shared=True)
        self.xray.parent.mkdir()
        original = self.root / "original.dat"
        original.write_bytes(b"old")
        self.xray.symlink_to(original)
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(original.read_bytes(), b"old")

    def test_http_endpoint_rejected(self):
        self.config.write_text(self.config.read_text().replace("https://", "http://"))
        result = self.run_client()
        self.assertEqual(result.returncode, 2)

    def test_manifest_rollout_restarts_both_services(self):
        self.manifest_config()
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old")
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Validated immutable GeoIP release", result.stdout)
        self.assertEqual(self.xray.read_bytes(), self.dat.read_bytes())
        self.assertEqual(len(self.logged()), 4)
        urls = self.curl_log.read_text().splitlines()
        self.assertEqual(len(urls), 3)
        self.assertTrue(urls[0].endswith("/latest.json"))
        checksum = hashlib.sha256(self.dat.read_bytes()).hexdigest()
        self.assertEqual(urls[1:], [
            f"https://example.test/releases/{checksum}/geoip.dat",
            f"https://example.test/releases/{checksum}/geoip.dat.sha256",
        ])

    def test_manifest_no_restart_when_unchanged(self):
        self.manifest_config()
        self.xray.parent.mkdir()
        self.xray.write_bytes(self.dat.read_bytes())
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.logged(), [])

    def test_unchanged_dat_fetches_only_manifest(self):
        self.manifest_config()
        self.xray.parent.mkdir()
        self.xray.write_bytes(self.dat.read_bytes())
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.curl_log.read_text().splitlines(),
                         ["https://example.test/latest.json"])
        self.assertEqual(self.logged(), [])
        self.assertFalse(self.xray.with_suffix(".dat.bak").exists())

    def test_partial_dat_change_downloads_once(self):
        self.manifest_config(shared=False)
        self.xray.parent.mkdir()
        self.hysteria.parent.mkdir()
        self.xray.write_bytes(self.dat.read_bytes())
        self.hysteria.write_bytes(b"corrupt")
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.curl_log.read_text().splitlines()), 3)
        self.assertEqual(self.hysteria.read_bytes(), self.dat.read_bytes())
        self.assertEqual(self.logged(), ["restart hysteria-server",
                                         "is-active --quiet hysteria-server"])

    def test_both_unchanged_fetch_only_two_manifests(self):
        self.module_config(with_geoip=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(self.dat.read_bytes())
        self.module_dst.write_bytes(self.module.read_bytes())
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.curl_log.read_text().splitlines(),
                         ["https://example.test/latest.json",
                          "https://example.test/module-latest.json"])
        self.assertEqual(self.logged(), [])

    def test_module_only_unchanged_fetches_only_manifest(self):
        self.module_config()
        self.module_dst.write_bytes(self.module.read_bytes())
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.curl_log.read_text().splitlines(),
                         ["https://example.test/module-latest.json"])
        self.assertEqual(self.logged(), [])

    def test_manifest_malformed_json_fails_closed(self):
        self.manifest_config()
        self.manifest.write_text("{bad")
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old")
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("manifest rejected", result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"old")
        self.assertEqual(self.curl_log.read_text().splitlines(),
                         ["https://example.test/latest.json"])

    def test_manifest_rejects_arbitrary_url(self):
        self.manifest_config()
        data = json.loads(self.manifest.read_text())
        data["files"]["geoip"] = "https://evil.example/geoip.dat"
        self.manifest.write_text(json.dumps(data))
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unexpected manifest files.geoip path", result.stderr)
        self.assertFalse(self.xray.exists())

    def test_manifest_rejects_directory_traversal(self):
        self.manifest_config()
        data = json.loads(self.manifest.read_text())
        data["files"]["geoip"] = "../../geoip.dat"
        self.manifest.write_text(json.dumps(data))
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.xray.exists())

    def test_manifest_restart_failure_preserves_old_bases(self):
        self.manifest_config(shared=False)
        self.xray.parent.mkdir()
        self.hysteria.parent.mkdir()
        self.xray.write_bytes(b"old-x")
        self.hysteria.write_bytes(b"old-h")
        result = self.run_client({"TEST_FAIL_SERVICE": "hysteria-server"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rolling back", result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"old-x")
        self.assertEqual(self.hysteria.read_bytes(), b"old-h")

    def test_manifest_unsupported_schema_fails_closed(self):
        self.manifest_config()
        self.make_manifest(schema_version=2)
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("schema_version", result.stderr)
        self.assertEqual(self.logged(), [])

    def test_manifest_rejects_wrong_size(self):
        self.manifest_config()
        data = json.loads(self.manifest.read_text())
        data["size_bytes"] += 1
        self.manifest.write_text(json.dumps(data))
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old")
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.xray.read_bytes(), b"old")
        self.assertIn("pinned release manifest", result.stderr)

    def test_manifest_rejects_wrong_sha(self):
        self.manifest_config()
        self.dat.write_bytes(b"tampered")
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old")
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.xray.read_bytes(), b"old")
        self.assertIn("SHA256 validation failed", result.stderr)

    def test_manifest_rejects_duplicate_json_keys(self):
        self.manifest_config()
        valid = self.manifest.read_text()
        self.manifest.write_text('{"schema_version": 1, "schema_version": 2}')
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate JSON key", result.stderr)
        self.assertFalse(self.xray.exists())

    def test_manifest_missing_does_not_downgrade_to_legacy(self):
        self.manifest_config()
        self.manifest.unlink()
        result = self.run_client()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.xray.exists())
        self.assertEqual(self.curl_log.read_text().splitlines(),
                         ["https://example.test/latest.json"])

    def test_manifest_does_not_use_changed_legacy_file(self):
        self.manifest_config()
        legacy = self.root / "legacy.dat"
        legacy.write_bytes(b"wrong-legacy-data")
        result = self.run_client({"TEST_LEGACY_DAT": str(legacy)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.xray.read_bytes(), b"new-geodata")
        self.assertNotIn("https://example.test/geoip.dat",
                         self.curl_log.read_text())

    def test_unknown_geodata_mode_rejected(self):
        self.configure(extra='GEODATA_MODE="unknown"\n')
        self.assertEqual(self.run_client().returncode, 2)

    def module_config(self, with_geoip=False):
        self.configure(shared=True, xray=with_geoip, hysteria=with_geoip,
                       extra=f'GEODATA_MODE="manifest"\nINSTALL_MODULE="true"\nMODULE_PATH="{self.module_dst}"\n')

    def test_module_only_no_geoip_or_restarts(self):
        self.module_config()
        self.module_dst.write_bytes(b"old")
        r = self.run_client()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.module_dst.read_bytes(), self.module.read_bytes())
        self.assertEqual(self.module_dst.with_suffix(".txt.bak").read_bytes(), b"old")
        self.assertFalse(self.xray.exists())
        self.assertEqual(self.logged(), [])
        self.assertNotIn("/geoip.dat", self.curl_log.read_text())

    def test_module_tampering_prevents_all_installs(self):
        self.module_config(with_geoip=True)
        self.module.write_bytes(b"tampered")
        r = self.run_client()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.xray.exists())
        self.assertFalse(self.module_dst.exists())
        self.assertEqual(self.logged(), [])

    def test_module_and_geoip_rollback_together(self):
        self.module_config(with_geoip=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old-dat")
        self.module_dst.write_bytes(b"old-module")
        r = self.run_client({"TEST_FAIL_SERVICE": "xray"})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.xray.read_bytes(), b"old-dat")
        self.assertEqual(self.module_dst.read_bytes(), b"old-module")

    def test_module_change_alone_does_not_restart_geoip_services(self):
        self.module_config(with_geoip=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(self.dat.read_bytes())
        r = self.run_client()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.logged(), [])
        self.assertEqual(self.module_dst.read_bytes(), self.module.read_bytes())

    def test_preflight_missing_or_masked_service_preserves_all_files(self):
        self.module_config(with_geoip=True)
        self.xray.parent.mkdir()
        self.xray.write_bytes(b"old-dat")
        self.module_dst.write_bytes(b"old-module")
        for env in ({"TEST_MISSING_SERVICE": "xray"},
                    {"TEST_MASKED_SERVICE": "hysteria-server"},
                    {"TEST_SHOW_FAIL": "xray"}):
            with self.subTest(env=env):
                result = self.run_client(env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Preflight:", result.stderr)
                self.assertEqual(self.xray.read_bytes(), b"old-dat")
                self.assertEqual(self.module_dst.read_bytes(), b"old-module")
                self.assertFalse(self.curl_log.exists())
                self.assertEqual(self.logged(), [])
                self.assertFalse(self.module_dst.with_suffix(".txt.bak").exists())

    def test_preflight_skips_module_only_and_install_only(self):
        self.module_config()
        result = self.run_client({"TEST_MISSING_SERVICE": "xray"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.preflight_log.exists())
        self.configure(xray=False, hysteria=False, extra='INSTALL_XRAY="true"\n')
        result = self.run_client({"TEST_MISSING_SERVICE": "xray"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.preflight_log.exists())

    def test_preflight_checks_both_selected_services(self):
        result = self.run_client()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.preflight_log.read_text().splitlines(),
                         ["xray", "hysteria-server"])

    def test_no_destinations_rejected(self):
        self.configure(xray=False, hysteria=False)
        self.assertEqual(self.run_client().returncode, 2)


if __name__ == "__main__":
    unittest.main()
