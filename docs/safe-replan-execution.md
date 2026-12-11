# Safe Replan — Execution (isolated)

P2.7g.3b.4d.2b.3a.2 follows PR66 final acceptance: 521/521 CI and
host, 3/3 real-data planning cases, independent 17-file archive audit.
Archive SHA256:
af55a702ee82a57837c99c1449bdcb0ec0c432bcbee33d057f776757cbd74a50.

## Bounded contract

Explicit caller selection of proposal SHA256, intent SHA256, disposition
archive SHA256, selected input paths and cache identity. Require preparation
lease, revalidate the entire proposal with PR66 planner, then under publication
lock recheck state and archive before admitting a durable private
.safe-replan.json (stage, fsync, rename, fsync). No authority comes from
the historical intent or proposal alone. Existing SplitLocks.commit grants
separate scoped authority to each lower transaction after checking the exact
current full token and advancing generation.

| Start | Operations | Expected generation delta |
| --- | --- | --- |
| old-old | GeoIP then Module | +2 |
| new-old | Module | +1 |
| new-new | audit only | 0 |

Check provenance before each commit and final audit. GeoIP uses existing
sealed import and active baseline handoff, module uses existing transaction.
Verify immutable hot/cold pin, protected baseline, active payloads, unchanged
other endpoint, module coherence, independent cache and prepared inputs.
Final cleanup only under publication lock and exact final state, archive
and durable intent. Audit-only writes neither an intent nor a generation.
PR65 disposition archive remains byte-identical.

## Failure boundary

No automatic resume or cleanup of interrupted outer execution intent in
this PR. Failed admissions before intent write leave no new intent; torn
scratch or committed intent after interruption blocks new replan planning,
execution and old integrated writer begin/load. Existing lower journals
and Emergency remain authoritative and independent. A fence change before
or between commits or before finalization rejects stale execution. A
failure after a successful lower commit may leave a partially completed
cycle and pending outer intent, not an atomic two-artifact rollback.
Do not delete that intent manually or retry against a bumped epoch.
Actual outer/nested SIGKILL recovery, archive/disposition of new intent,
retry/idempotency and same-digest generalization remain separate work.
No production wiring, no promotion, no release deployment.

## Rehearsal

Use independently hash-selected PR66 reports. Clone their isolated
workspaces under a private mmu-stale-disposition-execution-* directory.
Generate a fresh proposal bound to the clone; compare to the accepted
planning proposal except for the workspace identity. Do not execute the
old proposal as authorization. Select frozen historical inputs from
PR65; verify original path-bound cache identity from PR64. Compare
snapshots of all three originals and clone's cache/inputs/module stage.
Audit-only verifies entire clone byte-identical. Use read-only original
workspaces, config and repository, PrivateNetwork, and legacy global
lock during host rehearsal. Current upstream freshness and production
SLA remain unverified. Execution time includes plan revalidation and
integrity checks and is not Emergency SLA.
