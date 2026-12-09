# P2.7f.3a: same-pin daily controller integration

Checkout-only, no changes to update-all.sh, installed code, services, timers,
real Candidate eligibility or redistribution. Under the existing global lock,
the rehearsal activates a known historical MaxMind surrogate in a copied
public channel, runs independent MaxMind generation/cache, keeps the eligible
surrogate, then runs the cache again and falls back when eligibility is false.
Both independent DAT and its semantic manifest must agree with the existing
verified pin. Independent publication timestamps need not match; the canonical
pinned metadata remains untouched. A changed baseline digest is rejected before
any public switch or pin write. Build failures propagate rather than being
treated as eligibility failures. Existing integrity and journal gates remain.

This is the unchanged-pin portion of daily integration, not the daily
production writer. It deliberately does not rotate a pin or automatically
publish a new baseline. P2.7f.3b and P2.7f.4 must define new-digest staging,
provenance, previous-baseline regression checks, crash recovery and retention
before production integration. Controller timings are reported separately
from preparation and build; P2.8 is not accepted by this test.

Run scripts/rehearse_daily_controller.py --target <historical-maxmind-sha>
in the offline systemd sandbox with /opt/maxmind-updater read-only.
Requires the current MaxMind CSV/config to reproduce the pinned public DAT;
otherwise fail closed and retain the isolated workspace for inspection.
