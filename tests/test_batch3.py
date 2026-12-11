from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from etl.clean_batch3 import builds, ebay, gpu_reference, listing, load_rows, memradar_change
from etl.clean_batch3 import prepare_row, ratio_rows, review_keys

WINDOW = (date(2021,1,1),date(2026,11,30))
ENTRY = dict(dataset_id="gpu_time_series",currency="unknown",market="unknown",
             price_type="sold statistic",source_name="eBay",source_url="unverified",
             relative_file_path="data/raw/fixture.csv")
LABELS = ["Tier","Graphics","CPU","Motherboard","RAM","Total"]


class Batch3Tests(unittest.TestCase):
    def test_failed_block_resets_snapshot_and_keys_are_dated(self):
        build = ["","Entry","GPU$50","CPU$20","Board$20","RAM$10","$160"]
        rows = [["20250101",*LABELS],build,["20250201","FAILED","","","","",""],
                build,["20250301",*LABELS],build,build]
        records = list(builds(rows))
        self.assertEqual(records[3][2]["disposition"],"quarantined")
        self.assertEqual(records[1][2]["observation_period"],"2025-01-01")
        self.assertEqual(records[1][2]["gpu_description"],"GPU")
        self.assertEqual(records[1][2]["total_minus_listed_components"],60)
        self.assertEqual(review_keys(records,"logicalincrements_history_2013_to_2024"),1)
        self.assertEqual(records[1][2]["disposition"],"cleaned")

    def test_ebay_metrics_are_independent(self):
        raw = {"Month":"November 2026","GPU":"GPU","eBay Price":"—","QTY Sold":"0"}
        row = prepare_row(ENTRY,"hash",1,"",ebay(raw),WINDOW)
        self.assertEqual(row["observation_period"],"2026-11")
        self.assertIsNone(row["analytical_price"])
        self.assertTrue(row["quantity_eligible"])
        raw.update({"eBay Price":"$1,503","QTY Sold":"$175"})
        row = prepare_row(ENTRY,"hash",2,"",ebay(raw),WINDOW)
        self.assertFalse(row["quantity_eligible"])
        self.assertEqual(row["analytical_price"],1503)
        self.assertTrue(row["series_eligible"])
        self.assertFalse(row["headline_eligible"])

    def test_ratio_slot_lineage_and_window(self):
        raw = {"Date":"01-12-2026","NVMe SSD ($/TB)":"100","External SSD ($/TB)":"NaN"}
        rows = [prepare_row(ENTRY,"hash",5,key,item,WINDOW) for key,item in ratio_rows(raw,"ssd")]
        self.assertEqual(len({r["record_id"] for r in rows}),2)
        self.assertEqual(rows[0]["capacity_denominator"],"TB")
        self.assertFalse(rows[0]["series_eligible"])
        self.assertEqual(rows[1]["disposition"],"quarantined")

    def test_listing_discovery_and_discrepancy(self):
        raw = dict(capture_date_utc="30-11-2026", price_usd="100", msrp_usd="80",
                   premium_pct="24.0", verification_status="discovery_only")
        row = listing(raw,True)
        self.assertEqual(row["calculated_msrp_premium_pct"],Decimal("25"))
        self.assertIn("msrp_premium_discrepancy",row["quality_flags"])
        self.assertFalse(row["price_candidate"])

    def test_yoy_scale_and_launch_precision(self):
        raw = dict(month="2026-11",base_month="2025-11",median="142.42",p25="120.02",p75="182.46",
                   rose_share=100,loo_low="141.38",loo_high="142.72",n=51,pair_count=51)
        row=memradar_change(raw)
        self.assertEqual(row["raw"]["median"],"142.42")
        self.assertIsNone(row["analytical_price"])
        gpu=dict(GPU_Name="GPU",Manufacturer="M",OEM="OEM",Released_Year="2025",Released_Month="4",
                 MSRP_USD="100",Stock_Date="2025-04-03",Stock_Price="2")
        launch,stock=list(gpu_reference(gpu,True))
        self.assertEqual(launch[1]["observation_period"],"2025-04")
        self.assertNotIn("Stock_Price",launch[1]["raw"])
        self.assertEqual(stock[1]["observation_period"],"2025-04-03")

    def test_preamble(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"source.csv"
            path.write_text("# comment\nmonth,price\n2026-11,1\n",encoding="utf-8")
            rows,_=load_rows(path,dict(file_format="csv",expected_columns=["month","price"],comment_prefix="#"))
        self.assertEqual(rows,[{"month":"2026-11","price":"1"}])
