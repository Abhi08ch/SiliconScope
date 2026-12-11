from datetime import date
import unittest

from etl.core.archive import archive_lineage
from etl.core.records import lineage
from etl.validate_processed import check_row, counts_equal, identity, readiness_summary

WINDOW = (date(2021,1,1),date(2026,11,30))


class IntegrationTests(unittest.TestCase):
    def test_identity_and_reconciliation(self):
        row = dict(dataset_id="test",source_fingerprint="abc",source_row_number="1")
        self.assertEqual(identity(row),lineage("test","abc",1)["record_id"])
        nested=dict(row,archive_member="file",nested_position="daily:1")
        self.assertEqual(identity(nested),archive_lineage("test","abc","file",1,"daily:1")["record_id"])
        self.assertNotEqual(identity(row),identity(nested))
        with self.assertRaises(ValueError):
            counts_equal({"cleaned":2},{"cleaned":1,"excluded":1},"fixture")

    def test_counted_and_unknown_stock(self):
        row=dict(dataset_id="cpu_intel",currency="AUD",market="Australia",source_availability="",
                 availability="unknown",category="CPU",segment="Intel CPU",condition="new",price="50",
                 disposition="cleaned",source_counted="no",observation_date="2026-06-01",
                 in_analytical_window="True",headline_eligible="False")
        self.assertFalse(check_row(row,"pricedrift_cleaned",WINDOW))
        with self.assertRaises(ValueError):
            check_row(dict(row,headline_eligible="True"),"pricedrift_cleaned",WINDOW)
        with self.assertRaises(ValueError):
            check_row(dict(row,availability="in_stock"),"pricedrift_cleaned",WINDOW)

    def test_missing_price_and_month_precision(self):
        row=dict(dataset_id="gpu_time_series",currency="unknown",market="unknown",
                 disposition="cleaned",analytical_price="10",observation_period="2026-11",
                 date_precision="month",in_analytical_window="True",headline_eligible="False")
        self.assertFalse(check_row(row,"ebay_gpu_sold_statistics",WINDOW))
        with self.assertRaises(ValueError):
            check_row(dict(row,observation_period="2026-11-01"),"ebay_gpu_sold_statistics",WINDOW)
        daily=dict(row,dataset_id="pc_hardware_prices_main",market="United States",currency="USD",
                   observation_date="2026-11-29",date_precision="day",price="")
        daily.pop("observation_period")
        self.assertFalse(check_row(daily,"pricify_daily",WINDOW))
        with self.assertRaises(ValueError):
            check_row(dict(daily,price="NaN",headline_eligible="True"),"pricify_daily",WINDOW)

    def test_readiness_uses_distinct_periods(self):
        groups={("ebay_gpu_sold_statistics",("gpu",),"analytical_price","month"):
                {"2023-10":10,"2023-11":12,"2024-01":2}}
        result=readiness_summary(groups,WINDOW[1])["series"][0]
        self.assertEqual(result["observations"],24)
        self.assertEqual(result["distinct_observed_periods"],3)
        self.assertEqual(result["missing_periods"],1)
        self.assertEqual(result["longest_consecutive_periods"],2)
        self.assertEqual(result["status"],"stale")
