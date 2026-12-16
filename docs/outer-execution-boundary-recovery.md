# Outer execution boundary recovery (isolated)

P2.7g.3b.4d.2b.3c.1 builds on PR68 final acceptance.
The old schema-1 outer intent deliberately cannot resume. New admission
persists schema 2 with the exact canonical proposal and SHA256, empty
completed prefix, and full initial publication state. An existing intent
still blocks fresh planning, execution and integrated writer admission.

## Receipt protocol

1. Explicit fresh selection and full planning validation as before.
2. Persist admission intent by exclusive private scratch, file fsync,
   atomic rename, directory fsync, under prepare and publication locks.
3. For each required operation, verify frozen input/cache/module provenance,
   invoke the existing fenced lower transaction, capture its complete state,
   check the operation's expected endpoint and exact generation increment.
4. While still under the same publication lock, durably replace intent
   with the new complete prefix and full state. Only then release lock.
5. Final provenance/endpoint audit and exact locked state/receipt recheck
   before unlink and directory fsync. No-op plans do not write an intent.

The explicit resume API takes the original proposal hash and selected
disposition/archive/input identities. It requires a canonical schema-2
receipt, exact operation prefix, exact generation and whole-state equality,
immutable endpoint/seal/cache/provenance checks, and reconstruction of
the original canonical proposal from the selected archive and frozen
inputs. It skips receipted operations. A completed prefix can finalize
without another fence. The legacy schema, any scratch, missing receipt
after fencing or after lower commit, any changed epoch, and pending lower
journal are rejected without publication or cleanup.

The proof is based on private durable records and cooperating writers,
not protection against a malicious root user or arbitrary external
filesystem writes. A crash between lower commit and receipt persistence
intentionally leaves ambiguity; do not infer completion from endpoint
hashes alone. A later Emergency always advances generation and invalidates
the receipt, even if endpoints remain unchanged. The Emergency path
does not read or modify the outer intent. No automatic retry of stale
intent, no nested transaction recovery changes and no production wiring.

## Rehearsal

Use exact accepted PR66 report hash and cloned fixture, never alter
original workspace, cache origin, source inputs or archived disposition.
Fork a fresh coordinator, SIGKILL at actual admission/receipt boundaries,
verify process exit -9 and inspect the persisted receipt. Resume only
the remaining operations. Negative cases assert byte-for-byte unchanged
workspace across rejection; retain rejected intents and scratch for the
next contract. Cases: intent, geo-receipt, module-receipt, module-only,
missing-receipt, torn-receipt, emergency, admission-scratch. Synthetic
fixtures cover all eight plus legacy/malformed selection and CLI.

Receipt verification extends the publication critical section; contention
latency under real workloads is not yet a production SLA result.
No new upstream freshness claim, rebuild, render, promotion, or installed
writer changes. Stale outer disposition, nested Emergency and recovery
idempotency remain follow-up contracts.
