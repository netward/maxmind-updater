# P2.7g.3b.4c.1 — durable public release leases

PR59 exact b3e1e56bc3165f69162874bdd5e94b2737730e22: host 466/466 in
67.186s, seven matching JSON and seven successful service logs. 2 discard,
3 rollback, 2 roll-forward, 7/7 <=30s. Emergency mean10.313 max10.823s;
module recovery mean46.511 max65.874ms. Service total1132.755s CPU1122.993s,
peak507M swap4.7M, minimum free12770.5MiB. Historical evidence
/root/mmu-routinator-test.DZQMZ4Ss/module-acceptance-b3e1e56b.
Accepted isolated. PR57 busy-lock max27.610s remains separate.

Typed registry coordination/release-leases.json under enrolled root only.
Explicit stable caller ID binds store/digest and exact immutable hashes.
Acquisition/release require fenced authority; no automatic expiry,
no PID-based removal. Atomic fixed preparation/replace/fsync. A dead
caller before rename has no acknowledged hold; after rename its hold
persists. Retry same ID is idempotent, incompatible rebind rejected.
Read-only planning validates registry and release bytes. Existing implicit
active/keep/pin protections and in-flight transaction guards remain.
Both module and GeoIP retention plans exclude leases; deletion/recovery
rechecks registry before mutating. Acquire and release clear prior grace before registry commit, so even a
lease acquired and released between retention observations starts a new
full grace period. Interruption during grace reset only delays deletion.
Shared holds independently protect.
No registry dependency in normal clean Emergency; only deletion recovery
consults registry. Private Candidate, provider and RPKI leases remain
separate and not migrated. No automatic cleanup of abandoned acknowledged
leases; explicit owner reconciliation required. No reader filesystem
security or production enrollment. Historical synthetic module fixture,
simulated 49h grace, real deletion and 3 real SIGKILL checkpoints.
