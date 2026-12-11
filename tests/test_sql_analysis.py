"""Regression checks for the Phase 8 query and reporting contracts."""
from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from etl.mysql_warehouse import ROOT
from etl.run_sql_analysis import MARTS, json_value, named_queries, statements


class ReportingTests(unittest.TestCase):
    def test_analysis_scripts_have_unique_ids(self):
        queries=named_queries(ROOT/"sql/analysis")
        self.assertGreaterEqual(len(queries),20)
        self.assertLessEqual(len(queries),25)
        for name,(script,query) in queries.items():
            self.assertTrue(script.endswith(".sql"),name)
            self.assertTrue(query.startswith(("SELECT","WITH")),name)

    def test_invalid_analysis_scripts(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"fixture.sql"
            path.write_text("-- query: repeated\nSELECT 1;\n-- query: repeated\nSELECT 2;\n")
            with self.assertRaises(ValueError):
                named_queries(Path(folder))
            path.write_text("-- query: mutation\nDELETE FROM table_name;\n")
            with self.assertRaises(ValueError):
                named_queries(Path(folder))

    def test_reporting_views_match_manifest(self):
        sql=(ROOT/"sql/04_reporting_views.sql").read_text(encoding="utf-8-sig")
        self.assertEqual({statement.split()[4] for statement in statements(sql)},set(MARTS))
        condition_key,*_=MARTS["rpt_gpu_condition_month"]
        for part in ("product_condition","market","currency","marketplace"):
            self.assertIn(part,condition_key.split())
        self.assertIn("measurement_unit",MARTS["rpt_monthly_memory_series"][0].split())

    def test_json_preserves_money_and_date_precision(self):
        self.assertEqual(json_value(Decimal("2.30")),"2.30")
        self.assertEqual(json_value(date(2026,11,30)),"2026-11-30")
        self.assertIsNone(json_value(None))

    def test_fixture_uses_production_date_conditions(self):
        queries=named_queries(ROOT/"sql/analysis")
        change=queries["month_and_year_changes"][1]
        rolling=queries["consecutive_rolling_memory"][1]
        self.assertIn("TIMESTAMPDIFF(MONTH,a.prior_month,a.month_start)=1",change)
        self.assertIn("DATE_SUB(a.month_start,INTERVAL 1 YEAR)",change)
        self.assertIn("TIMESTAMPDIFF(MONTH,first_3,month_start)=2",rolling)
        self.assertIn("TIMESTAMPDIFF(MONTH,first_12,month_start)=11",rolling)
