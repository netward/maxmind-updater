# P2.7 isolated host acceptance after PR72

Run this matrix on `orchestrator` only after independent review of the
PR72 archive and the full regression on the selected follow-up revision.
Use a fresh, clean, root-owned Git checkout. Keep the approved PR70 and
PR72 runs and their original archives under
`/root/mmu-routinator-test.DZQMZ4Ss`. Preserve the seven workspaces, their
PR64–66 inputs and `/root/pr72-retention-III-064aswty`. Never rerun deletion.

## Inputs and command

Use the reviewed full 40-character commit ID in `REVISION`. Set
`PR72_ARCHIVE` to the absolute archive path emitted by the PR72 four-case
runner and `PR72_SHA256` to its **independently accepted** 64-digit hash.
Computing a replacement approval from the current host bytes would
defeat the check. Run from the checkout root.

```bash
(
    set -Eeuo pipefail
    umask 077
    /usr/bin/python3 -I -B scripts/accept_p27_host.py \
        --revision "${REVISION:?}" \
        --pr72-archive "${PR72_ARCHIVE:?}" \
        --pr72-sha256 "${PR72_SHA256:?}"
)
```

The runner uses systemd-run, Git, the installed GeoIP converter, current
MaxMind Country and ASN CSVs, enabled module and build cache, the frozen GeoSite/RIPE files,
the service configuration, Python with PyYAML and ijson, OpenSSL, curl
and standard Linux client tools. Use an idle maintenance window. The
worker holds the existing global updater lock, so concurrent scheduled
operations can report busy. No timer or live service is stopped or
started by this runner. The transient unit has private networking with
loopback, read-only host paths, private temporary space and one writable
run directory. The installed `.env` is inaccessible.

## What must pass

1. Confirm the selected checkout, Retention III result and journal
   and the operator-selected PR72 archive. Match all
   26 PR72 members to the retained files, including its 598-test log.
2. Plan [migration](publication-migration.md) before the seven rehearsals.
   Verify the legacy layout, including the optional installer notice.
   Reserve at least 10 GiB plus the verified legacy copy size and at
   least 2 GiB of working headroom. The private config enables the
   10 GiB floor for subsequent build steps and preserves stricter limits.
3. Check the pinned PR70 archive and the shared historical source.
   Run [fresh planning](fresh-post-disposition.md) twice per endpoint on
   read-only historical inputs. Preserve the original config, Python and
   fingerprinted source bytes. Any drift stops the run.

| Source | Case | Observed state | Proposed operations |
| --- | --- | --- | --- |
| PR70 | geo-rollback | G6 old-old | GeoIP, module |
| PR70 | module-rollback | G7 new-old | module |
| PR70 | module-forward | G7 new-new | audit only |
| PR72 | missing-receipt | G5 new-old | module |
| PR72 | emergency | G6 new-old | module |
| PR72 | admission-scratch | G4 old-old | GeoIP, module |
| PR72 | torn-receipt | G5 new-old | module |

4. Recheck capacity and the original plan pin before staging any copies.
   Enroll a fresh private destination. Run the coordinated writer from
   current local CSVs plus the frozen external files bound by PR70.
   Require a fresh DAT build equal to the selected live DAT, followed
   by a cache hit with unchanged epoch and [export](publication-export.md).
5. Exercise the [actual client](publication-e2e.md) over loopback HTTPS,
   including corrupt input rejection, failed commit rollback, repeat
   and legacy repair. Retire the isolated enrollment. Recheck both
   channels of the original publication and the retired deployment.

## Results and limitations

The command prints the private run path before invoking systemd. Follow
`progress.jsonl` there. A successful command prints the SHA-256 of
`evidence.tar.gz`. The archive contains only seven planning reports, the
migration receipt, first and repeated writer summaries, client report,
retirement record, final verdict, progress log and `SHA256SUMS`. Keep
`service.log` local for diagnosis. Avoid submitting the entire run
directory, which contains licensed input and output data.

On failure the controller returns a nonzero status and prints the log
locations. The last progress entry identifies the stage that started.
Inspect the final exception in `service.log` locally. Preserve a failed
attempt for review. Each invocation uses a new directory.
A pass establishes isolated behavior with real local inputs and a
temporary TLS server. It confers no Candidate promotion, upstream
freshness, production cutover, deployed-origin validation, real service
restart or P2.8 latency approval.
