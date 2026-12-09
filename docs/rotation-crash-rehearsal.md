# P2.7f.4a — rotation interruption and retry

Checkout-only. Real SIGKILL of a forked child at hot scratch creation,
hot staged, cold staged, before pin commit, and after fsynced pin commit.
Before commit the old pin must remain valid; after commit the new pin
must remain valid. The selected surrogate and module do not change.
Retry discards only the deterministic target-specific private staging
directory and never overwrites an immutable release. Reject unsafe scratch
paths. Exercise retention before retry and a two-pass 49-hour simulated
retention after retry: old hot is removed, old cold and new pin survive.
Then fallback selects the new baseline.

Host uses read-only prior successful PR43 workspace as a source of three
known MaxMind releases and verified cache outputs, not a fresh download
or a new builder run. Each selected checkpoint uses a fresh copied
workspace. Source and prior evidence are checked unchanged. Requires
global updater lock. No production integration.

Limitations: process-kill boundaries, not power-loss testing, not all
instructions inside atomic pin write; independent build interruption,
journal preparation/cleanup orphan reconciliation, retention interrupted
mid-rmtree, changed pin while MaxMind active, cache fingerprint across
copied workspaces and global lock latency remain separate. Do not treat
this rehearsal as full P2.7f.4 or P2.8 acceptance.
