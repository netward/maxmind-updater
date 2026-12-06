# P1.5: Manual rollback

Run on the server. List versions (metadata only):

```bash
python3 /opt/maxmind-updater/rollback_release.py geoip
python3 /opt/maxmind-updater/rollback_release.py module
```

Pass a full SHA256 to verify a target without writing. Add --apply to commit
the rollback. The command takes the same exclusive server lock as update-all.
Stop the timer before applying if the previous release should remain active;
the next normal update may republish the latest source data. Restore the timer
when ready. This is not a permanent version pin.

Both immutable payload and checksum, canonical manifest and file structure are
validated before committing. The flat files are staged with snapshots; latest
manifest is replaced last. The target directory mtime is refreshed for
retention. GeoIP and module are independent; rolling one back does not change
the other. Cache detects changed output hashes and rebuilds on the next cycle.
Clients will pick up the rollback on their next update; they can be run
manually. No new data is generated and no external download is required.
The prior flat GeoIP is saved in geoip.dat.bak. The command deliberately
permits old categories, so check that the target contains tags your clients use.

The staged-file transaction restores already replaced files on ordinary
exceptions. It cannot provide crash-atomicity across distinct paths or undo
a download by a concurrent client; the immutable manifest remains the commit
point. A recovery I/O error preserves snapshots for manual recovery.
