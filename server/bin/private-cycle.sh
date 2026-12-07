#!/usr/bin/env bash
set +x
set -euo pipefail
umask 077
cd /opt/maxmind-updater
set -a
source /opt/maxmind-updater/.env
set +a

if [[ "${MMU_GEODB_SEPARATE_STAGE:-false}" != true ]]; then
  echo 'Private cycle requires MMU_GEODB_SEPARATE_STAGE=true' >&2
  exit 2
fi

# Do not run two independent daily private schedules. Standalone manual
# stages still share the Python coordinator's global updater lock.
if systemctl is-active --quiet mmu-provider-sync.timer ||
   systemctl is-enabled --quiet mmu-provider-sync.timer; then
  echo 'Disable the standalone mmu-provider-sync.timer before using the private cycle' >&2
  exit 2
fi

# StateDirectory is provisioned by systemd on disk, not the /tmp tmpfs.
export TMPDIR=/var/lib/mmu-private-cycle
exec /usr/bin/python3 -u ./providers/private_cycle.py \
    --base /opt/maxmind-updater --root /root/mmu-private-candidates \
    --mode auto --validation-timeout 1800
