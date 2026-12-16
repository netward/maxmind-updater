# Boundary and execution scratch disposition

P2.7g.3b.4d.2b.3c.3b extends PR71. The default two-fence disposition
contract and archive bytes remain unchanged. The caller must explicitly
select fence_gap=1 to archive a stale receipt one generation behind
a coherent current state. This is classification, not authorization.

If the full publication token apart from generation matches the last
receipt, validate its exact prefix and immutable endpoints (including
a fully completed receipt). Otherwise only the next unreceipted
operation may have advanced, with all earlier and unrelated endpoints
unchanged. Pending lower journals, wrong state/proposal/receipt/source
hashes, unsupported gaps and execution scratch remain refused by this API.
Archive reason records the selected gap; no new generation or payload write.

## Execution scratch disposition

A separate API requires the exact scratch SHA256, active receipt SHA256
(or explicit None for admission), current full state SHA256, proposal
SHA256, original integrated intent and archive SHA256 and selected
frozen input paths. It never renames execution scratch into active
writer intent.

* Abandoned admission: no active receipt, canonical initial scratch,
  empty prefix and exact initial state including generation.
* Uncommitted next receipt: both original records canonical, identical
  admitted proposal, exact next operation prefix, one-fence gap and
  current full state equal to the candidate scratch; prior endpoints
  and current immutable data/provenance independently validated.

The archive contains both original byte sequences (or null active),
the classification and observed full state. The private archive is
durably committed and verified before removing active receipt, then
execution scratch last, each with directory fsync. The execution
scratch remains a blocker across intermediate cleanup. Retry requires
the same selection and exact state. Exact archival preparation may
be committed; committed archive is never overwritten. Read-only retry
reconstructs from archived bytes; conflicting/malformed data and
later fences fail closed. No general historical lookup or arbitrary
scratch repair. "Torn receipt" refers to the complete staged next
receipt before rename, not arbitrary partially written JSON.

Admission abandonment does not invalidate a still-valid original
planning token; a later independently validated explicit proposal
is permissible, not a resumption or grant of authority. Other
one-fence stale plans remain rejected. No new planning authority
after stale disposition, no production wiring.

## Acceptance

Reuse four real SIGKILL cases from PR69 on newly cloned protected
PR66 old-old sources: missing receipt, Emergency at boundary,
admission scratch and uncommitted next receipt. Archive exact records,
preserve all other file hashes and publication token, verify read-only
repeat and archive identity. Synthetic tests additionally cover
all four scratch archival interruption boundaries, full completed
receipt after fence, unfenced receipt, malformed scratch, bad prefix,
changed epoch, wrong active hash, clone harness and CLI.
Host matrix is gated by Retention III; do not lower the 10 GiB guard.
