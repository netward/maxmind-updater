# P2.3: Compare MaxMind and IPinfo (private analysis)

Use a consistent copy of MaxMind current/data and current/country (copy
while holding the server lock), and the checksum-verified IPinfo database.
The tool reads both, does not update any provider data or routing artifact.

```bash
python3 server/providers/compare_providers.py --maxmind "$SNAPSHOT" --ipinfo "$ROOT/ipinfo.sqlite3" --config "$SNAPSHOT/config.yaml" > "$ROOT/comparison.json"
```

Per family it measures exact address cardinalities, not CSV rows or BGP
prefix counts. The two-pointer interval sweep coalesces equal overlapping
and adjacent intervals; conflicting overlaps within a provider fail closed.
Known country/ASN differences, one-sided known coverage, and unknown labels
are reported separately. Country uses MaxMind geoname_id only (not the
registered country, RIPE allocations, or the current module's union).
Group coverage matches organization names using the configured match mode
and adds audit-only defaults for Google, Apple, Amazon, Cloudflare,
Microsoft, Meta and Telegram when not configured. This is not a claim of
ownership; names may produce false positives. Distinct ASN/ country labels
are compared by family, not summed across families.
IPv6 cardinalities are exact decimal strings; raw address counts do not
measure users, traffic, or actual BGP reachability.

This compares source coverage, not the actual published geoip.dat or
Shadowrocket module. BGP origin comparison, conflict interval exports,
organization entity resolution and routing policy remain separate work.
The MaxMind side is sorted in memory, IPinfo streams using its address
index. Actual runtime and peak memory need to be tested on full data.
Keep reports private until redistribution terms are reviewed.
