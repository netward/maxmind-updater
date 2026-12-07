# P2.6e: private release-channel rehearsal

This is not a switch for the public updater. No production timer, Nginx
configuration or published geoip.dat/module.txt is changed. The new CLI uses
the normal updater lock and publishes only beneath a separate root owned by
the current user, mode 0700. Do not serve or copy this directory to a CDN
or other users. Verify licenses of all inputs before any public integration.

Modes:
- maxmind: independently build from local MaxMind ASN and Country CSV;
  no IPinfo, BGP, RPKI, candidate cache or network dependency.
- candidate: require enabled managed sync and candidate generation, a fresh
  synchronized generation, and reject_invalid or require_valid RPKI policy.
  Obtain a fresh build or verified cache under the generation lease.
  Independently check DAT SHA256, MaxMind and builder hashes, source hashes,
  current VRP digest/age, exact per-tag coverage and report consistency.
  No removals or additions to countries/private are allowed.

Both use the existing immutable release publisher and manifest protocol.
The selected channel is ROOT/publication, with latest.json, releases/HASH,
geoip.dat, geoip.dat.sha256 and version.json. Existing structural publisher checks still apply. In this private channel,
the CIDR-count drop gate is replaced by a per-group, per-family exact
address-count regression guard using max_group_drop_percent. This avoids
false rejection caused by prefix aggregation. The exact candidate versus
same-snapshot baseline coverage proof remains unchanged. Production
publication retains its existing CIDR-count guard.
MaxMind fallback rebuilds from the current local snapshot, not an arbitrary
historical release. In case of unchanged data the same immutable release is
reactivated. Prevalidation failures leave the active manifest unchanged.
As with the existing publisher, flat files are individually atomic, not a
multi-file transaction; a mid-publication I/O failure may require repair.
The command does not automatically retry, switch on failures, clean private
releases or deploy a client. Normal production MaxMind is unaffected.

## Test

```bash
python3 server/providers/private_publication.py --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode maxmind
python3 server/providers/private_publication.py --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode candidate
python3 server/providers/private_publication.py --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode maxmind
```

For candidate mode, configure a healthy local Routinator service with its
HTTP interface on 127.0.0.1:8323 and enable:

```yaml
candidate_build:
  enabled: true
  allow_unverified_bgp: true
  rpki_mode: reject_invalid
  rpki_source: routinator_http
  rpki_max_age_hours: 24
```

The optional loopback refresh uses a bounded GET of /json (no proxies,
redirects or token environment) and validates before atomically replacing
vrps.json. An unsuccessful refresh fails the candidate, even with a
previous export. Alternatively use rpki_source: file (default), with a
trusted local export. Routinator installation and TAL/health configuration
are external; recent generated metadata and minimum VRP count do not prove
every trust anchor is healthy. The normal candidate stage also supports
this option, but nothing enables it automatically. RPKI validates origin
authorization, not IP ownership or geography; NotFound is allowed in
reject_invalid mode. Keep all artifacts private.

Remaining: real-data RPKI test and trusted validator health monitoring,
license review, production selection and automatic fallback policy,
private artifact retention, client integration, full rollback PR testing.

## Automatic fallback rehearsal

The optional --mode auto first attempts candidate preparation. If a known
validation, source, lock, or I/O error occurs before publication starts,
it independently builds and selects the current MaxMind snapshot. It logs
the fallback explicitly. Once publication is attempted, errors propagate
rather than risking a second write after a partial commit. Strict candidate
mode still fails without switching. The configured private address-count
regression gate also applies to the fallback; severe regressions fail closed.
No automatic production switch, no timer and no license approval are implied.
