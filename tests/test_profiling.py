"""Phase 4 contract checks against isolated files and small in-memory partitions."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from etl.validate_registry import inspect_structure, load_registry, metadata_errors
from etl.profilers.metrics import Table, parse_day, number
from etl.profilers.sources import build_blocks, csv_rows, historical_week, profile_source, unpivot

WINDOW = ["2021-01-01","2026-11-30"]


class ProfilingTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/"sample"

    def test_date_formats(self):
        self.assertEqual(parse_day("30-11-2026"),parse_day("2026-11-30"))
        self.assertIsNone(parse_day("31-02-2026"))
        self.assertIsNone(parse_day("11/30/26"))

    def test_numbers(self):
        self.assertEqual(number(""),(None,"missing"))
        self.assertEqual(number("1,2"),(None,"malformed"))
        self.assertEqual(number("inf"),(None,"nonfinite"))
        self.assertEqual(number("$2,300"),(2300,"valid"))

    def test_commented_header(self):
        self.path.write_text("# first\n# second\ndate,value\n2025-01,1\n")
        spec=dict(file_format="csv",comment_prefix="#",expected_columns=["date","value"])
        inspect_structure(self.path,spec)
        self.assertEqual(len(csv_rows(self.path,"#")),1)

    def test_dated_header_and_failed_blocks(self):
        labels=["Tier","Graphics","CPU","Motherboard","RAM","Total"]
        self.path.write_text("20250101,"+",".join(labels)+"\n")
        inspect_structure(self.path,dict(file_format="csv",expected_structure={"marker_labels":labels}))
        build=["","A","GPU$5","CPU$6","Board$7","RAM$2","$20"]
        counts, rows=build_blocks([["20250101",*labels],build,["20250201","FAILED","","","","",""],build,[""]*7])
        self.assertEqual((len(rows),counts["unassociated"],counts["empty"]),(1,1,1))
        self.assertEqual(rows[0]["snapshot"],"2025-01-01")

    def test_nested_records(self):
        entry=dict(file_format="json",expected_structure=dict(kind="object",segment_record_fields=["median"]))
        self.path.write_text('{"metadata":{},"records":{"a":{"median":2}}}')
        inspect_structure(self.path,entry)
        self.path.write_text('{"metadata":{},"records":{"a":{}}}')
        with self.assertRaises(ValueError):
            inspect_structure(self.path,entry)

    def test_wide(self):
        self.assertEqual(len(unpivot([{"Date":"2025-01","a":"2","b":""}])),2)

    def test_snapshots_and_partial_failure(self):
        prefix="a/historical-gpu-deals-data/GPU-"
        with zipfile.ZipFile(self.path,"w") as archive:
            rows=[dict(title="card",link="id",price="2",condition="New")]*2
            for day in ("01","02"):
                archive.writestr(prefix+"2025-01-"+day+".json",json.dumps(rows))
            archive.writestr(prefix+"2025-01-03.json","broken")
            archive.writestr("a/current-gpu-deals.json",json.dumps(rows))
        entry=dict(file_format="zip",expected_structure=dict(required_members=["a/current-gpu-deals.json"],
                   snapshot_pattern=prefix+"*.json",sample_record_fields=["title","price"]),dataset_id="gpu_deals_main",
                   candidate_business_keys=["snapshot","link","condition"],currency="unknown")
        inspect_structure(self.path,entry)
        r=profile_source(entry,self.path,WINDOW)
        t=r["tables"]["historical listings"]
        self.assertEqual((r["raw_records"],t["exact_duplicates"],t["key_duplicates"],t["conflicting_keys"]),(4,2,2,0))
        self.assertEqual(len(r["failures"]),1)

    def test_week_selection(self):
        self.assertTrue(historical_week("root/data/2026/W41/json/cpu.json"))
        self.assertFalse(historical_week("root/latest/json/cpu.json"))
        self.assertFalse(historical_week("root/data/2026/W41/products.xlsx"))

    def test_measurement_separation_and_window(self):
        t=Table(WINDOW)
        rows=[dict(date=d,currency=c,unit=u,price="10") for d,c,u in [
            ("2021-01-01","USD","GB"),("2026-11-30","AUD","GB"),("2026-12-01","USD","TB")]]
        t.batch(rows,date_field="date",measures=["price"])
        result=t.report()
        self.assertEqual(len(result["series"]),3)
        self.assertEqual(result["dates"],{"inside":2,"outside":1})

    def test_window_and_invalid_spec(self):
        for window in (["2026-11-30","2021-01-01"], ["2021-02-30","2026-11-30"], "unknown"):
            self.path.write_text(json.dumps(dict(analytical_window=window,datasets=[{}])))
            with self.assertRaises(ValueError):
                load_registry(self.path)
        errors=metadata_errors(dict(file_format="json",expected_structure={"kind":"object","required_keys":"text"}))
        self.assertIn("required_keys",errors)
