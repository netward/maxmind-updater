# Stale integrated intent disposition (isolated)

P2.7g.3b.4d.2b.2 follows PR64 (491/491 CI and host, 8/8 nested cases,
16/16 fallback/emergency measurements <=30s; max emergency 23.674s).
The host retained all 15 concurrent-build workspaces after explicit evidence
retention removed 55 unrelated old workspaces; 16 GiB free, 73% used.

## Contract

The caller explicitly selects the SHA256 of the current original intent
and holds the preparation lease. Verify the current coherent enrolled
isolated publication, original immutable old endpoints, prepared seal,
immutable current endpoint, exact token hashes, snapshot input fingerprint,
cache and sealed module. No dependency on today's live CSV bytes.
Original intent must be canonical, owner-private, regular, unlinked to other
inodes, and byte-identical to the selected hash. Lower journals must be clear.

Supported stale states (G is original token generation):

| Current GeoIP / module | minimum epoch |
| --- | --- |
| old / old | G+2 |
| new / old | G+2 |
| new / new | G+3 |

These are sufficient conditions for non-resumability in this cooperative
writer contract, not proof of a particular emergency invocation. Reject
resumable, ambiguous or unknown endpoints. The archive reason describes
observed stale generation/endpoints, not an inferred event.

Validate under preparation lease, recheck state under publication lock,
then fsync a private archive of exact original bytes (hex), SHA256, current
state and classification. Rename scratch to committed archive and fsync
directory before unlinking original; verify exact archive before removal.
Never advance generation, invoke a writer, mutate public data or prepared
payloads, or grant promotion. Retrying the same SHA in the same coherent
state is idempotent. Torn archive scratch may be discarded only with
matching validated active intent and no committed archive. A conflicting
archive, changed generation/state or unresolved outer scratch fails closed.
No automatic handling of stale prepared payloads or new cycle admission.

## Acceptance

Use real SIGKILL tests on synthetic DAT inputs, including crash after
archive preparing, archive commit and intent removal. Reject live/resumable
intent, wrong hash, lower pending transaction, corrupt original/archive and
mutated published module.

Host rehearsal reads accepted PR64 JSON and clones its canonical private
workspace to a fresh mmu-stale-disposition-* sibling, preserving original
evidence. Compare before/after hashes of public stores, prepared inputs,
cache, GeoIP stage and module stage. Verify the exact archived original and
repeat operation. The host report supplies the initial selected hash from
the source workspace; PR64 JSON did not independently seal that intent hash.
The independent cache fingerprint binds its absolute output path. For a clone,
recompute the original fingerprint with the original canonical cache path but
hash the clone's actual outputs and copied inputs. Do not rewrite cache metadata
or treat the copied cache as a new independently authorized cache.
No production writes, no network acquisition and no new DAT build.
Use PrivateNetwork, read-only production and original evidence; config
must still match the prepared fingerprint. Runtime is not emergency SLA:
disposition is a separate explicit maintenance operation.

## Limits

Cooperating processes only. No disposition of ambiguous endpoints, torn
outer intent, unrelated generation changes during archive retry, same-digest
module, automatic replan, or installed production integration. Evidence
archive is not a full workspace backup. The prepared files remain leased
to the explicit maintenance/replan workflow; do not claim readiness for
a fresh integrated cycle until the separate replan/cleanup contract is
implemented.
