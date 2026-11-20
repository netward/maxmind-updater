#!/usr/bin/env bash
set -euo pipefail

# P0: use one transaction for all GeoIP destinations. Preserve the existing
# RESTART_* defaults as enablement defaults for backwards compatibility.
umask 077
CONFIG_FILE="${MMU_CONFIG_FILE:-/opt/mmu-client/.env}"
if [[ ! -r "$CONFIG_FILE" ]]; then
  echo "Cannot read configuration: $CONFIG_FILE" >&2
  exit 1
fi
# shellcheck source=/dev/null
source "$CONFIG_FILE"

: "${GEODATA_URL:?GEODATA_URL is required}"
: "${GEODATA_USER:?GEODATA_USER is required}"
: "${GEODATA_PASS:?GEODATA_PASS is required}"
if [[ "$GEODATA_URL" != https://* ]]; then
  echo "GEODATA_URL must use HTTPS" >&2
  exit 2
fi

# On pre-P0 clients RESTART_* also selected whether to install the file.
# Explicit INSTALL_* options now let operators install without restarting.
INSTALL_XRAY="${INSTALL_XRAY:-${RESTART_XRAY:-true}}"
INSTALL_HYSTERIA="${INSTALL_HYSTERIA:-${RESTART_HYSTERIA:-false}}"
RESTART_XRAY="${RESTART_XRAY:-true}"
RESTART_HYSTERIA="${RESTART_HYSTERIA:-false}"
for flag in INSTALL_XRAY INSTALL_HYSTERIA RESTART_XRAY RESTART_HYSTERIA; do
  case "${!flag}" in
    true|false) ;;
    *) echo "$flag must be 'true' or 'false'" >&2; exit 2 ;;
  esac
done

if [[ "$INSTALL_XRAY" != true && "$INSTALL_HYSTERIA" != true ]]; then
  echo 'No GeoIP destination is enabled (INSTALL_XRAY / INSTALL_HYSTERIA)' >&2
  exit 2
fi

for required in curl sha256sum awk mktemp flock realpath install mv cp systemctl; do
  if ! command -v "$required" >/dev/null 2>&1; then
    echo "Required command is missing: $required" >&2
    exit 1
  fi
done

LOCK_FILE="${MMU_LOCK_FILE:-/run/lock/mmu-client.lock}"
mkdir -p -- "$(dirname -- "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo 'Another mmu-client update is already running' >&2
  exit 75
fi

TMP_DIR="$(mktemp -d)"
NEW_DAT="$TMP_DIR/geoip.dat"
NEW_SHA="$TMP_DIR/geoip.dat.sha256"

# Arrays are indexed together. All transaction snapshots are retained until
# validation and service restarts have completed successfully.
UPDATED_PATHS=()
STAGED_FILES=()
SNAPSHOTS=()
HAD_OLD=()
SERVICES_TO_RESTART=()
COMMITTED_COUNT=0
RESTARTS_STARTED=0

declare -A TARGET_SET=()
declare -A SERVICE_SET=()
TARGETS=()

