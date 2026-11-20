#!/usr/bin/env python3
from pathlib import Path
import yaml

from maxmind_data import extract_downloads

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
extract_downloads(BASE, CONFIG)
