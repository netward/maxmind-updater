import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from organization_policy import classifier, evaluate, load_rules

GROUPS = {"meta": {"mode": "contains", "names": ["Facebook", "WhatsApp"]},
          "google": {"mode": "contains", "names": ["Google"]}}
POLICY = {"schema_version": 1, "rules": [
    {"group": "meta", "asn": 32934, "names": ["Meta Platforms, Inc."], "reason": "reviewed alias"}]}


class OrganizationPolicyTests(unittest.TestCase):
    def test_scoped_exact_alias(self):
        c = classifier(GROUPS, POLICY)
        self.assertEqual(c(32934, " META PLATFORMS, INC. "), (frozenset(), frozenset({"meta"})))
        self.assertEqual(c(123, "Meta Platforms, Inc."), (frozenset(), frozenset()))
        self.assertEqual(c(32934, "Metaverse Meta Platforms, Inc."), (frozenset(), frozenset()))
        self.assertEqual(c(None, "Facebook"), (frozenset(), frozenset()))

    def test_alias_restores_agreement(self):
        r = evaluate([(0, 255, (32934, "Facebook, Inc."))],
                     [(0, 255, (32934, "Meta Platforms, Inc."))],
                     classifier(GROUPS, POLICY), GROUPS)
        g = r["groups"]["meta"]
        self.assertEqual(g["before"]["maxmind_only"], "256")
        self.assertEqual(g["after"]["both"], "256")
        self.assertEqual(g["alias_added"]["ipinfo"], "256")
        self.assertEqual(g["baseline_maxmind_addresses"], g["proposed_maxmind_addresses"])

    def test_no_ipinfo_promotion_and_reasons(self):
        r = evaluate([(4, 7, (10, "Other")), (8, 11, (32934, "Other"))],
                     [(0, 11, (32934, "Meta Platforms, Inc."))],
                     classifier(GROUPS, POLICY), GROUPS)
        g = r["groups"]["meta"]
        self.assertEqual(g["after"]["ipinfo_only"], "12")
        self.assertEqual(g["ipinfo_only_reasons"], {"missing_maxmind_asn": "4",
            "different_asn": "4", "same_asn": "4", "ambiguous_group": "0"})
        self.assertEqual(g["proposed_maxmind_addresses"], "0")

    def test_different_asn_same_group_is_not_asn_agreement(self):
        r = evaluate([(0, 15, (1, "Google"))], [(0, 15, (2, "Google LLC"))],
                     classifier(GROUPS, POLICY), GROUPS)
        self.assertEqual(r["totals"]["different_asn"], "16")
        self.assertEqual(r["totals"]["different_asn_same_groups"], "16")

    def test_ambiguity_is_explicit(self):
        r = evaluate([(0, 3, (1, "Other"))], [(0, 3, (2, "Google Facebook"))],
                     classifier(GROUPS, POLICY), GROUPS)
        self.assertEqual(r["totals"]["ambiguous_group"], "4")
        self.assertEqual(r["groups"]["meta"]["ipinfo_only_reasons"]["ambiguous_group"], "4")

    def test_invalid_and_duplicate_rules(self):
        rule = POLICY["rules"][0]
        for rules in ([rule, rule], [dict(rule, asn=True)], [dict(rule, group="bad")],
                      [dict(rule, names=[" "])], [dict(rule, reason="")]):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                load_rules({"schema_version": 1, "rules": rules}, GROUPS)

    def test_ipv6_exact_counts(self):
        g = evaluate([], [(0, 2**128-1, (32934, "Meta Platforms, Inc."))],
                     classifier(GROUPS, POLICY), GROUPS)["groups"]["meta"]
        self.assertEqual(g["after"]["ipinfo_only"], str(2**128))

    def test_bundled_policy(self):
        path = Path(__file__).resolve().parents[1] / "server/providers/organization-policy.json"
        c = classifier(GROUPS, json.loads(path.read_text()))
        for number in (32934, 63293):
            self.assertIn("meta", c(number, "Meta Platforms, Inc.")[1])


if __name__ == "__main__":
    unittest.main()
