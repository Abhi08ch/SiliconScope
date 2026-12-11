"""Exercise the actual GPU mart expressions on overlapping label variants."""
import sqlite3
from statistics import pstdev
import unittest
from pathlib import Path

from etl.mysql_warehouse import ROOT
from etl.run_sql_analysis import named_queries, statements


class PopulationDeviation:
    def __init__(self):
        self.prices=[]

    def step(self,price):
        self.prices.append(price)

    def finalize(self):
        return pstdev(self.prices)


class GPUReportingTests(unittest.TestCase):
    def test_normalized_mart_recomputes_from_rows_and_keeps_distinct_days(self):
        sql=(ROOT/"sql/04_reporting_views.sql").read_text(encoding="utf-8-sig")
        ddl,=[s for s in statements(sql) if s.startswith("CREATE OR REPLACE VIEW rpt_gpu_condition_month ")]
        sql=ddl.replace("CREATE OR REPLACE VIEW", "CREATE VIEW").replace(" IGNORE INDEX (ix_headline_period)","")
        sql=sql.replace("CAST(DATE_FORMAT(observation_date,'%Y-%m-01') AS DATE)","strftime('%Y-%m-01',observation_date)")
        with sqlite3.connect(":memory:") as db:
            db.create_aggregate("STDDEV_POP",1,PopulationDeviation)
            db.execute("""CREATE TABLE hardwaredeals_cleaned (
                dataset_id TEXT, observation_date TEXT, chipset TEXT, brand TEXT,
                condition TEXT, source TEXT, market TEXT, currency TEXT, price REAL, headline_eligible INTEGER
            )""")
            cases=[
                ("2026-10-01","RX 580","used","Ebay","unknown","USD",100,1),
                ("2026-10-01"," Rx 580 ","used","Ebay","unknown","USD",120,1),
                ("2026-10-02","rx 580","used","Ebay","unknown","USD",200,1),
                ("2026-10-02","rx 580","used","Ebay","unknown","USD",400,0),
                ("2026-10-01","rx 580","new","Ebay","unknown","USD",300,1),
                ("2026-10-01","RX 580 XT","used","Ebay","unknown","USD",800,1),
                ("2026-10-01","RX 580","used","Other","unknown","USD",600,1),
                ("2026-10-01","RX 580","used","Ebay","Australia","AUD",500,1),
                ("2026-10-01","RX 580","used","Ebay","unknown","CAD",700,1),
            ]
            db.executemany("INSERT INTO hardwaredeals_cleaned VALUES ('gpu',?,?,'AMD',?,?,?,?,?,?)",cases)
            db.execute(sql)
            row,=db.execute("""SELECT observations,observed_days,mean_price,min_price,max_price,price_stddev
             FROM rpt_gpu_condition_month WHERE chipset='RX 580' AND product_condition='used'
             AND marketplace='Ebay' AND market='unknown' AND currency='USD'""").fetchall()
            self.assertEqual(row[:2],(3,2))
            self.assertAlmostEqual(row[2],420/3)
            self.assertEqual(row[3:5],(100,200))
            self.assertAlmostEqual(row[5],pstdev([100,120,200]))
            self.assertEqual(db.execute("SELECT COUNT(*),SUM(observations) FROM rpt_gpu_condition_month").fetchone(),(6,8))

    def test_percentile_query_normalizes_before_filtering_and_ranking(self):
        _,sql=named_queries(ROOT/"sql/analysis")["gpu_listing_percentiles"]
        self.assertIn("UPPER(TRIM(chipset))='RTX 5070'",sql)
        self.assertIn("FROM normalized",sql)
        self.assertIn("PARTITION BY chipset,brand,source,market,currency",sql)
