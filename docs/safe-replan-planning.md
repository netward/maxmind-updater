# Safe Replan — Planning (isolated)

P2.7g.3b.4d.2b.3a.1, after PR65 acceptance (506/506 CI and host,
7/7 real-data dispositions, 3/3 SIGKILL, independent archive audit).
PR65 evidence SHA256:
93b5702ebf2ff7684c35d08ab8e3d1c57ae7d4766cdd935a1707d1f47f32b60b.

## Contract

Explicitly select the original intent SHA256 and the independently trusted
disposition archive SHA256. Under the preparation lease, capture the complete
current publication token and require exact equality to the archived state.
Refuse any unresolved integrated intent, disposition scratch, generation
scratch, reserved replan intent, or lower-level transaction. Validate the
canonical archive and decoded original intent, the enrolled isolated root,
both immutable endpoints, prepared payloads, cache and seals with PR65
verification. Independently validate the explicitly selected input CSV,
converter, module source checksums and fingerprints. Recheck full state
and archive under publication lock before returning the proposal.

| Current endpoint | Proposed operations | Expected generation delta |
| --- | --- | --- |
| old-old | geoip, module | 2 |
| new-old | module | 1 |
| new-new | none (audit only) | 0 |

The delta is a prediction conditional on future successful fenced commits,
not an actual epoch advance. A proposal is not an executable intent or
authorization. It binds workspace, full state token, selected archive,
target payload digests, selected input paths and fingerprints, and cache
origin. Revalidation recomputes the whole proposal and compares canonical
bytes. Reject a changed generation early and recheck after validation.
Any state change since disposition requires explicit investigation.
Changed valid selected input fingerprints require fresh preparation;
invalid/corrupt or unverifiable data fail closed. Config/runtime/code
fingerprint drift can also cause refusal; no automatic migration.
Caller must own stable inputs for the duration of validation. No guarantee
against uncoordinated filesystem writers or changes after plan return.

## Real-data rehearsal

Clone a hash-selected accepted PR65 workspace into a new isolated
mmu-stale-disposition-replan-* directory. Preserve the PR65 source and
PR64 origin. Check exact full-file snapshots of all three workspaces before
and after planning and revalidation. Use the original cache identity
without rewriting path-bound metadata. Select the frozen PR65 input set
explicitly; this does not demonstrate current upstream freshness. The
current config must still match the sealed fingerprint. No network
acquisition, publication, render, DAT build, generation advance, or
promotion. Host acceptance uses three endpoint classes, exact report
SHA256 values from the accepted archive, and deterministic repeated plans.

## Deferred

Durable replan execution intent, crash recovery of new commits, authorization
and handling of later emergencies, live-source acquisition/freshness policy,
same-digest Module, cleanup of old stages, production installation and SLA.
Planning runtime is not Emergency SLA. No old intent is revived.
