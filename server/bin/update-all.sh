#!/usr/bin/env bash
set -euo pipefail

cd /opt/maxmind-updater
exec 9>/run/lock/maxmind-updater.lock
if ! flock -n 9; then
  echo 'Another MaxMind server update is running' >&2
  exit 75
fi

set -a
# shellcheck source=/dev/null
source /opt/maxmind-updater/.env
set +a

python3 ./disk_guard.py
./downloader.py
./verify.py
./extract.py
python3 ./build_cache.py

./generate_module.py

./release_retention.py --lock-held

# Optional private experiment; normal publication is already complete.
python3 ./providers/managed_candidate.py --lock-held
