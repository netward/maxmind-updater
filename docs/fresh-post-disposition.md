# Fresh planning after outer disposition

P2.7g.3b.4d.2b.3c.4 covers a previously archived outer receipt or execution scratch in an isolated workspace. The planner answers which operations remain against the **current verified state**. A result carries no publication or promotion permission. It has a distinct proposal kind and cannot pass the original execution contract.

## Evidence and lock ordering

1. Select the accepted disposition report by an independently verified SHA-256. The CLI acquires the legacy global updater lock. When calling `rehearse_post_disposition.rehearsal` directly, the caller holds this lock.
2. Keep the report, execution workspace, original planning workspace, frozen inputs, cache origin, configuration and checkout stable. The original workspace path is part of the archived receipt. The rehearsal uses that path and checks full file hashes of all four trees before and after planning. Linux exclusive advisory locks use existing read-only file descriptors. A missing or busy lock stops the run.
3. Under the preparation lease, capture the complete generation, baseline pin, GeoIP and Module snapshots under the publication lock. Refuse active intents, unfinished staging, lower transactions and generation drift. Check the selected outer archive against the hash and state in the report.
4. Reconstruct the historical proposal from the original integrated archive and selected inputs. Recheck exact receipt bytes, operation prefix and fence gap, including both records for an uncommitted next receipt. Recompute the endpoint classification and the canonical archive. Check the sealed outputs, active files, immutable copies, protected baseline, independent cache, converter and input fingerprints.
5. Under publication lock again, recheck all blockers, state and both archives. Build a deterministic proposal using the verified endpoint. Rebuild and compare every canonical byte on revalidation. A later fence invalidates the proposal even when the file digests are unchanged.

The read path never calls archival cleanup, recovery, execution, or generation advancement. Abandoned admission can leave the original epoch intact. The new proposal still binds the scratch archive and prior proposal hash.

## Acceptance matrix

| Source | Case | Observed state | Remaining operations | Predicted generation |
| --- | --- | --- | --- | --- |
| PR70 | geo-rollback | old-old G6 | GeoIP, Module | 8 |
| PR70 | module-rollback | new-old G7 | Module | 8 |
| PR70 | module-forward | new-new G7 | Audit only | 7 |
| PR72 | missing-receipt | new-old G5 | Module | 6 |
| PR72 | emergency | new-old G6 | Module | 7 |
| PR72 | admission-scratch | old-old G4 | GeoIP, Module | 6 |
| PR72 | torn-receipt | new-old G5 | Module | 6 |

The final column assumes one successful fenced commit per remaining operation. No such commit occurs during planning. The PR71 retry report format is accepted when the original workspace still exists.

## Offline rehearsal

Use the original Python runtime and unchanged fingerprinted source files with network disabled and evidence mounted read-only. For example, with `REPORT` set to the absolute path of an accepted JSON report and `EXPECTED_SHA256` set from its audited archive, run the following command from the checkout.

```bash
/usr/bin/python3 -E -s -B scripts/rehearse_post_disposition.py \
    --report "$REPORT" --report-sha256 "$EXPECTED_SHA256"
```

Check the output scope `isolated-post-disposition-planning`, source report hash, disposition hash, proposal hash, endpoint, remaining operations, token and generation. Require `repeat_identical`, `workspace_unchanged` and `source_unchanged` to be true. The CLI uses the installed config and frozen PR65 inputs. It does not check upstream freshness, deploy a writer, modify production or establish an Emergency SLA. Never substitute a newly computed report hash for the independent selection after a mismatch.

Run the local regression with `python3 -m unittest discover -s tests -p test_post_disposition.py`. The tests use isolated fixtures and real process termination to create the dispositions. The CLI itself only reads an existing result.
