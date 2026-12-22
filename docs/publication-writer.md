# P2.7g.3b.6 and P2.7g.4 — coordinated MaxMind publication

This branch adds an opt-in path to the scheduled server. The legacy path
remains the default. Neither a Git checkout nor an installer run enrolls a
publication, selects the new mode, changes HTTP routing or activates a timer.
All tools in this path keep private providers out of public distribution.

## Release gates

| Work | Implementation | Remaining evidence |
| --- | --- | --- |
| PR72 boundary disposition | Four isolated SIGKILL cases | Original PR72 host bundle and independent review |
| [Fresh planning](fresh-post-disposition.md) | Recompute remaining operations at a verified epoch | Seven real PR70/PR72 endpoints |
| [Deployment and migration](publication-migration.md) | Plan, verify, enroll, abort and retire a private copy | Host bootstrap, retirement and prior route preservation |
| Production writer | Installed dispatcher, MaxMind builder, sealed module, receipt checks, recovery and retention | Host repeat, failure review and separately approved cutover |
| [Public delivery](publication-export.md) and [client](publication-e2e.md) | Paired projection, TLS acceptance, negative cases and rollback | Real reverse proxy, both live destinations and service health |

Run the [offline host matrix](p27-host.md) before considering deployment.
The historical source reports depend on exact converter, Python, config,
input and source code fingerprints. A new source plan never authorizes
the private Candidate or a write. No automatic replay follows archival.

## Ownership and ordering

```mermaid
flowchart TD
    G["Global updater lock"] --> Q{"Configured mode"}
    Q -->|legacy| L["Existing update pipeline"]
    Q -->|maxmind| P["Check enrolled identity and pin"]
    P --> D["Refresh and verify MaxMind CSV"]
    D --> S["Preparation lock and input snapshot"]
    S --> B["Independent DAT build or cache hit"]
    S --> M["Render and seal module"]
    B --> V["Recheck both fingerprints and generation"]
    M --> V
    V --> A{"GeoIP changed"}
    A -->|yes| C["Durable cycle and GeoIP commit"]
    A -->|no| F{"Module changed"}
    C --> F
    F -->|yes| T["Fenced module transaction"]
    F -->|no| U["Audit active pair and both pins"]
    T --> U
    U --> H["Verify export and switch current"]
    H --> Z["Remove owned temporary inputs"]
```

The global updater lock protects legacy inputs. A caller of the Python API
must hold that lease or supply exclusively owned offline data. The shell
passes the open file description on descriptor 9. The writer validates its
inode and acquires the same flock. The coordinator verifies installation
identity before and after each lock acquisition. The lock order is global,
prepare, publication. Only the short compare and commit phases, state checks
and export hold publication. Preparing a snapshot does not confer authority.

GeoIP activation consumes one generation when its digest changes. A changed
module consumes another generation. A verified no-op consumes none. A
same-DAT rebuild has to match the pinned group and tag metadata and report.
Previously inactive immutable GeoIP targets require explicit reconciliation.
The writer refuses to overwrite a collision. Unchanged payloads in the
export are checked before reuse.

The two private commits are independent. If the second fails, clients still
see the previous verified export. Only an audited pair can switch the one
HTTP pointer. Separate HTTP requests can span that switch. Old immutable
files remain available. No power-loss, concurrent uncoordinated root writer,
upstream freshness, licensed redistribution or 30-second fallback claim
follows from this mechanism.

## Controlled activation after approval

1. Test the exact revision in a new checkout. Run the existing PR72 regression
   and four host cases, the full branch regression and the offline P2.7 matrix.
   Preserve both evidence archives. Review the real source, storage reserve,
   transfer rights and rollback route before deployment.
2. Quiesce all writers, timers and legacy copies. The server installer copies
   the runtime dependency list into a private directory and preserves existing
   config, environment and ACLs. Verify the installed files match the accepted
   tree. Keep the old URL and a complete copy of the old application.
3. Require MaxMind Country CSV, the normal output at
   `<base_dir>/geobase/geoip.dat`, both metadata flags, an enabled build cache
   and `module.enabled: true`. Forced rebuild mode is refused. Set the required
   disk guard and retention policy **before** approving migration. A configuration
   change requires a new review. Follow the [migration contract](publication-migration.md)
   for the exact source plan, bootstrap and external 64-digit plan pin.
4. Choose a new sibling HTTP export with a trusted parent. Keep the private
   publication and legacy roots separate. Validate the installed CLI with the
   approved values. This check holds the global updater lock and does not
   refresh or publish any data.

```bash
writer=/opt/maxmind-updater/publication_writer.py
private=/var/lib/mmu-publication
export_root=/var/lib/mmu-export
args=(--destination "$private" --plan-sha256 "${APPROVED_PLAN_SHA256:?}")
/usr/bin/python3 -I -B "$writer" check "${args[@]}" --export "$export_root"
```

5. For the separately approved trial, set all four `MMU_PUBLICATION_*` entries
   together with `MMU_GEODB_SEPARATE_STAGE=true` as shown in
   [the example](../server/.env.example). Keep private jobs separate and
   quiescent until their own review. The daily entrypoint checks enrollment
   before downloads, then fetches fresh GeoSite and RIPE pairs, renders the
   module against the same copied MaxMind inputs as the DAT and runs the
   coordinated writer. A failed check exits without legacy fallback.
6. Verify both hashes, unchanged repeat and [local TLS client checks](publication-e2e.md).
   Exercise the [HTTP template](publication-export.md) on staging. Validate
   the public origin independently with the reviewed pins, including an
   unauthorized request. Restore the legacy web route on discrepancy.
   Keep the old immutable URLs available for in-flight clients. Only after
   explicit operator approval change live routing or resume the timer.

## Recovery

Stop scheduled and manual writers. Establish that the service cgroup and
any converter children are drained. Preserve the private base, both locks,
evidence and the previous export. Inspect the active pin, last HTTP pair,
generation and any transaction journals. Do not remove a lock, manufacture
a marker, rewind an epoch or promote preparation scratch.

For an active `coordination/.integrated-cycle.json`, review and select its
exact SHA-256. Recovery accepts a selected, canonical cycle only. The
selected live record binds the prior state and sealed input hashes.
A clean boundary can finish from that frozen snapshot without fetching,
rebuilding or using later CSVs. A pending lower transaction is reconciled
under a fresh fence. An ambiguous pre-journal fence is explicitly invalidated
before verified stale disposition. An unsupported or corrupted record stops
the operation. Review unknown generation or admission scratch separately.

```bash
/usr/bin/python3 -I -B "$writer" recover "${args[@]}" \
    --intent-sha256 "${REVIEWED_INTENT_SHA256:?}"
```

If no integrated intent exists, omit the intent argument. This is also the
path for a module-only interruption or abandoned input preparation. The
command retains interrupted stages in a new private directory. It does
not switch the client export. Verify the result before requesting a fresh
cycle. Check the pointer separately after an uncertain HTTP switch.

The explicit `retain` action requires the pinned retention policy to be
enabled. It fences and rechecks the active pair and uses transactional
retention with durable release leases and baseline protection. It is
separate from scheduled publication. It never prunes the export, cold
store, failed stages or external evidence. Budget those separately until
automated retention is accepted. For rollback, restore the previous HTTP
route, retire the deployment with the original plan pin, and remove all
four coordinated settings before restarting legacy operation.

P2.8 latency, P2.9 automated operations and actual RPKI deletion acceptance
retain separate gates.
