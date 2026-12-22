# P2.7g.3b.6 and P2.7g.4 — HTTP delivery of the committed pair

The coordinated writer keeps its transaction roots private. Under the publication
lock it verifies migration identity, a complete MaxMind generation and module,
and passes the selected digests to `server/publication_export.py`. The exporter
checks the authority marker, rejects unfinished publication, module, handoff
and retention transactions, then verifies flat and immutable payloads against
the same two digests. The caller owns the outer intent, eligibility and locking
checks. A successful export never grants Candidate promotion.

## Files and commit point

Use a dedicated missing leaf such as `/var/lib/mmu-export` outside the private
writer tree. Its parent must already exist, have its canonical path, belong to
the writer and deny group and other writes. First publication builds a complete
sibling tree and renames it into place. Existing directories need the private
enrollment record, exact layout, matching source and destination identities,
and a verified active snapshot. Never point export at the existing legacy site.

| URL | Export path relative to the destination |
| --- | --- |
| `/latest.json`, `/module-latest.json`, `/version.json` | `current/<name>` |
| `/geoip.dat`, `/module.txt` and their SHA256 files | `current/<name>` |
| `/releases/<sha>/geoip.dat` and checksum | `releases/<sha>/<name>` |
| `/module-releases/<sha>/module.txt` and checksum | `module-releases/<sha>/<name>` |

The exporter generates canonical metadata from the version, size, hash, timestamp
and relative artifact paths. It omits the build report, group inventory, extra
manifest fields, journals, inputs, backups and private releases. File copies
have independent inodes. The export directory is 0711, public directories 0755
and public files 0644. To restrict local reads to the web service and publisher,
place the export beneath a dedicated parent directory with 0710 permissions and
the web service group. Adjust both Nginx root paths to match.

Only the selected digest directories are added. On updates, a single relative
`current` symlink selects a verified `snapshots/<sha256>` directory. The hash
commits to both canonical manifests. Files and directories are synced before
the atomic pointer replacement. A single lookup sees one snapshot. Separate
requests can still span a switch, including the two manifest requests. Retained
immutable URLs let a client finish downloading either selected version.
Manifest mode checks the hashes before installing anything.

## Cutover and recovery

1. Keep the legacy site active while verifying the side-by-side installation.
   Require a clean writer result. Compare both SHA256 pins with the read-only
   `publication_export.inspect(destination)` result.
2. Run the [client acceptance](publication-e2e.md) with the export destination
   as the root. Preserve the result and the selected digests.
3. Before any separately approved live change, review publishing rights, the
   TLS certificate and the Basic Auth account. Adapt
   [the Nginx example](../deploy/nginx/coordinated-geobase.conf.example).
   Keep the default denial for every unlisted URL. Check the effective config
   with `nginx -t` and verify authenticated payloads and unauthorized requests
   on a staging listener. Retain the old configuration for rollback.
4. Only after explicit cutover, check both deployed clients and their installed
   digests. If the origin check fails, restore the previous web configuration
   and use the migration rollback procedure. Preserve both roots and receipts.

A retry after interruption revalidates the old visible pair and any staged
immutable directories before reuse. An identical committed pair returns
`changed=false`. A conflicting file or unsafe link stops the operation.
When the outcome is uncertain, inspect the current pointer and compare its
two digests before taking further action. The writer can have completed a
private commit while the web endpoint still serves the earlier pair.

Old snapshots and immutable URLs remain on disk. Budget up to two copies of
the new payload pair plus staging overhead per change. The configured disk
guard runs before staging. Interrupted runs may also leave private scratch
beneath `.staging` or sibling `.mmu-export-*` directories. They grant no
authority and are never reused automatically. Review them separately under
the retention policy. The exporter assumes a trusted local filesystem and
cooperating writers. SIGKILL tests cover process interruption, while power
loss, HTTP server configuration and actual client rollout need host evidence.
