# P2.6f.4b — separate manual staged services

This change builds on P2.6f.4a. It adds two installed oneshot units:
mmu-geodb-prepare.service and mmu-geodb-activate.service. Prepare uses rpki_pipeline.py; activate uses staged_publication.py.
Both use the default private root /root/mmu-private-candidates.
They have no timers, no automatic activation, no [Install] section and no
dependency that starts production services or Routinator. After= only orders
jobs already in the transaction. Existing production behavior is unchanged.

Prepare timeout: 90 minutes (stop timeout: 90 seconds). Activate timeout: 10 minutes.
Both share the updater's nonblocking lock; simultaneous operations can
still fail busy. These are separate jobs, not concurrent snapshot workers.
Do not start them while the normal updater is running. On a server with
2 GiB RAM avoid running provider import, preparation and other heavy
tasks simultaneously.

The default mode is maxmind. After testing, optionally copy
/opt/maxmind-updater/geodb-stage.env.example to
/opt/maxmind-updater/geodb-stage.env (0600) and set MMU_GEODB_MODE=candidate
or auto. The mode applies to both units. No provider credentials are needed
in this file. To prevent duplicate private builds in the normal update,
explicitly add MMU_GEODB_SEPARATE_STAGE=true to its protected .env.
The default false retains the previous inline private candidate stage.
This flag does not affect production MaxMind or module publication.

Once installed and configured, manually start prepare, inspect its journal,
then start activate. No schedule is enabled by the installer. Remove stops
both new units and removes their installed files; private data and local
configuration remain unless application purge is requested.
Do not install this draft on a live server; use the transient systemd test
with a test checkout and private root first.

Activation can reject a changed completed RPKI validation or generation.
In auto mode it selects the staged baseline if the common inputs still
match. This does not deliver combined data to any external system.
A future scheduling step must deal with frequent RPKI updates and snapshot
pinning before enabling a timer or production mode.

## Final offline acceptance and systemd rehearsal (2026-12-07)

At ca8a942, orchestrator passed all 279 tests in 22.820s. Two-thread
Routinator TOML was validated with strict settings, loopback HTTP and
no RTR. The current snapshot held 1043985 VRPs (804234 IPv4, 239751
IPv6); all five TAL gates passed, bootstrap=false. Retention dry-run
protected three generations, with no deletion or resume targets.
The synchronized provider generation passed freshness checks.

Final offline prepare: 426.02s, max RSS 530444 KiB, exit 0.
Candidate activation: 19.331s (idempotent, already active digest).
Isolated strict rejection and auto fallback: 125.771s fallback;
whole acceptance 147.92s, max RSS 273472 KiB, exit 0.
Candidate SHA256:
13d103121cb7e45c0bf3fe4a531b6f635c83ac43dda4bdba03cf4c46dcb96f70
Baseline SHA256:
79c271dba8c112ca5a70290d4e8adb1b73ea47febfe05a856b0a4b07a2e9bc5e
Prepared archive SHA256:
83fc4aa457d8eff4ae8f3334ca3d970f62e0d85dfaaa4fd6373baed7ce234c13
The report matched the accepted VRP export SHA256. Per-group IPv4
additions: amazon 7168, google 208, cloudflare 512; IPv6 additions
in the same three groups. No address removals in those seven groups.
RPKI route observations across CAIDA and RIS: 69076 valid, 76 invalid,
857 notfound (not unique routes; reject_invalid is unchanged).
BGP input hashes are retained locally but upstream checksums were not
matched for the four BGP inputs; explicit opt-in remains required.

Next, with fresh prepared inputs and the same server Python sources,
run the isolated systemd rehearsal as root:

```bash
bash scripts/test-staged-systemd.sh "$TEST_BASE" "$SNAP_ROOT"
```

This is a oneshot transient unit with a 10-minute timeout, UMask=0077
and PrivateNetwork=yes. It reactivates the already accepted private
candidate and checks its SHA256 and validator absence. It does not
exercise the installed preparation unit, provider refresh, first-time
publication or fallback under systemd. The source fingerprint excludes
this shell test, documentation and tests, so no DAT rebuild is needed
solely for these changes. Do not retry expired or changed inputs by
disabling the freshness gates.

## Remaining production gates

The normal update-all.sh still publishes the MaxMind DAT and module
before the optional private candidate stage. Separate-stage=true only
suppresses that optional inline experiment; it does not switch the
public channel. The staged units have no timers and use the same
nonblocking updater lock as provider sync. After= does not acquire
the lock or launch dependencies. A real scheduled design must specify
job ordering, contention handling, input freshness, and failure policy.
Do not enable a timer or point a public web server at the private root.
Verify source redistribution permissions before public integration;
no license approval is implied by these tests. The production promoter,
rollback and client-facing compatibility need an independent review.
Actual age-eligible RPKI deletion remains untested on the host.

## Systemd host acceptance and upgrade gate (2026-12-07, 7c0c61c)

Host tests: 280/280 in 22.683s. The isolated systemd activation
passed with runtime 20.587s, total 21.28s, CPU 20.524s, cgroup
memory peak 137.2 MiB and zero swap. Active private DAT and archived
prepared ZIP hashes matched the previous acceptance. Public DAT
still equals the accepted MaxMind baseline (79c271d...); the flat
file, latest.json and version.json agree. No active jobs. The
packaged Routinator service is disabled and inactive. The existing
MaxMind timer is enabled but has no scheduled next activation in the
inventory; verify ActiveState before maintenance. Provider sync and
both staged units are absent, as is the installed providers directory
and default private root. New configuration sections are absent or
null. Public data occupies 299 MiB; 33 GiB free on the root filesystem,
but only 963 MiB available in /tmp (tmpfs).

The installer now preflights all six installed unit files and acquires
the same nonblocking updater lock before package or application
changes. It refuses with exit 75 on contention. This protects
cooperating operations, not arbitrary external writers. The installer
is still not a transactional package manager. Stop scheduling before
upgrade, ensure jobs are idle, preserve existing ACLs and take a
root-only backup of the installation (including .env) and actual
unit files/drop-ins. Do not copy test evidence into a public path.
Keep the existing config and .env; no opt-in to additional sources
or publication by default. Missing optional settings use code
defaults; explicit YAML null may fail validation and must be fixed
locally if present. Do not replace custom groups with the example.

Merge the full tested stack as one integration PR against main;
do not merge the intermediate draft versions separately into the
public branch. Verify combined CI and review before merge. Code
deployment and enabling public candidate publication are distinct
operations. The former can preserve the existing public MaxMind
channel; the latter needs source-license approval, scheduling and
rollback design. No new timers should be enabled during upgrade.
After upgrade compare public DAT, module, manifests, config and ACLs
with the backup before testing a normal update. An idempotent
private activation is not a first-time public release test.
