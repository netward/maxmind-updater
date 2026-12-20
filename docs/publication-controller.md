# P2.7 — Public publication controller (design and read-only preflight)

For the opt-in implementation, recovery and release gates, see
[coordinated MaxMind publication](publication-writer.md). The design
and rehearsal results below remain historical context.

Public distribution stays MaxMind-only.
The private candidate remains under the private root and must not be copied or linked
into the Nginx tree. Redistribution rights are a separate blocking gate. The audit
does not authorize promotion, check evidence freshness, parse archive contents, or
re-run semantic coverage. It checks bytes and completed-cycle linkage using existing
publication verification, under the global lock. A public baseline newer than the
private pin is a normal intermediate state and must be reported, not interpreted
as a failed build or permission to promote. Run from the exact checkout:
`python3 scripts/audit-publication.py`. No installation needed, no server Python
fingerprint changes.

## Findings on 4accf149

- update-all invokes build_cache; a cache miss runs the MaxMind builder which
  publishes directly to the configured public output. Switching only latest.json
  or copying a Candidate is therefore not a durable publication mode.
- release_retention protects active and newest releases; there is no dedicated
  public fallback pin. Private baseline-pin is not itself a public retention pin.
- Legacy flat files cannot form an atomic pair across two HTTP requests. Manifest
  clients read an immutable release selected by latest.json.
- PR #9 targets an older base, stages file replacements and handles caught
  exceptions, but does not implement a durable crash journal, a mode selector,
  or persistent protection for the fallback baseline. Reuse its ideas only
  after review against current code.
- GeoIP and Shadowrocket module must remain separate artifacts. Changing GeoIP
  must not change module publication or its cache.

## Proposed acceptance sequence

1. Read-only preflight; verify public GeoIP/module, private active DAT and pin,
   archive digest and cycle state. Do not treat this as freshness/semantic proof.
2. Isolated MaxMind-only rollback primitive: verified immutable target, durable
   intent journal, manifest-last commit, recovery after interruption, retained
   active/fallback/previous hashes, and no new licensed data in public fixtures.
3. Decouple building the current MaxMind baseline from choosing active public
   release. Explicit policy default MaxMind, independent baseline pin, no
   implicit candidate promotion. Integrate with cache and retention.
4. Isolated promotion policy: strict evidence provenance/freshness, current
   input compatibility, address coverage, exact selected digest and explicit
   authorization. No live promotion until redistribution clearance.
5. Fault injection at each commit/recovery boundary, concurrent writer rejection,
   normal daily build while candidate selected, hash/size mismatch, stale evidence,
   retained rollback target, module unchanged, idempotent retry.
6. Measure real fallback to a distinct verified baseline with network disabled.
   Server publication target <=30s is independent of client polling/restarts.
7. Host acceptance on isolated output only; production cutover requires separate
   operator approval and redistribution clearance.

Do not alter existing schedules, builder fingerprints, Nginx or production data
at this stage. Recovery/rollback and public promotion are deliberately separate
from the RPKI retention deployment.


## P2.7b — isolated immutable rollback rehearsal

The checkout-only script `scripts/rehearse_public_rollback.py --target <64-character SHA256>`
takes the nonblocking global lock, reads the installed config and verifies the
active public GeoIP/module plus two distinct existing public GeoIP releases.
It validates their DAT structure, required tags, report and manifest counts,
payload size and SHA256. Use only a known MaxMind-only historical public
release; selecting a digest does not prove its license or origin. It creates a
new root-only workspace under /root, copies only those two immutable releases,
the active module and flat endpoints, switches the copy to the chosen older
release, then returns to the starting release. It verifies source bytes and
module are unchanged, records both elapsed times, and leaves the isolated
workspace for inspection. No production switch command, installer change,
provider download or builder invocation. Do not copy the candidate into the
public tree. Run under a transient systemd unit with PrivateNetwork=yes for
host acceptance. The global lock is acquired by the script, not the caller.

Each switch stages all replacement and recovery files, replaces legacy
endpoints, commits latest.json last, and verifies output. Caught exceptions
(including KeyboardInterrupt) restore already-replaced endpoints. A failed
restoration leaves the staging directory intact. Tests inject failures before
each of the five replacements and at post-validation. This is not a durable
crash-recovery mechanism: SIGKILL/power loss can leave a partial flat switch.
The next stage must introduce persistent intent, recovery, coordination with
daily writers, and retention pins before any live switching. No assertion
that these elapsed times satisfy P2.8, and no client propagation measurement.


## P2.7c — isolated durable intent and crash recovery

