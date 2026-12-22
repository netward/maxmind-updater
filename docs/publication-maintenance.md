# P2.9 — bounded maintenance of coordinated hot releases

The [writer](publication-writer.md) and [migration](publication-migration.md)
must already have produced an enrolled MaxMind publication and a verified
HTTP export. Only the private hot `geobase/releases` and
`geobase/module-releases` trees participate. The cold baseline, HTTP export,
legacy publication, failed workspaces, private providers and acceptance
evidence remain outside the deletion scope.

Set `retention.enabled` and `disk_guard.enabled` to true **before** migration.
Choose the reserve, `keep_last` and `min_age_hours` in the same pinned
configuration. The grace period is at least 48 hours. Use a trustworthy
host clock. Keep all writers coordinated and choose a maintenance window.
The scan holds the existing global, prepare and publication locks while
checking historical data. Measure contention separately for P2.8.

## Review

Use the approved deployment digest and the same paths as the writer.
The equivalent checkout entry point is `server/publication_maintenance.py`.
Store the JSON outside managed roots. Progress goes to standard error.

```bash
umask 077
maintenance=(/usr/bin/python3 -I -B /opt/maxmind-updater/publication_maintenance.py
    --destination /var/lib/mmu-publication --export /var/lib/mmu-export
    --plan-sha256 "${APPROVED_PLAN_SHA256:?}" --max-remove 2)
"${maintenance[@]}" > maintenance-review.json
```

By default the command only reviews. It leaves generations and observations
unchanged. Check `plan.export`, the policy, `protected`, `observing` and every
`deletions` entry. The limit is a combined count across both stores. The
default allows two releases, the size of one changed pair. Exceeding it
stops the entire operation before fencing. Use `--max-remove 0` in the
array for an observation-only cycle with no eligible releases.

## Apply one reviewed decision

Only after a separate review, supply the returned `maintenance_sha256`.
Keep the same arguments, including the removal limit. The installation pin
and maintenance digest serve different purposes. Never pipe a fresh review
directly into apply.

```bash
read -r -p 'Reviewed maintenance SHA256 > ' reviewed
"${maintenance[@]}" --apply "${reviewed:?}" > maintenance-result.json
```

An approved observation cycle starts the grace clock for new unprotected
releases. Every apply fences once, even if `removed` is zero. Each later
cycle needs a new review. An intervening generation, inventory drift, lease
change, changed policy or newly eligible digest invalidates the decision.
The plan excludes the wall time of *new* observations so approval can
survive the human review interval. Existing observations and selected
directory identities are bound. Each invocation uses a single time sample.

Before deletion the command verifies every hot release, the active pair,
the baseline, leases, export identity and bytes, available space and
absence of pending transactions. It repeats selection under the same lock
and delegates to [transactional retention](transactional-retention.md).
Afterwards it compares the remaining inventory and observations to the
expected set, then verifies generation and delivery again.

Deletion is durable **per release**. Interruption can leave part of the
batch committed. Preserve receipts and inspect any pending transaction.
Use the [writer recovery procedure](publication-writer.md#recovery) before
requesting another review. Never reuse an earlier approval or erase scratch
to unblock a review.

## Optional scheduling

The [service](../deploy/examples/mmu-publication-review.service) and
[timer](../deploy/examples/mmu-publication-review.timer) are uninstalled
examples for daily **review only**. They never supply an apply digest.
Adapt both data paths and the lock paths together. The service expects
a root-owned private `/etc/mmu-publication-review.conf` containing only
`MMU_PUBLICATION_PLAN_SHA256=<reviewed migration digest>`. The example
allows write access only to the three existing lock files within the
managed paths. Review the system journal and alert on failures, including
lock contention. Test in isolation before any separately approved schedule.

This step automates selection and verification. Unattended deletion, live
timer operation, host recovery under load and production latency still
require independent acceptance.
