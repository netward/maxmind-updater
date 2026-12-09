# P2.7f.3b: isolated baseline pin rotation

Three known MaxMind releases: previous baseline from an explicitly identified
private historical pin, distinct historical surrogate, and current baseline
reproduced from actual MaxMind CSV by the independent builder. No provider
Candidate, production writer, service or timer change. Under the existing
global lock, activate surrogate in a copied channel, build the new baseline,
validate against the previous MaxMind manifest, prepare verified immutable
hot and cold copies and atomically replace the pin only after both exist.
An existing hot release is reusable only with matching semantic metadata
and report bytes; no immutable overwrite. Old hot and cold releases remain.
A failed precommit pin write leaves old pin in place; staged complete copies
may remain and be reused. Retention and abrupt-death reconciliation are
not exercised here; P2.7f.4 must define those before production integration.
The controller retains eligible surrogate and later falls back to new pin.
The outer round trip restores the original copied public snapshot.

Run offline with --target, --previous-store and --previous. The historical
store must be a verified prior rehearsal, not arbitrary provider data.
Three distinct digests are required. No claim of production authorization
or latency acceptance. The independent build API is used directly in the
rehearsal; rotation's internal API assumes this trusted caller and lock.
