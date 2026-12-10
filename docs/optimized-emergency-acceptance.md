# P2.7g.3a.2 — optimized emergency acceptance

PR51 host regression 437/437; clean hot fallback 51.039 -> 27.397s
(A/B same initial/final bytes), parse 4 -> 2, read/hash unchanged.
Fresh active A->D 336.846 -> 74.416s, handoff 206.862 -> 7.061s,
repeat 98.546 -> 17.108s. First scope 24 calls/2 parses/22 hits,
repeat 8/1/7. Production and source unchanged. No pending journal,
handoff, deletion or lock wait in clean benchmark. P2.8 not final.

This follow-up changes acceptance scripts/tests only, not the validator
or writer. Run each of seven historical handoff checkpoints with
--via-fallback: emergency fallback calls startup itself, selects the
recovered A/A or C/C without another publication, verifies all previous
guard/idempotence/retry checks and reports recovery and retry parse
profiles. Scope starts after the killed child exits. This is recovery
latency, not B->C switching latency. Separately run emergency script
--case journal-rollback (killed B->A journal before commit, recover B
then fallback B->C) and --case retention-partial (killed deletion of A,
recover existing intent even with retention disabled, fallback B->C).
Both verify no new build or prune, final pin and public bytes, old cold
copy, unchanged cache/module, and repeat bytewise no-op. No new network
input and no requirement for live digest to match historical C. Run
one checkpoint per transient service, retain validated JSON per case,
no batch-wide global lock. Record actual measured latency even if >30s.
Prior 31 historical crash checkpoints remain on their exact revisions;
this focused renewed host gate covers changed scoped lifecycle paths,
not every possible crash or power loss. Production migration/lock wait
and sustained fallback SLA remain separate gates.
