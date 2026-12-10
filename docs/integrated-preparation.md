# P2.7g.3b.4d.1 — integrated MaxMind and module preparation

PR61 host accepted exact 6809895e8e8b8592391ee8600bc9a244956864e2:
476/476 64.732s, three private writers blocked, one reader SIGKILL,
three locks reacquired, two synthetic private payloads deleted.
Emergency10.400s no-op, runtime109.888s CPU109.177s peak414.6M swap0.
Evidence /root/mmu-routinator-test.DZQMZ4Ss/private-lease-acceptance-bdfKEe.
Actual RPKI deletion remains pending.

Fetch GeoSite and RIPE with existing HTTPS/checksum protocol into a new
private directory; separate offline rehearsal verifies retained checksums.
One copied MaxMind CSV snapshot feeds both GeoIP and actual module render.
Separate module fingerprint includes external payloads and checksum files,
CSV, config and generator code. Seal module bytes with SHA256, size and
fingerprint. Preparation outside publication lock; emergency invalidates
both tokens. Recheck provenance outside publication lock, seal bytes
inside it. Two separately fenced commits: GeoIP then module. No joint
atomic transaction; interruption between them can leave different input
epochs, subject to next integration/crash stage. Same module digest is
no-op. Existing legacy updater lock protects live input stability during
host exercise. No deployment, no actual Candidate promotion. Network
fetch is separate; offline rehearsal uses historical surrogate and
current live MaxMind CSV; expects built DAT equal current live digest.
Source checksums establish transfer integrity, not independent signatures.
