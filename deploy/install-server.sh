#!/usr/bin/env bash
set -euo pipefail

# Updating an existing directory must NOT reset Nginx traversal ACL.
if (( EUID != 0 )); then
  echo "Run as root: sudo bash deploy/install-server.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
SOURCE="$REPO_ROOT/server"
DEST="/opt/maxmind-updater"
publication_runtime=(
  active_baseline_handoff.py integrated_disposition.py integrated_writer.py
  isolated_publication_lifecycle.py module_transaction.py prepared_release.py
  rehearse_baseline_store.py rehearse_concurrent_build.py rehearse_integrated_preparation.py
  rehearse_pin_rotation.py rehearse_public_crash.py rehearse_public_rollback.py
  rehearse_publication_mode.py rehearse_rotation_crash.py split_publication_locks.py
)
for file in "${publication_runtime[@]}"; do
  [[ -f "$REPO_ROOT/scripts/$file" ]] || { echo "Missing writer dependency $file" >&2; exit 1; }
done

for file in downloader.py verify.py extract.py generate_asn_groups.py \
            build_geoip_dat.py geobase_release.py maxmind_data.py build_inputs.py generate_module.py publication_authority.py release_leases.py publication_writer.py publication_emergency.py publication_maintenance.py publication_migration.py publication_export.py release_retention.py build_cache.py disk_guard.py config.yaml bin/update-all.sh bin/sync-providers.sh bin/private-cycle.sh .env.example geodb-stage.env.example; do
  if [[ ! -f "$SOURCE/$file" ]]; then
    echo "Missing source file: $SOURCE/$file" >&2
    exit 1
  fi
done

for file in private_lease.py build_candidate.py managed_candidate.py sync_providers.py rpki_guard.py routinator_health.py rpki_disk.py rpki_snapshot.py rpki_lifecycle.py rpki_pipeline.py private_cycle.py private_publication.py private_retention.py staged_publication.py compare_providers.py reconcile_providers.py organization_policy.py organization-policy.json fetch_providers.py fetch_bgp.py import_evidence.py; do
  [[ -f "$SOURCE/providers/$file" ]] || { echo "Missing provider file: $file" >&2; exit 1; }
done

for unit in maxmind-updater.service maxmind-updater.timer mmu-provider-sync.service mmu-provider-sync.timer mmu-geodb-prepare.service mmu-geodb-activate.service mmu-private-cycle.service mmu-private-cycle.timer mmu-rpki-retention.service mmu-rpki-retention.timer; do
  [[ -f "$SCRIPT_DIR/systemd/$unit" ]] || { echo "Missing systemd unit: $unit" >&2; exit 1; }
done

# Do not replace code or unit files while any cooperating updater is using
# them. The operator must also stop timers before upgrading an old install.
# flock is supplied by util-linux on the supported distributions.
if ! command -v flock >/dev/null 2>&1; then
  echo 'Install util-linux before running the server installer' >&2
  exit 1
fi
exec 9>/run/lock/maxmind-updater.lock
if ! flock -n 9; then
  echo 'Another MaxMind server operation is running; installation refused' >&2
  exit 75
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Ubuntu/Debian (apt-get) only" >&2
  exit 1
fi

echo '[1/5] Installing dependencies'
apt-get update
apt-get install -y python3 python3-yaml python3-ijson unzip curl git golang-go ca-certificates util-linux

if [[ ! -x /usr/local/bin/geoip ]]; then
  echo 'Installing github.com/v2fly/geoip@latest (existing unpinned dependency)'
  GOBIN=/usr/local/bin go install -v github.com/v2fly/geoip@latest
fi

echo '[2/5] Creating runtime directories'
if [[ ! -d "$DEST" ]]; then
  install -d -m 0700 "$DEST"
else
  echo "Preserving access mode and ACL of existing $DEST"
fi
install -d -m 0755 "$DEST/bin"
# These are internal directories, NOT served by Nginx.
install -d -m 0700 "$DEST/work" "$DEST/downloads" "$DEST/current" \
  "$DEST/generated" "$DEST/generated/text" "$DEST/generated/dat" "$DEST/base" "$DEST/logs"
