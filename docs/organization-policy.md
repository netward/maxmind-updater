# P2.5b: Organization identity shadow policy

Evaluates whole address ranges from private MaxMind and checksum-verified
IPinfo snapshots, not just bounded samples. It does not publish or change the
daily updater. Each curated rule matches an explicit ASN AND an exact,
case-insensitive organization name. Existing name-based groups remain intact.
Aliases are not global substring matches. The initial Meta rules cover two
observed ASNs; the list is not exhaustive and is not an authoritative registry.

```bash
python3 server/providers/organization_policy.py \
  --maxmind "$TEST/maxmind" --ipinfo "$TEST/data/ipinfo.sqlite3" \
  --config "$TEST/maxmind/config.yaml" \
  --policy server/providers/organization-policy.json
```

The report compares old and proposed group coverage for IPv4 and IPv6, quantifies
alias additions per source, separates IPinfo-only addresses with missing ASN,
different ASN, same ASN or ambiguous group membership, and preserves exact
decimal-string address cardinalities. Group matches may overlap; never sum group
counts as global coverage. Matching groups do not imply matching ASN.
Proposed MaxMind counts are diagnostic, not approved routing rules. No IPinfo
candidate is promoted. No BGP country inference or whole-range BGP validation.
BGP samples from reconciliation are not enough to promote entire ranges.
Use consistent snapshots and keep reports private. Review ownership, freshness,
license/attribution, and validate candidate artifacts before production integration.
