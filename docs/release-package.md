# P3 — Reproducible installation kit

Use a trusted checkout containing the reviewed builder and
[distribution list](../deploy/release-files.txt). Select the full Git commit
independently. The builder reads Git blobs, ignores untracked files and
working edits, disables replacement objects and requires the list in that
commit to match the reviewed one. Changes to the list require review.
A missing file, symlink, submodule or payload exceeding 16 MiB in total
stops packaging.

## Build and compare

Use a new private directory outside the checkout. Supply a full commit
ID in `REVISION`. Preserve the output JSON separately.

```bash
set -Eeuo pipefail
umask 077
dist=$(mktemp -d)
kit="$dist/mmu-${REVISION:?}.tar"
/usr/bin/python3 -I -B scripts/release_package.py build \
    --revision "$REVISION" --archive "$kit"
```

The distribution contains application code, installers, example configurations,
service files, optional review templates and the private writer dependencies.
The network bootstrap wrappers are excluded. The tar uses fixed metadata
and ordering. Its first entry, `MANIFEST.json`, lists each payload size and
SHA-256. Installers set the runtime permissions. Invoke them with Bash.
The origin and client observations in this kit still require a matching
Git checkout for collection.

On the reviewing machine, use a separately trusted checkout and obtain the
approved archive digest through a trusted channel. Verification reconstructs
the tar and compares every byte without extracting the supplied file.

```bash
/usr/bin/python3 -I -B scripts/release_package.py verify \
    --revision "${REVISION:?}" --archive "${kit:?}" --sha256 "${APPROVED_KIT_SHA256:?}"
```

The regression suite exercises application file installation for both
roles in a private prefix using just the packaged files. It checks imports
of the installed operational CLIs and rejects modified or appended bytes,
wrong commits, missing files and symlinks. No package manager, unit
installation or service activation runs in the test.

## Remaining release work

The archive reproduces the selected repository inputs. System dependencies
and the existing Go converter installation at `@latest` still need version
pins and provenance. Review the allowlist and configuration templates for
secrets, verify the release signature and record separate staging upgrade,
rollback and live acceptance results before publishing an RC. These tools
do not sign a release, create a tag or upload the archive.
