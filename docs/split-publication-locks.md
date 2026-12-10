# P2.7g.3b.1 — isolated split-lock and generation fence

PR52 host acceptance 441/441, nine SIGKILL cases 9/9. Full emergency
calls 13.406–28.639s; no lock wait measured. Separate JSON files for
journal-rollback, retention-partial, pin-committed match console; all
nine systemd services successful. P2.8 remains partial.

## Prototype contract

* Preparation lock: exclusive, held across preparation and commit.
* Publication lock: exclusive, capture/compare/commit or emergency only.
* Order prepare -> publication; emergency acquires publication only.
* Persistent monotonic epoch under publication lock, fsync before any
  mutation/recovery, including no-op emergency. Stale token compares
  epoch first, then full pin and output snapshots. No stale callback.
* All cooperating writers must use coordinator. Lock files never removed
  or replaced. Owner-private canonical test directory, no symlink lock
  files, bounded acquisition timeout, actual fork/flock regression.
* A failed operation may advance the epoch; do not roll it back.
  No claim of atomic multi-file visibility or arbitrary power-loss proof.

Host test uses historical A/B/C, child holds real preparation lock and
captures token; parent fails to acquire second preparation lock, completes
fallback B->A while child waits, then child rejects stale commit. Replan
and commit A->C via accepted historical handoff. No actual builder is
running during the test: this demonstrates lock isolation, not CPU
contention or full current-input refresh. Outer legacy global lock is
held only to protect source/evidence during this isolated rehearsal.
Production writers/timers are not migrated. Initialization must be explicit,
never recreate a missing epoch on an already deployed store; migration
must enforce this with an installation marker in the eventual contract.

## Remaining migration gates

Actual split fresh build with immutable input snapshots and current
fingerprint, CAS revalidation and pin staging; all legacy GeoIP/module/
retention writers inventoried and routed through one publication authority;
private provider eligibility and lease rules; installation/migration
marker, fail-closed restart, lock ownership/path lifecycle, rollback
contract. Retention uses publication lock until a separate safe quarantine
protocol is accepted. Measure lock-inclusive fallback during real build
CPU/I/O contention and pending transactions, plus cold path. No real
promotion or production enablement yet.
