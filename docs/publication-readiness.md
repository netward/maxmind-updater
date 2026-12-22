# P2.7 — live origin and installed client observations

Use this procedure only after independent authorization for the selected
origin and host. It checks an already installed pair. It never schedules a
pull, edits a destination, changes a route, or starts or restarts services.
The origin step sends authenticated HTTPS GET requests and runs the existing
[temporary loopback client exercise](publication-e2e.md). The client step
only reads local state. Verification is offline.

## Select the evidence before collecting it

Use the approved revision on both Linux hosts. Collection checks Git HEAD and
the bytes of both Python probes, `client/pull-geobase.sh` and
`client/resolve_manifest.py` before and after the observation.
Use a trusted checkout. This does not attest the installed
writer or the code of the running services. Use synchronized clocks. In a
private directory generate a fresh, one-use session value on the review host.

```bash
umask 077
SESSION="$(/usr/bin/python3 -I -B -c 'import secrets; print(secrets.token_hex(32))')"
```

Supply the same session and approved 40-character revision to each operator.
Take the lowercase SHA-256 values from the reviewed writer receipt. Select
the exact credential-free HTTPS base URL independently. On each host use
Bash from the checkout root and a new private evidence directory outside it.

```bash
set -Eeuo pipefail
set -C
umask 077
probe=(/usr/bin/python3 -I -B scripts/verify_publication_readiness.py)
pair=(--revision "${REVISION:?}" --session "${SESSION:?}"
      --geoip-sha256 "${GEOIP_SHA256:?}" --module-sha256 "${MODULE_SHA256:?}")
```

## Observe the selected origin

Follow the storage, tool and credential requirements in the E2E guide.
Supply `MMU_ACCEPT_USER` and `MMU_ACCEPT_PASSWORD` through a protected
environment on this host only. The report binds the URL and requires the
complete E2E result including `origin_verified=true`. The original isolated
PR73 report cannot satisfy this check.

```bash
"${probe[@]}" origin "${pair[@]}" --root "${EXPORT:?}" --origin "${HTTPS_BASE_URL:?}" \
    > "${OUT:?}/origin.json"
sha256sum -- "$OUT/origin.json"
```

## Observe one installed host

Independently match the selection to the real client configuration and
consumer configuration. Neither file is sourced by the probe. Set the exact
kernel hostname, absolute canonical paths, the existing client's lock and
canonical systemd service IDs including the `.service` suffix. The default
lock is `/run/lock/mmu-client.lock`. Use `--lock` if the installation
overrides it. Missing, busy, replaced or unsafe locks fail the check. Never
create a lock specifically to pass this probe.

Use the same selection on the client and the review host. Include every
required role. For a single daemon omit the other path and service together.
The two services may share a DAT path. Omit `--module-path` only if that
client does not install a module. The report then records
`installed_module_verified=false` even though the origin must still serve
both pins.

```bash
selection=(--client-host "${CLIENT_HOST:?}"
           --xray-path "${XRAY_GEOIP_PATH:?}" --xray-service "${XRAY_UNIT:?}"
           --hysteria-path "${HYSTERIA_GEOIP_PATH:?}" --hysteria-service "${HYSTERIA_UNIT:?}"
           --module-path "${MODULE_PATH:?}")
"${probe[@]}" client "${pair[@]}" "${selection[@]}" > "${OUT:?}/client.json"
sha256sum -- "$OUT/client.json"
```

Files must be regular, singly linked, owned by root or the observer, with
no group or other write bits. DAT names end in `.dat` and the module name
is `module.txt`. A shared, nonblocking flock excludes the normal pull while
the probe checks hashes, metadata and transaction scratch. Each selected
unit must be loaded, active and running with a stable nonzero PID and
invocation ID across the sample. This cannot prove a process loaded the
bytes, served requests, or remained healthy afterwards. Check actual daemon
behavior separately.

## Review offline

Transfer both exact JSON files privately. Send their digests separately
through a trusted channel. Keep the approved selection independent of the
files. Reports include host, paths, services and process identities. Keep
them outside Git. Set `OUT` to an absolute private directory on the review
host and reconstruct the same `probe`, `pair` and `selection` arrays there.

```bash
"${probe[@]}" verify "${pair[@]}" "${selection[@]}" --origin "${HTTPS_BASE_URL:?}" \
    --origin-report "${OUT:?}/origin.json" --origin-sha256 "${ORIGIN_REPORT_SHA256:?}" \
    --client-report "$OUT/client.json" --client-sha256 "${CLIENT_REPORT_SHA256:?}" \
    > "$OUT/review.json"
```

Both complete observations must fall inside the preceding 15 minutes.
Future times, different sessions, changed role selections, incomplete or
reformatted evidence, and wrong pins fail closed. Discard the session
after review. The verifier is stateless and cannot prevent reuse of the
same challenge inside that window or detect a dishonest collector. A
successful review covers this URL and the selected files and services on
one host. Record one review per required host. Separate gates cover
upstream freshness, installation provenance, failover timing and deployment
approval.
