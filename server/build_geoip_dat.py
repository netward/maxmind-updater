#!/usr/bin/env python3
"""Build, validate and publish GeoIP. Paths are preserved for legacy installs."""
import json
import subprocess
from pathlib import Path

import yaml

from geobase_release import publish, ReleaseError

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
TEXT_DIR = BASE / "generated/text"
DAT_DIR = BASE / "generated/dat"
BUILD_CONFIG = BASE / "generated/v2fly-geoip-config.json"
OUTPUT_GEOIP = Path(CONFIG["paths"]["output_geoip_path"])

DAT_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_GEOIP.parent.mkdir(parents=True, exist_ok=True)

inputs = []
build = CONFIG.get("build", {})
if build.get("preserve_builtin_geoip", True):
    builtin = Path(build["builtin_geoip_path"])
    if not builtin.is_file() or builtin.stat().st_size == 0:
        raise SystemExit(
            f"Missing required builtin GeoIP: {builtin}. "
            "Supply a compatible full GeoIP DAT, or explicitly set "
            "build.preserve_builtin_geoip: false for custom ASN-only output."
        )
    inputs.append({
        "type": "v2rayGeoIPDat",
        "action": "add",
        "args": {"uri": str(builtin)},
    })

if build.get("include_private", True):
    inputs.append({"type": "private", "action": "add"})

inputs.append({
    "type": "text",
    "action": "add",
    "args": {"inputDir": str(TEXT_DIR)},
})
BUILD_CONFIG.write_text(json.dumps({
    "input": inputs,
    "output": [{
        "type": "v2rayGeoIPDat",
        "action": "output",
        "args": {"outputDir": str(DAT_DIR), "outputName": "geoip.dat"},
    }],
}, indent=2), encoding="utf-8")

new_geoip = DAT_DIR / "geoip.dat"
# Prevent a stale output being mistaken for this build's successful result.
new_geoip.unlink(missing_ok=True)
subprocess.run(["/usr/local/bin/geoip", "-c", str(BUILD_CONFIG)], check=True)
if not new_geoip.is_file():
    raise SystemExit("Builder did not produce generated/dat/geoip.dat")

try:
    publish(new_geoip, OUTPUT_GEOIP, CONFIG, BASE / "generated/report.json")
except ReleaseError as exc:
    raise SystemExit(f"GeoIP publication rejected: {exc}") from exc
