# Shadowrocket module.txt

The optional export is independent of the existing GeoIP DAT API. Existing
servers and clients remain unchanged until explicitly enabled.

## Server

Add to the existing config.yaml (do not replace other settings):

    module:
      enabled: true

Requires build.country_source: maxmind. No template or ASN groups are needed.
The generator reads the freshly extracted GeoLite2 Country Locations-en and
Blocks-IPv4/IPv6 CSVs. It selects only networks whose geoname_id maps to RU,
not the registered or represented country. Adjacent and overlapping networks
are collapsed without adding IP addresses. Both families must be nonempty.

The module contains one DOMAIN-SUFFIX,ru,DIRECT and explicit
IP-CIDR/IP-CIDR6 DIRECT,no-resolve rules. No other domain suffixes, PROXY,
GEOIP or FINAL rules are added; unmatched traffic follows the client's
existing configuration. no-resolve does not trigger DNS solely to match IP
rules; these rules apply to IP destinations or already available addresses.
The .ru suffix covers all .ru subdomains, not .su or .рф. MaxMind does not
enumerate domain names and geolocation is an estimate.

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
restart Xray/Hysteria. The previous file is retained as module.txt.bak
after successful installation. The parent directory must be suitable for
the chosen consumer; install does not automatically configure a web server
on the client.

## Test

Run python3 -m unittest discover -s tests -v.
Deploy first to a test host, verify the authenticated module manifest and
its pinned SHA256, then update one client with INSTALL_MODULE=true.
Automatic tests use synthetic Country CSV fixtures and mock curl/systemctl, not the
operator's actual VPS or Shadowrocket.
