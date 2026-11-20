"""Offline MaxMind Country + ASN CSV pipeline tests."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from maxmind_data import (ASN_EDITION, COUNTRY_EDITION, ASN_FILES, COUNTRY_FILES,
                          datasets, country_source, extract_downloads,
                          verify_downloads)
from build_inputs import build_inputs


class CountryPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        (self.base / "downloads").mkdir()
        self.config = {
            "maxmind": {},
            "groups": {"google": {"mode": "contains", "names": ["Google"]}},
            "build": {"country_source": "maxmind", "include_private": True},
        }
        self.write_zip(ASN_EDITION, {
            ASN_FILES[0]: "network,autonomous_system_number,autonomous_system_organization\n8.8.8.0/24,15169,Google LLC\n",
            ASN_FILES[1]: "network,autonomous_system_number,autonomous_system_organization\n2001:4860::/32,15169,Google LLC\n",
        })
        self.write_zip(COUNTRY_EDITION, {
            COUNTRY_FILES[0]: "network,geoname_id,registered_country_geoname_id\n8.8.8.0/24,6252001,6252001\n",
            COUNTRY_FILES[1]: "network,geoname_id,registered_country_geoname_id\n2001:4860::/32,6252001,6252001\n",
            COUNTRY_FILES[2]: "geoname_id,locale_code,continent_code,continent_name,country_iso_code,country_name\n6252001,en,NA,North America,US,United States\n",
        })

    def write_zip(self, edition, files):
        archive = self.base / "downloads" / f"{edition}.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as z:
            for file, body in files.items():
                z.writestr(f"{edition}_20261121/{file}", body)
        (self.base / "downloads" / f"{edition}.zip.sha256").write_text(
            hashlib.sha256(archive.read_bytes()).hexdigest() + "\n",
            encoding="utf-8",
        )

    def test_default_legacy_mode_is_country_from_maxmind(self):
        self.assertEqual(country_source({"build": {"preserve_builtin_geoip": True}}), "maxmind")
        self.assertEqual(country_source({"build": {"preserve_builtin_geoip": False}}), "none")

    def test_country_and_asn_editions_selected(self):
        editions = [item[0] for item in datasets(self.config)]
        self.assertEqual(editions, [ASN_EDITION, COUNTRY_EDITION])

    def test_both_editions_checksum_verification(self):
        verify_downloads(self.base, self.config)

    def test_extraction_produces_both_input_directories(self):
        extract_downloads(self.base, self.config)
        for file in ASN_FILES:
            self.assertTrue((self.base / "current/data" / file).is_file())
        for file in COUNTRY_FILES:
            self.assertTrue((self.base / "current/country" / file).is_file())

    def test_v2fly_input_configuration_includes_both_sources(self):
        extract_downloads(self.base, self.config)
        out_dir = self.base / "generated/text"
        out_dir.mkdir(parents=True)
        (out_dir / "google.txt").write_text("8.8.8.0/24\n")
        inputs = build_inputs(self.config, self.base)
        self.assertEqual([obj["type"] for obj in inputs],
                         ["maxmindGeoLite2CountryCSV", "private", "text"])
        self.assertEqual(inputs[0]["args"]["country"],
                         str(self.base / "current/country" / COUNTRY_FILES[2]))

    def test_checksum_failure_does_not_touch_installed_dataset(self):
        extract_downloads(self.base, self.config)
        original = (self.base / "current/country" / COUNTRY_FILES[2]).read_bytes()
        (self.base / "downloads" / f"{COUNTRY_EDITION}.zip.sha256").write_text("0" * 64 + "\n")
        with self.assertRaises(ValueError):
            extract_downloads(self.base, self.config)
        self.assertEqual((self.base / "current/country" / COUNTRY_FILES[2]).read_bytes(), original)

    def test_missing_country_csv_rejected(self):
        self.write_zip(COUNTRY_EDITION, {
            COUNTRY_FILES[0]: "network,geoname_id,registered_country_geoname_id\n8.8.8.0/24,6252001,6252001\n",
            COUNTRY_FILES[2]: "geoname_id,country_iso_code\n6252001,US\n",
        })
        with self.assertRaisesRegex(ValueError, "missing"):
            extract_downloads(self.base, self.config)

    def test_missing_country_input_rejected_by_builder(self):
        (self.base / "generated/text").mkdir(parents=True)
        (self.base / "generated/text/google.txt").write_text("8.8.8.0/24\n")
        with self.assertRaisesRegex(ValueError, "Country CSV"):
            build_inputs(self.config, self.base)

    def test_asn_only_skips_country_download(self):
        self.config["build"]["country_source"] = "none"
        self.assertEqual(len(datasets(self.config)), 1)
        extract_downloads(self.base, self.config)
        (self.base / "generated/text").mkdir(parents=True)
        (self.base / "generated/text/google.txt").write_text("8.8.8.0/24\n")
        self.assertEqual([part["type"] for part in build_inputs(self.config, self.base)],
                         ["private", "text"])

    def test_country_code_group_collision_rejected(self):
        self.config["groups"] = {"us": {"mode": "exact", "names": ["United States"]}}
        extract_downloads(self.base, self.config)
        (self.base / "generated/text").mkdir(parents=True)
        (self.base / "generated/text/us.txt").write_text("8.8.8.0/24\n")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            build_inputs(self.config, self.base)

    def test_invalid_country_source_rejected(self):
        self.config["build"]["country_source"] = "unknown"
        with self.assertRaises(ValueError):
            datasets(self.config)

    def test_reject_http_maxmind_sources(self):
        self.config["maxmind"]["country_database_url"] = "http://not-secure.example/country.zip"
        with self.assertRaises(ValueError):
            datasets(self.config)


if __name__ == "__main__":
    unittest.main()
