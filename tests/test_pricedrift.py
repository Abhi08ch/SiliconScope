import csv
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from etl.clean_pricedrift import FORMATS, process_source, transform
from etl.core.records import atomic_output, lineage, parse_date, positive_decimal, reconcile


WINDOW = (date(2021, 1, 1), date(2026, 11, 30))
RAW = dict(product_id="sku", product="Original label", brand="  Brand  Name ", retailer=" Shop ",
           condition="New", observed_at="30-11-2026", price_aud="19.99", capacity_gb="4",
           availability="", counted="yes", source_url="https://example.test/archive")
ENTRY = dict(dataset_id="ram_ddr4", market="Australia", currency="AUD",
             expected_columns=list(RAW), candidate_business_keys=[
                 "product_id", "observed_at", "retailer", "condition", "source_url"])


class PriceDriftTests(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual(parse_date("2026-11-30", FORMATS), parse_date("30-11-2026", FORMATS))
        self.assertEqual(parse_date("31-02-2026", FORMATS), (None, "invalid"))
        for value, error in [("", "missing"), ("NaN", "nonfinite"), ("Infinity", "nonfinite"),
                             ("no", "invalid"), ("-5", "nonpositive"), ("1_5", "invalid")]:
            self.assertEqual(positive_decimal(value), (None, error))
        self.assertEqual(positive_decimal("19.99"), (Decimal("19.99"), None))

    def test_transform(self):
        row, flags = transform(RAW, ENTRY, "hash", 1, WINDOW)
        self.assertEqual(row["price_per_gb"], Decimal("4.9975"))
        self.assertEqual(row["brand"], "Brand Name")
        self.assertTrue(row["in_analytical_window"])
        self.assertEqual(row["availability"], "unknown")
        self.assertIn("unknown_availability", flags)
        cpu, flags = transform(RAW, dict(ENTRY, dataset_id="cpu_intel"), "hash", 1, WINDOW)
        self.assertIsNone(cpu["capacity_gb"])
        self.assertIsNone(cpu["price_per_gb"])
        self.assertEqual(cpu["capacity_basis"], "not_applicable")
        self.assertEqual(row["record_id"], lineage("ram_ddr4", "hash", 1)["record_id"])
        self.assertNotEqual(row["record_id"], cpu["record_id"])

    def test_dispositions(self):
        raw = [RAW, dict(RAW, observed_at="2026-11-30", price_aud="20"), RAW,
               dict(RAW, product_id="other", counted="no"),
               dict(RAW, observed_at="2026-12-01"), dict(RAW, product_id="bad", price_aud="0"),
               dict(RAW, product_id="good"), dict(RAW, product_id="good")]
        with TemporaryDirectory() as folder:
            source = Path(folder) / "source.csv"
            with source.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(RAW))
                writer.writeheader()
                writer.writerows(raw)
            rows, audit = process_source(source, ENTRY, "hash", WINDOW)
        self.assertEqual(audit["exact_repeat_occurrences"], 2)
        self.assertEqual(audit["conflicting_keys"], 1)
        self.assertEqual(audit["out_of_window"], 1)
        self.assertEqual(audit["headline_eligible"], 1)
        self.assertEqual([r["disposition"] for r in rows],
                         ["unresolved_conflict"]*3+["cleaned","cleaned","invalid_required_field","cleaned","exact_repeat"])

    def test_atomic_output_and_reconciliation(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "output"
            path.write_text("existing")

            def fail(stream):
                stream.write("partial")
                raise ValueError("failed render")

            with self.assertRaises(ValueError):
                atomic_output(path, fail)
            self.assertEqual(path.read_text(), "existing")
            self.assertEqual(list(path.parent.iterdir()), [path])
        with self.assertRaises(ValueError):
            reconcile(2, {"cleaned":1})
