import ipaddress
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"server/providers"))
from compare_providers import interval_segments, segments, matcher
from reconcile_providers import decide, audit, bgp_lookup


class ReconcileTests(unittest.TestCase):
    def test_baseline_policy(self):
        for a,b,status,selected in [
            ("RU","RU","agreement","RU"),("RU","US","conflict","RU"),
            ("RU",None,"maxmind_only","RU"),(None,"RU","ipinfo_candidate",None),
            (None,None,"unknown",None)]:
            self.assertEqual(decide(a,b),(status,selected))

    def test_intervals_and_old_api(self):
        left=[(0,9,"RU")]
        right=[(5,14,"US")]
        self.assertEqual(list(interval_segments(left,right)),
                         [(0,4,"RU",None),(5,9,"RU","US"),(10,14,None,"US")])
        self.assertEqual(list(segments(left,right)),[(5,"RU",None),(5,"RU","US"),(5,None,"US")])

    def test_ru_disagreement_and_candidates(self):
        r=audit([(0,9,"RU")],[(5,14,"US")],4,"country",None,[],1)
        self.assertEqual(r["address_counts"]["conflict"],"5")
        self.assertEqual(r["address_counts"]["ipinfo_candidate"],"5")
        self.assertEqual(r["samples"]["conflict"][0]["baseline"],"RU")
        self.assertIsNone(r["samples"]["ipinfo_candidate"][0]["baseline"])
        self.assertEqual(r["groups"]["RU"]["maxmind_only"],"10")

    def test_same_asn_different_names_not_asn_conflict(self):
        m=matcher({"meta":{"mode":"contains","names":["Facebook"]}})
        r=audit([(0,9,(32934,"Facebook"))],[(0,9,(32934,"Meta Platforms"))],
                4,"asn",m,["meta"],10)
        self.assertEqual(r["address_counts"]["agreement"],"10")
        self.assertEqual(r["groups"]["meta"]["maxmind_only"],"10")
        self.assertEqual(r["groups"]["meta"]["samples"]["maxmind_only"][0]["reason"],
                         "same_asn_name_mismatch")

    def test_limit_zero_still_counts_and_ipv6_exact(self):
        r=audit([],[(0,2**128-1,"RU")],6,"country",None,[],0)
        self.assertEqual(r["address_counts"]["ipinfo_candidate"],str(2**128))
        self.assertEqual(r["samples"],{})

    def test_bgp_longest_prefix_and_multiple_origins(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE evidence (family,ip_start,ip_end,prefix_length,origin_groups)")
        for prefix,origins in [("192.0.2.0/24","[[1]]"),("192.0.2.0/25","[[2]]"),
                               ("192.0.2.0/25","[[3,4]]"),("2001:db8::/32","[[5]]"),("0.0.0.0/0","[[99]]"),("::/0","[[99]]")]:
            n=ipaddress.ip_network(prefix)
            db.execute("INSERT INTO evidence VALUES (?,?,?,?,?)",
                       (n.version,n.network_address.packed,n.broadcast_address.packed,n.prefixlen,origins))
        self.assertEqual(bgp_lookup(db,4,"192.0.2.1"),
                         {"prefix":"192.0.2.0/25","origin_groups":[[2],[3,4]]})
        self.assertEqual(bgp_lookup(db,6,"2001:db8::1")["origin_groups"],[[5]])
        self.assertIsNone(bgp_lookup(db,4,"198.51.100.1"))
        self.assertIsNone(bgp_lookup(db,6,"2001:db9::1"))

if __name__ == "__main__":
    unittest.main()
