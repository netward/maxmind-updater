# P0: Client GeoIP transaction

This is the first P0 change and does not modify the server builder, the
GitHub bootstrap, or the publication format.

## Behaviour

1. Take an exclusive lock with flock (default /run/lock/mmu-client.lock).
2. Download geoip.dat and its SHA256 over HTTPS with bounded curl retries.
3. Verify SHA256 before touching any destination.
4. Deduplicate destinations: shared Xray/Hysteria paths are written once.
5. Stage and snapshot each changed destination on its own filesystem.
6. Atomically rename staged files, restart the enabled dependent services,
   and verify active state using systemctl.
7. On failure, restore previous files and attempt to restart affected services
   if any restart was already attempted.
8. Write legacy .bak files only after successful completion.

## Configuration

INSTALL_XRAY and INSTALL_HYSTERIA select destination files. When omitted,
they default to the matching RESTART_* values for backwards compatibility.
RESTART_XRAY and RESTART_HYSTERIA independently control service restarts.
A common path is supported, with a single file change and separate restarts.
MMU_LOCK_FILE optionally overrides the default lock location.

Existing .env is preserved by updates. A destination symlink is rejected:
configure the actual regular-file location instead. Verify Hysteria ACL
references that file before enabling it.

## Testing

Run: python3 -m unittest discover -s tests -v

All offline tests mock systemctl/curl and use temporary directories. Test on a
disposable VPS before rollout to production.

## Limitations

A collection of distinct destination paths cannot be committed by one atomic
filesystem operation. systemctl is-active is not an application-level health
check. SHA256 does not prove that the DAT file is semantically valid. If
application configuration is faulty, restoring DAT might not restore service.
The server publication process is still non-atomic across DAT and SHA256.
