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
# Legacy mode preserves existing deployments until the Nginx manifest routes
# are explicitly configured. Manifest mode NEVER silently downgrades to legacy.
GEODATA_MODE="${GEODATA_MODE:-legacy}"
case "$GEODATA_MODE" in
  legacy|manifest) ;;
  *) echo "GEODATA_MODE must be 'legacy' or 'manifest'" >&2; exit 2 ;;
esac

# On pre-P0 clients RESTART_* also selected whether to install the file.
# Explicit INSTALL_* options now let operators install without restarting.
INSTALL_XRAY="${INSTALL_XRAY:-${RESTART_XRAY:-true}}"
INSTALL_HYSTERIA="${INSTALL_HYSTERIA:-${RESTART_HYSTERIA:-false}}"
RESTART_XRAY="${RESTART_XRAY:-true}"
RESTART_HYSTERIA="${RESTART_HYSTERIA:-false}"
INSTALL_MODULE="${INSTALL_MODULE:-false}"
MODULE_PATH="${MODULE_PATH:-/opt/mmu-client/module.txt}"
for flag in INSTALL_XRAY INSTALL_HYSTERIA RESTART_XRAY RESTART_HYSTERIA INSTALL_MODULE; do
  case "${!flag}" in
    true|false) ;;
    *) echo "$flag must be 'true' or 'false'" >&2; exit 2 ;;
  esac
done

if [[ "$INSTALL_XRAY" != true && "$INSTALL_HYSTERIA" != true && "$INSTALL_MODULE" != true ]]; then
  echo 'No destination is enabled (INSTALL_XRAY / INSTALL_HYSTERIA / INSTALL_MODULE)' >&2
  exit 2
fi

for required in curl sha256sum awk mktemp flock realpath install mv cp systemctl stat; do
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
MODULE_TARGET=''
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
if [[ "$INSTALL_MODULE" == true ]]; then
  if [[ "$MODULE_PATH" != /* || -L "$MODULE_PATH" || "${MODULE_PATH##*/}" != module.txt ]]; then
    echo 'MODULE_PATH must be an absolute regular-file path ending in module.txt' >&2
    exit 2
  fi
  MODULE_TARGET="$(realpath -m -- "$MODULE_PATH")"
  for dst in "${TARGETS[@]}"; do
    if [[ "$MODULE_TARGET" == "$dst" || "$MODULE_TARGET" == "$dst.bak" ||
          "$MODULE_TARGET.bak" == "$dst" ]]; then
      echo 'Module and GeoIP destinations must not overlap' >&2
      exit 2
    fi
  done
fi

# Fail before any download or destination change if a requested service is
# absent, masked or otherwise not loadable. Do not query install-only targets.
declare -A PREFLIGHT_SEEN=()
preflight_service() {
  local restart="$1" enabled="$2" unit="$3" load
  [[ "$restart" == true && "$enabled" == true ]] || return 0
  if [[ ! "$unit" =~ ^[A-Za-z0-9_][A-Za-z0-9_.@:-]*$ ]]; then
    echo "Preflight: invalid systemd service name: $unit" >&2
    exit 2
  fi
  [[ -z "${PREFLIGHT_SEEN[$unit]+set}" ]] || return 0
  if ! load="$(systemctl show --property=LoadState --value -- "$unit")"; then
    echo "Preflight: unable to inspect systemd service $unit" >&2
    exit 2
  fi
  if [[ "$load" != loaded ]]; then
    echo "Preflight: systemd service $unit is not loadable (LoadState=$load); check INSTALL_* and RESTART_* settings" >&2
    exit 2
  fi
  PREFLIGHT_SEEN[$unit]=1
}
preflight_service "$RESTART_XRAY" "$INSTALL_XRAY" "${XRAY_SERVICE:-xray}"
preflight_service "$RESTART_HYSTERIA" "$INSTALL_HYSTERIA" "${HYSTERIA_SERVICE:-hysteria-server}"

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
    --proto '=https' --proto-redir '=https' \
    --retry 3 --connect-timeout 15 --max-time 120 --max-filesize 536870912 \
    --config "$AUTH_CONFIG" --output "$output" "$url"
}
BASE_URL="${GEODATA_URL%/}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# Trust the authenticated, validated manifest only after hashing actual local
# files. Missing, damaged or wrong-sized destinations still download normally.
local_matches() {
  local path="$1" expected="$2" size="$3" actual
  [[ -f "$path" && ! -L "$path" ]] || return 1
  [[ "$(stat -c %s -- "$path")" == "$size" ]] || return 1
  actual="$(sha256sum -- "$path" | awk '{print $1}')" || return 1
  [[ "$actual" == "$expected" ]]
}

if [[ "$INSTALL_MODULE" == true || ( "${#TARGETS[@]}" -gt 0 && "$GEODATA_MODE" == manifest ) ]]; then
  if ! command -v python3 >/dev/null 2>&1 || [[ ! -f "$SCRIPT_DIR/resolve_manifest.py" ]]; then
    echo "Immutable releases require python3 and resolve_manifest.py" >&2
    exit 1
  fi
fi

