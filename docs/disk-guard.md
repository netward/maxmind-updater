# P1.4: Disk guard

The server guard is enabled by default, also on existing configurations:

```yaml
disk_guard:
  enabled: true
  min_free_mb: 1024
  min_free_percent: 5
```

MB is interpreted as MiB (1024 squared bytes). The reserve is the greater of
the configured absolute amount and the percentage of filesystem capacity.
Available space uses statvfs f_bavail (not reserved blocks).
Each distinct filesystem has its own reserve; anticipated simultaneous
writes on the same filesystem are summed.

The normal pipeline checks download, work, current, generation, publication
and (when enabled) module release paths before acquiring sources. GeoSite and
RIPE are staged in the private work/ directory, not the system /tmp; each
source request budgets its configured maximum payload plus checksum. There are
additional checks before each MaxMind request, before module downloads, before
CSV extraction and activation, before GeoIP generation and before each
publication. CSV extraction budgets the validated ZIP members' uncompressed
sizes. Publication budgets new immutable and flat copies, GeoIP's prior flat
backup and report, with metadata allowances. Existing files are counted
conservatively even if the publisher can reuse a release.

A standalone read-only preflight:

```bash
python3 /opt/maxmind-updater/disk_guard.py
```

A rejection stops the operation before the guarded stage; it does not prune
releases automatically. The checks are not a reservation or quota: unknown
download sizes, concurrent writers, inode exhaustion, filesystem quotas,
mount changes and I/O errors can still cause failures. GeoIP and module
publication are independent transactions: GeoIP may have already committed
when a later module check fails. No guarantee of cross-artifact rollback.
