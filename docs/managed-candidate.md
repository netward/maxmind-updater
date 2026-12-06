# Managed private candidate builds

Disabled by default. Existing configurations and normal published GeoIP remain unchanged. Set `candidate_build.enabled: true` and explicitly set `allow_unverified_bgp: true` only for private experiments with HTTPS-only BGP snapshots. Place the five evidence SQLite databases in `/root/mmu-private-candidates/evidence` (directory mode 0700). The updater invokes the candidate step after normal publication and retention, under the same lock. Failure marks the update failed but does not roll back an already published baseline. No candidate publication or provider download occurs. Every successful run creates a separate private bundle; manage disk retention manually. Prefer testing the standalone command first. No freshness enforcement yet.

Standalone: `python3 /opt/maxmind-updater/providers/managed_candidate.py`.
