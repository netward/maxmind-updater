# P2.7g.3b.4b — durable module publication

PR58 e3e70adb9da7abcdfe5ac99789b8508e50061fc2: host 462/462 in
63.083s, 13/13 denied entrypoints, bare lock and stale token rejected,
commit9.323s, import2.810ms, emergency8.611s (no-op), generation2/3/4,
zero retention deletions, module/cache/old baseline unchanged. Systemd
171.606s CPU169.525s memory447.9M swap0. Evidence authority-acceptance-coRwtF.
P2.7g.3b.4a accepted isolated. PR57 busy-lock SLA remains 27.610s worst.

Module transaction on enrolled isolated root only. Caller prepares nonempty
bytes before commit, no network/render in lock. Import complete immutable
release via fixed private scratch and rename/fsync, never replace existing
digest directory. Intent binds generation and exact immutable hashes for
both endpoints. Fixed apply scratch with fsync, atomic replacement of
module.txt, checksum, module-latest.json last. Pointer hash selects old or
new during recovery; validate both immutable releases and every flat
endpoint before mutation. Scratch before intent discarded only with
coherent current publication. Complete imported uncommitted immutable may
remain for later retention, never deleted by recovery. No auto resumption.
Emergency first resolves module, then prepared/GeoIP; reject overlapping
transactions. Capture and guarded writers reject pending module state.
Seven actual SIGKILL checkpoints, extra corruption and interrupted
recovery unit tests; same-content no-op and stale token test. Host uses
synthetic appended comment on historical module, not new source provenance
or production render. No combined GeoIP/module atomic reader view or
arbitrary power-loss claim. Module bytes and metadata may be transiently
mixed until recovery; compatible clients verify hashes. No deployment,
public Candidate promotion, general leases or sustained SLA claim.
