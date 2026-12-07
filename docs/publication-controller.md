# P2.7 — Public publication controller (design and read-only preflight)

Status: proposal, not production activation. Public distribution stays MaxMind-only.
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
