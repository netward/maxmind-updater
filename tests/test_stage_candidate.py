import ipaddress
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server/providers"))
from stage_candidate import (SOURCES, POLICY, check_sources, verify_bundle,
                             select_overlays, compile_overlay, run, copy_input)
from build_candidate import read_dat, validate_diff, union
from geobase_release import sha256


def varint(n):
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def field(n, data):
    return varint((n << 3) | 2) + varint(len(data)) + data


def write_dat(path, tags):
    data = b""
    for tag, nets in tags.items():
        entry = field(1, tag.upper().encode())
        for s in nets:
            net = ipaddress.ip_network(s)
            entry += field(2, field(1, net.network_address.packed) + b"\x10" + varint(net.prefixlen))
        data += field(1, entry)
    path.write_bytes(data)


class StageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "candidate"
        self.bundle.mkdir(mode=0o700)
        self.base = self.bundle / "geoip-baseline.dat"
        self.trial = self.bundle / "geoip-candidate.dat"
        self.tags = {"google": ["11.0.0.0/16"], "amazon": ["12.0.0.0/16"],
                     "ru": ["13.0.0.0/16"], "private": ["10.0.0.0/8"]}
        write_dat(self.base, self.tags)
        write_dat(self.trial, dict(self.tags, google=["11.0.0.0/16","14.0.0.1/32"],
                                   amazon=["12.0.0.0/16","14.0.0.2/32"]))
        self.builder = self.root / "geoip"
        self.builder.write_text("#!/bin/sh\nexit 1\n")
        self.builder.chmod(0o700)
        self.old, self.new = read_dat(self.base), read_dat(self.trial)
        self.groups = {"google", "amazon"}
        self.approved = {t: {4: [(int(ipaddress.IPv4Address(ip)), int(ipaddress.IPv4Address(ip)))], 6: []}
                         for t, ip in (("google","14.0.0.1"),("amazon","14.0.0.2"))}
        self.report = {"schema_version":1,"policy":POLICY,
                       "sources":{k:{"source":v,"input_sha256":"a"*64,"checksum_matched":k=="ipinfo"}
                                  for k,v in SOURCES.items()},
                       "groups":{t:{} for t in self.groups},
                       "coverage":validate_diff(self.old,self.new,{t:self.old[t] for t in self.groups},self.approved),
                       "selection":{str(f):{t:dict.fromkeys(("eligible","caida-pfx2as","ripe-ris"),str(int(f==4)))
                                            for t in self.groups} for f in (4,6)},
                       "builder_sha256":sha256(self.builder),"baseline_sha256":sha256(self.base),
                       "candidate_sha256":sha256(self.trial)}
        self.report_path = self.bundle / "candidate-report.json"

    def pin(self):
        self.report_path.write_text(json.dumps(self.report))
        return sha256(self.report_path)

    def invoke(self, pin, baseline=None, allowed=None):
        with patch("stage_candidate.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10**10,0,10**10)):
            return run(self.bundle, baseline or self.base, self.root / "out", self.builder, pin,
                       {"google"} if allowed is None else allowed, allow_unverified=True)

    def test_checksum_gate(self):
        with self.assertRaisesRegex(ValueError,"verified checksum"):
            check_sources(self.report,False)
        self.assertEqual(check_sources(self.report,True),self.groups)
        self.report["sources"]["ipinfo"]["checksum_matched"]=False
        with self.assertRaisesRegex(ValueError,"verified checksum"):
            check_sources(self.report,True)

    def test_bundle_and_report_counts(self):
        self.assertEqual(verify_bundle(self.report,self.old,self.new,self.groups),self.approved)
        self.report["selection"]["4"]["google"]["ripe-ris"]="0"
        with self.assertRaisesRegex(ValueError,"selection and DAT"):
            verify_bundle(self.report,self.old,self.new,self.groups)

    def test_unexpected_country_change(self):
        bad=dict(self.new,ru={4:[(0,2)],6:[]})
        with self.assertRaises(ValueError):
            verify_bundle(self.report,self.old,bad,self.groups)

    def test_allowlist_and_growth_cap(self):
        self.assertEqual(select_overlays(self.old,self.approved,self.groups,{"google"},10),
                         {"google":self.approved["google"]})
        for allowed in (set(),{"ru"},{"private"}):
            with self.assertRaises(ValueError):
                select_overlays(self.old,self.approved,self.groups,allowed,10)
        big=dict(self.approved,google={4:[(1,1000)],6:[]})
        with self.assertRaisesRegex(ValueError,"Growth cap"):
            select_overlays(self.old,big,self.groups,{"google"},10)

    def test_cross_group_overlap(self):
        x=self.approved["google"]
        with self.assertRaisesRegex(ValueError,"New group overlap"):
            select_overlays(self.old,dict(self.approved,amazon=x),self.groups,self.groups,10)

    def test_wrong_report_pin_and_tampered_dat(self):
        pin=self.pin()
        with self.assertRaisesRegex(ValueError,"report SHA256"):
            self.invoke("0"*64)
        self.trial.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError,"Bundle hash mismatch"):
            self.invoke(pin)
        self.assertFalse((self.root/"out/staged").exists())

    def test_baseline_mismatch(self):
        bad=self.root/"bad.dat"
        write_dat(bad,dict(self.tags,ru=["15.0.0.0/16"]))
        with self.assertRaisesRegex(ValueError,"baseline coverage differs"):
            self.invoke(self.pin(),baseline=bad)

    def test_private_stage_selected_only_and_no_overwrite(self):
        def fake(stage, baseline, selected, builder):
            self.assertEqual(set(selected),{"google"})
            result=stage/"geoip-staged.dat"
            write_dat(result,dict(self.tags,google=["11.0.0.0/16","14.0.0.1/32"]))
            return result
        pin=self.pin()
        with patch("stage_candidate.compile_overlay",side_effect=fake):
            self.invoke(pin)
            out=self.root/"out/staged"
            data=json.loads((out/"stage-report.json").read_text())
            self.assertEqual(data["coverage"]["google"]["4"]["added"],"1")
            self.assertEqual(data["coverage"]["amazon"]["4"]["added"],"0")
            self.assertEqual(data["staged_sha256"],sha256(out/"geoip-staged.dat"))
            self.assertEqual((out/"geoip-staged.dat").stat().st_mode & 0o777,0o600)
            with self.assertRaisesRegex(ValueError,"already exists"):
                self.invoke(pin)

    def test_compile_overlay_config(self):
        stage=self.root/"compile"
        stage.mkdir()
        with patch("stage_candidate.subprocess.run") as proc:
            compile_overlay(stage,self.base,{"google":self.approved["google"]},self.builder)
        config=json.loads((stage/"builder.json").read_text())
        self.assertEqual(config["input"][0]["args"]["uri"],str(self.base))
        self.assertEqual((stage/"overlay/google.txt").read_text(),"14.0.0.1/32\n")
        self.assertTrue(proc.call_args.kwargs["check"])

    def test_bad_converter_output_rejected(self):
        def fake(stage, baseline, selected, builder):
            result=stage/"geoip-staged.dat"
            shutil.copyfile(self.trial,result) # includes unselected Amazon
            return result
        with patch("stage_candidate.compile_overlay",side_effect=fake):
            with self.assertRaisesRegex(ValueError,"Unexpected DAT coverage"):
                self.invoke(self.pin())
        self.assertFalse((self.root/"out/staged").exists())

    def test_copy_rejects_symlink(self):
        link=self.root/"link.dat"
        link.symlink_to(self.base)
        with self.assertRaises(ValueError):
            copy_input(link,self.root/"copy.dat",1024*1024)


if __name__=="__main__":
    unittest.main()
