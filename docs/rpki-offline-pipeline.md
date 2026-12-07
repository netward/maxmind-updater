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

## First real-host capture (2026-12-07, 71d5a79)

On orchestrator (2 vCPU, 1.9 GiB RAM), all 263 tests passed using a
disk-backed TMPDIR; /tmp is a 979 MiB tmpfs and cannot satisfy the real
disk guard. The first managed capture completed in 333.01 s, initial
validation in about 291 s, with no remaining validator or transient unit.
Controller maximum RSS was 41028 KiB (not the validator's RSS);
offline inspect took 2.80 s and 39700 KiB maximum RSS. Native JSON
was 90223306 bytes, SQLite 24694784 bytes; accepted IPv4/IPv6 counts
were 802368/237199. All five TALs were present. LACNIC had 289 rejected
and 6966 valid publication points (3.98%, below the 5% gate).
This first snapshot bootstrapped count history; the next capture must
also pass regression against that history. System swap was unchanged
at approximately 105 MiB; vmstat showed substantial IO wait, not
sustained swap-out. The validator's own peak memory was not measured.

The controller now logs available transient unit resource counters just
before shutdown; values are systemd bytes or nanoseconds and missing
counters are omitted. This is diagnostic only and does not change the
snapshot format or health policy.

For a small-host test suite, use a private disk-backed directory:
```bash
install -d -m 0700 "$TEST_ROOT/tmp"
TMPDIR="$TEST_ROOT/tmp" /usr/bin/python3 -m unittest discover -s tests -v
```

For isolated offline build acceptance, reuse a fresh previously verified
provider generation (under its shared .sync.lock, copy the active
generation and current.json together into a separate private root) and
a copy of the MaxMind fixture and config. Do not copy previous prepared
archives, publication or caches. Verify provider status/freshness and
the copied snapshot under the candidate configuration. Then run
staged_publication.py prepare --mode candidate directly to exercise
offline building without another RPKI capture. This is a test of the
already saved snapshot, not the daily pipeline's mandatory refresh.
Use unchanged code, MaxMind and config for activate; an isolated new
root containing only prepared-publication.zip is the safe auto fallback
test. No additional downloads or public publication are required if the
fixtures remain fresh. If any freshness or checksum gate fails, stop
rather than relax policy. A separate pipeline run must still verify the
full sequential path and collect validator metrics before production.

## Real offline DAT preparation (2026-12-07, 488a69c)

On orchestrator, the updated 264-test suite ran in 15.678 s with no
ResourceWarning in the supplied log. The copied provider generation
passed its checks and freshness gate; IPinfo 4,592,994 records, CAIDA
IPv4/IPv6 1,175,735/272,393, RIS IPv4/IPv6 1,269,301/321,334.
BGP evidence still uses the explicit HTTPS-only opt-in (no matching
upstream checksums); local database hashes remain mandatory.
The same schema-2 RPKI snapshot passed offline inspection.
The strict candidate prepare completed in 426.54 s with exit status 0,
518480 KiB maximum RSS as reported by GNU time and a 33 MiB prepared
ZIP. Both DATs and exact binary coverage were verified, with no
Routinator process observed before or after the run. Available system
RAM was 1.5 GiB both before and after; swap 109/110 MiB.
This does not measure concurrent aggregate RSS or the validator's
peak memory. Actual group coverage additions and route validation
counts are in candidate-report.json, not in the supplied console log.

### Offline activation and isolated fallback acceptance

Do not change server/provider Python sources, server Python sources,
the MaxMind fixture, organization policy or candidate configuration
between prepare and activate. The prepared archive pins those inputs.
The acceptance runner lives outside the pinned source directories.

```bash
/usr/bin/python3 -u scripts/test-offline-activation.py \
    --base "$TEST_BASE" --root "$SNAP_ROOT"
```

The runner takes the shared updater's exclusive lock, verifies the
archive input fingerprint, activates the prepared candidate in the
original private channel, checks both flat and immutable DAT SHA-256,
and copies that active channel and archive into a new private sibling
directory. The copy deliberately lacks provider/RPKI evidence. Strict
candidate activation must reject without changing its manifest; auto
must switch that same isolated channel to the staged baseline and pin
it. The original candidate channel and archive must remain unchanged.
Normal coverage regression gates remain in force. A failure is an
acceptance blocker, not a reason to bypass policy. The script retains
the isolated fallback directory for inspection and does not install or
publish anything to production. All freshness limits still apply.
The next stage is a full sequential prepare with fresh Routinator
telemetry and previous-count regression, followed by activation.

## Real offline activation and fallback (2026-12-07, a69a573)

All 265 local tests passed in 14.677 s with no ResourceWarning.
The real 33 MiB archive passed offline acceptance: candidate activation
30.905 s, strict missing-evidence rejection with unchanged manifest,
automatic MaxMind switch in the isolated copy 124.737 s, and original
channel/archive preservation. Total elapsed 158.75 s; maximum RSS
273116 KiB; exit 0. No Routinator process remained; available system
memory 1.5 GiB and swap 110 MiB before and after.
The candidate DAT was 17041925 bytes. Coverage additions by group:
Amazon 7168 IPv4 and 1 /48-equivalent IPv6; Google 208 and 16;
Cloudflare 512 and 12; other configured groups unchanged. No configured
group lost baseline coverage. Summed route validation results across
the four BGP source/family combinations: 69050 valid, 76 invalid,
883 notfound. These are observations, not unique routes. The configured
reject_invalid mode permits notfound subject to the other evidence gates.

The first candidate activation logged "No baseline pin"; the conservative
retention gate correctly skipped cleanup. Candidate activation now
validates and stores the archive's verified baseline as an immutable
release in a private scratch channel when missing, moves only the
immutable release into the target store, and pins its digest before
selecting the candidate. No temporary baseline activation is exposed.
An existing baseline release is verified before reuse. Failure in this
commit phase does not trigger auto fallback or retry. A verified baseline
release/pin may remain even if the subsequent candidate commit fails.
The acceptance runner checks the new pin and immutable baseline digest.
Existing private coverage regression checks are unchanged.

The server source changed for this fix, so the old prepared archive
cannot be activated by the new revision. Preserve it as evidence outside
the active slot; do not edit its input fingerprint. Use the same private
snapshot root (preserving the previous RPKI count history), unchanged
test configuration and still-fresh provider generation for the next run:

```bash
/usr/bin/python3 server/providers/sync_providers.py \
    --root "$SNAP_ROOT" --config "$TEST_BASE/config.yaml" --status
/usr/bin/time -v /usr/bin/python3 -u server/providers/rpki_pipeline.py \
    --base "$TEST_BASE" --root "$SNAP_ROOT" --mode candidate --validation-timeout 1800
/usr/bin/python3 server/providers/rpki_snapshot.py inspect \
    --root "$SNAP_ROOT" --config "$TEST_BASE/config.yaml"
```

Check previous_counts, bootstrap=false, all five TALs, the transient
resource counters, confirmed validator shutdown before import/build,
and the newly prepared candidate metadata. Then repeat the acceptance
runner with the new archive. First baseline staging adds validation
and disk writes, so do not assume faster activation; measure both
activation and fallback again. If provider freshness has expired,
refresh it through the normal private sync with authorized credentials;
do not loosen any age or count gates. This run covers the sequential
RPKI/Prepare path with existing verified BGP/IPinfo evidence, not a
full network refresh of every provider. RPKI retention remains a
separate implementation/acceptance stage. Do not merge or enable
production units before final acceptance.

## Full sequential acceptance and startup latency (2026-12-07, b2afd03)

267 local tests passed in 15.514 s. Full strict sequential prepare passed
in 2030.83 s with 525648 KiB maximum RSS; the separate transient unit
reported peak memory 1704849408 bytes, peak swap 230748160 bytes,
CPU 335970841000 ns, reads 3960012800 bytes and writes 2477248512 bytes.
Readiness took 1464 s, including 47 periodic HTTP 503 log messages.
The completed validation lasted 1459.516 s. All five TALs and prior
count checks passed (bootstrap=false): 804186 IPv4 + 239735 IPv6 =
1043921 VRPs, +4354 vs previous. LACNIC rejected points improved
from 289 to 20 out of 7247. The immutable baseline pin, unchanged
candidate activation, strict rejection, isolated auto fallback and
original-channel preservation passed. Activation 47.342 s, fallback
124.939 s, total acceptance 175.30 s, max RSS 273356 KiB, exit 0.
No transient unit remained; system available RAM 1.5 GiB and swap
117 MiB. Candidate DAT digest unchanged from the previous test;
7888 IPv4 and 29 /48-equivalent IPv6 additions, zero baseline loss.
RPKI results: 69076 valid, 76 invalid, 857 notfound (70009 observations).
These are separate timings, not a simultaneous peak or controlled
storage benchmark.

### P2.6f.5f.1: readiness and performance

Routinator v0.16.2 starts with a cache-only quick pass, then starts a
network-backed run immediately (also if the quick pass fails). A new
validation timestamp alone does NOT prove that repositories were
contacted. See upstream v0.16.2 src/operation.rs, src/engine.rs,
src/http/status.rs. Managed capture now requires nonempty RRDP/rsync
attempt metrics in both coherent status samples. This proves an update
was attempted, not that every remote repository was reachable; strict
validation, prior count and rejected-point gates still apply. Existing
schema-2 snapshots remain inspectable; do not treat older captures
as proof of a network-backed run without checking their raw status.

The controller logs startup progress on transitions and at most every
120s during an unchanged state; polls every 2s for the first 30s and
every 10s thereafter. It records unit counters every 300s, on readiness
timeout, and after export. At completion it prints the eight slowest
repository update durations and counts of failures, with hosts only.
This improves diagnostics, NOT validation wall time by itself.
Resource weights now use Nice=0, CPUWeight=100, IOWeight=100, to avoid
unnecessary local deprioritization. No hard memory cap is imposed.
Weights may have little effect absent contention or a supporting
scheduler. Retain one validation thread for the first comparison,
then consider two only after observing memory and repository timings.
Keep all network timeouts, strictness, TALs and health gates unchanged
until the actual slow repository evidence is examined. Do not mount
the cache as tmpfs or discard it.

Inspect the previous captured raw status before starting another run:
```bash
generation=$(jq -er .generation "$SNAP_ROOT/rpki-snapshots/current.json")
status="$SNAP_ROOT/rpki-snapshots/$generation/status.json"
jq '{lastUpdateDuration,rrdp_count:(.rrdp|length),rsync_count:(.rsync|length),
     slowest:([(.rrdp|to_entries[]|. + {protocol:"rrdp"}),
                (.rsync|to_entries[]|. + {protocol:"rsync"})]
               |map(select(.value.duration|type=="number"))
               |sort_by(.value.duration)|reverse|.[0:15]
               |map({protocol,repository:.key,status:.value.status,
                     duration:.value.duration}))}' "$status"
```

Preserve the accepted archive outside the active slot before updating
the checkout, since server source fingerprints changed. Benchmark
only managed capture first, with the same snapshot root and prior
counts, rather than rebuilding the DAT for every experiment. Do not
activate the old archive with the new Python sources. After the tuned
capture, verify the new snapshot and perform a fresh offline prepare
and activation/fallback if the provider data remains fresh. RPKI
retention is still pending; two snapshots used 221 MiB.

### P2.6f.5f.1 real optimized capture (2026-12-07, ed679f2)

272 host tests passed in 15.316s. One thread, normal systemd weights,
same timeouts: readiness 629s (previous 1464s), snapshot total 674s,
controller maximum RSS 39252 KiB, exit 0. Unit peak memory 1582747648 B,
swap peak 175505408 B, CPU 239358550000 ns, I/O read 5259800576 B,
write 549859328 B. Six HTTP 503 heartbeat lines, 74 unsuccessful
polls, 75 total. 116 RRDP repositories (9 failures), 9 rsync (7
failures). Two RRDP TCP connection failures ~30s each and four rsync
daemon connection failures ~10s each; same counts before and after.
Other failures were DNS, connection refused, no route, TLS or
dubious host. These do not establish the entire critical path;
cache changes and lower write volume confound the weight comparison.
Do not shorten timeouts or exclude repositories without evidence.
The semantic VRP digest changed; new DAT preparation is required.
The console manifest shows prior counts, not new counts; inspect
the current snapshot health to determine the new totals.
Next: optional controlled two-thread comparison with identical
strictness, timeouts, cache path and weights; restore one thread if
memory pressure or validation regressions worsen.

### P2.6f.5g explicit RPKI retention

```bash
python3 server/providers/rpki_snapshot.py prune --root "$SNAP_ROOT" --config "$TEST_BASE/config.yaml"
```

Dry-run by default; add --apply only after reviewing targets. Default
keep three newest generations plus the current generation, the prepared
archive's referenced generation, and any --protect-generation NAME
arguments (repeatable for archived evidence). Only expired snapshots
at least 48 hours old can be deleted. Options --keep-last (2..100)
and --min-age-hours (>=48) are explicit. Both global updater lock
and exclusive snapshot lock are held by the CLI. All generations are
verified using stored health and payload digests before deletion;
expired generations may be inspected for retention but not used for
candidate validation. Corrupt/missing references, unexpected entries,
symlinks, hard-linked payloads and active read leases reject cleanup.
No automatic retention or staging recovery is enabled. Incomplete
.capture-* or .pointer-* directories (including interruption residue)
block retention pending manual audit. An eligible generation is atomically renamed to a private .prune-generation-* quarantine before recursive deletion. If interrupted, normal prune refuses to continue; use --resume-prune for a dry-run, then --resume-prune --apply after reviewing the plan. Recovery checks the live store, current pointer, prepared archive and explicit pins, and rejects unsafe quarantine layouts. Remaining quarantine bytes are not included in payload_bytes. This does
not change current.json or touch the validator cache or public DAT.
A prepared archive is checked for layout and matching snapshot
manifest, not for successful activation with current source fingerprints.
Archive evidence outside the snapshot root is not discovered
automatically; preserve its generation explicitly if needed.

### P2.6f.5f.2 two-thread real capture (2026-12-07, bc1a42d)

277 local tests passed in 19.888s. Retention dry-run verified three
live generations (332 MiB on disk), protected all three, and selected
zero targets. The inspected one-thread generation contained 1043970
VRPs (804219 IPv4 + 239751 IPv6), bootstrap=false; all TALs passed,
LACNIC rejected 14 of 7247 points.

Two-thread capture completed in 446.58s, readiness 397s, four HTTP 503
heartbeats and 51 unavailable polls out of 52. Validator cgroup peak
1561079808 bytes, swap peak 245354496 bytes, CPU 251753520000 ns,
I/O reads 6060916736 bytes and writes 432783360 bytes. Controller
max RSS 39300 KiB. 116 RRDP repositories / 9 failures; 9 rsync / 7
failures, unchanged from prior run. Validator shutdown preceded import.
Generation b0cab311df1e45cea92dcdb0792c5aa3 committed, exit 0.
The manifest reports previous counts only; inspect the new generation
for actual health counts. System swap peaked at about 367 MiB in
vmstat and returned to 118 MiB after completion; memory PSI full
avg10=0 and IO PSI full avg10=0.02 in the final sample.

Readiness fell by 36.9% versus the optimized one-thread run (629s).
This is an observed comparison, not a controlled benchmark.
Recommended host profile: validation-threads=2, standard unit weights,
unchanged timeouts and strict validation. The normal pipeline reads
the host TOML; set two threads there after confirming no validator is
running. One thread remains the rollback profile. Do not rerun
network validation merely for a source-code change if the accepted
snapshot and provider generation are still fresh. Reprepare and
reaccept offline with the final code and existing verified evidence.

Retention interruption handling: an eligible generation is renamed
atomically within its store before deleting payloads. Normal prune
stops on quarantine residue. Explicit --resume-prune dry-run lists
resume_targets; --resume-prune --apply permits deleting those
quarantines and other eligible generations only after checking the
live store and references. Incomplete capture directories still
require separate manual audit. Actual age-eligible deletion has
not yet occurred on orchestrator; the new failure/recovery tests
use synthetic snapshots. Retention remains manual.
