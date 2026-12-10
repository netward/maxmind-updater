# P2.7g.3b.3a — private input snapshot and prepared release import

PR54 host functional PASS at c921ecf: actual build 53.499s, overlap
28.899826s, child CPU delta28.6s, fallback28.900s incl lock wait65.816us,
commit33.802s. Host regression output absent in supplied paste; CI450/450.
Two vCPU, peak440.1M, swap27.5M. No production modification.

First narrow step of immutable preparation. Copy actual CSV and converter
into owner-private sibling snapshot, fsync, mark files read-only, verify
byte fingerprints (config and code also covered). Build from snapshot;
config is in memory and checkout is read-only during host rehearsal.
Keep preparation lock throughout. Validate previous baseline regression,
make two verified read-only copies in private stage outside publication
lock. Seal exact hashes and previous pin. Fallback invalidates token;
stale import is rejected with all files unchanged. Replan only same pin,
reverify source, snapshot, cache and seal outside publication lock.
Under publication lock CAS and fence, rehash sealed copies, require both
targets absent and same filesystem, rename each and fsync directories,
then unchanged durable handoff revalidates release and performs switch/pin.
Scoped DAT parse cache spans the single preparation/commit operation;
actual bytes always reread and hashed. Report timings; no latency promise.

Read-only files are cooperative immutability, not protection against root
or uncoordinated writers. Legacy global lock still protects source and
read-only mounts protect original evidence. No durable lease registry,
no restart/reuse after interrupted stage/import, no arbitrary power-loss
claim. A crash between renames or before handoff intent can leave
unreferenced releases; this prototype rejects collisions rather than
overwriting or deleting them. Next gate: durable prepared intent/leases,
restart reconciliation and contention acceptance. Do not deploy.