if (( ${#TARGETS[@]} > 0 )); then
  need_dat=true
  if [[ "$GEODATA_MODE" == manifest ]]; then
    LATEST="$TMP_DIR/latest.json"
    fetch "$BASE_URL/latest.json" "$LATEST"
    MANIFEST_DATA="$(python3 "$SCRIPT_DIR/resolve_manifest.py" "$LATEST")" || exit 1
    read -r EXPECTED MANIFEST_SIZE <<< "$MANIFEST_DATA"
    need_dat=false
    for dst in "${TARGETS[@]}"; do
      if ! local_matches "$dst" "$EXPECTED" "$MANIFEST_SIZE"; then
        need_dat=true
        break
      fi
    done
    if [[ "$need_dat" == true ]]; then
      fetch "$BASE_URL/releases/$EXPECTED/geoip.dat" "$NEW_DAT"
      fetch "$BASE_URL/releases/$EXPECTED/geoip.dat.sha256" "$NEW_SHA"
    else
      ACTUAL="$EXPECTED"
      echo "Local GeoIP destinations match manifest: $EXPECTED; skipping payload download"
    fi
  else
    fetch "$BASE_URL/geoip.dat" "$NEW_DAT"
    fetch "$BASE_URL/geoip.dat.sha256" "$NEW_SHA"
  fi
  if [[ "$need_dat" == true ]]; then
    if [[ ! -s "$NEW_DAT" ]]; then
      echo "Downloaded GeoIP file is empty" >&2
      exit 1
    fi
    REMOTE_SHA="$(awk 'NR==1 {print $1}' "$NEW_SHA")"
    ACTUAL="$(sha256sum "$NEW_DAT" | awk '{print $1}')"
    if [[ ! "$REMOTE_SHA" =~ ^[[:xdigit:]]{64}$ || "${REMOTE_SHA,,}" != "$ACTUAL" ]]; then
      echo "GeoIP SHA256 validation failed (expected: $REMOTE_SHA, actual: $ACTUAL)" >&2
      exit 1
    fi
    if [[ "$GEODATA_MODE" == manifest ]]; then
      if [[ "$REMOTE_SHA" != "$EXPECTED" ||
            "$(stat -c %s -- "$NEW_DAT")" != "$MANIFEST_SIZE" ]]; then
        echo "Downloaded GeoIP DAT does not match the pinned release manifest" >&2
        exit 1
      fi
      echo "Validated immutable GeoIP release: $EXPECTED"
    fi
    echo "SHA256 OK: $ACTUAL"
  fi
fi

if [[ "$INSTALL_MODULE" == true ]]; then
  MODULE_MANIFEST="$TMP_DIR/module-latest.json"
  NEW_MODULE="$TMP_DIR/module.txt"
  fetch "$BASE_URL/module-latest.json" "$MODULE_MANIFEST"
  MODULE_INFO="$(python3 "$SCRIPT_DIR/resolve_manifest.py" "$MODULE_MANIFEST" module)" || exit 1
  read -r MODULE_SHA MODULE_SIZE <<< "$MODULE_INFO"
  if local_matches "$MODULE_TARGET" "$MODULE_SHA" "$MODULE_SIZE"; then
    echo "Local Shadowrocket module matches manifest: $MODULE_SHA; skipping payload download"
  else
    fetch "$BASE_URL/module-releases/$MODULE_SHA/module.txt" "$NEW_MODULE"
    fetch "$BASE_URL/module-releases/$MODULE_SHA/module.txt.sha256" "$TMP_DIR/module.sha256"
    if [[ "$(sha256sum "$NEW_MODULE" | awk '{print $1}')" != "$MODULE_SHA" ||
          "$(cat "$TMP_DIR/module.sha256")" != "$MODULE_SHA" ||
          "$(stat -c %s -- "$NEW_MODULE")" != "$MODULE_SIZE" ]]; then
      echo 'Shadowrocket module checksum or size mismatch' >&2
      exit 1
    fi
    echo "Validated immutable Shadowrocket module: $MODULE_SHA"
  fi
  TARGETS+=("$MODULE_TARGET")
fi

for dst in "${TARGETS[@]}"; do
  if [[ "$dst" == "$MODULE_TARGET" ]]; then
    source_file="$NEW_MODULE"
    expected_hash="$MODULE_SHA"
  else
    source_file="$NEW_DAT"
    expected_hash="$ACTUAL"
  fi
  if [[ -L "$dst" || ( -e "$dst" && ! -f "$dst" ) ]]; then
    echo "Unsafe or non-file GeoIP destination: $dst" >&2
    exit 1
  fi
  if [[ -f "$dst" && "$(sha256sum "$dst" | awk '{print $1}')" == "$expected_hash" ]]; then
    echo "$dst already up to date"
    continue
  fi

  # A local file may have changed after the initial hash check. If its
  # payload was skipped, fail before committing any destination.
  if [[ ! -f "$source_file" ]]; then
    echo "Destination changed after manifest check: $dst; retry the update" >&2
    exit 1
  fi
  mkdir -p -- "$(dirname -- "$dst")"
  staged="$(mktemp "${dst}.mmu-new.XXXXXXXX")"
  STAGED_FILES+=("$staged")
  install -m 0644 -- "$source_file" "$staged"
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
