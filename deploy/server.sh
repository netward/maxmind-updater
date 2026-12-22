#!/usr/bin/env bash
set -euo pipefail

# Standalone GitHub bootstrap: works with
# bash -c "$(curl -fsSL https://raw.githubusercontent.com/netward/maxmind-updater/main/deploy/server.sh)" @ install|update|remove
# Does not rely on BASH_SOURCE or a local Git checkout.
ROLE="server"
REPOSITORY="netward/maxmind-updater"

usage() {
  printf 'Usage: bash -c "$(curl -fsSL <raw-url-to-deploy/%s.sh>)" @ {install|update|remove}\n' "$ROLE" >&2
  printf 'Optional: MMU_REF=<git ref> for install/update; MMU_PURGE=1 for remove (deletes local configs/data).\n' >&2
}

if (( $# != 1 )); then
  usage
  exit 2
fi
ACTION="$1"
case "$ACTION" in
  install|update|remove) ;;
  *) usage; exit 2 ;;
esac

if (( EUID != 0 )); then
  echo 'Run as root (for example with sudo bash -c ...).' >&2
  exit 1
fi

if [[ "$ROLE" == 'server' ]]; then
  DEST='/opt/maxmind-updater'
  SERVICE='maxmind-updater.service'
  TIMER='maxmind-updater.timer'
  INSTALLER='install-server.sh'
  # Only files managed by the installer; never remove generated or private data by default.
  PROGRAM_FILES=(
    'publication_authority.py' 'release_leases.py' 'providers/private_lease.py'
    'publication_emergency.py' 'publication_maintenance.py'
    'publication_writer.py' 'publication_migration.py' 'publication_export.py'
    'publication-runtime/active_baseline_handoff.py'
    'publication-runtime/integrated_disposition.py'
    'publication-runtime/integrated_writer.py'
    'publication-runtime/isolated_publication_lifecycle.py'
    'publication-runtime/module_transaction.py'
    'publication-runtime/prepared_release.py'
    'publication-runtime/rehearse_baseline_store.py'
    'publication-runtime/rehearse_concurrent_build.py'
    'publication-runtime/rehearse_integrated_preparation.py'
    'publication-runtime/rehearse_pin_rotation.py'
    'publication-runtime/rehearse_public_crash.py'
    'publication-runtime/rehearse_public_rollback.py'
    'publication-runtime/rehearse_publication_mode.py'
    'publication-runtime/rehearse_rotation_crash.py'
    'publication-runtime/split_publication_locks.py'
    'bin/update-all.sh' 'bin/sync-providers.sh' 'bin/private-cycle.sh' 'downloader.py' 'verify.py' 'extract.py'
    'generate_asn_groups.py' 'build_geoip_dat.py' 'geobase_release.py' 'maxmind_data.py' 'build_inputs.py' 'generate_module.py' 'release_retention.py' 'build_cache.py' 'disk_guard.py' '.env.example' 'geodb-stage.env.example'
    'providers/build_candidate.py' 'providers/managed_candidate.py' 'providers/sync_providers.py' 'providers/rpki_guard.py' 'providers/routinator_health.py' 'providers/rpki_disk.py' 'providers/rpki_snapshot.py' 'providers/rpki_lifecycle.py' 'providers/rpki_pipeline.py' 'providers/private_cycle.py' 'providers/private_publication.py' 'providers/private_retention.py' 'providers/staged_publication.py'
    'providers/compare_providers.py' 'providers/reconcile_providers.py' 'providers/organization_policy.py'
    'providers/organization-policy.json' 'providers/fetch_providers.py' 'providers/fetch_bgp.py' 'providers/import_evidence.py'
  )
else
  DEST='/opt/mmu-client'
  SERVICE='mmu-client.service'
  TIMER='mmu-client.timer'
  INSTALLER='install-client.sh'
  PROGRAM_FILES=('pull-geobase.sh' '.env.example')
fi
UNIT_DIR='/etc/systemd/system'

