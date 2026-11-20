#!/usr/bin/env bash
set -euo pipefail

cd /opt/maxmind-updater

set -a
source /opt/maxmind-updater/.env
set +a

./downloader.py
./verify.py
./extract.py
./generate_asn_groups.py
./build_geoip_dat.py
