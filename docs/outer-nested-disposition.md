# Nested Emergency and stale outer disposition (isolated)

P2.7g.3b.4d.2b.3c.2 extends the receipted Safe Replan of PR69.
Emergency still owns all lower recovery and does not consult the outer
intent. It fences before recovering the prepared GeoIP import or Module
transaction. The original Safe Replan resume must reject the stale
receipt even when rollback restores its exact payloads.

## Explicit disposition

This bounded archival API requires caller-selected SHA256 of the active
schema-2 receipt, full current publication token, original admitted
proposal, integrated intent and original disposition archive, and exact
frozen input paths. The caller holds preparation lease. It reconstructs
the admitted proposal, verifies the canonical receipt prefix and exact
receipt epoch, requires precisely two additional generation advances
(one unreceipted operation and one additional fence in the rehearsal),
and captures coherent current state with no lower journals. The current
endpoint must be either the last receipted endpoint or the result of
exactly the next operation; unrelated changes and changes to previously
completed operations fail closed. Verify original immutable endpoints,
current pin and protected baseline, actual prepared cache and sealed
module and selected inputs. Recheck exact state, receipt and source
archive under publication lock.

Archive the original bytes and observed state in a private canonical
disposed-outer-<receipt SHA256>.json record (exclusive scratch, fsync,
rename, directory fsync). Verify committed archive before removing the
active intent and fsyncing coordination directory. Exact archive already
committed with the same active intent is acceptable; conflicting archives
or any scratch are rejected. No generation advance or artifact write.
A two-fence gap is not proof of the identity of the fencing process;
classification is evidence-only, never authorization. The rehearsal
additionally proves actual SIGKILL and Emergency result.

The original integrated disposition still belongs to its original epoch.
Clearing a stale outer intent does not update that archive or authorize
its proposal. Old planning and execution remain rejected. Fresh
post-disposition planning, repeated recovery after interrupted archival,
scratch handling (including PR69 admission scratch and torn receipt),
boundary-only one-fence stale receipts and broader epoch gaps are not
covered here. No production wiring.

## Acceptance

Seven real SIGKILL cases on clones of the accepted PR66 old-old
fixture: GeoIP rollback, roll-forward, preparing; Module rollback,
roll-forward, preparing; and missing receipt after completed lower
GeoIP publication followed by Emergency. Verify exact recovery action,
post-Emergency generation and endpoint, unchanged receipt, stale resume
rejection without mutation, durable archival of exact bytes, no
publication changes during disposition, original archive unchanged,
old planning rejection, all source evidence unchanged. Preserve all
workspaces and archives. Test one-fence, pending lower, scratch, wrong
receipt hash, changed state and concurrent fence rejection. Measure
Emergency separately from archival and full service runtime. Production
contention SLA is not established by isolated measurements.
