#!/usr/bin/env python3
import os
import subprocess
import yaml
from pathlib import Path

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))

ACCOUNT_ID = os.environ.get("MAXMIND_ACCOUNT_ID")
LICENSE_KEY = os.environ.get("MAXMIND_LICENSE_KEY")

if not ACCOUNT_ID or not LICENSE_KEY:
    raise SystemExit("MAXMIND_ACCOUNT_ID or MAXMIND_LICENSE_KEY is missing")

downloads = BASE / "downloads"
downloads.mkdir(parents=True, exist_ok=True)

def download(url: str, output: Path):
    cmd = [
        "curl",
        "-fL",
        "--connect-timeout", "30",
        "--max-time", "300",
        "--retry", "3",
        "--retry-delay", "5",
        "--user", f"{ACCOUNT_ID}:{LICENSE_KEY}",
        "-o", str(output),
        url,
    ]

    subprocess.run(cmd, check=True)

download(CONFIG["maxmind"]["database_url"], downloads / "GeoLite2-ASN-CSV.zip")
download(CONFIG["maxmind"]["sha256_url"], downloads / "GeoLite2-ASN-CSV.zip.sha256")

print("Downloaded GeoLite2-ASN-CSV.zip and SHA256")
