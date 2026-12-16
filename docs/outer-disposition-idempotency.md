# Outer disposition archival idempotency

P2.7g.3b.4d.2b.3c.3a extends the PR70 two-fence archival contract.
The canonical schema-1 archive format and classification are unchanged.
The five explicit selection hashes, full original proposal reconstruction,
current coherent publication state and frozen provenance are still required.

## Allowed on-disk combinations

| Active receipt | Selected archive scratch | Committed archive | Action |
| --- | --- | --- | --- |
| present | absent | absent | First archival |
| present | exact expected bytes | absent | Rename verified scratch and fsync directory |
| present | absent | exact expected bytes | Verify archive, remove active receipt and fsync |
| absent | absent | exact expected bytes | Revalidate and return identical result without writes |

Every other combination fails closed. A staged archive is never accepted
without its original active receipt. Partial or conflicting bytes,
unrelated disposition scratch and any execution scratch are retained,
not repaired or silently deleted. Never replace a committed archive.
All selected records and the full current state are reread under the
publication lock after provenance verification. Retry after another
fence fails, including archive-only retry. No generation advance or
publication, and no new authority. Archive-only retry is a bounded
same-state verification, not general historical lookup.

## Acceptance

Reuse the PR70 nested recovery harness with a fresh process for archival.
Three cases: GeoIP rollback then SIGKILL after archive preparation;
Module rollback then SIGKILL after archive commit; Module roll-forward
then SIGKILL after active intent removal. Each case proves two actual
SIGKILL exits, correct lower Emergency, and exact interrupted file set.
Retry preserves the archived bytes, device, inode and mtime; third call
returns the same result and leaves the full workspace content and
publication state unchanged. Verify protected original sources and
reject the original proposal after final archival. Negative tests cover
partial scratch, archive/scratch conflict, unrelated scratch, later
fence, corrupt archive and scratch without active receipt.

This supersedes only PR70's restriction on retrying its own archival
scratch and archive-only state. It does not adopt an uncommitted outer
execution receipt, handle admission scratch or torn execution receipt,
or extend the two-fence classification to one-fence cases. Those
boundary dispositions and fresh post-disposition planning remain
explicit follow-up contracts. No production wiring. The three
representative real-data cases keep disk use bounded; the 10 GiB
admission guard is not reduced.
