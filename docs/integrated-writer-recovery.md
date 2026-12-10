# P2.7g.3b.4d.2 — isolated integrated writer crash recovery

## Accepted predecessor
PR62 exact 3a46fa4e3d2311e75975f46ef1d895c866f892b4:
479/479 push, PR and host regression (host 64.826s).
Host evidence /root/mmu-routinator-test.DZQMZ4Ss/integrated-preparation-junAzW.
GeoSite/RIPE acquisition 1.596s, four matching SHA256 values.
Offline real GeoIP rebuild 51.664s matched live DAT; module render
16.250s (1,082,393 bytes). Actual surrogate fallback 14.185s,
stale commits 2/2 rejected, GeoIP commit 8.376s, module commit 0.449s,
repeat module no-op. Generation 2/3/4/5. Runtime 238.993s,
peak 749.3M, swap 0. Production and evidence unchanged.

## Recovery contract
Private cycle intent in coordination/.integrated-cycle.json is written
with fsync and rename before GeoIP commit. It binds the old full
publication token, both seals and the GeoIP fingerprint. It is not a
public release pointer. The existing per-artifact transaction journals
remain authoritative. Restart with the preparation lease rechecks
input provenance, cache and module seal, plus exact generation and
publication endpoints. Only three clean boundaries are accepted:

- original token: commit prepared GeoIP then module;
- original generation + 1 and exact new pin/GeoIP, original module:
  commit only sealed module;
- original generation + 2 and exact new pin/GeoIP and coherent new
  module: audit and remove cycle intent, without republishing.

Intent cleanup occurs with publication lock held after rechecking the
full final token and record. The test verifies bytewise unchanged cache
and sealed module. No rebuilding or rendering is invoked on restart.

Emergency does not inspect the cycle intent, does not acquire the
preparation lock, and advances generation. A subsequent restart rejects
the stale cycle, preserving the intent for explicit disposition.
This is isolated fail-closed behavior, not a production scheduler.

## Limits / next acceptance
Not an atomic paired release: readers may see mixed epochs until recovery.
This increment tests actual SIGKILL only before GeoIP commit, between
completed commits, and after completed module commit before cleanup.
Torn intent staging, an interruption inside either underlying transaction,
same-digest module, or an emergency-invalidated record are not automatically
resumed here. Existing transaction recovery remains available via emergency;
its epoch change deliberately invalidates the cycle. Explicit stale-intent
disposition/replan, full nested crash recovery, same-digest completion,
production writer/migration and sustained SLA remain pending.
No Candidate promotion or production integration.

CLI: scripts/rehearse_integrated_writer_crash.py --evidence PATH
--module-sources PATH --crash-point before-geo|after-geo|after-module
[--emergency-after-crash (after-geo only)].
Run in offline systemd sandbox, production/evidence/repo/sources read-only.
Each run creates a private workspace with Disk Guard; preserve evidence.
