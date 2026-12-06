# BGP source acquisition (private evidence)

CAIDA pfx2as is derived from RouteViews: do not count them as independent votes.
RISwhois is a separate observed prefix/origin feed. None of these feeds is a
country or ownership database. RIS peer counts are validated but not stored in
this schema; each observed pair is retained. CAIDA MOAS and AS sets are retained.
RouteViews native RIB observations are deduplicated by prefix and origin, not
selected as a single winner.

From the checkout, with a private root directory (0700):

```bash
python3 server/providers/fetch_bgp.py sync ripe-ris 4 --root "$ROOT" --allow-unverified
python3 server/providers/fetch_bgp.py sync ripe-ris 6 --root "$ROOT" --allow-unverified
```

RIS daily URLs: https://ris.ripe.net/docs/ris-whois/. CAIDA dated URLs are
listed at https://publicdata.caida.org/datasets/routing/routeviews-prefix2as/
and https://publicdata.caida.org/datasets/routing/routeviews6-prefix2as/.
Select actual files from those directories; no fabricated latest date.
Use:

```bash
python3 server/providers/fetch_bgp.py sync caida-pfx2as 4 --root "$ROOT" --url "$CAIDA_V4_URL" --allow-unverified
python3 server/providers/fetch_bgp.py sync caida-pfx2as 6 --root "$ROOT" --url "$CAIDA_V6_URL" --allow-unverified
```

Supply --expected-sha256 instead if a trusted checksum is available.
HTTPS-only downloads are explicitly marked checksum_matched=0; locally
computed SHA256 is provenance, not independent authenticity. Source terms
must be reviewed before redistribution. No scheduler or stale-data SLA yet.

Native RouteViews: obtain a dated RIB from https://archive.routeviews.org/
or the latestDumpFile reported by https://api.routeviews.org/docs/ metadata.
Use an installed bgpdump decoder (version not pinned by this PR):

```bash
bgpdump -m "$RIB_FILE" > "$ROOT/routeviews-rib.txt"
python3 server/providers/fetch_bgp.py normalize-rib "$ROOT/routeviews-rib.txt" "$ROOT/routeviews-prefix.tsv"
python3 server/providers/import_evidence.py routeviews-rib "$ROOT/routeviews-prefix.tsv" "$ROOT/routeviews.sqlite3" --allow-unverified
```

Check bgpdump exit status before normalization; use a RIB, not updates.
Intermediate text may be multiple GiB. Unsupported path syntax fails closed.
The import hash identifies the normalized TSV, not the original MRT file;
retain the original RIB URL/date/hash independently. No production publishing.