# Nginx needs to traverse and read public release files; preserve its ACL.
if [[ ! -d "$DEST/geobase" ]]; then
  install -d -m 0755 "$DEST/geobase"
else
  echo "Preserving access mode and ACL of existing $DEST/geobase"
fi

echo '[3/5] Installing application files'
for file in downloader.py verify.py extract.py generate_asn_groups.py \
            build_geoip_dat.py geobase_release.py maxmind_data.py build_inputs.py generate_module.py publication_authority.py release_leases.py publication_writer.py publication_emergency.py publication_maintenance.py publication_migration.py publication_export.py release_retention.py build_cache.py disk_guard.py; do
  install -m 0755 "$SOURCE/$file" "$DEST/$file"
done
install -d -m 0700 "$DEST/publication-runtime"
for file in "${publication_runtime[@]}"; do
  install -m 0600 "$REPO_ROOT/scripts/$file" "$DEST/publication-runtime/$file"
done
install -d -m 0700 "$DEST/providers"
for file in private_lease.py build_candidate.py managed_candidate.py sync_providers.py rpki_guard.py routinator_health.py rpki_disk.py rpki_snapshot.py rpki_lifecycle.py rpki_pipeline.py private_cycle.py private_publication.py private_retention.py staged_publication.py compare_providers.py reconcile_providers.py organization_policy.py fetch_providers.py fetch_bgp.py import_evidence.py; do
  install -m 0700 "$SOURCE/providers/$file" "$DEST/providers/$file"
done
install -m 0600 "$SOURCE/providers/organization-policy.json" "$DEST/providers/organization-policy.json"
install -m 0755 "$SOURCE/bin/update-all.sh" "$DEST/bin/update-all.sh"
install -m 0700 "$SOURCE/bin/sync-providers.sh" "$DEST/bin/sync-providers.sh"
install -m 0700 "$SOURCE/bin/private-cycle.sh" "$DEST/bin/private-cycle.sh"
install -m 0644 "$SOURCE/.env.example" "$DEST/.env.example"
install -m 0644 "$SOURCE/geodb-stage.env.example" "$DEST/geodb-stage.env.example"

if [[ ! -f "$DEST/config.yaml" ]]; then
  install -m 0644 "$SOURCE/config.yaml" "$DEST/config.yaml"
  echo "Created $DEST/config.yaml"
else
  echo "Preserved existing $DEST/config.yaml"
fi
if [[ ! -f "$DEST/.env" ]]; then
  install -m 0600 "$SOURCE/.env.example" "$DEST/.env"
  echo "Created $DEST/.env — set MaxMind credentials"
else
  echo "Preserved existing $DEST/.env"
fi
chmod 0600 "$DEST/.env"

echo '[4/5] Installing systemd units'
install -m 0644 "$SCRIPT_DIR/systemd/maxmind-updater.service" \
  /etc/systemd/system/maxmind-updater.service
install -m 0644 "$SCRIPT_DIR/systemd/maxmind-updater.timer" \
  /etc/systemd/system/maxmind-updater.timer
for unit in mmu-provider-sync.service mmu-provider-sync.timer mmu-geodb-prepare.service mmu-geodb-activate.service mmu-private-cycle.service mmu-private-cycle.timer mmu-rpki-retention.service mmu-rpki-retention.timer; do
  install -m 0644 "$SCRIPT_DIR/systemd/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload

echo '[5/5] Done'
echo 'Application: /opt/maxmind-updater'
echo 'Country categories are built from MaxMind Country CSV by default.'
echo 'The installer preserves existing publication-directory ACL.'
echo 'Configure and test: systemctl start maxmind-updater.service'
echo 'Enable timer after success: systemctl enable --now maxmind-updater.timer'

echo 'Private cycle service and timer installed; enable only after explicit configuration and acceptance.'

echo 'RPKI retention units installed; enable only after manual maintenance acceptance.'
