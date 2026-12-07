#!/usr/bin/env bash
# Real systemd activation rehearsal; never install or enable units.
set -euo pipefail
umask 077
if [[ $# != 2 || $EUID != 0 ]]; then
    echo "Usage (root): bash scripts/test-staged-systemd.sh TEST_BASE SNAP_ROOT" >&2
    exit 2
fi
REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
BASE=$(realpath -e -- "$1")
ROOT=$(realpath -e -- "$2")
# Only the dedicated test hierarchy, never the default installed private root.
case "$BASE" in /root/mmu-*/maxmind-*) ;; *) echo "Not an isolated test base" >&2; exit 2;; esac
case "$ROOT" in /root/mmu-*/snapshot) ;; *) echo "Not an isolated snapshot root" >&2; exit 2;; esac
[[ "${BASE%/*}" == "${ROOT%/*}" && "$BASE" != "$ROOT" ]]
[[ -f "$BASE/config.yaml" && -f "$ROOT/prepared-publication.zip" ]]
[[ $(systemctl show routinator.service -p ActiveState --value) == inactive ]]
if pgrep -x routinator >/dev/null; then
    echo "Routinator running; refusing offline rehearsal" >&2
    exit 1
fi
# Compare the archive's expected candidate with the already selected private release.
# Do not test fallback by overwriting that release.
BEFORE=$(/usr/bin/python3 - "$ROOT" "$REPO" <<'PY'
import json, sys
from pathlib import Path
root, repo = map(Path, sys.argv[1:])
sys.path.insert(0, str(repo / "server/providers"))
import staged_publication as sp
with sp.open_archive(root / "prepared-publication.zip") as (_, meta):
    expected = meta["files"]["geoip-candidate.dat"]["sha256"]
from hashlib import sha256
active = root / "publication/geoip.dat"
assert sha256(active.read_bytes()).hexdigest() == expected, "Not an already accepted candidate"
print(expected)
PY
)
UNIT="mmu-test-offline-activate-$(cat /proc/sys/kernel/random/uuid).service"
echo "Testing idempotent activation in $UNIT (private network)"
systemd-run --unit="$UNIT" --wait --pipe --collect --service-type=oneshot \
    --property=TimeoutStartSec=10min --property=UMask=0077 \
    --property=PrivateNetwork=yes --property=WorkingDirectory="$BASE" \
    /usr/bin/python3 -u "$REPO/server/providers/staged_publication.py" activate \
    --base "$BASE" --root "$ROOT" --mode candidate
AFTER=$(sha256sum "$ROOT/publication/geoip.dat")
[[ "${AFTER%% *}" == "$BEFORE" ]]
[[ $(systemctl show routinator.service -p ActiveState --value) == inactive ]]
if pgrep -x routinator >/dev/null; then
    echo "Unexpected Routinator process after offline activation" >&2
    exit 1
fi
echo "Private candidate SHA256: $BEFORE"
echo "Systemd offline activation rehearsal: PASS"
