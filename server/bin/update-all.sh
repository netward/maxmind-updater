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

case "${MMU_GEODB_SEPARATE_STAGE:-false}" in
  true|false) ;;
  *) echo 'MMU_GEODB_SEPARATE_STAGE must be true or false' >&2; exit 2 ;;
esac

python3 ./disk_guard.py
./downloader.py
./verify.py
./extract.py
python3 ./build_cache.py

./generate_module.py

./release_retention.py --lock-held

# Optional private experiment; normal publication is already complete.
if [[ "${MMU_GEODB_SEPARATE_STAGE:-false}" == false ]]; then
  python3 ./providers/managed_candidate.py --lock-held
else
  echo 'Private candidate stage delegated to manual staged services'
fi
