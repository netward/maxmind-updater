# Integrated nested recovery — isolated acceptance

PR63 boundary recovery host acceptance, exact revision
1cbe973ecd1f824e26e14325abb9e0e8edf9f6f9: 483/483 regression (67.794s)
and four scenarios passed. Initial fallback 12.865/13.441/12.261/13.358s;
emergency invalidation 9.614s. after-module systemd journal confirms success;
its JSON still needs final evidence filename normalization. No production SLA
claim or production deployment.

## Scope of this increment (P2.7g.3b.4d.2b.1)

Forward namespaced checkpoints from the integrated cycle into the existing
GeoIP prepared import / handoff and module transactions. Kill the child at
a real nested checkpoint. The parent must observe exactly one unresolved
lower transaction and the fenced epoch, then call the existing emergency
controller, not the integrated writer, to resolve it. Require the exact
lower recovery action, expected old/new pin and module, coherent endpoints,
clean lower journals, one new fence, unchanged sealed module and build
cache. Reject stale integrated intent and verify public/cold bytes and
generation do not change during rejection. The cycle intent is preserved.

| checkpoint | lower recovery | GeoIP | module | epoch after emergency |
|---|---|---|---|---|
| geo:import-preparing | discard-preparing | old | old | 4 |
| geo:hot-imported | rollback | old | old | 4 |
| geo:cold-imported | rollback | old | old | 4 |
| geo:handoff-intent | rollback | old | old | 4 |
| geo:publication-committed | roll-forward | new | old | 4 |
| module:intent-preparing | discard-preparing | new | old | 5 |
| module:module.txt | rollback | new | old | 5 |
| module:module-latest.json | roll-forward | new | new | 5 |

Synthetic DAT tests exercise real transaction code and SIGKILL. Host
representative checks use the same rehearsal with --crash-point and
--emergency-after-crash, unchanged verified source bundle, PrivateNetwork
and read-only production inputs. Measure fallback and emergency separately.
No SLA guarantee for arbitrary nested recovery; measure before accepting.

## Not implemented here

No stale-intent disposal, same-digest module, scratch handling for the outer
intent, automatic resumption/replan after nested recovery, repeated kill
during recovery, or joint atomic publication. No new recovery authority.
Never reinterpret a bumped generation as consent to resume old work.
This PR does not modify production or permit candidate promotion.
