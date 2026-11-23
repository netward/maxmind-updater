#!/usr/bin/env bash
set -euo pipefail

if (( EUID != 0 )); then
  echo "Run as root: sudo bash deploy/install-client.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
SOURCE="$REPO_ROOT/client"
DEST="/opt/mmu-client"

for file in pull-geobase.sh resolve_manifest.py .env.example; do
  if [[ ! -f "$SOURCE/$file" ]]; then
    echo "Missing source file: $SOURCE/$file" >&2
    exit 1
  fi
done
if ! command -v apt-get >/dev/null 2>&1; then
  echo "This installer supports Ubuntu/Debian (apt-get) only" >&2
  exit 1
fi

echo '[1/4] Installing dependencies'
apt-get update
apt-get install -y bash curl ca-certificates coreutils util-linux python3

echo '[2/4] Installing application files'
install -d -m 0700 "$DEST"
install -m 0755 "$SOURCE/pull-geobase.sh" "$DEST/pull-geobase.sh"
install -m 0644 "$SOURCE/resolve_manifest.py" "$DEST/resolve_manifest.py"
install -m 0644 "$SOURCE/.env.example" "$DEST/.env.example"
if [[ ! -f "$DEST/.env" ]]; then
  install -m 0600 "$SOURCE/.env.example" "$DEST/.env"
  echo "Created $DEST/.env — set HTTPS endpoint and credentials"
else
  echo "Preserved existing $DEST/.env"
fi
chmod 0600 "$DEST/.env"

echo '[3/4] Installing systemd units'
install -m 0644 "$SCRIPT_DIR/systemd/mmu-client.service" /etc/systemd/system/mmu-client.service
install -m 0644 "$SCRIPT_DIR/systemd/mmu-client.timer" /etc/systemd/system/mmu-client.timer
systemctl daemon-reload

echo '[4/4] Done'
echo 'Application: /opt/mmu-client'
echo 'Configure: /opt/mmu-client/.env'
echo 'Run once: systemctl start mmu-client.service'
echo 'After successful testing: systemctl enable --now mmu-client.timer'
echo 'Timer is not enabled automatically on first install.'
