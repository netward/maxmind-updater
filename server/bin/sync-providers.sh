#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077
cd /opt/maxmind-updater
set -a
source /opt/maxmind-updater/.env
set +a
exec python3 -u ./providers/sync_providers.py
