# P2.7g.2 — durable active MaxMind handoff (isolated)

Stage and verify both new hot/cold immutable copies, compare the fresh
build against the old MaxMind manifest, persist old/new pin records and
module hashes in a fixed, fsynced outer intent. Then switch with the
nested publication journal. latest.json is the only commit point:
before it, rollback keeps A/A; after it, roll forward to C/C, including
a fixed fsynced pin stage and atomic pin replacement. Do not change the
pin before the public pointer commits. Clear the intent only after
verified active/pin equality. Old copies remain. Recovery uses staged
verified releases, never the builder. An uncommitted preparation can
be discarded only in a coherent private store.

Normal journal switch/recover, pin/restore, controller and retention
reject unresolved handoff; the internal nested journal bypass is for the
exclusive handoff owner only. Startup rejects concurrent deletion and
handoff. No external concurrent writers or adversarial tampering
supported. The flat public endpoints still have a short mixed-state
window during switch; this is crash recovery, not cross-file atomic
visibility. Existing copy staging before intent is retryable for the
same digest, not a general orphan sweeper.

Seven host SIGKILL checkpoints use previously verified PR43 historical
MaxMind independent output, not a fresh current-input fingerprint. Each
case has its own disposable copy, active A, no surrogate activation,
then recovery and retry to C/C. The integrated refresh path checks
current input fingerprint before handoff; unit orchestration uses
synthetic builder fixtures. No production activation, real promotion,
arbitrary power-loss guarantee or fallback SLA. Next: installed writer
migration, lock separation and deployment contract.

## Host acceptance protocol after the 60-minute timeout

Run exactly one --point per transient service. Multiple points are rejected
before acquiring the updater lock. Each invocation verifies source/evidence
before emitting its standalone JSON with one case. The operator must retain
stdout as a temporary file, validate the successful service exit and case
postconditions, then rename to a checkpoint-specific final JSON. Never mark
partial output as accepted. Retain the logs; failed attempts remain separate.
Combine seven validated reports from the same checkout and fixture identity;
use an operator-selected batch directory, never reuse an old revision's PASS.
Release the global updater lock between cases; run only when sufficiently
far from a scheduled cycle. Phase timing logs are flushed after each phase,
and JSON includes fixture_setup, initial_validation, sigkill, writer_guards,
recovery, recovery_postcheck, retry, final_audit and overall elapsed_seconds.
These changes do not weaken validation or change the handoff algorithm.
The original timeout is not a complete acceptance: six cases appear to have
finished but no final JSON was emitted, and the seventh was interrupted.
