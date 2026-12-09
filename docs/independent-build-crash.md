# P2.7f.4b — independent build/cache interruption recovery

Checkout-only, under the global updater lock, with the installed source
read-only and no network. The independent workspace is private and must be
exclusively owned; reject symlinks, nonregular files, foreign owners and
hardlinks. Retry removes only known atomic/release staging artifacts inside
that workspace. On a miss all generated intermediates are disposable and
regenerated. Existing digest-named immutable directories are never removed
or overwritten; strict reuse validates metadata and exact report bytes
against the fresh build, rejecting mismatches instead of recording success.
The old success record is removed before rebuild; the independent cache
directory is fsynced after invalidation and success-record commit.

The host rehearsal kills a child at selected explicit checkpoints, waits
for SIGKILL, checks the presence/absence of the success record, retries,
then verifies a hit and cache output hashes. Before cache commit a retry
rebuilds; after cache commit it verifies and hits. Uses real CSV/converter,
requires resulting DAT equal the current known live MaxMind, and validates
prior PR43 pin/cache evidence without altering it. Each case uses a fresh
private workspace. Test fixture coverage also includes invalidating an
existing record, stale ASN staging and corrupted immutable metadata.

Not a general power-loss guarantee: the checkpoints are after converter
exit or outside converter execution. Recovery of a converter still
running after its parent is killed, arbitrary instruction boundaries,
public journal recovery and interrupted retention remain separate.
No production mode switch, writer integration, install or promotion.
