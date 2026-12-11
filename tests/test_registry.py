"""Registry contract tests using isolated files and no production observations."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from etl.validate_registry import fingerprint, validate


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.raw = self.root / "data/raw"
        self.raw.mkdir(parents=True)
        (self.root / "config").mkdir()
        self.path = self.raw / "prices.csv"
        self.path.write_bytes(b"date,price\n")
        self.entry = {
            "dataset_id": "prices", "dataset_name": "Prices", "relative_file_path": "data/raw/prices.csv",
            "source_name": "unknown", "source_url": "unverified", "license": "unverified",
            "redistribution_status": "unverified", "file_format": "csv", "hardware_categories": ["GPU"],
            "market": "unknown", "currency": "USD", "dataset_role": "listing history",
            "observation_granularity": "listing", "price_type": "asking price",
            "expected_columns": ["date", "price"], "date_fields": ["date"], "price_fields": ["price"],
            "candidate_business_keys": ["date"], "analytical_eligibility_rules": ["Check date"],
            "known_limitations": ["Incomplete history"], "processing_status": "registered",
        }

    def check(self, *entries):
        registry = self.root / "config/dataset_registry.json"
        registry.write_text(json.dumps({"analytical_window": ["2021-01-01", "2026-11-30"], "datasets": entries or [self.entry]}))
        return validate(self.root)

    def test_valid(self):
        report = self.check()
        self.assertEqual(report["validation_errors"], [])
        self.assertEqual(report["total_discovered_raw_files"], 1)

    def test_duplicate_ids(self):
        (self.raw / "b.csv").write_bytes(self.path.read_bytes())
        report = self.check(self.entry, dict(self.entry, relative_file_path="data/raw/b.csv"))
        self.assertIn("Duplicate dataset ID: prices", report["validation_errors"])

    def test_duplicate_paths(self):
        report = self.check(self.entry, dict(self.entry, dataset_id="other"))
        self.assertTrue(any("Duplicate registered path" in e for e in report["validation_errors"]))

    def test_missing_file(self):
        report = self.check(dict(self.entry, relative_file_path="data/raw/missing.csv"))
        self.assertEqual(report["missing_files"], ["data/raw/missing.csv"])
        self.assertTrue(report["validation_errors"])

    def test_unregistered_file(self):
        (self.raw / "extra.txt").touch()
        self.assertEqual(self.check()["unregistered_files"], ["data/raw/extra.txt"])

    def test_missing_metadata(self):
        del self.entry["market"]
        self.assertIn("market", self.check()["validation_errors"][0])

    def test_invalid_format(self):
        self.assertTrue(self.check(dict(self.entry, file_format="yaml"))["validation_errors"])

    def test_bad_zip(self):
        self.path.rename(self.raw / "bad.zip")
        report = self.check(dict(self.entry, file_format="zip", relative_file_path="data/raw/bad.zip",
                                 expected_structure={"kind": "zip", "required_members": ["a.csv"]}))
        self.assertTrue(any("zip" in e.lower() for e in report["validation_errors"]))

    def test_unknown_metadata(self):
        report = self.check()
        self.assertIn("license", report["metadata_warnings"][0]["unverified_fields"])
        self.assertFalse(report["validation_errors"])

    def test_fingerprint(self):
        expected = hashlib.sha256(b"date,price\n").hexdigest()
        self.assertEqual(fingerprint(self.path), expected)
        self.assertEqual(self.check()["files"][0]["sha256"], expected)

    def test_changed_header(self):
        self.path.write_bytes(b"day,price\n")
        self.assertTrue(self.check()["validation_errors"])

    def test_json_structure(self):
        path = self.raw / "example.json"
        entry = dict(self.entry, relative_file_path="data/raw/example.json", dataset_id="example",
                     file_format="json", expected_structure={"kind": "object", "required_keys": ["records"]})
        path.write_text('{"records":[]}')
        self.assertFalse(self.check(self.entry, entry)["validation_errors"])
        path.write_text("[]")
        self.assertTrue(self.check(self.entry, entry)["validation_errors"])
