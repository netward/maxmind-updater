# P2.1: Multi-provider evidence import (experimental)

This is a private, manual import layer; it does not change GeoIP or
Shadowrocket generation, timers, installer, or MaxMind precedence.
Each dataset has its own SQLite file, source URL, license identifier,
input SHA256, checksum-match flag, import time and country semantics.
IPv4/IPv6 ranges are stored as binary bounds. CAIDA MOAS and AS sets are
kept as ordered origin groups, never as unique ASN ownership.
Do not publish imported data or derivatives until licensing is reviewed.

## Supported local files

- IPinfo Lite CSV/gzip: https://ipinfo.io/developers/ipinfo-lite-database
  (CC BY-SA 4.0, attribution and share-alike for applicable derivatives).
- DB-IP Country Lite CSV/gzip: https://db-ip.com/db/download/ip-to-country-lite
  (CC BY 4.0; attribution).
- IPtoASN combined TSV/gzip: https://iptoasn.com/ (PDDL 1.0);
  country semantics remain unspecified, not automatically geolocation.
- CAIDA RouteViews pfx2as TSV/gzip, separate IPv4/IPv6 imports:
  https://www.caida.org/catalog/datasets/routeviews-prefix2as/
  (CAIDA public AUA, cite and report publications; confirm redistribution).

IPinfo's full database needs an account token. Its official checksum endpoint
is /data/ipinfo_lite.csv.gz/checksums; obtain the expected SHA256 independently
from the provider. See https://ipinfo.io/developers/database-download.
For a no-token development test use the official 100-row sample:

```bash
curl -fsSL https://ipinfo.io/data/sample/ipinfo_lite.csv -o ipinfo-sample.csv
python3 server/providers/import_evidence.py ipinfo-lite ipinfo-sample.csv ipinfo.sqlite3 --allow-unverified
```

For a full verified local download, use --expected-sha256 <provider SHA256>
instead. A hash computed only from the same local file is not independent
verification. --allow-unverified is explicit for development or datasets
without independent checksums. A successful import is not proof of data
completeness. Use a private directory with enough disk space; SQLite staging
may be much larger than compressed downloads. --replace is explicit and
only swaps the resulting SQLite file after a successful import.

## Planned sources and resolution

2IP: official geolocation/ASN API, not scraping. Terms restrict systematic
database compilation without written permission (https://2ip.io/terms/).
Confirm bulk access and redistribution rights before implementation.
Hurricane Electric: use authorised BGP Toolkit API access, not scraping
https://bgp.he.net/. CAIDA, RIPE RIS and RouteViews are better bulk BGP feeds.
DB-IP ASN Lite and IP2Location ASN/Country Lite are next candidates; verify
each exact file schema and license. Use RIR delegated allocation and
CAIDA AS-to-organization data separately from BGP observations.

Keep MaxMind as the published baseline until conflict-resolution is tested.
Never union country prefixes from competing datasets indiscriminately:
compare overlapping intervals, keep geolocation separate from registration
and BGP origin, mark disagreement, preserve provenance and measure routing
false positives. No licensed data is included in this repository.

Authenticated IPinfo synchronization and single 2IP diagnostics: see [provider fetch](provider-fetch.md).

BGP snapshots: see [BGP source acquisition](bgp-sources.md). CAIDA pfx2as is derived from RouteViews, not an independent routing observation. RIPE RIS and native RouteViews RIBs remain separate evidence; no voting or publication is implemented.
