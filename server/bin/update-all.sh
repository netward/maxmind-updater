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

# Only an explicitly enrolled, pinned deployment can select the new path.
# Refuse partial configuration before refreshing inputs or writing any release.
case "${MMU_PUBLICATION_MODE-legacy}" in
  legacy)
    if [[ -v MMU_PUBLICATION_ROOT || -v MMU_PUBLICATION_PLAN_SHA256 || -v MMU_PUBLICATION_EXPORT ]]; then
      echo 'Legacy mode conflicts with coordinated publication settings' >&2
      exit 2
    fi
    ;;
  maxmind)
    : "${MMU_PUBLICATION_ROOT:?Missing private publication root}"
    : "${MMU_PUBLICATION_PLAN_SHA256:?Missing migration plan pin}"
    : "${MMU_PUBLICATION_EXPORT:?Missing HTTP export directory}"
    if [[ "${MMU_GEODB_SEPARATE_STAGE:-false}" != true ]]; then
      echo 'Coordinated MaxMind requires separate private processing' >&2
      exit 2
    fi
    writer_args=(--inherited-lock --destination "$MMU_PUBLICATION_ROOT"
                 --plan-sha256 "$MMU_PUBLICATION_PLAN_SHA256" --export "$MMU_PUBLICATION_EXPORT")
    /usr/bin/python3 -I -B ./publication_writer.py check "${writer_args[@]}"
    ;;
  *) echo 'Unknown MMU_PUBLICATION_MODE' >&2; exit 2 ;;
esac

python3 ./disk_guard.py
./downloader.py
./verify.py
./extract.py
if [[ "${MMU_PUBLICATION_MODE-legacy}" == maxmind ]]; then
  exec /usr/bin/python3 -I -B ./publication_writer.py run "${writer_args[@]}"
fi

python3 ./build_cache.py

./generate_module.py

./release_retention.py --lock-held

# Optional private experiment; normal publication is already complete.
if [[ "${MMU_GEODB_SEPARATE_STAGE:-false}" == false ]]; then
  python3 ./providers/managed_candidate.py --lock-held
else
  echo 'Private candidate stage delegated to manual staged services'
fi
