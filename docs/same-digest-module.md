# Same-digest Module (isolated)

P2.7g.3b.4d.2b.3b follows PR67 final isolated acceptance:
534/534 CI and host, three real-data execution cases, independent archive
SHA256 234fd727ef211a0cf87697f9f2a226593300027f5b4a4ec29f05b564a8ddb8c2.

## Contract

An integrated intent may target a distinct GeoIP and an identical Module
digest. The full original module snapshot must remain unchanged, not only
the module.txt SHA256. Revalidate selected inputs and sealed bytes. The
existing GeoIP fenced commit advances G to G+1; no module publish call or
fence is required for a same-digest module. The durable completion proof
is exact new pin, immutable GeoIP files, unchanged full Module snapshot
and G+1; audit and remove intent only under exact current state.
A restart at before-geo or after-geo (including module-noop-verified)
can finish; G+2 is never considered a same-digest completion.
Distinct-module behavior and intent schema remain backward compatible.

For stale same-digest intent, verify original immutable endpoints,
coherent full unchanged Module snapshot and provenance, and classify:

| Current endpoint | Minimum epoch | Safe replan |
| --- | --- | --- |
| old-same | G+1 | GeoIP only |
| new-same | G+2 | Audit only |

These are sufficient non-resumability conditions within cooperating
writer contract, not evidence of a particular Emergency. Valid resumable
epochs are rejected. Archive exact original intent before cleanup with
existing PR65 transaction. New plan and explicit execution use current
token, never the old epoch. Audit-only consumes no epoch.

## Rehearsal

Use a hash-selected accepted PR66 old-old report and clone the isolated
workspace. Explicitly publish prepared Module once as fixture setup, to
create an active same-digest Module before the integrated cycle starts.
Report this setup generation separately; it is not a same-digest commit.
Freeze the complete public Module snapshot after setup and compare after
normal execution, actual SIGKILL before/after GeoIP and after no-op
verification, and actual Emergency following boundary SIGKILL.
Emergency invalidates the stale cycle; demonstrate disposition and
fresh replan for both old-same and new-same. Preserve original PR64/65/66
workspaces, previous disposition archive, cache metadata, inputs and
module stage. Use verified historical cache identity in clone audit.
No DAT rebuild or Module render, no promotion, no production changes.

Host tests select frozen historical inputs; not a current upstream
freshness proof. Same-digest GeoIP itself, nested same-digest crash matrix,
recovery of interrupted Safe Replan outer execution intent, repeated
Emergency and production installation/SLA remain separate. Only actual
Emergency elapsed_seconds is compared to the 30s SLA.
