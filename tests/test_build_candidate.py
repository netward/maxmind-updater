import ipaddress
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from build_candidate import (route_records, effective_routes, confirm, baseline_and_candidates,
                             difference, validate_diff, read_dat, union)
from organization_policy import classifier


class CandidateTests(unittest.TestCase):
    def test_longest_prefix_and_ambiguous_child(self):
        records = [(0, 255, 1), (64, 127, 2), (80, 95, None), (128, 191, 1)]
        got = list(effective_routes(records))
        self.assertEqual(got, [(0,63,1),(64,79,2),(80,95,None),(96,127,2),
                               (128,191,1),(192,255,1)])
        c = [(0, 255, (1, "google"))]
        self.assertEqual(list(confirm(c, got)), [(0,63,(1,"google")), (128,255,(1,"google"))])

    def test_random_lpm_matches_address_oracle(self):
        rng = random.Random(217)
        for _ in range(50):
            routes = {}
            for _ in range(30):
                size = 1 << rng.randrange(0,9)
                start = rng.randrange(256 // size) * size
                routes[(start,start+size-1)] = rng.choice([None,1,2])
            records = [(a,b,n) for (a,b),n in sorted(routes.items(), key=lambda x:(x[0][0],-x[0][1]))]
            got = {}
            for a,b,n in effective_routes(records):
                for x in range(a,b+1):
                    self.assertNotIn(x,got)
                    got[x] = n
            for x in range(256):
                matches = [(b-a,n) for (a,b),n in routes.items() if a<=x<=b]
                if matches:
                    self.assertIn(x,got)
                    self.assertEqual(got[x], min(matches,key=lambda p:p[0])[1])
                else:
                    self.assertNotIn(x,got)

    def test_bgp_observations_and_default(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE evidence(family,ip_start,ip_end,prefix_length,origin_groups)")
        for prefix, origins in [("0.0.0.0/0",[[9]]),("192.0.2.0/24",[[1]]),
                                ("192.0.2.0/24",[[2]]),("192.0.2.0/25",[[1,2]]),
                                ("192.0.2.128/25",[[3]]),("192.0.2.128/25",[[3]]),
                                ("2001:db8::/32",[[3]]),("::/0",[[9]])]:
            n=ipaddress.ip_network(prefix)
            db.execute("INSERT INTO evidence VALUES (?,?,?,?,?)",
                       (n.version,n.network_address.packed,n.broadcast_address.packed,n.prefixlen,json.dumps(origins)))
        r=list(route_records(db,4))
        self.assertEqual([x[2] for x in r],[None,None,3])
        self.assertEqual([x[2] for x in route_records(db,6)],[3])

    def test_missing_asn_only_and_single_group(self):
        groups={"google":{"mode":"contains","names":["Google"]},
                "meta":{"mode":"contains","names":["Facebook"]}}
        classify=classifier(groups,{"schema_version":1,"rules":[]})
        baseline,c=baseline_and_candidates(
            [(0,9,(1,"Google")), (10,19,(2,"Other"))],
            [(0,29,(3,"Google")), (30,39,(4,"Google Facebook"))],
            classify,groups)
        self.assertEqual(baseline["google"],[(0,9)])
        self.assertEqual(c,[(20,29,(3,"google"))])

    def test_both_bgp_sources_required_entire_subrange(self):
        c=[(0,99,(1,"google"))]
        r=list(confirm(c,[(0,49,1),(50,99,2)]))
        r=list(confirm(r,[(0,19,None),(20,79,1)]))
        self.assertEqual(r,[(20,49,(1,"google"))])

    def test_validate_actual_coverage_no_country_changes(self):
        old={"google":{4:[(0,9)],6:[]},"ru":{4:[(40,49)],6:[]}}
        new={"google":{4:[(0,19)],6:[]},"ru":{4:[(40,49)],6:[]}}
        expected={"google":old["google"]}
        approved={"google":{4:[(10,19)],6:[]}}
        self.assertEqual(validate_diff(old,new,expected,approved)["google"]["4"]["added"],"10")
        for bad in [
            {"google":{4:[(0,20)],6:[]},"ru":old["ru"]},
            {"google":{4:[(1,19)],6:[]},"ru":old["ru"]},
            {"google":new["google"],"ru":{4:[(40,50)],6:[]}},
            {"google":new["google"]},
        ]:
            with self.assertRaises(ValueError):
                validate_diff(old,bad,expected,approved)

    def test_private_overlap_rejected(self):
        old={"google":{4:[(0,9)],6:[]},"private":{4:[(10,19)],6:[]}}
        new={"google":{4:[(0,19)],6:[]},"private":old["private"]}
        with self.assertRaisesRegex(ValueError,"PRIVATE"):
            validate_diff(old,new,{"google":old["google"]},{"google":{4:[(10,19)],6:[]}})

    def test_ipv6_exact_difference(self):
        self.assertEqual(difference([(0,2**128-1)],[(0,2**64-1)]),[(2**64,2**128-1)])

    def test_dat_reader(self):
        def field(n, value):
            return bytes([(n<<3)|2,len(value)])+value
        def cidr(ip,prefix):
            return field(1,ipaddress.ip_address(ip).packed)+bytes([16,prefix])
        entry=field(1,b"GOOGLE")+field(2,cidr("192.0.2.0",24))+field(2,cidr("2001:db8::",32))
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"test.dat"
            p.write_bytes(field(1,entry))
            result=read_dat(p)
            self.assertEqual(result["google"][4],[(3221225984,3221226239)])
            self.assertEqual(result["google"][6][0][1]-result["google"][6][0][0]+1,2**96)
            p.write_bytes(field(1,entry)+field(1,entry))
            with self.assertRaises(ValueError):
                read_dat(p)


if __name__ == "__main__":
    unittest.main()
