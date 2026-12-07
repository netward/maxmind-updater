# P2.6f.4b — separate manual staged services

This change builds on P2.6f.4a. It adds two installed oneshot units:
mmu-geodb-prepare.service and mmu-geodb-activate.service. Both use the
same private staged CLI and default private root /root/mmu-private-candidates.
They have no timers, no automatic activation, no [Install] section and no
dependency that starts production services or Routinator. After= only orders
jobs already in the transaction. Existing production behavior is unchanged.

Prepare timeout: 45 minutes. Activate timeout: 10 minutes.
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
