# P2.7f.4d — transactional retention (isolated opt-in)

The internal transactional=True mode requires protect_baseline=True and
a canonical owner-private geobase and parent, outside installed/public
paths. Caller holds the global updater lock. The default CLI does not
enable this mode. Both stores and active/pinned releases must validate
before any recovery or removal. An unresolved publication journal blocks
retention. Journal switch, controller plan, pin/restore and legacy
retention reject unresolved deletion.

For one eligible digest, record exact file hashes and directory identity
in a fsynced intent, then rename the release within its store to a
reserved quarantine name and fsync the parent. Rename is removal commit.
Delete only verified remaining ordinary files (no links, foreign owner,
unknown entries or changed hashes), fsync after each unlink, remove
quarantine then intent. Retry discards a safe uncommitted preparation;
a committed intent before rename is cancelled and current policy
re-evaluated. After rename, retry finishes the authorized removal even
if policy changes, unless current active/pin safety fails. Unknown or
conflicting quarantine fails closed. Missing source and quarantine with
valid intent is treated as completed removal in the trusted private root.
Dry-run never mutates unresolved state. This is not adversarial tamper
resistance, and external concurrent writers are unsupported.

Host checks five SIGKILL boundaries on separate read-only PR43 evidence
copies, with actual old hot deletion after simulated 49h, cold copy,
new pin, independent cache, module and source preserved; fallback to pin
after recovery. Module deletion and policy re-evaluation also covered
with synthetic test releases. No cold store pruning, deployment, arbitrary
power-loss guarantee, active converter kill or latency acceptance.
