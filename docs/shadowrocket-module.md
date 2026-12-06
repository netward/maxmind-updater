# Shadowrocket module.txt

The optional export is independent of the existing GeoIP DAT API. Existing
servers and clients remain unchanged until explicitly enabled.

## Server

Add to the existing config.yaml:

    module:
      enabled: true

Requires build.country_source: maxmind. No manual domain list or template.
On each enabled run, the generator downloads V2Fly domain-list-community
dlc.dat and its SHA256 checksum, plus RIPE NCC delegated extended statistics
and its MD5 checksum over HTTPS. MD5 here detects transport/file mismatch,
not malicious modification; neither checksum is a signature. No MaxMind
credentials are sent to these sources.

Domains: compiled category-ru (includes resolved upstream), exact domains
and suffixes, plus ru, xn--p1ai and su. Keyword and regex entries are counted
and logged but not translated because their semantics may differ; .su is
not exclusively Russian. Domain classification is community-maintained,
not exhaustive. MaxMind does not provide domain ownership.

IP union: MaxMind Country geoname_id=RU OR registered_country_geoname_id=RU;
RIPE NCC allocated/assigned RU IPv4/IPv6 ranges; and all MaxMind ASN CSV
networks belonging to ASN numbers registered with RIPE NCC as RU.
No represented-country match. ASN coverage includes networks outside Russia;
shared infrastructure can match unrelated services. ASN rules are expanded
to explicit CIDRs (no dependence on Shadowrocket's ASN database).
Exact aggregation separately for each IP family, no extra addresses beyond
the union. Both families and ASN sources must be nonempty.

Only DOMAIN-SUFFIX, DOMAIN and IP-CIDR DIRECT rules are emitted.
IP-CIDR is used for both IPv4 and IPv6; the CIDR itself determines the family.
No PROXY, GEOIP or FINAL. no-resolve does not initiate DNS solely to match IP
rules. Unmatched traffic uses the existing client configuration.

The existing update-all.sh calls generate_module.py after successful GeoIP
publication. A failed module build leaves its last valid release intact and
fails the service; the already published GeoIP release is not rolled back.
Module publishing is content-addressed and separate from the DAT:

- module.txt (stable URL for consumers)
- module.txt.sha256 (legacy convenience checksum)
- module-latest.json (atomic commit point)
- module-releases/<sha256>/module.txt and module.txt.sha256

The manifest schema is independent; old GeoIP clients remain compatible.
Keep old immutable releases until retention policy is implemented.

## Nginx

For an existing HTTPS server using root /opt/maxmind-updater and inherited
Basic Auth, add these locations inside its server block:

    location = /geobase/module.txt {
        default_type text/plain;
        add_header Cache-Control "no-store" always;
    }
    location = /geobase/module-latest.json {
        default_type application/json;
        add_header Cache-Control "no-store" always;
    }
    location ~ "^/geobase/module-releases/[0-9a-f]{64}/(module\.txt|module\.txt\.sha256)$" {
        default_type text/plain;
        add_header Cache-Control "private, max-age=31536000, immutable";
    }

Keep existing TLS, credentials and GeoIP locations. Run nginx -t before
reload. Direct Shadowrocket import of an authenticated URL depends on app
support; no anonymous distribution is enabled here.

## Client

Add to the existing /opt/mmu-client/.env:

    INSTALL_MODULE="true"
    MODULE_PATH="/opt/mmu-client/module.txt"

Use the same GEODATA_URL, credentials and existing GeoIP settings.
For module-only clients set INSTALL_XRAY="false" and INSTALL_HYSTERIA="false".
Module downloads always use the independent immutable manifest, even when
GeoIP is in legacy mode. The verified module and DAT, if both requested,
are staged in the same client transaction. A module-only change does not
restart Xray/Hysteria. Before downloads, the client checks LoadState=loaded
for every selected service whose restart is enabled; module-only and
install-only configurations do not require those services. The previous file is retained as module.txt.bak
after successful installation. The parent directory must be suitable for
the chosen consumer; install does not automatically configure a web server
on the client.

## Test

Run python3 -m unittest discover -s tests -v.
Deploy first to a test host, verify the authenticated module manifest and
its pinned SHA256, then update one client with INSTALL_MODULE=true.
Automatic tests use synthetic Country/ASN CSV, RIPE and GeoSite fixtures and mock curl/systemctl, not the
operator's actual VPS or Shadowrocket.

P1 optimization: a local module with the same SHA256 and size as the
validated manifest requires only the manifest HTTP request; changed or
missing modules still receive the full immutable checksum validation.
