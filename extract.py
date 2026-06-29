#!/usr/bin/env python3
import shutil
import zipfile
from pathlib import Path

BASE = Path("/opt/maxmind-updater")
ZIP = BASE / "downloads/GeoLite2-ASN-CSV.zip"
WORK = BASE / "work/extracted"
CURRENT = BASE / "current"

if WORK.exists():
    shutil.rmtree(WORK)

WORK.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(ZIP, "r") as z:
    z.extractall(WORK)

dirs = list(WORK.glob("GeoLite2-ASN-CSV_*"))

if not dirs:
    raise SystemExit("Extracted GeoLite2-ASN-CSV directory not found")

src = dirs[0]
tmp = CURRENT / "data.tmp"
dst = CURRENT / "data"

if tmp.exists():
    shutil.rmtree(tmp)

shutil.copytree(src, tmp)

if dst.exists():
    shutil.rmtree(dst)

tmp.rename(dst)

print(f"Extracted to {dst}")
