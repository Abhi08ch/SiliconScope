"""Exercise the CPU view statements on a small fixture without a live warehouse."""
import sqlite3
import unittest

from etl.mysql_warehouse import ROOT
from etl.run_sql_analysis import CPU_MARTS, MARTS, statements


class CPUReportingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE v_australian_hardware_prices (
                dataset_id TEXT, segment TEXT, brand TEXT, product_id TEXT, market TEXT,
                currency TEXT, condition TEXT, price REAL, category TEXT, observation_date TEXT
            );
            CREATE TABLE rpt_pricify_latest_available (
                dataset_id TEXT, product_id TEXT, name TEXT, maker TEXT, observation_date TEXT,
                market TEXT, currency TEXT, price REAL, category TEXT
            );
            CREATE TABLE v_cpu_benchmarks (
                dataset_id TEXT, normalized_model_name TEXT, score REAL, snapshot_date TEXT
            );
        """)
        self.ddl = statements((ROOT/"sql/05_cpu_reporting_views.sql").read_text(encoding="utf-8-sig"))
        for sql in self.ddl:
            self.db.execute(sql.replace("CREATE OR REPLACE VIEW", "CREATE VIEW"))

    def test_only_supplementary_view_names_are_deployed(self):
        self.assertEqual({stmt.split()[4] for stmt in self.ddl}, set(CPU_MARTS))
        self.assertTrue(set(CPU_MARTS).isdisjoint(MARTS))

    def test_panel_weights_products_not_capture_counts(self):
        self.db.executemany(
            "INSERT INTO v_australian_hardware_prices VALUES ('cpu_amd','AMD CPU','AMD',?,'Australia','AUD','new',?,'CPU',?)",
            [("a",50,"2026-09-01"),("a",50,"2026-10-01"),("b",100,"2026-11-30"),
             ("a",999,"2026-08-31"),("b",999,"2026-12-01")],
        )
        row = self.db.execute("SELECT product_count,observation_count,equal_product_mean_price FROM rpt_cpu_brand_price_panel").fetchone()
        self.assertEqual(row, (2,3,75))

    def test_duplicate_and_nonmatching_full_names_stay_in_coverage(self):
        self.db.executemany(
            """INSERT INTO rpt_pricify_latest_available
               VALUES ('pc_hardware_prices_main',?,?,'Maker','2026-11-29','United States','USD',80,?)""",
            [("1"," CPU One ","CPU"),("2","Repeat","CPU"),("3","repeat","CPU"),
             ("4","Ambiguous","CPU"),("5","CPU One X","CPU"),("6","CPU One","GPU")],
        )
        self.db.executemany(
            "INSERT INTO v_cpu_benchmarks VALUES ('cpumark_20240222',?,?,'2024-02-22')",
            [("cpu one",19200),("repeat",10000),("Ambiguous",5000),("ambiguous",5500)],
        )
        match = self.db.execute(
            "SELECT product_id,manufacturer,benchmark_snapshot_date,cpu_mark_points_per_usd FROM rpt_cpu_performance_value"
        ).fetchall()
        self.assertEqual(match,[("1","Maker","2024-02-22",240)])
        coverage = self.db.execute(
            """SELECT priced_product_count,matched_product_count,unmatched_product_count,coverage_pct,
                      first_benchmark_snapshot_date,last_benchmark_snapshot_date FROM rpt_cpu_benchmark_coverage"""
        ).fetchone()
        self.assertEqual(coverage,(5,1,4,20,"2024-02-22","2024-02-22"))
