# P2.6c: Private provider synchronization

A separate oneshot and timer refresh IPinfo Lite, CAIDA IPv4/IPv6 and RIPE RIS
IPv4/IPv6. MaxMind continues to update independently. 2IP is explicit lookup
only; raw RouteViews RIB import is still manual. CAIDA creation logs supply
dated paths; choose the newest date common to both address families, with
a default seven-day maximum age. RIS uses its fixed on-demand dump URLs.
No independent checksum is supplied for these BGP sources, so both private
sync and candidate generation require explicit HTTPS-only opt-in.

```yaml
provider_sync:
  enabled: true
  allow_unverified_bgp: true
  caida_max_age_days: 7

candidate_build:
  enabled: true
  allow_unverified_bgp: true
```

Provider sync is disabled by default; installation does not enable its timer.
Set IPINFO_TOKEN in the existing protected .env. The service sources that file
without tracing. Run the initial sync independently of the normal updater:

```bash
systemctl start mmu-provider-sync.service
systemctl enable --now mmu-provider-sync.timer
```

The timer is daily at 02:10 UTC (one hour before the existing 03:10 UTC
override on orchestrator, if present). The service timeout is 45 minutes.
Do not enable on an untested server. To test from checkout:

```bash
python3 server/providers/sync_providers.py --config "$TEST/maxmind/config.yaml" --root "$TEST/managed" --plan
python3 server/providers/sync_providers.py --config "$TEST/maxmind/config.yaml" --root "$TEST/managed"
python3 server/providers/sync_providers.py --config "$TEST/maxmind/config.yaml" --root "$TEST/managed" --status
```

Source the token into the shell environment only for the actual refresh.
A complete generation is staged privately, checked for SQLite integrity,
address families, row counts (heuristic minimums and at most 50% drop from
previous generation), and recorded SHA256. A single atomic current.json
switches to the new generation; failure before this point leaves the prior
pointer unchanged. The IPinfo cache is seeded from the prior generation.
BGP is currently downloaded and reimported every refresh.
An enabled candidate build resolves and verifies one immutable generation;
if no generation exists it fails, rather than silently using manual data.
When sync is disabled the previous manual evidence directory is used.
Sync does not publish routing artifacts or start/restart the normal updater.

The root is /root/mmu-private-candidates by default. Previous generations
are intentionally retained so concurrent readers can finish. No automatic
cleanup or generation reuse yet; inspect disk usage and remove old
generations manually only while both services are idle, never the active
generation. The free-space guard is a floor, not a reservation. A corrupted
active generation fails closed and needs manual intervention. The manifest
records the selected CAIDA URLs and check/import times, not proven RIS
observation time; a failed refresh can leave stale evidence active.
Full age enforcement at consumption time, RPKI, candidate caching and
license review remain future gates. Nothing is exposed to Nginx.
