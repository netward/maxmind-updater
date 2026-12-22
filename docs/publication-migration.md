# P2.7g.3b.5 — MaxMind publication migration

The migration copies the **verified legacy publication** into a new private
writer directory. The old writer, its files and its current HTTP route remain
in place until a separate cutover. The CLI has no network, systemd, Nginx
or provider promotion action. The private root must stay outside the web
tree. Serve only the explicit delivery export.

## Before enrollment

1. Inventory all writers. Quiesce the daily timer, manual publisher,
   standalone release retention, rollback utilities, cache writers, deploy
   jobs and any old copies of the updater. Keep the legacy root frozen
   until rollback acceptance. Never point an old binary at the new store.
2. Keep the original configuration file. Preserve ACLs on the old directory.
   The new destination must be absent and absolute, outside the legacy
   geobase, `/opt`, `/var/www` and `/usr/share/nginx`. Its existing parent
   must belong to the invoking user with no group or world write access.
   Use trusted local filesystems with working flock, rename and directory
   fsync. Both the CLI and legacy updater must share the same existing
   regular `/run/lock/maxmind-updater.lock` inode.
3. Establish that the legacy GeoIP publication is MaxMind-only using the
   accepted build records. A syntactically valid DAT, an internally
   consistent manifest and a matching hash cannot establish its historical
   origin. The operator's approval binds that decision to specific bytes.
   Private Candidate data stays in its own channel. Country mode
   `builtin` is refused. ASN-only `none` is supported for migration of a
   complete publication, subject to the writer's own input requirements.
4. Save the review output outside all managed roots. The example uses an
   installed copy of the utility. The same commands work from a checkout
   by changing the script path.

```bash
umask 077
script=/opt/maxmind-updater/publication_migration.py
config=/opt/maxmind-updater/config.yaml
destination=/var/lib/mmu-publication
python3 -B "$script" plan --config "$config" --destination "$destination" > migration-review.json
```

Review the source directory identity, target and parent identity, config
hash, expected space, active GeoIP and module digests, and file inventory.
The configuration digest preserves key order and contains no plaintext
settings. The plan includes every immutable GeoIP and module release,
its sidecars and manifests, the active flat endpoints and the optional
GeoIP backup. Current GeoIP tags and group counts are checked against
the DAT and generation report. Historical releases are checked for
consistent layout, manifest, checksum and payload identity. Unknown
entries and outstanding transactions fail closed. Existing retention
observations are validated but never reused across copies with new inodes.
The new store starts fresh retention grace periods. Existing client requests
for old releases need a separate HTTP transition window on the old route.

### Legacy installer notice

The [historical installer](https://github.com/netward/maxmind-updater/blob/2179fceb4373f46bafb07d2273bfd4d7f6fa2fee/install.sh#L129-L146)
created a 193-byte `README.txt` at the default path. Migration accepts
that exact notice only in the legacy root. It must be an owned regular
file with one link, no group or world write access and SHA-256
`2415f9727d508c236a5b3824cf3e4f79049e0d74142565062c92f2e0b45945ca`.
Leave it in place. The optional `source_only` entry binds its presence
and digest to the plan. Its bytes remain outside the copy budget, enrolled
tree, baseline store and HTTP export. Installations without this file
keep their existing plan format. A different notice, an unsafe file or
an unexpected entry stops the migration. Inspect the reported name before
retrying. Never delete an unknown file or pending journal to pass this check.

## Approved bootstrap

Enter the reviewed 64-character `plan_sha256` separately. Preserve it in
operator-controlled configuration outside the mutable destination.
Do not regenerate and automatically approve a changed plan.

```bash
read -r -p 'Reviewed plan SHA256 > ' approved
python3 -B "$script" apply --config "$config" --destination "$destination" \
    --plan-sha256 "$approved" > migration-installed.json
python3 -B "$script" verify --config "$config" --destination "$destination" \
    --plan-sha256 "$approved"
```

The migration checks the plan again under the global lock and reserves
the configured disk budget for independent copies. A sibling directory
named `.<destination-name>.migrating` holds the entire private store,
including the approval, the new immutable trees, an independent cold
copy of the active baseline and its pin, the authority marker, two
persistent lock files and epoch 1. The existing cooperative marker
schema protects the enrolled root. The separate migration receipt binds
the plan and directory, marker and lock identities. Bootstrap verifies
the staged and legacy bytes again before one directory rename followed
by parent fsync. No direct file replacement occurs in the legacy store.

The writer must validate enrollment **before** constructing a coordinator
and again under the publication lock. Existing installation, missing
generation, changed lock inode, incomplete migration, configuration drift
or retirement must never trigger initialization. Verification checks
installation identity and a positive generation. Live publication
validation and journal recovery remain writer responsibilities.
Changing the configuration requires a reviewed migration to a new
destination. The generation fence protects cooperating writers and
does not authenticate storage after privileged rollback or tampering.

## Interrupted migration and withdrawal

| Observed state | Operator action |
| --- | --- |
| Only the staging sibling exists | Inspect it, then use the exact approved abort command below. Abort moves it to private quarantine, preserving evidence. |
| Only the destination exists | Use verify with the approved digest. Success confirms that rename committed. Never run bootstrap again. |
| Both paths exist, or the approval is missing or torn | Stop and inspect the filesystem and retained evidence manually. Never infer authority from a partial stage. |
| Destination verification fails after use | Freeze writers, investigate lock and epoch history, and resolve or explicitly dispose outstanding writer intents. Never remove lock or marker files to force acceptance. |

```bash
python3 -B "$script" abort --config "$config" --destination "$destination" \
    --plan-sha256 "$approved"
```

After a committed enrollment, withdrawal is a separate **terminal**
operation. Quiesce the new writer and verify the old HTTP route, client
compatibility and acceptable age of the frozen legacy publication before
selecting it. Rollback takes the legacy lock then prepare then publication,
requires the exact original legacy snapshot, coherent current outputs
and pin, checked lease records and no unresolved coordination scratch.
It records the final digests and generation in `coordination/retired.json`.
Even a torn retirement marker blocks future starts.

```bash
python3 -B "$script" rollback --config "$config" --destination "$destination" \
    --plan-sha256 "$approved"
```

Select the legacy writer and route explicitly under the maintenance
window. Rollback leaves both trees, the export, every epoch and every
lock intact. Redeployment uses a different, empty destination. An
interrupted host or a copied store on the same filesystem still needs
an independent backup. These steps do not demonstrate power-loss safety,
source licensing or the P2.8 latency objective.

## Verification

```bash
python3 -B -m unittest discover -s tests -p test_publication_migration.py -v
```

Tests use disposable stores, actual lock contention and SIGKILL on both
sides of the directory rename. They do not touch an installed service.
