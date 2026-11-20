#!/usr/bin/env bash
set -euo pipefail

set -a
source /opt/mmu-client/.env
set +a

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

NEW_DAT="$TMP_DIR/geoip.dat"
NEW_SHA="$TMP_DIR/geoip.dat.sha256"

curl -fsSL \
  -u "$GEODATA_USER:$GEODATA_PASS" \
  -o "$NEW_DAT" \
  "$GEODATA_URL/geoip.dat"

curl -fsSL \
  -u "$GEODATA_USER:$GEODATA_PASS" \
  -o "$NEW_SHA" \
  "$GEODATA_URL/geoip.dat.sha256"

EXPECTED="$(awk '{print $1}' "$NEW_SHA")"
ACTUAL="$(sha256sum "$NEW_DAT" | awk '{print $1}')"

if [[ "$EXPECTED" != "$ACTUAL" ]]; then
  echo "SHA256 mismatch"
  echo "Expected: $EXPECTED"
  echo "Actual:   $ACTUAL"
  exit 1
fi

echo "SHA256 OK: $ACTUAL"

install_geoip() {
  local src="$1"
  local dst="$2"

  mkdir -p "$(dirname "$dst")"

  if [[ -f "$dst" ]]; then
    local current
    current="$(sha256sum "$dst" | awk '{print $1}')"

    if [[ "$current" == "$ACTUAL" ]]; then
      echo "$dst already up to date"
      return 1
    fi

    cp "$dst" "$dst.bak"
  fi

  install -m 644 "$src" "$dst"
  echo "Installed $dst"
  return 0
}

XRAY_UPDATED="false"

if [[ "${RESTART_XRAY:-true}" == "true" ]]; then
  if install_geoip "$NEW_DAT" "$XRAY_GEOIP_PATH"; then
    XRAY_UPDATED="true"
  fi
fi

HYSTERIA_UPDATED="false"

if [[ "${RESTART_HYSTERIA:-false}" == "true" ]]; then
  if install_geoip "$NEW_DAT" "$HYSTERIA_GEOIP_PATH"; then
    HYSTERIA_UPDATED="true"
  fi
fi

if [[ "$XRAY_UPDATED" == "true" ]]; then
  systemctl restart "${XRAY_SERVICE:-xray}"
  echo "Restarted ${XRAY_SERVICE:-xray}"
fi

if [[ "$HYSTERIA_UPDATED" == "true" ]]; then
  systemctl restart "${HYSTERIA_SERVICE:-hysteria-server}"
  echo "Restarted ${HYSTERIA_SERVICE:-hysteria-server}"
fi

if [[ "$XRAY_UPDATED" == "false" && "$HYSTERIA_UPDATED" == "false" ]]; then
  echo "No service restart needed"
fi
