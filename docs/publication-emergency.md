# P2.8 — Recover the HTTP export from the active MaxMind pin

A [coordinated writer](publication-writer.md) can finish committing and
auditing a new GeoIP and stop before replacing the HTTP export's
`current` symlink. This command handles that specific gap when the
published module can stay byte-for-byte identical, including its public
manifest. It can also verify an already switched export and fence stale
work. It never selects a historical release, rolls back a bad active pin,
imports a cold release, activates a Candidate or changes routing.

## Preconditions

Use an isolated, enrolled MaxMind deployment and an existing
[verified export](publication-export.md). Keep the original migration
plan digest outside the deployment. Ensure exclusive administrative control
and stop scheduled writers for the rehearsal. After a writer crash, drain
its processes, preserve evidence and follow the [writer recovery
procedure](publication-writer.md#recovery) first. Unresolved stages,
journals, ambiguous coordination records and failed verification block
this operation. Review them separately. Never remove lock or journal files.

The command takes only the publication lock. It reads no legacy CSVs,
performs no downloads or builds and never runs retention. All writers must
participate in the same fencing protocol. A held preparation lease alone
does not block a switch. Once preparation has created a writer workspace,
this limited command refuses to proceed. It cannot guarantee availability
during the entire daily build.

## Review and apply on an isolated copy

Use the approved revision and paths for the rehearsal. The command does
not install software, enable a service or initiate a live deployment.

```bash
umask 077
tool=/opt/maxmind-updater/publication_emergency.py
args=(--config "${REHEARSAL_CONFIG:?}"
      --destination "${REHEARSAL_PRIVATE:?}" --export "${REHEARSAL_EXPORT:?}"
      --plan-sha256 "${APPROVED_PLAN_SHA256:?}" --timeout 5)
/usr/bin/python3 -I -B "$tool" plan "${args[@]}"
```

Check the export identity, generation, source and target snapshots, both
GeoIP digests and the unchanged module against independent records. The
read-only plan checks the installation receipt, current export, flat files
and immutable hot and cold releases. Its `selection_sha256` binds these
values. Only after review supply that digest separately.

```bash
/usr/bin/python3 -I -B "$tool" apply "${args[@]}" \
    --selection-sha256 "${REVIEWED_SELECTION_SHA256:?}"
```

Apply recomputes the plan under the same lock, advances the durable generation
even on a no-op, rechecks the private state and delegates the atomic pointer
replacement to the ordinary exporter. Earlier immutable URLs remain available.
An interruption can leave the fence advanced and the pointer on either side
of the switch. Preserve the output and any export staging files. Inspect
the pointer and run a fresh plan before retrying. Never rewind the epoch.
A changed module, including a timestamp-only change, requires the full
coordinated writer. An absent export also requires the normal writer.

## Interpreting a result

* The default publication lock wait is five seconds. `--timeout` accepts
  0 through 30 seconds. Zero requests an immediate attempt. Contention
  beyond the limit stops the operation before fencing.
* `elapsed_ns` measures execution from entry to the Python apply function
  through enrollment checks, lock wait, revalidation, fencing, projection,
  postchecks and lock release. `lock_wait_seconds` is part of that duration.
  CLI startup, configuration loading, review, prior recovery, network
  delivery and client polling are outside the measurement.
* `within_budget` uses the full elapsed nanoseconds and an inclusive 30 s
  threshold. `switch_within_budget` is null for a no-op. A successful
  switch over budget still reports functional success and a false timing
  result. The command never interrupts a commit at the deadline.
* Record failed attempts, timeouts, overruns and no-ops separately. Require
  distinct source and target GeoIP hashes and an independent read of the
  served bytes for switch acceptance. Local fixtures and isolated host
  measurements do not establish a sustained production SLA.
