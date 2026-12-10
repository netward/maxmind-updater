# P2.7g.3b.4c.2 — private lease contract

PR60 accepted exact 31c0c1406e3b8dd924a2fe95c45a25f878008b98:
push 471/471 12.069s, PR 471/471 22.827s, host 471/471 64.540s.
Three SIGKILL checkpoints, three actual deletions, 49h simulated grace,
all public/pin/module/cold/cache invariants. Emergency 10.277s,
deletion recovery 11.214s, both no-op GeoIP, runtime 280.146s
CPU279.174s memory366M swap0 min disk12603.4MiB. Evidence
/root/mmu-routinator-test.DZQMZ4Ss/leases-acceptance-ivUk8u.
PR57 busy public lock worst27.610s still separate.

One common private flock helper preserves .sync.lock, .snapshot.lock
and .candidate.lock names, scope and nonblocking behavior. Validate
regular inode/owner/link count/write permissions, canonical directory,
NOFOLLOW/CLOEXEC/NONBLOCK, compare inode after acquisition. Private
provider mutating retention requires an exclusive helper scope in the
calling process/thread. RPKI prune/capture already lock internally.
Candidate builder and retention use same run-local lock; managed
candidate additionally holds shared lock and validates the bundle while
yielded to consumers. Cache selection and private release writer still
rely on the existing outer updater lock. No lock file deletion except
candidate removal under existing retention protocol. Fork with inherited
private descriptor unsupported; CLOEXEC protects exec, not fork.
No common physical registry with public durable holds. Public emergency
does not acquire private locks. Existing private generation freshness,
archive provenance, snapshot pruning and licensing gates unchanged.
Install lists include new helper and previously introduced server
authority/lease dependencies, no installation executed. Host rehearsal
uses synthetic private payloads, real subprocess contention/SIGKILL and
actual provider/candidate deletion; RPKI tests lock exclusion only,
not real VRP deletion. Existing historical public fixture no-op emergency.
No full production migration, general private durable named leases,
real RPKI deletion, or sustained SLA claim.
