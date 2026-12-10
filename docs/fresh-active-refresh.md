# P2.7g.2b — fresh active MaxMind refresh gate

PR49 historical SIGKILL acceptance is complete on 4b656699: 427/427 host
regression, seven individual reports matched the aggregate and systemd logs.
Recovery mean 79.941s, range 48.810–87.452s. Retry means 221.521s precommit
and 119.643s postcommit. This is a functional acceptance, not a latency SLA.

This independent follow-up leaves the accepted handoff algorithm unchanged.
Under the existing exclusive global lock, copy PR43 evidence, select old A
as active/pin and preserve historical C in separate private seed directories.
Do not activate historical B. Start with no independent-cache and no new
hot/cold target. Build from the current installed MaxMind CSV/config and
converter; check current fingerprint, import new hot/cold, and commit
active/pin with the existing handoff. Current output must match the installed
live digest (which need not equal historical C), and differ from A and B.
A mismatch is rejected in the private copy, never written to production.
Repeat refresh must hit the verified cache and leave all regular file bytes
in public, baseline and independent cache unchanged. Final audit checks old
and new copies, module, surrogate, clean journal/retention/handoff and
unchanged source inputs/publication/evidence. Unit tests use real cache,
publication and handoff code with synthetic converter/generation boundary.

No fresh network download, no real provider candidate, no installed writer
migration, no global lock split, no optimization yet. Production/fixture
read-only service mount and PrivateNetwork=yes are required for host run.
The next gate is a real-data fresh refresh PASS; only then proceed with
migration/deployment design. Profile semantic DAT validation in a separate
optimization change, avoiding invalidating already accepted crash cases
without new regression and host evidence.