Checkout-only `scripts/rehearse_public_crash.py --target <historical-public-sha>`
reuses the read-only source copy and the global lock from P2.7b. It creates a new
private workspace and kills only its own forked child at two explicit
checkpoints (version.json, latest.json). The parent verifies recovery and a
second idempotent recovery, completes the round trip, and leaves JSON evidence.
The reported switch durations include fault injection, recovery and retry;
the separate recovery_seconds measure recovery alone. No production switch
command is exposed.

Before changing any endpoint, stage both old and new bytes with SHA256 records
under .publication-preparing, fsync files and directory, rename to
.publication-txn, fsync publication directory. The old backup may be absent.
Verify all snapshots, digest linkage, version and manifest, and require every
live endpoint to match a known old/new value. Apply copies from retained
snapshots with latest.json last, fsync after replacement; do not consume
snapshots. After interruption, the observed latest.json selects old (rollback)
or new (roll-forward); verify the selected channel then retire the journal by
rename to .publication-done before deleting it. If killed during recovery, retry
using the same snapshots. Corrupt or unknown state fails closed. Leftover
preparing/done directories are deliberately blocked for inspection, not removed
automatically. A partial scratch copy inside the pending journal is discarded
only after validating the other journal records.

Tests use actual SIGKILL at each durable intent/endpoint boundary and during
recovery, corrupt journal, unknown live bytes, absent backup, pending-state
rejection and abandoned preparation/cleanup. Scope is trusted root-owned
isolated copies, not adversarial root modification, power-loss certification,
full atomicity for legacy HTTP clients or production writer/retention
coordination. Production ACL preservation, boot recovery integration, cleanup
recovery and independent pinned baseline remain future work.


## P2.7d — independent baseline store rehearsal

Run `python3 scripts/rehearse_baseline_store.py --target <known historical public MaxMind SHA256>`
in a checkout under PrivateNetwork=yes. Global lock and fresh root-only workspace.
The active public MaxMind release is copied to a sibling baseline-store/releases
directory. All four immutable files are independently hashed, validated, synced
and installed before baseline-pin.json is atomically replaced. An identical
pin is a no-op; a failed pointer write leaves the previous pin. Existing
immutable bytes must match. This does not authenticate origin: the rehearsal
depends on the known MaxMind-only source channel, never a Candidate.

Switch the isolated public copy to the distinct historical MaxMind release.
Use real release_retention.run with keep_last=1, min_age_hours=48 and supplied
test clock advanced 49 hours, only inside the isolated copy. The public copy
of the pinned release must actually be deleted, while the independent pin and
all four files survive. Reimport the pinned release and use the durable journal
to switch back. Verify the source channel and module unchanged. Report
import_and_switch_seconds separately; this includes reimport/validation and
is not a guaranteed production latency. No host clock or live policy changes,
no Candidate exposure. No production integration yet. Baseline storage
retention, abandoned staging cleanup and provenance from the daily builder
must be designed before deployment; arbitrary active public releases must
not be automatically treated as MaxMind once promotion is implemented.


## P2.7e — isolated publication mode policy rehearsal

Run `python3 scripts/rehearse_publication_mode.py --target <known historical public MaxMind SHA256>`
under PrivateNetwork=yes from a checkout. Only a fresh private copy of two
public MaxMind releases is used. The older release is a Candidate *surrogate*;
the boolean eligibility gate is injected test input, not a production freshness,
provenance, semantic or redistribution authorization. The fixture carries the
exact four immutable file hashes; all reports retain promotion_authorized=false.

The default mode is maxmind. Strict candidate rejects an ineligible fixture,
auto chooses candidate when explicitly eligible and MaxMind otherwise. Unknown
modes, corrupted bytes, pending journals, missing hot baseline, or transaction
errors fail closed; auto never catches a transaction error and retries another
switch. The hot baseline must already exist and match the independent pin; cold
reimport is a separate recovery path. Policy planning does not write. Apply
uses the durable journal, and derives the current release from latest.json,
not a separate mode pointer. The rehearsal checks default mode and strict
denial, activates the eligible surrogate, revokes eligibility and returns to
MaxMind with auto, leaving real source and module unchanged. Controller plan,
switch and full elapsed timings are separate from enclosing rehearsal timing.

PR #38 host cold reimport + switch took 48.409s, exceeding 30s. A hot fallback
copy protected by production retention is therefore required; cold recovery
remains independent. No timing guarantee yet. This step does NOT persist
production desired mode, alter the builder/cache/retention, implement real
evidence eligibility, or install production commands. All those gates are
required before production publication; licensing clearance remains separate.
