# P2.6d: private evidence maintenance and origin validation

Private generation consumption now rejects a check older than 36 hours
or in the future, and rechecks CAIDA observation dates (seven days by
default). The generation check is a successful retrieval/check timestamp,
NOT a known observation time for RIS or IPinfo. Manual evidence mode does
not enforce generation freshness. Production MaxMind output is unchanged.

```yaml
provider_maintenance:
  max_checked_age_hours: 36
  retention_enabled: true
  keep_last: 3
  min_age_hours: 48
  candidate_cache: true
```

Retention is opt-in. It protects the active generation and newest N,
and only removes older recognized complete-layout generations after at
least 48 hours. Unknown directories are ignored; unexpected contents in
a recognized directory abort pruning before deletion. A shared generation
lease covers the entire managed candidate build/status; refresh/prune
require an exclusive nonblocking lock. A simultaneous task exits busy
instead of racing. The standalone experimental build CLI is not covered
by this lock; do not point it at managed generations during retention.
No deletion of candidate run bundles yet. Inspect usage.

```bash
python3 server/providers/sync_providers.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml" --prune-dry-run
python3 server/providers/sync_providers.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml" --status
```

After a successful sync, enabled retention runs automatically. On failure
the sync preserves the prior active pointer. Cleanup failure is logged
separately after the new generation commit. Status includes freshness
errors and the latest attempt state (no raw error strings). SIGKILL may
leave a running state; a busy lock is not recorded as an attempted sync.

BGP archives are still fetched and SHA256 hashed every time. Import is
skipped only if archive digest, importer fingerprint, verification flag,
source/family and previous SQLite digest match. Existing v1 generations
lack the importer fingerprint, so the first refresh after upgrading
reimports BGP. IPinfo still uses its existing source checksum cache.
New generations still copy database bytes.

Managed candidate cache checks MaxMind CSVs, all five actual SQLite files,
configuration, organization policy, source code, Python version, converter,
and optional VRP export. It verifies all three output file hashes before
reuse and rechecks inputs after a build. On damage it builds a fresh bundle.
Cache is enabled by default for managed private builds; set candidate_cache
to false to force rebuilding. No cache hit across changed SQLite bytes.

## Opt-in RPKI

```yaml
candidate_build:
  enabled: true
  allow_unverified_bgp: true
  rpki_mode: reject_invalid
  rpki_max_age_hours: 24
```

Modes: off (default), reject_invalid (allow NotFound), require_valid.
Supply a locally generated, trusted Routinator JSON export at
`$SYNC_ROOT/vrps.json` (production default /root/mmu-private-candidates/vrps.json).
The export must be fresh, nonempty, and contain both families; the count
floor is a heuristic, not evidence of full RPKI coverage.

Use an already configured and healthy Routinator relying party with all
intended trust anchors, e.g.:

```bash
umask 077
routinator vrps --format json --output "$SYNC_ROOT/vrps.json.tmp" &&
mv "$SYNC_ROOT/vrps.json.tmp" "$SYNC_ROOT/vrps.json"
```

Do not substitute arbitrary downloaded JSON. This module validates route
origins against VRPs; it does not validate ROA signatures or certificate
chains itself. Routinator installation and automated export are not
included. No RPKI mode modifies existing MaxMind coverage. Validation
checks original observed BGP prefixes and masks rejected more-specific
routes, before intersecting intervals. Counts are relevant BGP prefixes
per source and family, not unique IPs and not a global RPKI audit. Missing
or stale exports fail the opt-in build. This is not a location/ownership
test. See RFC 6811 and Routinator output formats.

Before enabling production timers, test live cache reuse, fresh/stale
generation handling and retention on isolated copies, and separately
verify Routinator availability and VRP health.
