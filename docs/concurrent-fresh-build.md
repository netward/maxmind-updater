# P2.7g.3b.2 — concurrent fresh build

PR53 host PASS exact b733661: 447/447 (49.152s); fallback including
publication lock 27.412s, lock wait 74.585us, internal 27.406s,
generation 0->1->2, stale rejection and replan successful, peak244.5M,
swap0. Independent JSON and log match console. Preparation was idle.

This rehearsal uses real installed local CSVs and converter; no prepared
cache copied. Historical A/B/C provides A pin and B active surrogate.
Historical C moved to private seed dirs to ensure absent new hot/cold
copies even if the current live digest equals C. Child holds prepare
lock and actually executes independent cache MISS. At invalidated
checkpoint it signals parent without waiting; parent executes emergency
fallback B->A and measures wall-clock interval, lock wait and observed
child CPU tick delta (includes waited subprocess CPU, not instantaneous
CPU accounting). Positive intersection of build/fallback intervals and
positive CPU delta required. No synthetic sleeps or forced suspension in
host path. A fast build with no measured overlap rejects the test, not
the fallback. Build must match current live digest and current input
fingerprint. Stale token refused without altering public/cold/cache
files, replan and verified cache HIT under same preparation lease, then
A->new handoff. Final audit checks old/new, cache, module, surrogate and
source/evidence unchanged. Tests mock generation/converter only.

Functional PASS independent of <=30s latency. No real concurrent
production job: outer legacy lock protects source evidence, mount read
only, no network. Commit revalidates input fingerprint under publication
lock; future immutable preparation contract must shorten this. No
production migration, actual provider promotion, or claim of sustained
SLA. One run cannot establish tail latency. Test default CPU scheduling
first, then consider scheduler priority and parser profiling if needed.
