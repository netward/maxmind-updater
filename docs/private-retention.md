# P2.6f.3: private artifact retention

Both policies are disabled by default, independent of production retention.

```yaml
candidate_retention:
  enabled: true
  keep_last: 3
  min_age_hours: 48
private_release_retention:
  enabled: true
  keep_last: 5
  min_age_hours: 48
```

Candidate cleanup runs after successful managed consumption; release cleanup
runs after successful private publication. Both share the normal updater
lock; candidate deletion also checks each run-local lock. Keep newest N,
all entries younger than the minimum age, the cache-referenced bundle,
the current build, the active release, the pinned MaxMind-only release,
and the previous flat backup if its immutable release exists.
Counts are minimums, not storage quotas. Unknown names are ignored;
recognized but malformed directories, corrupt hashes and invalid cache
or active pointers reject cleanup. Incomplete runs require manual review.
The minimum age is based on the newest mtime of the directory and its
known files. No persistent first-observation grace state.
A dry run performs validation but does not delete or update retention state.
No provider snapshot or production file is removed by this module.

A successful maxmind or auto-fallback publication pins the selected
MaxMind SHA256 in publication/baseline-pin.json. Before deleting older
private releases from an existing channel, either select maxmind again
or explicitly pin a known baseline SHA256 from verified prior logs.
The pin command verifies immutable file contents and manifest but cannot
infer source provenance from the DAT; the operator must identify the
correct MaxMind-only release. No implicit pin from the active release.
A pin failure after publication is reported as an error; it does not
roll back an already committed release.

```bash
python3 server/providers/private_retention.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml" --pin-baseline SHA256
python3 server/providers/private_retention.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml"
python3 server/providers/private_retention.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml" --apply
```

Inspect the dry run before apply. Tests simulate aged artifacts; do not
change real release timestamps to force deletion. If a standalone reader
uses private artifacts, keep it stopped during cleanup (only managed
readers and the build-local lock participate). No deletion of arbitrary
temporary staging directories; review abandoned incomplete runs manually.
Automatic retention failures log a warning; manual CLI failures exit
nonzero. No additional timer or production publication is introduced.
