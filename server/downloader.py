#!/usr/bin/env python3
import os
from pathlib import Path
import yaml

from maxmind_data import download_datasets

BASE = Path("/opt/maxmind-updater")
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
download_datasets(BASE, CONFIG, os.environ.get("MAXMIND_ACCOUNT_ID", ""),
                  os.environ.get("MAXMIND_LICENSE_KEY", ""))