cleanup() {
  local status=$? i path restore failures=0 service
  trap - EXIT
  if (( status != 0 && COMMITTED_COUNT > 0 )); then
    echo 'GeoIP update failed; rolling back changed destinations' >&2
    for (( i=COMMITTED_COUNT-1; i>=0; i-- )); do
      path="${UPDATED_PATHS[i]}"
      if [[ "${HAD_OLD[i]}" == true ]]; then
        restore="$(mktemp "${path}.mmu-restore.XXXXXXXX")" || { failures=1; continue; }
        if ! cp -p -- "${SNAPSHOTS[i]}" "$restore" || ! mv -f -- "$restore" "$path"; then
          echo "FAILED to restore $path" >&2
          rm -f -- "$restore"
          failures=1
        fi
      elif ! rm -f -- "$path"; then
        echo "FAILED to remove newly created $path" >&2
        failures=1
      fi
    done
    # Attempt to reload the restored file for all affected services. Even the
    # service that caused failure may have partially loaded the new file.
    if (( RESTARTS_STARTED > 0 )); then
      for service in "${SERVICES_TO_RESTART[@]}"; do
        if ! systemctl restart "$service" || ! systemctl is-active --quiet "$service"; then
        echo "WARNING: service $service did not recover after rollback" >&2
          failures=1
        fi
      done
    fi
    (( failures == 0 )) && echo 'GeoIP rollback completed' >&2
  fi
  for path in "${STAGED_FILES[@]}" "${SNAPSHOTS[@]}"; do
    [[ -z "$path" ]] || rm -f -- "$path"
  done
  rm -rf -- "$TMP_DIR"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

add_destination() {
  local selected="$1" input="$2" normalized
  [[ "$selected" == true ]] || return 0
  if [[ -z "$input" || "$input" != /* ]]; then
    echo "GeoIP destination must be an absolute path: $input" >&2
    exit 2
  fi
  if [[ -L "$input" ]]; then
    echo "Symlink destination is not supported; configure its real path: $input" >&2
    exit 2
  fi
  normalized="$(realpath -m -- "$input")"
  if [[ -z "${TARGET_SET[$normalized]+set}" ]]; then
    TARGET_SET[$normalized]=1
    TARGETS+=("$normalized")
  fi
}

add_destination "$INSTALL_XRAY" "${XRAY_GEOIP_PATH:-}"
add_destination "$INSTALL_HYSTERIA" "${HYSTERIA_GEOIP_PATH:-}"

# Keep Basic Auth credentials out of the curl process command line and env.
# A temporary curl config is readable only by root and removed on exit.
if [[ "$GEODATA_USER" == *$'\n'* || "$GEODATA_PASS" == *$'\n'* ||
      "$GEODATA_USER" == *$'\r'* || "$GEODATA_PASS" == *$'\r'* ]]; then
  echo 'Basic Auth credentials must not contain line breaks' >&2
  exit 2
fi
credentials="${GEODATA_USER}:${GEODATA_PASS}"
credentials="${credentials//\\/\\\\}"
credentials="${credentials//\"/\\\"}"
AUTH_CONFIG="$TMP_DIR/curl-auth.conf"
printf 'user = "%s"\n' "$credentials" > "$AUTH_CONFIG"
chmod 0600 "$AUTH_CONFIG"
unset credentials

fetch() {
  local url="$1" output="$2"
  curl --fail --silent --show-error --location \
    --retry 3 --connect-timeout 15 --max-time 120 \
    --config "$AUTH_CONFIG" --output "$output" "$url"
}
BASE_URL="${GEODATA_URL%/}"
fetch "$BASE_URL/geoip.dat" "$NEW_DAT"
fetch "$BASE_URL/geoip.dat.sha256" "$NEW_SHA"
if [[ ! -s "$NEW_DAT" ]]; then
  echo "Downloaded GeoIP file is empty" >&2
  exit 1
fi

EXPECTED="$(awk 'NR==1 {print $1}' "$NEW_SHA")"
ACTUAL="$(sha256sum "$NEW_DAT" | awk '{print $1}')"
if [[ ! "$EXPECTED" =~ ^[[:xdigit:]]{64}$ || "${EXPECTED,,}" != "$ACTUAL" ]]; then
  echo "GeoIP SHA256 validation failed (expected: $EXPECTED, actual: $ACTUAL)" >&2
  exit 1
fi
echo "SHA256 OK: $ACTUAL"

for dst in "${TARGETS[@]}"; do
  if [[ -L "$dst" || ( -e "$dst" && ! -f "$dst" ) ]]; then
    echo "Unsafe or non-file GeoIP destination: $dst" >&2
    exit 1
  fi
  if [[ -f "$dst" && "$(sha256sum "$dst" | awk '{print $1}')" == "$ACTUAL" ]]; then
    echo "$dst already up to date"
    continue
  fi

  mkdir -p -- "$(dirname -- "$dst")"
  staged="$(mktemp "${dst}.mmu-new.XXXXXXXX")"
  STAGED_FILES+=("$staged")
  install -m 0644 -- "$NEW_DAT" "$staged"
  snapshot=''
  had_old=false
  if [[ -f "$dst" ]]; then
    snapshot="$(mktemp "${dst}.mmu-old.XXXXXXXX")"
    SNAPSHOTS+=("$snapshot")
    cp -p -- "$dst" "$snapshot"
    had_old=true
  else
    SNAPSHOTS+=('')
  fi
  UPDATED_PATHS+=("$dst")
  HAD_OLD+=("$had_old")
done

if (( ${#UPDATED_PATHS[@]} == 0 )); then
  echo 'All selected GeoIP destinations are up to date; no restart needed'
  exit 0
fi

changed_destination() {
  local candidate="$1" dst
  for dst in "${UPDATED_PATHS[@]}"; do
    [[ "$candidate" == "$dst" ]] && return 0
  done
  return 1
}

add_service() {
  local should_restart="$1" enabled="$2" destination="$3" unit="$4" normalized
  [[ "$should_restart" == true && "$enabled" == true ]] || return 0
  normalized="$(realpath -m -- "$destination")"
  if changed_destination "$normalized" && [[ -z "${SERVICE_SET[$unit]+set}" ]]; then
    SERVICE_SET[$unit]=1
    SERVICES_TO_RESTART+=("$unit")
  fi
}
add_service "$RESTART_XRAY" "$INSTALL_XRAY" "${XRAY_GEOIP_PATH:-}" "${XRAY_SERVICE:-xray}"
add_service "$RESTART_HYSTERIA" "$INSTALL_HYSTERIA" "${HYSTERIA_GEOIP_PATH:-}" "${HYSTERIA_SERVICE:-hysteria-server}"

# All changed destinations are staged and snapshotted before the first rename.
for (( i=0; i<${#UPDATED_PATHS[@]}; i++ )); do
  mv -f -- "${STAGED_FILES[i]}" "${UPDATED_PATHS[i]}"
  COMMITTED_COUNT=$((COMMITTED_COUNT + 1))
  echo "Installed ${UPDATED_PATHS[i]}"
done

for service in "${SERVICES_TO_RESTART[@]}"; do
  RESTARTS_STARTED=$((RESTARTS_STARTED + 1))
  systemctl restart "$service"
  systemctl is-active --quiet "$service"
  echo "Restarted and verified active: $service"
done

# Refresh the legacy .bak only after all restarts and checks succeeded.
for (( i=0; i<${#UPDATED_PATHS[@]}; i++ )); do
  [[ "${HAD_OLD[i]}" == true ]] || continue
  backup_stage="$(mktemp "${UPDATED_PATHS[i]}.mmu-bak.XXXXXXXX")"
  STAGED_FILES+=("$backup_stage")
  cp -p -- "${SNAPSHOTS[i]}" "$backup_stage"
  mv -f -- "$backup_stage" "${UPDATED_PATHS[i]}.bak"
done

echo "GeoIP transaction applied: ${#UPDATED_PATHS[@]} destination(s), ${#SERVICES_TO_RESTART[@]} restart(s)"
