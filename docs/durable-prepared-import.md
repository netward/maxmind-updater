# P2.7g.3b.3b — durable prepared import / in-flight lease

PR54 host 450/450 56.735s; PR55 453/453 64.790s, host prepared PASS.
Snapshot1.699s build54.999s staging0.719s commit7.543s (4.48x)
rename/fsync0.002062s. 26/29 DAT reuse hits. Fallback16.437s warmed
same process, not independent SLA. Peak555.4M swap0.
Evidence /root/mmu-concurrent-build-55ey1095.

Prepared import intent under coordination acts as durable in-flight lease:
write/fsync PREP then rename/fsync intent before first imported directory.
Record binds generation, old pin, old flat snapshot, module and seal.
Capture/commit reject pending import. Retention.run rejects either marker
before pruning. Emergency fences then recovers under publication only.
Validate both copy locations, exact hashes, read-only files, old pin and
module before mutation; nested handoff must match the intent. Before
latest commit rollback by renaming imported directories back to stage.
After commit retain both new copies and reconcile pin via existing handoff.
Never resume uncommitted publication from recovery. Idempotent rollback,
no physical deletion. PREP alone is discardable only with coherent old
endpoint and both copies staged. Retry requires fresh token and caller
provenance checks; host retry uses accepted historical bytes, not fresh
CSV proof. No source fingerprint read by emergency.

Seven actual kill checkpoints, one service per point; additional synthetic
tests corrupt a copy and kill recovery after rollback rename. No general
lease registry, abandoned pre-seal stage cleanup, direct legacy writer
enforcement or production migration. Cooperative locks required; all
paths private. No claim of arbitrary power-loss or lock-contention SLA.
