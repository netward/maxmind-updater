# P2.6a: Private candidate DAT

This experiment builds a fresh baseline and a candidate from the **same**
MaxMind snapshot and GeoIP converter. Country and private tags are unchanged.
Existing ASN group coverage is preserved; only ranges missing a MaxMind ASN,
with a single configured IPinfo group and a matching unique origin ASN in both
CAIDA and RIS, can be added. The full range is partitioned at every observed
more-specific route; ambiguous origins and /0 never authorize additions.
A shared origin does not establish legal ownership, actual reachability,
geolocation or provider independence. CAIDA derives from RouteViews.
No change to the daily updater, published DAT, module or client.

Run from the checkout with a fresh private output root and consistent inputs:

```bash
OUT=$(mktemp -d "$TEST/candidate.XXXXXXXX")
python3 -u server/providers/build_candidate.py \
  --maxmind "$TEST/maxmind" --ipinfo "$TEST/data/ipinfo.sqlite3" \
  --config "$TEST/maxmind/config.yaml" \
  --policy server/providers/organization-policy.json \
  --bgp-dir "$TEST/data" --root "$OUT" --allow-unverified-bgp
```

The opt-in permits HTTPS-only snapshots without an independent provider
checksum; the report records this fact. The initial snapshots are manually
selected; no automated freshness or RPKI gate is implemented. Keep the output
private pending licensing review. Requires MaxMind Country CSV and a local
v2fly/geoip executable. Uses only explicitly configured groups, and aliases
for IPinfo candidate classification (not retroactive baseline expansion).
No country conflicts or existing ASN conflicts are resolved. It checks free
space (2 GiB floor, not a reservation), records input hashes, validates both
binary DATs and compares exact per-tag address coverage. Any removed address,
unexpected addition, changed country/private coverage, or missing tag aborts.
The rebuilt baseline is not a byte-for-byte copy of the deployed artifact.
The completed bundle is committed as a directory; a failed build does not
replace a prior bundle. No production release publisher is called.
The first full-data run must establish actual memory/time and converter compatibility.
