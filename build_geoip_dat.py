#!/usr/bin/env python3
import hashlib
import json
import shutil
import subprocess
import yaml
from pathlib import Path

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))

TEXT_DIR = BASE / "generated/text"
DAT_DIR = BASE / "generated/dat"
BUILD_CONFIG = BASE / "generated/v2fly-geoip-config.json"

XRAY_GEOIP = Path(CONFIG["paths"]["xray_geoip_path"])
XRAY_SERVICE = CONFIG["paths"].get("xray_service", "xray")

DAT_DIR.mkdir(parents=True, exist_ok=True)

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

need_deploy = True

if XRAY_GEOIP.exists():
    need_deploy = sha256(new_geoip) != sha256(XRAY_GEOIP)

if not need_deploy:
    print("geoip.dat unchanged, Xray restart not needed")
    raise SystemExit(0)

backup = XRAY_GEOIP.with_suffix(".dat.bak")

if XRAY_GEOIP.exists():
    shutil.copy2(XRAY_GEOIP, backup)

shutil.copy2(new_geoip, XRAY_GEOIP)
XRAY_GEOIP.chmod(0o644)

print(f"Deployed new geoip.dat to {XRAY_GEOIP}")

subprocess.run(["systemctl", "restart", XRAY_SERVICE], check=True)
print(f"Restarted {XRAY_SERVICE}")
