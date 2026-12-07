# Installed private candidate acceptance (P2.6f.6c.2 / 6c.3)

At main 6f0477d1148afeef9c95f33f35acf46a5200549d (PR #29), merge CI succeeded. Host installed 33 matching application files. A real offline strict candidate prepare finished in 430.36s (max RSS 485328 KiB; exit 0). All 258 reported tags have consistent address arithmetic and zero removals. Only amazon, google, cloudflare and microsoft changed. IPv4 additions summed by tag: 7168, 720, 512, 256 respectively; IPv6 additions equivalent to 5, 16.00286865234375, 13, 0 /48 blocks. RPKI route observations: 74940 valid, 75 invalid, 885 notfound. These are not distinct prefixes. All seven original public artifacts remained unchanged; both channels still selected MaxMind.

Reviewed archive SHA256: 34f8cb865db605a4af31e9f0291b1871446fe20ea10fa0c5887826ab53677063
Baseline: 79c271dba8c112ca5a70290d4e8adb1b73ea47febfe05a856b0a4b07a2e9bc5e
Candidate: ce20e3c9e467461d2aed2861623f76b631c5a47d18255fcf056909b827202da2
Report: 1404c80763789648a52ff211dc7d9a200b047b4ff51ea1aa4e0daa6015b8247d

The review checked report bytes and metadata, not the actual host DAT/ZIP bytes. The local acceptance script independently verifies ZIP payloads and active/private immutable files under the updater lock. It is intentionally specific to a first switch from the reviewed MaxMind baseline, not a general steady-state health monitor. It must not be used to replace runtime freshness or source validation.

Stop scheduled jobs, verify validator idle and current provider/RPKI freshness, preserve the archive, and run the new script with --phase before and the independently reviewed --archive-sha256. Then activate strict candidate using the installed activation unit with explicit candidate mode, never auto for this acceptance. Inspect the result and run --phase after, check all public artifact hashes against the original checkpoint and verify Nginx cannot read private files. Do not edit server Python/config between prepare and activation. No timers or publication changes are authorized by this PR.

## P2.6f.6d design gate

After successful installed activation, design a single coordinator that serializes provider sync, managed RPKI capture/shutdown, private preparation and activation. A systemd After= relationship alone is not a transaction. Either hold the existing global lock over the entire operation and use lock-aware internal entrypoints, or explicitly design safe inter-stage contention and input-generation checks. Do not recursively acquire the same lock. Keep public MaxMind publication independent for now. Auto fallback is limited to verified independent baseline and must never mask interrupted validator cleanup or publication commit failure. Add end-to-end failure tests (busy lock, failed sync, failed validator shutdown, changed inputs, stale archive, cancellation) before installing any new schedule. Keep the public timer disabled only for the maintenance window; restoring MaxMind-only scheduling is separate from enabling the private cycle. Source-license review remains a prerequisite to distribution.
