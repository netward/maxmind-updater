# Isolated recovery and maintenance acceptance

Use a clean checkout of the exact reviewed revision on `orchestrator`.
Run the full regression first. Keep the original PR73 archive, the earlier
runs and their evidence in place. The controller checks the accepted PR73
bytes before, during and after the unit. It requires the existing updater
lock, a 10 GiB free floor plus the copy size and 1 GiB reserve, a complete
active MaxMind pair and a distinct backup with a matching immutable release.
The earlier archive establishes which test passed. The rehearsal uses the
current local files, which can change after the accepted run.

```bash
(
    set -Eeuo pipefail
    umask 077
    /usr/bin/python3 -I -B scripts/accept_publication_operations.py \
        --revision "${REVISION:?}" --pr73-archive "${PR73_ARCHIVE:?}"
)
```

The transient unit has loopback only, read-only host paths, an inaccessible
installed `.env` and one new private workspace. It holds the global updater
lock. Choose an idle window since scheduled jobs can report busy.

1. Copy the verified legacy history to a new unserved enrollment at G1.
   Enable retention only in the in-memory rehearsal configuration.
2. Use two journaled private commits to stage the previous GeoIP in a
   fresh HTTP export at G2 and restore the active hot pin privately at G3.
   Never substitute an arbitrary historical digest for a missing backup.
3. Review and apply the [emergency switch](publication-emergency.md). Require
   a different GeoIP, the same module, the old immutable URL and G4. Plan
   again for the no-op and verify G5. Record the apply time including lock
   wait and the separate plan-plus-apply time. Only the changed apply is
   tested against the isolated 30-second budget.
4. Review [maintenance](publication-maintenance.md) with a zero deletion
   limit. Apply that exact observation plan on the disposable copy at G6.
   Require zero removals. Check the real client over temporary loopback
   HTTPS, retire the copy and compare the original inventory.
5. Keep the printed archive and digest, regression log and revision.
   The bundle contains switch, no-op, maintenance, client, retirement and
   result reports, the progress log and SHA256SUMS. A timing miss still
   produces evidence and exits unsuccessfully. After any earlier failure
   preserve the directory and inspect `service.log` and `progress.jsonl`.
   Never submit the entire workspace with licensed payloads.

A pass covers one local state transition with warm files. Production
service latency, older-pin rollback, changes to both channels, contention,
client polling and retention across the full grace period need separate
measurements. The rehearsal does not install code, activate routes or timers,
or perform live cleanup.
