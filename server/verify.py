#!/usr/bin/env python3
import hashlib
import re
from pathlib import Path

BASE = Path("/opt/maxmind-updater")
ZIP = BASE / "downloads/GeoLite2-ASN-CSV.zip"
SHA = BASE / "downloads/GeoLite2-ASN-CSV.zip.sha256"

if not ZIP.exists():
    raise SystemExit("ZIP file not found")

if not SHA.exists():
    raise SystemExit("SHA256 file not found")

sha_text = SHA.read_text(encoding="utf-8", errors="ignore")
match = re.search(r"\b[a-fA-F0-9]{64}\b", sha_text)

if not match:
    raise SystemExit("Cannot parse SHA256 file")

expected = match.group(0).lower()
actual = hashlib.sha256(ZIP.read_bytes()).hexdigest().lower()

if expected != actual:
    raise SystemExit(f"SHA256 mismatch\nExpected: {expected}\nActual:   {actual}")

print(f"SHA256 OK: {actual}")
