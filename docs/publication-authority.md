# P2.7g.3b.4a — opt-in publication authority guard

PR57 host exact 2f55ac535636a97388cb62873f4f95140996280a:
458/458 tests 58.569s. Six matching JSON records, all six systemd
services successful, 6/6 functional and <=30s. Recovery latest23.234,
version22.413, handoff21.255; busy commit18.614, rollback27.325,
roll-forward27.610. Max wait8.664s, worst slack2.390s. Historical
fixture, not general production SLA. Evidence directory
/root/mmu-routinator-test.DZQMZ4Ss/prepared-contention-2f55ac53.

Explicit enrollment on isolated root only under prepare -> publication
locks and generation fence; durable owner-private marker. Updated APIs
check marker regardless of config aliases. Legacy GeoIP publisher,
module publisher, legacy switch, and build cache writing to enrolled
root are denied even inside authorized scope. Independent workspace
and existing private Candidate channel remain unmarked and unaffected.
Coordinator commit/emergency establish process/thread/root/generation
scoped authorization after fence. Journal, pin, rotation, handoff,
prepared import, retention entrypoints require authority. Retention
must use transactional protected mode. Marker malformed or symlink
fails closed. No ordinary removal API. A partial enrollment is not
automatically repaired. Direct root writes, old installed code, arbitrary
low-level calls, deletion of marker, uncoordinated processes are outside
this cooperative guard; not a filesystem security boundary. Do not deploy.
No new module transaction or private Candidate promotion. Next stages:
module durable writer, unified lease policy and private/public boundary,
inventory and migration of all entrypoints and deployment protections.
