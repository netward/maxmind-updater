# P2.7f.4c — publication journal phase reconciliation

Checkout-only, under the global updater lock, in an exclusively owned private
geobase. The three reserved phase names are mutually exclusive. PREPARING
precedes endpoint writes, PENDING contains the durable intent, DONE follows
verified rollback or commit. Recover PREPARING/DONE only after validating
the complete active immutable release and flat endpoints, all scratch
entry names/types/ownership/link counts, and any surviving intent against
the current side (including backup). Unlink only known scratch files,
intent last, fsync directory updates, and allow retry after partial cleanup.
Empty or partially cleaned phase directories are accepted only in the
trusted private root with coherent active publication; phase names are not
a proof of external provenance or protection against arbitrary tampering.
Conflicting phases, unknown entries, unsafe paths and inconsistent endpoints
fail closed. PENDING recovery retains its existing latest.json commit rule.
Switch and retention still refuse unresolved phases until recover succeeds.

Seven real process-kill boundaries: preparation created/partial/ready,
pending before/after latest.json, done renamed/partial. Unit tests also
kill recovery during preparation cleanup and rollback cleanup. Host
rehearsal copies verified prior PR43 evidence read-only, pins the copied
baseline and checks it after each case, verifies the retention guard while
journal exists and preserves source publication and module. No production
deployment, power-loss claim, automatic deletion of foreign artifacts,
or latency acceptance. Full retention interruption remains P2.7f.4d.
