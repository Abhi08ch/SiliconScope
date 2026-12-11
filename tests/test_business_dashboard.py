from datetime import date
from decimal import Decimal
import unittest

from openpyxl import Workbook

from excel.build_business_dashboard import case_gpu, change_pct, latest_movement, monthly_panel, safe_text, verify_retail


class BusinessDashboardTests(unittest.TestCase):
    def test_missing_month_does_not_produce_growth(self):
        rows=[dict(month_start=date(2026,9,1),price_value=Decimal("10")),
              dict(month_start=date(2026,11,1),price_value=Decimal("14"))]
        _,_,change=latest_movement(rows,lambda row: True)
        self.assertIsNone(change)
        self.assertIsNone(change_pct(2,0))
        self.assertEqual(change_pct(Decimal("15"),Decimal("10")),Decimal("0.5"))

    def test_memory_panel_keeps_missing_price_blank_and_preserves_unit(self):
        base=dict(dataset_id="memradar_price_index_monthly",market="United States",currency="USD",
                  measurement_unit="median USD per GB",month_start=date(2026,11,1))
        rows=[dict(base,series_id="ddr5",price_value=Decimal("18.75")),
              dict(base,series_id="ddr4",price_value=Decimal("100"),measurement_unit="median USD per product")]
        self.assertEqual(monthly_panel(rows,("ddr4","ddr5")),[(date(2026,11,1),None,Decimal("18.75"))])

    def test_gpu_conditions_require_common_market_and_currency(self):
        base=dict(dataset_id="gpu_deals_main",chipset="RX 580",brand="AMD",marketplace="Ebay",
                  market="unknown",currency="USD",month_start=date(2026,10,1),observations=40)
        rows=[dict(base,product_condition="new"),dict(base,product_condition="used",currency="AUD")]
        self.assertEqual(case_gpu(rows),[])
        rows[1]["currency"]="USD"
        self.assertEqual(len(case_gpu(rows)),1)

    def test_labels_cannot_inject_formulas(self):
        sheet=Workbook().active
        safe_text(sheet["A1"],'=1+2')
        self.assertEqual(sheet["A1"].data_type,"s")

    def test_cross_day_offers_are_not_a_spread(self):
        class Result:
            def mappings(self): return self
            def all(self):
                base=dict(dataset_id="gpu_amd",product_id="eccb451e57a8f026192b",market="Australia",
                          currency="AUD",product_condition="new")
                return [dict(base,observation_date=date(2026,11,7),price=Decimal("789"),retailer="Umart"),
                        dict(base,observation_date=date(2026,11,8),price=Decimal("1114.50"),retailer="Shopping Express")]

        class Connection:
            def execute(self,query,params): return Result()

        with self.assertRaises(ValueError):
            verify_retail(Connection(),[])
