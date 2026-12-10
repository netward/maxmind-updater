# P2.7g.3a.1 — scoped DAT parse reuse and measurement

PR50 host accepted at 39f39f1: 430/430, fresh active A -> current D,
build 53.389s, handoff 206.862s, first refresh 336.846s, repeat 98.546s
(cache hit 1.217s), source/evidence unchanged.

Reuse only the pure protobuf parse result of actual bytes read on each
inspect_dat call. SHA-256 key computed from the exact bytes that would
be parsed; no trusting paths, timestamps, manifest digest or a persistent
verified flag. Bounded eight-entry in-memory cache, copied results, only
successful parses cached. Report, config, previous manifest regression,
manifest/checksum/path and transaction checks run every time. Default
unscoped production callers still parse every invocation. Explicit
scope on isolated lifecycle startup/refresh/fallback/audit and handoff/
recover; nested calls share scope, exception resets, PID change denies
inherited trust. No cross-process or cross-operation cache. Assumes
exclusive synchronous writers as existing rehearsals do.

Control mode disables reuse but records same read/hash and parse timing.
Historical fallback benchmark uses two independent byte-identical
fixtures, compares final file contents and checks parse-call counts.
Fresh active refresh also reports separate first/repeat parse counters.
No latency guarantee: benchmark excludes lock wait and pending handoff
recovery. Re-run crash acceptance on changed code before production
migration; prior 31 checkpoints refer to their accepted revisions.
No changes to transaction commit points, installed writer, timers or
candidate eligibility. No real promotion.