remove_role() {
  case "${MMU_PURGE:-0}" in
    0|1) ;;
    *) echo 'MMU_PURGE must be 0 or 1.' >&2; exit 2 ;;
  esac

  # Removing a role never requires a GitHub connection.
  if command -v systemctl >/dev/null 2>&1; then
    if [[ "$ROLE" == server ]]; then
      systemctl disable --now mmu-rpki-retention.timer 2>/dev/null || true
      systemctl stop mmu-rpki-retention.service 2>/dev/null || true
      systemctl disable --now mmu-private-cycle.timer 2>/dev/null || true
      systemctl stop mmu-private-cycle.service 2>/dev/null || true
      systemctl disable --now mmu-provider-sync.timer 2>/dev/null || true
      systemctl stop mmu-provider-sync.service 2>/dev/null || true
      systemctl stop mmu-geodb-prepare.service mmu-geodb-activate.service 2>/dev/null || true
    fi
    systemctl disable --now "$TIMER" 2>/dev/null || true
    systemctl stop "$SERVICE" 2>/dev/null || true
  fi

  rm -f -- "$UNIT_DIR/$SERVICE" "$UNIT_DIR/$TIMER"
  if [[ "$ROLE" == server ]]; then
    rm -f -- "$UNIT_DIR/mmu-provider-sync.service" "$UNIT_DIR/mmu-provider-sync.timer" \
      "$UNIT_DIR/mmu-geodb-prepare.service" "$UNIT_DIR/mmu-geodb-activate.service" \
      "$UNIT_DIR/mmu-private-cycle.service" "$UNIT_DIR/mmu-private-cycle.timer" \
      "$UNIT_DIR/mmu-rpki-retention.service" "$UNIT_DIR/mmu-rpki-retention.timer"
  fi
  for file in "${PROGRAM_FILES[@]}"; do
    rm -f -- "$DEST/$file"
  done
  if [[ "$ROLE" == 'server' ]]; then
    rmdir -- "$DEST/bin" "$DEST/publication-runtime" 2>/dev/null || true
  fi

  if [[ "${MMU_PURGE:-0}" == '1' ]]; then
    # Only this role's application directory, never Xray/Hysteria data or system dependencies.
    rm -rf -- "$DEST"
  fi

  if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload
    systemctl reset-failed "$SERVICE" "$TIMER" >/dev/null 2>&1 || true
  fi

  echo "Removed $ROLE application files and systemd units."
  if [[ "${MMU_PURGE:-0}" == '1' ]]; then
    echo "Purged $DEST (including configuration and generated data)."
  else
    echo "Preserved private configuration and data in $DEST, if present."
    echo 'To delete those too, run remove with MMU_PURGE=1.'
  fi
  if [[ "$ROLE" == 'server' ]]; then
    echo 'Private provider generations outside the application directory were preserved.'
    echo 'Any separately configured Nginx site and credentials were not changed.'
  else
    echo 'External GeoIP files and Xray/Hysteria services were not changed.'
  fi
}

if [[ "$ACTION" == 'remove' ]]; then
  remove_role
  exit 0
fi

# update is deliberately not a synonym for fresh installation.
if [[ "$ACTION" == 'update' ]]; then
  if [[ "$ROLE" == 'server' && ! -f "$DEST/bin/update-all.sh" ]] ||
     [[ "$ROLE" == 'client' && ! -f "$DEST/pull-geobase.sh" ]]; then
    echo "No existing $ROLE installation at $DEST; use install." >&2
    exit 1
  fi
fi

for command in curl tar mktemp; do
  if ! command -v "$command" >/dev/null 2>&1; then
    echo "Required command missing: $command" >&2
    exit 1
  fi
done

REF="${MMU_REF:-main}"
if [[ ! "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$ || "$REF" == *..* ]]; then
  echo 'Invalid MMU_REF; expected a branch, tag or commit without spaces or ..' >&2
  exit 2
fi

TEMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mmu-${ROLE}.XXXXXXXX")"
trap 'rm -rf -- "$TEMP_DIR"' EXIT
mkdir -p -- "$TEMP_DIR/repository"

URL="https://api.github.com/repos/${REPOSITORY}/tarball/${REF}"
echo "Downloading $REPOSITORY ($REF) for $ACTION [$ROLE]"
curl --fail --location --silent --show-error \
  --retry 3 --connect-timeout 15 --max-time 180 \
  --output "$TEMP_DIR/source.tar.gz" "$URL"
tar -xzf "$TEMP_DIR/source.tar.gz" -C "$TEMP_DIR/repository" --strip-components=1

INSTALL_PATH="$TEMP_DIR/repository/deploy/$INSTALLER"
if [[ ! -f "$INSTALL_PATH" ]]; then
  echo "The downloaded repository does not contain deploy/$INSTALLER" >&2
  exit 1
fi

# Existing installer copies code and systemd units. It preserves .env/config.yaml,
# generated data and the current enabled/disabled state of the timer.
bash "$INSTALL_PATH"
echo "$ROLE $ACTION finished. Application files installed in $DEST."
echo "Review configuration, then test: systemctl start $SERVICE"
echo "Enable the daily schedule after a successful run: systemctl enable --now $TIMER"
