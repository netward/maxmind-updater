# P2.7g.3b.3c — prepared commit contention and recovery profiling

PR56 host 456/456 in 54.304s, seven matching JSON records, functional
7/7 PASS, SLA 6/7. Emergency seconds 15.292,13.952,14.515,14.148,
29.099,31.626,27.332. Mean20.852; latest exceeded30 by1.626s.
Latest inner fallback1.101s, lock wait46.4us, remaining30.525s.
Six systemd logs supplied, handoff-complete log missing. Historical
evidence /root/mmu-concurrent-build-55ey1095. No production authorization.

All packed 4/16 byte sequences are valid IPv4/IPv6 representations.
Remove redundant ipaddress object construction per CIDR; keep address
length, missing fields, prefix range, wire parsing, tags, all report and
manifest checks, hashes, and regression policy. Test packed addresses
and malformed lengths/prefixes. No persistent trust or skipped reads.
Emergency reports fence, prepared recovery, fallback and scoped parse
statistics separately. Profile values are deltas if nested in an outer
scope; contention host emergency starts with its own cold scope.

Three actual process contention cases: successful writer, killed before
latest, killed after latest. Child warms its own verified DAT scope
outside publication lock using historical prepared cache. At durable
import intent the child waits for the emergency caller to demonstrate
a real failed nonblocking flock; callback releases child immediately.
No artificial hold duration. Emergency measures wait through result.
No builder or prune. Before commit rollback returns stage; after commit
roll-forward. Successful writer case is no-op fallback to committed pin.
These are prepared active-MaxMind cases, not a surrogate switch under
another writer. No general fairness or arbitrary contention bound.
SLA recorded separately from functional pass; a failed SLA is retained,
not discarded. Repeat PR56 three slow checkpoints (journal-version,
journal-latest, handoff-complete) and all three contention cases on host.
No fresh-input provenance claim, production migration or release promotion.
