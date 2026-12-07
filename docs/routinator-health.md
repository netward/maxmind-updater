# P2.6f.2: Routinator health gate

Opt-in, private only. The existing MaxMind publication and timers are unchanged.
Enable in the test config:

```yaml
rpki_health:
  enabled: true
  max_rejected_percent: 5
  max_drop_percent: 10
candidate_build:
  enabled: true
  allow_unverified_bgp: true
  rpki_mode: reject_invalid
  rpki_source: routinator_http
  rpki_max_age_hours: 24
```

The guard fetches /api/v1/status on 127.0.0.1:8323 before and after the
VRP download. Require a completed, recent validation and a local clock
within two minutes, all five expected TALs (afrinic, apnic, arin, lacnic,
ripe) with nonzero VRPs and valid publication points, and no more than
the configured rejected-publication-point percentage per TAL. A serial
of zero is legitimate after initial validation. Nonzero rejected points
or invalid ROAs are not by themselves a whole-validator failure.
Compare the completed validation identity twice and match export generation
 time and exact IPv4/IPv6 row counts. When lastUpdateStart is newer than
lastUpdateDone, the validator is updating; use the previous completed
cycle and its reported duration (with one second allowance for rounding).
Require that cycle to remain fresh and all health gates to pass. The
start of a new cycle alone is not a rejection. A new completed validation,
serial or counter change during download still rejects. Missing/invalid
lastUpdateDuration in updating state fails closed. validation_start is a
conservative lower bound during an update; current_update_start is the
actual latest start. validation_state is completed or updating.

The first accepted refresh bootstraps private rpki-health.json (0600).
Subsequent checks reject drops above the configured percentage relative
to the last accepted snapshot independently for each family and TAL.
TAL counts overlap and must not be summed as unique VRPs. The baseline
is rolling, not a high-water mark; gradual reductions can pass.
These heuristic thresholds are not proof of complete RPKI repository
availability. The configured TALs and local service remain trusted.
An unhealthy status/export fails candidate preparation; private auto
mode falls back to MaxMind. No status is stored on rejected preparation.
Export and count history are separately atomic files; a history write
failure after export replacement fails the candidate and does not
advance count history. Do not delete history to bypass a rejection;
investigate and archive it before a deliberate reset.

Manual checks (no generation or publication required):

```bash
python3 server/providers/routinator_health.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml"
python3 server/providers/routinator_health.py --root "$SYNC_ROOT" --config "$TEST/maxmind/config.yaml" --refresh
```

The first command checks status and existing count history without
updating them. The second additionally downloads and verifies the VRP
export and saves accepted counts. Both use the normal updater lock.
No extra scheduled service or production integration yet. File-mode
RPKI does not support the live health gate. Do not enable it for offline
file-mode builds. No network access outside the loopback RP.
