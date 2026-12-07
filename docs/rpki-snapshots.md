# P2.6f.5a — private RPKI snapshot store

First additive step toward a sequential RPKI pipeline. This draft captures from
the existing trusted loopback Routinator instance; it does not start or stop it,
change its config, enable a timer, alter production publication, or integrate
the snapshot into DAT preparation yet.

Use a separate test checkout and private root. Preserve the existing checkout
if it contains a prepared DAT, because adding Python source changes its code
fingerprint.

```bash
python3 server/providers/rpki_snapshot.py capture --root "$SNAP_ROOT" --config "$TEST/maxmind/config.yaml"
python3 server/providers/rpki_snapshot.py inspect --root "$SNAP_ROOT" --config "$TEST/maxmind/config.yaml"
```

Capture checks both status samples, all five TALs, counts and freshness using
the existing Health Guard. It requires a coherent completed validation across
the export. The first generation can seed count history from a legacy
rpki-health.json in the same private root; otherwise it explicitly bootstraps.
The source is local HTTP, not an independently authenticated remote validator.

Each generation includes the original VRP export, both parsed status samples,
accepted health and a manifest. All payload hashes and sizes are checked on
read. The current pointer is atomically replaced only after the generation
has been written and synced. Failed pre-commit captures preserve the previous
pointer; a complete orphan may remain after a pointer-write failure. No
automatic retention is implemented in this stage. Corrupt current generations
fail closed and are not silently replaced or rolled back.

The content hash describes effective ROV authorization tuples, not the exact
raw set: row ordering, timestamps, duplicates and dominated maxLength values
for the same prefix/ASN are ignored. Raw SHA256 still binds every export byte.
Expiry is conservatively measured from the start of validation. Historical
health is replayed at capture time; current reads enforce freshness and the
current health policy. Expired generations can still provide verified count
history for the next refresh. Inspect uses no network. A shared lease prevents
a concurrent writer.

Next: P2.6f.5b managed short-lived Routinator, P2.6f.5c DAT integration and
snapshot pinning, P2.6f.5d orchestrator and retention. Keep the existing daemon
and production timer unchanged until those stages are verified. No public
redistribution or external client testing is authorized by this change.
