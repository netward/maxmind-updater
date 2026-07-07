#!/usr/bin/env bash
set -euo pipefail

PROJECT_NAME="maxmind-updater"
INSTALL_DIR="${INSTALL_DIR:-/opt/maxmind-updater}"
GEOBASE_DIR="${GEOBASE_DIR:-$INSTALL_DIR/geobase}"
XRAY_SERVICE="${XRAY_SERVICE:-xray}"
TIMER_TIME="${TIMER_TIME:-04:10:00}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "$EUID" -ne 0 ]]; then
  echo "Please run as root"
  exit 1
fi

echo "[1/8] Installing system dependencies"

apt update
apt install -y \
  python3 \
  python3-yaml \
  unzip \
  curl \
  git \
  golang-go \
  ca-certificates

echo "[2/8] Installing v2fly/geoip"

if ! command -v geoip >/dev/null 2>&1; then
  GOBIN=/usr/local/bin go install -v github.com/v2fly/geoip@latest
else
  echo "geoip already installed: $(command -v geoip)"
fi

echo "[3/8] Creating install directories"

mkdir -p "$INSTALL_DIR"
mkdir -p "$INSTALL_DIR"/{bin,work,downloads,current,generated/text,generated/dat,base,logs}
mkdir -p "$GEOBASE_DIR"

chmod 700 "$INSTALL_DIR"
chmod 755 "$GEOBASE_DIR"

echo "[4/8] Copying project files"

copy_file() {
  local src="$1"
  local dst="$2"

  local src_path="$SCRIPT_DIR/$src"

  if [[ ! -f "$src_path" ]]; then
    echo "Missing file: $src_path"
    exit 1
  fi

  mkdir -p "$(dirname "$dst")"

  if [[ "$(realpath "$src_path")" == "$(realpath -m "$dst")" ]]; then
    echo "Skipping copy, source and destination are the same: $dst"
    chmod 755 "$dst"
    return 0
  fi

  install -m 755 "$src_path" "$dst"
}

copy_text_file() {
  local src="$1"
  local dst="$2"

  local src_path="$SCRIPT_DIR/$src"

  if [[ ! -f "$src_path" ]]; then
    echo "Missing file: $src_path"
    exit 1
  fi

  mkdir -p "$(dirname "$dst")"

  if [[ "$(realpath "$src_path")" == "$(realpath -m "$dst")" ]]; then
    echo "Skipping copy, source and destination are the same: $dst"
    chmod 644 "$dst"
    return 0
  fi

  install -m 644 "$src_path" "$dst"
}

copy_file "downloader.py" "$INSTALL_DIR/downloader.py"
copy_file "verify.py" "$INSTALL_DIR/verify.py"
copy_file "extract.py" "$INSTALL_DIR/extract.py"
copy_file "generate_asn_groups.py" "$INSTALL_DIR/generate_asn_groups.py"
copy_file "build_geoip_dat.py" "$INSTALL_DIR/build_geoip_dat.py"

mkdir -p "$INSTALL_DIR/bin"
copy_file "bin/update-all.sh" "$INSTALL_DIR/bin/update-all.sh"

if [[ -f "$SCRIPT_DIR/config.yaml" ]]; then
  if [[ ! -f "$INSTALL_DIR/config.yaml" ]]; then
    install -m 644 "$SCRIPT_DIR/config.yaml" "$INSTALL_DIR/config.yaml"
  else
    echo "config.yaml already exists, keeping existing file"
  fi
fi

if [[ -f "$SCRIPT_DIR/.env.example" ]]; then
  copy_text_file ".env.example" "$INSTALL_DIR/.env.example"
  chmod 600 "$INSTALL_DIR/.env.example"
fi

echo "[5/8] Creating .env if missing"

if [[ ! -f "$INSTALL_DIR/.env" ]]; then
  cat > "$INSTALL_DIR/.env" <<'EOF'
MAXMIND_ACCOUNT_ID="CHANGE_ME"
MAXMIND_LICENSE_KEY="CHANGE_ME"
EOF
  chmod 600 "$INSTALL_DIR/.env"
  echo "Created $INSTALL_DIR/.env"
  echo "Edit it and set your MaxMind Account ID and License Key"
else
  echo ".env already exists, keeping existing file"
  chmod 600 "$INSTALL_DIR/.env"
fi

echo "[6/8] Preparing geobase directory"

mkdir -p "$GEOBASE_DIR"
chmod 755 "$GEOBASE_DIR"

cat > "$GEOBASE_DIR/README.txt" <<EOF
This directory is used by maxmind-updater for storing distributable GeoIP files.

Expected files after update:
- geoip.dat
- geoip.dat.sha256
- version.json

Path:
$GEOBASE_DIR
EOF

chmod 644 "$GEOBASE_DIR/README.txt"

echo "Created geobase directory: $GEOBASE_DIR"

echo "[7/8] Installing systemd units"

cat > /etc/systemd/system/maxmind-updater.service <<EOF
[Unit]
Description=Update MaxMind GeoLite2 ASN CSV and rebuild custom geoip.dat
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/bin/update-all.sh
EOF

cat > /etc/systemd/system/maxmind-updater.timer <<EOF
[Unit]
Description=Run MaxMind updater daily

[Timer]
OnCalendar=*-*-* $TIMER_TIME
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now maxmind-updater.timer

echo "[8/8] Done"

echo
echo "Installation complete."
echo
echo "Directories:"
echo "  Install dir: $INSTALL_DIR"
echo "  Geobase dir: $GEOBASE_DIR"
echo
echo "Next steps:"
echo "1. Edit credentials:"
echo "   nano $INSTALL_DIR/.env"
echo
echo "2. Check config:"
echo "   nano $INSTALL_DIR/config.yaml"
echo
echo "3. Run manually:"
echo "   $INSTALL_DIR/bin/update-all.sh"
echo
echo "4. Check timer:"
echo "   systemctl list-timers | grep maxmind"
echo
echo "5. Check logs:"
echo "   journalctl -u maxmind-updater.service -n 100 --no-pager"