# P0: Full GeoIP generated from MaxMind Country + ASN CSV

**No third-party geoip-base.dat is required for the default setup.** The
server downloads two independent official MaxMind GeoLite2 editions and builds
its own complete **country-tagged + ASN-tagged** geoip.dat using v2fly/geoip.

Country tagging is approximate IP geolocation, not an exhaustive mapping of
every allocated address or a guarantee of physical location.

## Source datasets

- GeoLite2-ASN-CSV ZIP + ZIP SHA256
- GeoLite2-Country-CSV ZIP + ZIP SHA256

Both require the MaxMind account ID and license key already kept in
/opt/maxmind-updater/.env. The download uses HTTPS and a temporary private
curl configuration; credentials are not included in curl command arguments.
The two archives are fully downloaded and individually verified before
replacing any of the previous archive files.

The expected Country files are:
- GeoLite2-Country-Locations-en.csv
- GeoLite2-Country-Blocks-IPv4.csv
- GeoLite2-Country-Blocks-IPv6.csv

ASN IPv4 and IPv6 CSV remain in /opt/maxmind-updater/current/data/.
Country CSV will be stored in /opt/maxmind-updater/current/country/.

## Configuration

New installations use:

    build:
      country_source: maxmind
      include_private: true

Modes:
- maxmind (recommended): use Country CSV to generate country tags (e.g.,
  us, de, ru, cn), combine with custom ASN tags and private IPs.
- builtin: import /opt/maxmind-updater/base/geoip-base.dat for compatibility.
- none: ASN-only, no country database.

**Existing config.yaml is not overwritten by the installer.** If the new
country_source setting is absent, the old
preserve_builtin_geoip: true means **maxmind** now; false means **none**.
This is an intentional migration of the old true setting that previously
only produced a warning when an external DAT was missing. Set
country_source explicitly to remove ambiguity.

The builder uses the documented v2fly input type maxmindGeoLite2CountryCSV
with country, ipv4, ipv6 paths; then private, then text ASN groups. It
rejects ASN names colliding with country-code tags.

The next publication stage validates protobuf structure, SHA256, minimum
sizes, requested ASN categories, US/CN tags and at least 180 two-letter country tags when country_source != none, and
ASN report regressions. It keeps the immutable release flow from PR #2.

## Validation before deploying to orchestrator

On a separate Ubuntu test VPS with authenticated checkout:

    cd /opt/maxmind-updater-src
    python3 -m unittest discover -s tests -v

The unit tests use generated CSV archives and no MaxMind credentials. For
an actual end-to-end test, use a disposable VPS with your own license key
stored privately, install the server from this branch and run a single
update with systemd timer disabled. Verify:

    sudo systemctl start maxmind-updater.service
    sudo journalctl -u maxmind-updater.service -n 100 --no-pager
    sudo cat /opt/maxmind-updater/geobase/latest.json
    sudo sha256sum /opt/maxmind-updater/geobase/geoip.dat
    sudo ls -lh /opt/maxmind-updater/current/country

Check the manifest tags include us, de and any configured ASN categories.
Confirm Nginx ACL and download using the **existing** HTTPS client endpoint
before enabling production timer. Do not copy the default example nginx
file over a working TLS configuration.

## Data publication and compatibility

The output includes:
- legacy geoip.dat, geoip.dat.sha256, version.json
- immutable releases/<SHA256>/geoip.dat, checksum, manifest and ASN report
- latest.json committed last

Old clients retain the two-file HTTP race; until updated to latest.json
they are not guaranteed a single version snapshot.

## Security, license and provenance

The MaxMind zip SHA256 hashes are checked, but because both files are
obtained with the same credentials, these checks are not signatures.
Retain existing .env as mode 0600. Do not commit CSV databases or secrets.
The installer preserves root folder ACL to avoid Nginx 403 regressions.
Follow MaxMind's current GeoLite attribution, update and redistribution
terms before sharing derivative DAT files outside an authorized deployment.

Attribution: This product includes GeoLite Data created by MaxMind,
available from https://www.maxmind.com.
