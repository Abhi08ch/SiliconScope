from collections import Counter
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from etl.clean_hardwaredeals import clean_snapshot, condition_label, counters
from etl.clean_pricify import expand_release, historical_week, settle_duplicates
from etl.core.archive import members, staged_csvs

WINDOW = (date(2021,1,1),date(2026,11,30))


class ArchiveETLTests(unittest.TestCase):
    def test_listing_duplicates_conflicts_and_conditions(self):
        row = dict(title="GPU", link="a", condition="Used", price="40", vram_gb=4,
                   chipset="RTX 3060", currency="USD", source="Ebay", brand="Example")
        stats = counters()
        first = list(clean_snapshot([row,row,dict(row,price="50"),
            dict(row,condition="Open-box"),dict(row,link="b",title="GPU cooler only")],
            "snapshot-a",WINDOW[0],"digest",WINDOW,stats))
        self.assertEqual(stats["dispositions"], {"unresolved_conflict":2,"exact_repeat_removed":1,"cleaned":2})
        self.assertEqual(stats["conflicting_keys"],1)
        self.assertEqual(stats["headline_eligible"],1)
        self.assertEqual(first[2]["condition"],"open_box")
        self.assertEqual(condition_label("Seller refurbished"),"refurbished")
        self.assertEqual(condition_label(None),"unknown")
        self.assertEqual(condition_label("Gebraucht"),"used")
        later, = clean_snapshot([row],"snapshot-b",WINDOW[1],"digest",WINDOW,stats)
        self.assertTrue(later["headline_eligible"])
        self.assertNotEqual(first[0]["record_id"],later["record_id"])
        again, = clean_snapshot([row],"snapshot-b",WINDOW[1],"digest",WINDOW,counters())
        self.assertEqual(later["record_id"],again["record_id"])

    def test_nested_missing_and_overlap(self):
        doc = dict(site="a",week="2026-W48",currency="USD",**{"from":"2026-11-23","to":"2026-11-29"},
                   products=[dict(category="gpu",product_id=7,week_low=10,week_high=20,week_close=15,
                       launch_price=30,daily=[dict(date="2026-11-23",low=10),dict(date="2026-11-24",low=None)]),
                       dict(category="psu",product_id=8,daily=[dict(date="2026-11-23",low=10)])])
        counts = Counter()
        rows = list(expand_release(doc,"weekly","digest",WINDOW,counts))
        self.assertEqual(counts["nested_daily_all_categories"],3)
        self.assertEqual(counts["nested_daily_out_of_scope"],1)
        daily = [r for r in rows if r[0]=="daily"]
        self.assertEqual(daily[1][1]["nested_position"],"daily:2")
        self.assertFalse(daily[1][1]["headline_eligible"])
        self.assertIsNone(daily[1][1]["price"])
        self.assertEqual(rows[-1][3],"out_of_scope")
        copy = (daily[0][0],dict(daily[0][1],site="b"),set(),daily[0][3],daily[0][4])
        daily.append(copy)
        results=settle_duplicates(daily,["category","product_id","observation_date","currency"],["price","retailer"])
        self.assertEqual(results["equivalent_repeat"],1)
        self.assertFalse(daily[-1][1]["headline_eligible"])
        self.assertTrue(historical_week("root/data/2026/W48/json/gpu.json"))
        self.assertFalse(historical_week("root/latest/json/gpu.json"))
        self.assertFalse(historical_week("root/data/2026/W48/gpu.xlsx"))

    def test_staging_failure_leaves_existing_outputs(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            target=root/"old.csv"
            target.write_text("old")
            with self.assertRaises(ValueError):
                with staged_csvs(root,{"out":("old.csv",["price"])}) as writers:
                    writers["out"].writerow({"price":"new"})
                    raise ValueError("malformed archive member")
            self.assertEqual(target.read_text(),"old")
            self.assertEqual(list(root.iterdir()),[target])
            path=root/"data.zip"
            with ZipFile(path,"w") as archive:
                archive.writestr("a.json",json.dumps([{"price":2}]))
            with members(path) as (archive,names):
                self.assertEqual(names,["a.json"])
                self.assertEqual(json.loads(archive.read(names[0])),[{"price":2}])
