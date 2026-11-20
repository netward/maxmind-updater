#!/usr/bin/env python3
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import yaml

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))

TEXT_DIR = BASE / "generated/text"
DAT_DIR = BASE / "generated/dat"
BUILD_CONFIG = BASE / "generated/v2fly-geoip-config.json"

OUTPUT_GEOIP = Path(CONFIG["paths"]["output_geoip_path"])

DAT_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_GEOIP.parent.mkdir(parents=True, exist_ok=True)

inputs = []

if CONFIG["build"].get("preserve_builtin_geoip", True):
    builtin = Path(CONFIG["build"]["builtin_geoip_path"])
    if builtin.exists():
        inputs.append({
            "type": "v2rayGeoIPDat",
            "action": "add",
            "args": {
                "uri": str(builtin)
            }
        })
    else:
        print(f"WARNING: builtin geoip.dat not found: {builtin}")

if CONFIG["build"].get("include_private", True):
    inputs.append({
        "type": "private",
        "action": "add"
    })

inputs.append({
    "type": "text",
    "action": "add",
    "args": {
        "inputDir": str(TEXT_DIR)
    }
})

v2fly_config = {
    "input": inputs,
    "output": [
        {
            "type": "v2rayGeoIPDat",
            "action": "output",
            "args": {
                "outputDir": str(DAT_DIR),
                "outputName": "geoip.dat"
            }
        }
    ]
}

BUILD_CONFIG.write_text(json.dumps(v2fly_config, indent=2), encoding="utf-8")

subprocess.run(
    ["/usr/local/bin/geoip", "-c", str(BUILD_CONFIG)],
    check=True
)

new_geoip = DAT_DIR / "geoip.dat"

if not new_geoip.exists():
    raise SystemExit("Generated geoip.dat not found")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


new_hash = sha256(new_geoip)

if OUTPUT_GEOIP.exists():
    current_hash = sha256(OUTPUT_GEOIP)

    if current_hash == new_hash:
        print("geoip.dat unchanged")

        if CONFIG["build"].get("write_sha256", True):
            sha_file = OUTPUT_GEOIP.with_name("geoip.dat.sha256")
            sha_file.write_text(new_hash + "\n", encoding="utf-8")
            sha_file.chmod(0o644)

        if CONFIG["build"].get("write_version_json", True):
            version_file = OUTPUT_GEOIP.with_name("version.json")
            version_file.write_text(
                json.dumps(
                    {
                        "file": "geoip.dat",
                        "sha256": new_hash,
                        "updated_at": datetime.now(timezone.utc).isoformat()
                    },
                    indent=2
                ) + "\n",
                encoding="utf-8"
            )
            version_file.chmod(0o644)

        raise SystemExit(0)

backup = OUTPUT_GEOIP.with_suffix(".dat.bak")

if OUTPUT_GEOIP.exists():
    shutil.copy2(OUTPUT_GEOIP, backup)

tmp_output = OUTPUT_GEOIP.with_suffix(".dat.tmp")

shutil.copy2(new_geoip, tmp_output)
tmp_output.chmod(0o644)
tmp_output.replace(OUTPUT_GEOIP)

if CONFIG["build"].get("write_sha256", True):
    sha_file = OUTPUT_GEOIP.with_name("geoip.dat.sha256")
    sha_file.write_text(new_hash + "\n", encoding="utf-8")
    sha_file.chmod(0o644)

if CONFIG["build"].get("write_version_json", True):
    version_file = OUTPUT_GEOIP.with_name("version.json")
    version_file.write_text(
        json.dumps(
            {
                "file": "geoip.dat",
                "sha256": new_hash,
                "updated_at": datetime.now(timezone.utc).isoformat()
            },
            indent=2
        ) + "\n",
        encoding="utf-8"
    )
    version_file.chmod(0o644)

print(f"Deployed geoip.dat to {OUTPUT_GEOIP}")
print(f"SHA256: {new_hash}")