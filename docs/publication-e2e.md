# P2.7g.4 — publication through the real client

Run `scripts/accept_publication_e2e.py` from the exact checkout used for the
writer. Pass the export destination, plus both digests from its reviewed writer
receipt. Do not derive the expected digests from the HTTP replies.

```bash
/usr/bin/python3 -I -B scripts/accept_publication_e2e.py \
    --root "$EXPORT" --geoip-sha256 "$GEOIP_SHA256" --module-sha256 "$MODULE_SHA256"
```

The check requires Linux, Bash, coreutils, flock, Python, OpenSSL and curl in
the standard system paths. It works with private networking and an active IPv4
loopback interface. Keep the 10 GiB host disk reserve after budgeting private
temporary space for four DAT copies, three module copies and 4 MiB of overhead.
The probe caches the active pair in memory. Keep the export stable during the
check and use a private temporary directory outside it.

## Offline evidence

The probe accepts a canonical export root. The only allowed pointer is
`current -> snapshots/<sha256>`. Its name binds the exact concatenated
GeoIP and module manifests. A direct, flat geobase layout is also supported
for isolated fixtures. Both paths require the flat payloads, sidecars,
`version.json`, `latest.json`, `module-latest.json`, and the two selected
immutable payloads with sidecars. It reads only these eleven API paths,
checks both selected digests and repeats the read after acceptance.

A transient HTTPS server binds to 127.0.0.1 on an ephemeral port with a
fresh certificate, Basic Auth and an explicit route table. The unmodified
`client/pull-geobase.sh` uses curl with that certificate as its trust anchor.
The probe supplies a clean environment with isolated configuration, lock and
destinations. It traps unexpected service calls. The following must all pass.

1. An anonymous request gets a Basic Auth challenge.
2. Invalid manifest, invalid DAT checksum and damaged module each cause a
   client failure before installation. All previous destinations survive.
3. A temporary client configuration injects a failure on the third commit
   rename. The two already installed DAT copies roll back. The module stays
   unchanged, with no new backups or transaction scratch.
4. A normal manifest pull installs both DAT destinations and the module and
   preserves each previous file as a backup.
5. The repeated pull requests only the manifests and keeps destination
   inodes and modification times. Legacy GeoIP mode repairs a changed local
   DAT while the module remains on the manifest protocol.

On success the process exits zero and emits JSON with `status=PASS` and
`scope=publication-client-e2e`. Save this report with the checked revision,
writer receipt and export snapshot. The offline result sets
`origin_verified=false`. It covers a transient TLS server and temporary
destinations. It cannot certify the deployed reverse proxy, real service
restarts, public promotion or the emergency latency target.

## Optional read-only check of the actual HTTPS origin

After explicit deployment approval and independent verification of the
intended endpoint, inject `MMU_ACCEPT_USER` and `MMU_ACCEPT_PASSWORD` through
a protected process environment. Never include these values in command
arguments, URLs or evidence. Run outside the offline network sandbox.

```bash
/usr/bin/python3 -I -B scripts/accept_publication_e2e.py \
    --root "$EXPORT" --geoip-sha256 "$GEOIP_SHA256" --module-sha256 "$MODULE_SHA256" \
    --origin "$HTTPS_BASE_URL"
```

The extra probe first requires an unauthenticated 401 challenge on
`latest.json`. It then uses direct HTTPS GET requests with hostname and
certificate verification. It requires the exact eleven exported responses
and rechecks both manifests afterwards. A redirect, authentication error,
missing route or different response fails the run. Only the complete probe
returns `origin_verified=true`. No client on another server is updated and
no daemon is restarted. An actual production rollout still requires separate
installation and service health evidence.
