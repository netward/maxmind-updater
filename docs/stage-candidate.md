# P2.6b: Controlled private overlay generator

This stage consumes a reviewed P2.6a candidate bundle, not arbitrary provider
data. It rechecks both DAT hashes and exact address coverage against the pinned
report, checks source metadata and selection counters, and requires a separately
supplied baseline with identical coverage. It compiles only explicitly allowed
group additions using the same v2fly/geoip binary. Default maximum growth is
10 basis points (0.1%) per group and family; 1..100 bps are configurable.
New overlaps with other configured organization groups are rejected.
Country, private and all other unselected tags must have exactly the original
coverage. It never invokes the production publisher, timer or clients.

Use the actual locally reviewed report hash (not an untrusted external hash).
From the checkout:

```bash
BUNDLE="$OUT/candidate"  # existing P2.6a output
REPORT_SHA=$(sha256sum "$BUNDLE/candidate-report.json" | awk '{print $1}')
STAGE=$(mktemp -d "$TEST/stage.XXXXXXXX")
python3 -u server/providers/stage_candidate.py \
  --bundle "$BUNDLE" --baseline "$BUNDLE/geoip-baseline.dat" \
  --root "$STAGE" --expected-report-sha256 "$REPORT_SHA" \
  --allow-tag google --allow-tag amazon --allow-tag cloudflare \
  --max-growth-bps 10 --allow-unverified-bgp
```

The optional unverified-BGP flag permits the existing HTTPS-only snapshots
and is recorded; IPinfo still requires checksum verification. A separate
run with one allowed tag verifies selective application. An independently
copied deployed DAT can be used as baseline only if every tag's exact coverage
matches the bundle baseline; otherwise the candidate must be rebuilt from
matching snapshots. The command rejects changed converter binaries and
existing output bundles. Result: staged/geoip-staged.dat and stage-report.json
in a private directory. Do not copy these files to published locations.

The report pin is a local integrity and review binding, not a signature or
licensing authorization. The current stage does not prove BGP observation
freshness, run RPKI, authenticate upstream snapshots, or permit redistribution.
It does not re-run the BGP algorithm; it relies on the reviewed candidate
builder and independently verifies its reported DAT difference.
No automated updater integration yet. Converter compatibility for the DAT
input + text overlay must be checked on the actual server.
