# P2.2: Authenticated provider tools (experimental)

Run from a checkout, not the production timer. Store tokens in the existing
root-only /opt/maxmind-updater/.env: IPINFO_TOKEN and TWOIP_TOKEN.
Export them in a subshell before using the commands. Never paste secrets into
logs or commit them. The program uses fixed HTTPS endpoints and passes tokens
to curl via stdin, without curlrc, retries or verbose output.

```bash
(
  set -a
  source /opt/maxmind-updater/.env
  set +a
  ROOT=$(mktemp -d /root/mmu-provider.XXXXXXXX)
  python3 server/providers/fetch_providers.py --root "$ROOT" ipinfo-check
  python3 server/providers/fetch_providers.py --root "$ROOT" ipinfo-sync
  python3 server/providers/fetch_providers.py --root "$ROOT" ipinfo-sync
  python3 server/providers/fetch_providers.py --root "$ROOT" twoip-ip 8.8.8.8
  python3 server/providers/fetch_providers.py --root "$ROOT" twoip-asn 15169
)
```

IPinfo Lite: https://ipinfo.io/developers/ipinfo-lite-database
and https://ipinfo.io/developers/database-download. The first sync checks
the provider SHA256, downloads and verifies the gzip, imports a private
SQLite database and stores source/code/database hashes. The next sync
fetches only the checksum if the source, code and local database are unchanged.
A source changing between checksum and download causes a safe failure.
No data is exposed via Nginx. The 2 GiB free-space threshold plus 256 MiB
download budget is a preliminary check, not a reservation or an estimate of
all SQLite index space. Database and cache metadata use separate atomic
replacements; interruption between them causes a cache miss next time.
Full-size import performance and completeness need real-data testing.

2IP: https://2ip.io/api-docs/ and https://2ip.io/terms/. Only explicit,
one-request lookups of a public IP or ASN, with summary output and no
persistent 2IP response storage. No bulk collection, automatic retries,
monthly scheduler or routing changes. Each call consumes the applicable
provider quota; account limits and any charges must be checked by the
operator. Systematic collection requires provider permission.

Progress logs show the download size every five seconds when downloading the
full IPinfo payload, imported row counts, index phases and final publication.
Logs contain no token, raw provider body or request URL. A code fingerprint
change (including logging-only changes) intentionally triggers one reimport.
A zero IPv6 prefix count in a 2IP ASN response is only a count of the returned
prefix array, not proof that the ASN has no IPv6 routes.
