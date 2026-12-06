# P2.5a: Shadow reconciliation

Run only on private consistent MaxMind snapshots and checksum-verified IPinfo
evidence. The policy leaves published routing unchanged. For each family and
field, it distinguishes agreement, conflict (retain MaxMind in the baseline),
MaxMind-only known, IPinfo-only candidate (no promotion), and unknown.
Group differences include raw organization names and same-ASN name mismatch
examples; no group alias or ASN ownership is inferred automatically.

```bash
python3 server/providers/reconcile_providers.py \
  --maxmind "$TEST/maxmind" --ipinfo "$TEST/data/ipinfo.sqlite3" \
  --config "$TEST/maxmind/config.yaml" --samples 10 \
  --bgp caida-pfx2as 4 "$TEST/data/caida-pfx2as-v4.sqlite3" \
  --bgp caida-pfx2as 6 "$TEST/data/caida-pfx2as-v6.sqlite3" \
  --bgp ripe-ris 4 "$TEST/data/ripe-ris-v4.sqlite3"
```

All counts are exact address cardinalities represented as decimal strings.
Samples are the first N intervals in address order for each status or
group/direction, not representative or random. BGP lookups are only at the
start address of each ASN sample; the longest observed prefix and all
reported origin groups are preserved. No BGP country inference or vote:
CAIDA and native RouteViews share lineage. A missing match is not proof of
non-reachability. Source SHA256 and checksum-match flags are included;
they do not establish freshness or independent authenticity. Use current
consistent snapshots. Raw source names can expose overlaps previously
coalesced by group labels; these fail closed rather than guessing.

This is a diagnostic report, not a full merged database. No timer changes,
no export of derived rules, no automatic promotion of IPinfo candidates.
Next: inspect conflicts and validate entity aliases, define source freshness
and licensing gates, then test a separately generated candidate artifact.

Default routes (/0) are excluded from sample origin lookups in both families.
