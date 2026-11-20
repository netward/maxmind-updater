#!/usr/bin/env bash
set -euo pipefail

# Copy this distribution into a clean checkout of netward/maxmind-updater.
# Never pushes changes and never rewrites Git history.
if (( $# != 1 )); then
  echo "Usage: $0 /path/to/clean/checkout" >&2
  exit 2
fi
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SOURCE="$(cd -- "$SCRIPT_DIR/.." && pwd)"
TARGET="$(cd -- "$1" && pwd)"
if [[ "$SOURCE" == "$TARGET" ]]; then
  echo 'Source and target cannot be the same directory' >&2
  exit 1
fi
if [[ ! -d "$TARGET/.git" ]]; then
  echo 'Target must be a Git checkout (.git directory required)' >&2
  exit 1
fi
if [[ -n "$(git -C "$TARGET" status --porcelain)" ]]; then
  echo 'Target checkout is not clean. Commit/stash your changes first.' >&2
  exit 1
fi

# Legacy flat-layout files: remove only these known tracked paths.
for path in downloader.py verify.py extract.py generate_asn_groups.py   build_geoip_dat.py install.sh config.yaml .env.example bin/update-all.sh; do
  if git -C "$TARGET" ls-files --error-unmatch -- "$path" >/dev/null 2>&1; then
    git -C "$TARGET" rm -- "$path"
  fi
done

# Whitelist copied entries: do not copy .env, generated files, .git or CSV.
for file in README.md .gitignore .gitattributes; do
  cp -- "$SOURCE/$file" "$TARGET/$file"
done
for dir in server client deploy docs scripts tests .github; do
  if [[ -d "$SOURCE/$dir" ]]; then
    mkdir -p "$TARGET/$dir"
    cp -a "$SOURCE/$dir/." "$TARGET/$dir/"
  fi
done

echo 'Applied unified layout. Review changes before committing:'
git -C "$TARGET" status --short
echo "Next: git -C '$TARGET' add -A && git -C '$TARGET' diff --cached"
