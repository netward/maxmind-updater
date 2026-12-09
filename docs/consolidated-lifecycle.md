# P2.7g.1 — consolidated isolated lifecycle and production integration gate

## Implemented

One exclusively owned private publication, historical MaxMind fixtures A/B/C,
and one new independent workspace. Recover a real killed PENDING publication
before refresh; real build C, rotate A->C while B is selected, then verify
a cache hit and retained B. Start a real transactional deletion of A after
simulated 49h, kill mid-unlink; explicit fallback first reconciles only the
pending deletion (even if policy is disabled), then selects C. No builder
or new retention pass on fallback. Final audit validates current input
fingerprint, pinned hot/cold, flat endpoints, no journal or quarantine,
old cold preservation and unchanged source/module/cache. Startup refuses
simultaneous publication and deletion transactions. Synthetic tests cover
orchestration; host uses real data, converter and process kills.

## Audit of production boundaries (not a deployment)

* server/bin/update-all.sh still takes the single global lock, downloads,
  extracts, runs public build_cache.py, generate_module.py and legacy
  release_retention.py, then optionally managed_candidate.py. New
  lifecycle is not invoked by this script. Do not add a second public writer.
* Controller eligibility in rehearsal is an injected bool on a historical
  MaxMind surrogate, not evidence, RPKI health or redistribution authorization.
  The private staged provider path remains separate. Real promotion blocked.
* Private roots and stores are required; publishing to installed roots is
  intentionally rejected. Move/refactor shared verified primitives into
  installed modules and design explicit deployment/migration before enabling.
* Changed digest while MaxMind active is not yet supported transactionally.
  Need durable handoff coordinating public journal and pin; no temporary
  activation of a surrogate as a workaround.
* GeoIP transaction does not include module publication. Need separate
  module consistency contract, migration and cold store retention.
* Global lock held through downloads/build/private cycle/retention; isolated
  fallback bypasses build calls but still does not solve lock wait. Define
  immutable input snapshots, short publication lock, writer ordering and
  lock-inclusive latency tests before claiming <=30s.
* Process-kill tests are not arbitrary power-loss proof; active converter
  lifetime, arbitrary interruption, real natural timers/RPKI deletion,
  operational failure injection, disk budgeting and E2E production acceptance
  remain gates. Unknown/corrupt states fail closed.

No modification to update-all.sh, production, timers, Nginx or default
retention mode. Host requires historical PR43 C still equal to current
MaxMind DAT; mismatch aborts without using a new unreviewed fixture.
