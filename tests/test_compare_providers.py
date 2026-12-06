import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from compare_providers import compare, segments, coalesce, matcher, groups_from


class CompareTests(unittest.TestCase):
    def test_partial_country_overlap(self):
        r = compare([(0,9,"RU"),(10,19,"US")], [(5,14,"RU"),(15,24,"US")], "country")
        self.assertEqual(r["categories"]["RU"], {
            "maxmind":"10","ipinfo":"10","intersection":"5",
            "maxmind_only":"5","ipinfo_only":"5","union":"15"})
        self.assertEqual(r["address_counts"]["same"],"10")
        self.assertEqual(r["address_counts"]["different"],"5")
        self.assertEqual(r["address_counts"]["maxmind_only_known"],"5")
        self.assertEqual(r["address_counts"]["ipinfo_only_known"],"5")

    def test_fragmentation_does_not_change_coverage(self):
        r = compare([(0,255,"RU")],[(0,127,"RU"),(128,255,"RU")],"country")
        self.assertEqual(r["categories"]["RU"]["intersection"],"256")
        self.assertEqual(r["address_counts"]["different"],"0")

    def test_overlap_same_label_union_not_double_counted(self):
        self.assertEqual(list(coalesce([(0,10,"RU"),(5,20,"RU")])),[(0,20,"RU")])

    def test_ambiguous_source_overlap_rejected(self):
        with self.assertRaises(ValueError):
            list(segments([(0,10,"RU"),(5,20,"NL")],[]))

    def test_ipv6_exact_big_counts(self):
        r = compare([(0,2**128-1,"RU")],[(0,2**64-1,"RU")],"country")
        self.assertEqual(r["categories"]["RU"]["maxmind"],str(2**128))
        self.assertEqual(r["categories"]["RU"]["intersection"],str(2**64))

    def test_asn_group_names_different_asn_same_group(self):
        g=frozenset({"google"})
        r=compare([(0,9,(1,g))],[(0,9,(2,g))],"asn",["google"])
        self.assertEqual(r["address_counts"]["different"],"10")
        self.assertEqual(r["categories"]["google"]["intersection"],"10")
        self.assertEqual(r["distinct_labels"]["maxmind_only"],[1])

    def test_unknown_not_conflict(self):
        r=compare([(0,9,None)],[(0,9,"RU")],"country")
        self.assertEqual(r["address_counts"]["different"],"0")
        self.assertEqual(r["address_counts"]["ipinfo_only_known"],"10")

    def test_config_groups_override_defaults(self):
        groups=groups_from({"groups":{"google":{"mode":"exact","names":["Google LLC"]}}})
        match=matcher(groups)
        self.assertIn("google",match("Google LLC"))
        self.assertNotIn("google",match("Google other"))
        self.assertIn("amazon",match("Amazon AWS"))
