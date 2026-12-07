# P2.6f.5b — managed sequential Routinator lifecycle

Draft for the orchestrator test host, based on the verified private snapshot
store. No permanent service or timer is installed, enabled or modified here.

The operator must explicitly stop the existing routinator.service after
checking that no other consumer needs it. Never run two validators sharing
the same cache. The managed command refuses an active daemon, a detected
Routinator process or a busy HTTP port, and requires the known strict
loopback-only configuration. Python 3.11+ is required for tomllib.

The command holds the existing global updater lock, plus the snapshot writer
lock. It verifies the old snapshot before launching a unique transient systemd
unit as the routinator user with the existing cache and comparable hardening.
It waits for a new completed validation started after launch, then fetches
both status samples and the VRP export. The transient unit is stopped and
process/port absence checked before the expensive VRP parse, Health Guard
export check and atomic commit. An export failure, bad health, stale cycle
or unsuccessful shutdown preserves the previous pointer. Startup and
validation are bounded; RuntimeMaxSec provides a backstop if the controller
is killed before cleanup. Normal SIGTERM and Ctrl-C unwind cleanup. This is
not yet a fully managed production oneshot unit; SIGKILL can leave the
transient validator running until its runtime limit. Do not start the
packaged daemon manually during a managed session.

```bash
# Explicit test maintenance window, not a production migration:
systemctl stop routinator.service
python3 -u server/providers/rpki_lifecycle.py --root "$SNAP_ROOT" --config "$TEST/maxmind/config.yaml"
python3 -u server/providers/rpki_snapshot.py inspect --root "$SNAP_ROOT" --config "$TEST/maxmind/config.yaml"
# Restore the original mode when the test ends:
systemctl start routinator.service
```

The packaged unit remains enabled at boot; the existing cache is retained.
No RTR endpoint is used. Managed refresh currently uses the fixed installed
configuration, not arbitrary binaries or URLs. A future step installs a
dedicated controller unit and coordinates boot/timers. The existing
routinator_http DAT mode still needs a running daemon; the offline DAT
integration comes in P2.6f.5c. No external publication is involved.

## Startup diagnostics

HTTP 503 before the first completed validation is expected. The controller
captures curl diagnostics and reports progress at 30-second intervals;
other HTTP failures are rejected rather than silently retried. SIGINT and
SIGTERM trigger cleanup; start/stop transactions defer those signals until
complete. SIGKILL still requires the systemd runtime backstop.
For an auditable test redirect both streams to a private logfile, monitor
it from another SSH session, and let the job finish without Ctrl+C.
Before restoring the packaged daemon verify that no transient validator or
controller remains. Do not start a test close to the production timer.
