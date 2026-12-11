"""Forecast warehouse contract, provenance, and transaction regressions."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import hashlib
import unittest

from etl.mysql_warehouse import ROOT
from etl.run_sql_analysis import statements
from forecasting.load_forecasts_mysql import (
    artifact_rows, cast_csv, commit_generation, deploy, load_bundle, normalized_query, validate_bundle, verified_bytes,
)


class ForecastWarehouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = load_bundle()

    def test_typed_null_decimal_boolean_datetime_and_json(self):
        def cast(value, sql_type, nullable=False):
            return cast_csv(value, dict(sql_type=sql_type, nullable=nullable))
        self.assertIsNone(cast("", "decimal(50,24)", True))
        self.assertEqual(cast("0.199000000000000000000000000001", "decimal(64,30)"),
                         Decimal("0.199000000000000000000000000001"))
        self.assertEqual(cast("False", "tinyint unsigned"), 0)
        self.assertEqual(cast("2026-12-11T10:54:41+00:00", "datetime"), datetime(2026, 12, 11, 10, 54, 41))
        self.assertEqual(cast('{"z":null, "a":true}', "json"), '{"a":true,"z":null}')
        for value, sql_type in (("", "date"), ("false", "tinyint unsigned"),
                                ("1e-25", "decimal(50,24)"), ("Inf", "decimal(50,24)")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cast(value, sql_type)

    def test_verified_artifacts_reject_drift_and_directory_traversal(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "example.csv"
            old = b"header\nvalue\n"
            path.write_bytes(old)
            manifest = dict(file=path.name, sha256=hashlib.sha256(old).hexdigest())
            self.assertEqual(verified_bytes(folder, manifest), old)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                verified_bytes(folder, manifest)
            with self.assertRaisesRegex(ValueError, "direct children"):
                verified_bytes(folder, dict(manifest, file="../example.csv"))

    def test_seven_datasets_and_expected_scope_are_verified_before_mysql(self):
        rows = self.bundle.rows
        self.assertEqual(len(rows), 7)
        self.assertEqual(len(rows["forecast_paths"]), 255)
        self.assertEqual(len(rows["forecast_actuals"]), 695)
        self.assertTrue(all(row["lower_bound"] is None and row["upper_bound"] is None
                            for row in rows["forecast_paths"]))
        self.assertEqual(sum(row["scenario_type"] == "primary" for row in rows["forecast_paths"]), 180)

    def test_rejects_mixed_identity_wrong_steps_unsupported_horizons_and_bad_terminal(self):
        for table, changes, message in (
            ("forecast_paths", {"currency": "EUR"}, "identity"),
            ("forecast_paths", {"forecast_step": 6}, "exact requested step"),
            ("forecast_paths", {"requested_horizon": 12}, "unsupported"),
            ("forecast_summary", {"terminal_forecast_price": Decimal("999")}, "terminal path row"),
            ("forecast_paths", {"upper_bound": Decimal(100)}, "must remain null"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                rows = self.bundle.rows.copy()
                rows[table] = [dict(rows[table][0], **changes), *rows[table][1:]]
                validate_bundle(replace(self.bundle, rows=rows))

    def test_reporting_sql_uses_current_generation_and_explicit_fields(self):
        ddl = statements((ROOT / "sql/07_forecasting_reporting_views.sql").read_text(encoding="utf-8"))
        self.assertEqual(len(ddl), 7)
        for query in ddl:
            self.assertIn("ORDER BY load_sequence DESC LIMIT 1", query)
            self.assertIn("AS series_label", query)
            self.assertNotIn("SELECT *", query)
        sql = normalized_query("forecast_paths", ("forecast_series_id", "currency", "historical_cutoff"))
        self.assertIn("s.`currency`", sql)
        self.assertIn("r.`historical_cutoff`", sql)
        self.assertTrue(sql.endswith("WHERE t.generation_id = %s"))

    def test_inserts_follow_dependency_order(self):
        connection = Mock()
        connection.exec_driver_sql.return_value.one_or_none.return_value = None
        connection.exec_driver_sql.return_value.scalar_one.return_value = self.bundle.generation
        with patch("forecasting.load_forecasts_mysql.insert") as insert_rows, \
             patch("forecasting.load_forecasts_mysql.reconcile", return_value=1), \
             patch("forecasting.load_forecasts_mysql.verified_bytes"):
            status, _, _ = commit_generation(connection, ROOT, self.bundle)
        self.assertEqual(status, "loaded")
        self.assertEqual([call.args[1] for call in insert_rows.call_args_list],
                         ["forecast_load_run", *self.bundle.datasets, "forecast_load_artifact"])

    def test_identical_repeat_checks_provenance_and_does_not_insert(self):
        connection = Mock()
        from datetime import date
        metadata = (date.fromisoformat(self.bundle.report["as_of"]),
                    datetime.fromisoformat(self.bundle.report["generated_at_utc"]).replace(tzinfo=None),
                    self.bundle.report_sha256)
        connection.exec_driver_sql.return_value.one_or_none.return_value = metadata
        connection.exec_driver_sql.return_value.all.return_value = artifact_rows(self.bundle)
        connection.exec_driver_sql.return_value.scalar_one.return_value = self.bundle.generation
        with patch("forecasting.load_forecasts_mysql.insert") as insert_rows, \
             patch("forecasting.load_forecasts_mysql.reconcile", return_value=1) as reconcile_rows, \
             patch("forecasting.load_forecasts_mysql.verified_bytes"):
            status, _, _ = commit_generation(connection, ROOT, self.bundle)
        self.assertEqual(status, "verified_existing")
        self.assertEqual(reconcile_rows.call_count, 14)
        insert_rows.assert_not_called()
        connection.exec_driver_sql.return_value.all.return_value = []
        with self.assertRaisesRegex(ValueError, "different provenance"):
            commit_generation(connection, ROOT, self.bundle)

    def test_failed_reconciliation_rolls_back_transaction_and_releases_lock(self):
        connection = Mock()
        connection.execute.return_value.scalar_one.return_value = 1
        connection.exec_driver_sql.return_value.one.return_value = ("STRICT_TRANS_TABLES", 1)
        connection.exec_driver_sql.return_value.all.return_value = [
            *((name, "BASE TABLE") for name in ("forecast_load_run", "forecast_load_artifact", *self.bundle.datasets)),
            *((item["view"], "VIEW") for item in self.bundle.datasets.values()),
        ]
        events = []
        @contextmanager
        def transaction():
            events.append("begin")
            try:
                yield
            except Exception:
                events.append("rollback")
                raise
            else:
                events.append("commit")
        connection.begin.side_effect = transaction
        db = Mock()
        db.connect.return_value = nullcontext(connection)
        with patch("forecasting.load_forecasts_mysql.engine", return_value=db), \
             patch("forecasting.load_forecasts_mysql.server", return_value="8.0.46"), \
             patch("forecasting.load_forecasts_mysql.commit_generation", side_effect=ValueError("reconciliation failed")):
            with self.assertRaisesRegex(ValueError, "reconciliation failed"):
                deploy(ROOT, self.bundle)
        self.assertEqual(events, ["begin", "rollback"])
        self.assertIn("RELEASE_LOCK", str(connection.execute.call_args.args[0]))


if __name__ == "__main__":
    unittest.main()
