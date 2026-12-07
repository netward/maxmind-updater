# P2.6f.4a — staged private publication

Separate preparation and activation without introducing a public distribution
path. Existing update-all.sh, production manifest, clients and timers are
unchanged. This is a private rehearsal, not a production mode selector.

```bash
python3 server/providers/staged_publication.py prepare --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode candidate
python3 server/providers/staged_publication.py activate --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode candidate
python3 server/providers/staged_publication.py activate --base "$TEST/maxmind" --root "$SYNC_ROOT" --mode maxmind
```

Preparation performs the existing full coverage and provenance checks, and
requires the live Routinator health gate for a candidate. It atomically
replaces a single private, uncompressed ZIP (0600) containing baseline,
candidate, report and metadata. No extra permanent run generations are
created by the staging mechanism itself. A failed preparation before
replacement preserves the previous slot. The existing managed candidate
builder can create its normal run bundles and update the private cache/VRPs.

Activation never invokes the converter or rebuilds a DAT. It verifies
prepared archive layout, sizes and hashes, the same MaxMind CSV snapshot,
configuration, organization policy and Python source files. It accepts a
slot for at most 24 hours. Candidate activation requires the same active
provider generation, full database hash checks, freshness and the same
accepted VRP state/export and live completed Routinator validation. A
new completed validation or provider sync can therefore require a new
prepare, even if effective routes are unchanged. This is deliberately
strict for the initial experiment. An in-progress validation alone does
not invalidate the previous coherent, fresh completed payload.

Modes apply separately to prepare and activate. MaxMind requires no extra
provider; candidate is strict; auto falls back on known candidate preparation
or eligibility failures before publication. Activation fallback uses the
already staged baseline. Corrupt baseline, changed common inputs or expired
slot fail closed even in auto mode. Once publication is attempted, errors
propagate; no second write is attempted. Successful baseline activation
updates the existing baseline pin. Existing publication regression checks
still apply. Both CLI actions hold the normal updater lock; candidate use
also holds the provider generation lease. This is not yet a nonblocking
background preparation service.

To test automatic fallback without stopping real services, create a fresh
private root, copy only prepared-publication.zip there, and run activate
--mode auto with the same base/config/code. Missing generation rejects
candidate and activates the staged MaxMind in the isolated channel.
Do not expose either channel via Nginx or transfer the combined data until
source licenses are reviewed. Client compatibility and a separate service
schedule are subsequent work. The archive is integrity-checked local state,
not a signed artifact or a proof of legal data provenance.
