# Managed Routinator and offline private GeoDB preparation

Draft acceptance path for issue #25. This supersedes the rpki-client
experiment (#26). Keep the packaged Routinator service disabled; the
controller starts one bounded, uniquely named transient unit, exports
loopback HTTP status and /json, stops it, and only then imports the VRPs.
No new timer or public publication is enabled by this change.

## Host preparation

Use the installed Routinator 0.16.2 package and its persistent
/var/lib/routinator/rpki-cache. Do not remove the cache. Use
validation-threads = 1 for the initial warm-cache benchmark, strict = true,
stale = "reject", unsafe-vrps = "reject", enable-bgpsec = false,
enable-aspa = false, http-listen = ["127.0.0.1:8323"], empty RTR and TLS
listeners, refresh = 3600. See the lifecycle config checks; do not start
the packaged daemon during a managed run. The controller applies CPU/IO
weights and a runtime limit; no hard memory limit.

Inspect jobs first, then stop and disable rpki-client and Routinator's
packaged unit. Remove rpki-client via the package manager only after
confirming that no other consumer needs it. Keep the existing accepted
DAT and provider evidence. Install python3-ijson and python3-yaml for
the test checkout; Python 3.11+ is required.

## Private acceptance

Use an isolated checkout, private candidate root and copy of the MaxMind
configuration/data with synchronized provider evidence. Do not install
the draft on the production timer. Set candidate_build.rpki_source to
routinator_snapshot, enable rpki_health, and retain the existing explicit
candidate and provider opt-ins. Start by capturing a real snapshot:

```bash
umask 077
/usr/bin/python3 -u server/providers/rpki_lifecycle.py \
    --root "$SNAP_ROOT" --config "$TEST_BASE/config.yaml" --validation-timeout 1800
/usr/bin/python3 -u server/providers/rpki_snapshot.py inspect \
    --root "$SNAP_ROOT" --config "$TEST_BASE/config.yaml"
```

The snapshot schema is now 2: raw VRP JSON, status-before/status,
health.json and vrps.sqlite3 are hash-pinned together. Schema-1 snapshots
are not silently migrated; use a new isolated root or explicitly archive
the old snapshot store before capturing the new schema. A failed
capture does not replace the current pointer. The SQLite primary key
stores the largest maxLength for each canonical prefix and ASN; effective
digest matches the previous in-memory normalization. The importer uses
ijson, batches of 4096 and an 8 MiB SQLite page cache (not an RSS limit).
The /json payload has no per-VRP expiry, so freshness remains bounded by
the recorded validation start and configured maximum age; do not
interpret it as a certificate expiry guarantee.

For the first full sequential preparation, use the same test base and
private root with the pre-synchronized evidence:

```bash
/usr/bin/python3 -u server/providers/rpki_pipeline.py \
    --base "$TEST_BASE" --root "$SNAP_ROOT" --mode candidate --validation-timeout 1800
/usr/bin/python3 -u server/providers/staged_publication.py activate \
    --base "$TEST_BASE" --root "$SNAP_ROOT" --mode candidate
```

Both commands are private; activation updates only the private
publication channel. The pipeline holds the existing global updater
lock for capture and preparation. It never uses an old snapshot to
silently recover from a failed refresh. In auto mode, it can prepare
MaxMind alone only after confirming validator absence. If shutdown is
unconfirmed, fail rather than starting the fallback build. Activation
uses the current verified offline snapshot, compares count regressions
to the prepared snapshot and revalidates the prepared additions if
effective VRP content changed. An expired prepared snapshot still
requires preparation. No live HTTP needed during activation.

The staged prepare unit invokes the controller (90-minute outer
timeout); activate remains separate and bounded. The default mode is
MaxMind and no timer is enabled. Configure the separate-stage option
before any eventual production integration. The legacy direct HTTP mode
remains in older code for compatibility, but is not the selected design.

Measure cold/warm validator wall time, cgroup memory peak and swap,
import RSS, SQLite size, candidate build and activation wall time,
and verify all five TALs and per-family counts. Index throughput,
actual resource improvements and full host acceptance are not implied
by synthetic CI. Do not merge the stacked draft PRs or purge old
private artifacts until these checks succeed.
