# P1.3: Build fingerprint cache

Enabled by default, including existing installations. Disable with:

```yaml
build_cache:
  enabled: false
```

GeoIP and Shadowrocket have independent success records under the private
work/ directory. The cache hashes the actual extracted CSV files, the
configuration (including group order), relevant generator code and Python
version. GeoIP additionally hashes the converter executable and builtin DAT
when configured. The module additionally hashes freshly verified RIPE and
GeoSite payloads; temporary download names do not affect its fingerprint.

Sources are still downloaded, verified and extracted as before. This change
skips ASN generation and DAT conversion, or module rendering, and avoids
republishing unchanged verified releases. It does not skip source downloads.
The output check includes actual local SHA256, size, active and immutable
manifests, required flat files, and immutable report for GeoIP. Missing or
damaged cache metadata causes a rebuild; damage to an immutable release may
cause the existing publisher to reject publication instead of modifying it.
A failed build never records success. Retention still runs at the end of the
normal pipeline even when both builds are skipped.

Force the next manual full update under the existing server lock:

```bash
cd /opt/maxmind-updater
MMU_FORCE_REBUILD=1 ./bin/update-all.sh
```

Do not run concurrently with the normal timer. The forced or disabled mode
invalidates the success record, so the next enabled run rebuilds once.
The cache does not verify Nginx access or application-level routing, and
generated intermediate files are not guaranteed to be repaired on a cache hit.
Configuration changes unrelated to rendering can conservatively cause rebuilds.


## P2.7f.2: independent MaxMind baseline cache (checkout only)

The normal CLI and daily pipeline remain unchanged. The new
`run_independent_geoip(source_base, config, workspace)` API requires a
separate canonical owner-only workspace outside source/public trees and
MaxMind Country CSV. It uses the same ASN generator, converter, release
validation and fingerprint machinery as the daily builder but directs all
generated files, immutable releases, flat files and cache metadata to the
workspace. Its success record is work/build-cache-maxmind-baseline.json,
not the production GeoIP or module cache. It never uses the active public
DAT as input. The caller must hold the global updater lock.

Input or code changes and independent output corruption cause a cache miss;
failed builds invalidate the success record. Public selection changes do
not affect independent output verification. This is not yet a durable
baseline pin rotation protocol or a production writer integration. Existing
production cache fingerprints will conservatively invalidate when changed
code is eventually installed. No real Candidate or public switching.

Use `python3 scripts/rehearse_independent_cache.py --target <historical-maxmind-sha>`
under PrivateNetwork=yes. The actual converter builds once while a historical
surrogate is selected in a copied public channel, then verifies a hit after
fallback. All live artifacts remain unchanged. No source download or install.
