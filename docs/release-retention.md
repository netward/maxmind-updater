# P1.2: Release retention

Opt-in in config.yaml (existing and new installations default to disabled):

```yaml
retention:
  enabled: true
  keep_last: 7
  min_age_hours: 48
```

GeoIP and module releases are processed independently. The seven most recently
published distinct hashes in each store and the active manifest target are
protected, even if the latter is older. Re-publishing an existing hash updates
its directory mtime; payloads and immutable manifests are not modified.

Deletion requires a successful non-dry-run observation outside the protected
set at least 48 hours earlier, with the same directory inode, device and mtime.
The grace is measured from the later of first observation and directory mtime.
On the first enabled run no release is removed. Returning to the protected set
or being republished invalidates prior eligibility. This is intentionally more
conservative than simply deleting by creation age. No exact disk quota or upper
bound on retained releases is promised.

The daily pipeline runs cleanup only after successful publication under the
existing server lock. Standalone cleanup acquires that same lock:

```bash
python3 /opt/maxmind-updater/release_retention.py --dry-run
python3 /opt/maxmind-updater/release_retention.py
```

Dry-run does not delete or persist candidate observations. The first actual
run records eligibility in geobase/.retention-state.json. Do not expose this
file through Nginx; existing explicit endpoint allowlists require no changes.
Missing/invalid active manifests, malformed state, noncanonical contents or
symlinks in hash-named directories reject cleanup before any removal. Unknown
non-hash names, flat legacy paths, backups and private data are not removed.
A deletion I/O error can leave a partially pruned set; publication has already
committed and is not rolled back. All project writers must use the shared
server lock. Nginx readers do not take it; 48 hours is a grace period, not a
guarantee for indefinitely delayed clients. Existing releases created before
this feature receive the full observation grace. Manual rollback publishers
must also update the selected directory timestamp under the lock.

Tests use synthetic directories and simulated timestamps, not the live server.


## P2.7f.1: isolated hot baseline protection

The internal `run(..., protect_baseline=True)` option requires a valid sibling
baseline-store pin, matching SHA256 for all four immutable files in both
copies, and no unresolved publication journal. It adds the pinned GeoIP
digest to the protected set independently of active/newest. Protection resets
prior deletion grace; module retention is not given a GeoIP pin. Missing,
unsafe or corrupt pins/copies fail closed before either store is pruned.

This option is deliberately not exposed to the installed CLI/config/daily
writer yet. Existing retention behavior and PR38 cold deletion rehearsal
are unchanged. Run from an isolated checkout with PrivateNetwork=yes:
`python3 scripts/rehearse_publication_mode.py --target <historical-maxmind-sha> --protect-baseline`.
It exercises 49 simulated retention hours while the historical surrogate is
selected, then performs fallback. It does not change the host clock or live
data. No actual Candidate authorization. Independent build cache, writer
coordination and production pin lifecycle remain subsequent gates.
