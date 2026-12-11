from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from etl.load_mysql import insert, load_rows
from etl.mysql_warehouse import ROOT, cast, columns, csv_chunks, dimensions, ident, load_contract, validate_manifest
from etl.validate_mysql import expected_values


class WarehouseTests(unittest.TestCase):
    def test_decimal_null_and_boolean_conversion(self):
        self.assertEqual(cast("0.000000000934601","DECIMAL(60,30)"),Decimal("9.34601E-10"))
        self.assertIsNone(cast("","DECIMAL(60,30)"))
        self.assertFalse(cast("False","BOOLEAN"))
        for value in ("NaN","Infinity","1.123"):
            with self.assertRaises(ValueError):
                cast(value,"DECIMAL(5,2)")
        with self.assertRaises(ValueError):
            cast("no","BOOLEAN")

    def test_chunk_headers_and_precision(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"test.csv"
            path.write_text("price,period\n11.60,2026-11\n,2026-10\n",encoding="utf-8")
            rows=list(csv_chunks(path,{"price":"DECIMAL(60,30)","period":"VARCHAR(10)"},size=1))
            self.assertEqual(rows,[[dict(price=Decimal("11.60"),period="2026-11")],
                                   [dict(price=None,period="2026-10")]])
            with self.assertRaises(ValueError):
                list(csv_chunks(path,{"period":"VARCHAR(10)"}))

    def test_namespaced_product_and_month_precision(self):
        row=dict(dataset_id="source_a",product_id="7",category="RAM",observation_period="2026-11")
        observed,_,product=dimensions("fixture",row)
        self.assertIsNone(observed)
        self.assertNotEqual(product,dimensions("fixture",dict(row,dataset_id="source_b"))[2])
        self.assertEqual(dimensions("fixture",dict(row,observation_period="2026-11-15"))[0],date(2026,11,15))

    def test_bound_insert(self):
        class Fake:
            def exec_driver_sql(self,stmt,values):
                self.stmt,self.values=stmt,values
        connection=Fake()
        insert(connection,"dim_source",["source_name"],[("vendor's label",)])
        self.assertIn("%s",connection.stmt)
        self.assertNotIn("vendor",connection.stmt)
        self.assertEqual(connection.values,[("vendor's label",)])
        with self.assertRaises(ValueError):
            ident("tablename; DROP")

    def test_idempotent_manifest_and_drift(self):
        info=dict(sha256="hash",row_count=8,eligibility_counts={})
        saved={"sample":("hash",8,0)}
        validate_manifest("sample",info,(8,0),saved["sample"])
        with self.assertRaises(ValueError):
            validate_manifest("sample",info,(9,0),saved["sample"])
        with patch("etl.load_mysql.manifest_rows",return_value=saved), \
             patch("etl.load_mysql.table_counts",return_value=(8,0)), \
             patch("etl.load_mysql.insert") as insert_rows:
            self.assertEqual(load_rows(object(),{"sample":info},{},{}),("verified_existing",saved))
            insert_rows.assert_not_called()

    def test_actual_schema_matches_catalogue(self):
        tables,_,_=load_contract()
        schema=(ROOT/"sql/01_create_schema.sql").read_text(encoding="utf-8-sig")
        self.assertEqual(len(tables),20)
        for name,info in tables.items():
            ddl=schema.split(f"CREATE TABLE IF NOT EXISTS {ident(name)} (",1)[1].split(";")[0]
            for column,kind in columns(name,info).items():
                self.assertIn(f"{ident(column)} {kind}",ddl)
        self.assertEqual(columns("pricify_weekly",tables["pricify_weekly"])["week_close"],"DECIMAL(60,30)")
        nulls,currencies,_=expected_values(tables["pricify_indices"])
        self.assertGreater(nulls["currency"],0)
        self.assertEqual(currencies,{"USD"})
