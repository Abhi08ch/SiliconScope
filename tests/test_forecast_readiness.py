"""Focused checks for forecast readiness, series identity and backtest integrity."""

from datetime import date
from decimal import Decimal
import unittest

from etl.mysql_warehouse import ROOT
from forecasting.forecast_readiness import (
    IDENTITY, audit_series, grouped_rows, load_json, month_date, month_index, prior_identity, reconcile,
)


CATALOG = load_json(ROOT / "config/forecasting_catalog.json")
CUTOFF = date(2026, 11, 30)
LAST = month_index(CUTOFF)
KEY = ("memory_prices", "DDR4 (Keepa)", "keepa", "unknown", "USD", "USD per GB")


def row(month, price=Decimal("2.3"), key=KEY):
    return dict(zip(IDENTITY, key), month_start=month, price_value=price)


def recent_rows(months):
    return [row(date.fromisoformat(month_date(index))) for index in range(LAST - months + 1, LAST + 1)]


class ForecastReadinessTests(unittest.TestCase):
    def test_identity_uses_every_dimension(self):
        rows = [row(CUTOFF.replace(day=1))]
        for i in range(len(KEY)):
            variant = (*KEY[:i], f"variant-{i}", *KEY[i + 1:])
            rows.append(row(CUTOFF.replace(day=1), key=variant))
        groups = grouped_rows(rows)
        self.assertEqual(len(groups), 7)
        self.assertTrue(all(len(records) == 1 for records in groups.values()))

    def test_short_current_series_uses_only_three_month_nonseasonal_panel(self):
        audit = audit_series(KEY, recent_rows(28), CUTOFF, CATALOG)
        self.assertEqual(audit["status"], "conditionally eligible")
        self.assertEqual(audit["supported_horizons"], [3])
        self.assertEqual(audit["annual_model_horizons"], [])
        plan = audit["horizons"]["3"]
        self.assertEqual(plan["models"], ["Naive", "Linear regression", "Holt exponential smoothing"])
        self.assertEqual((plan["origin_count"], plan["training_minimum_months"]), (8, 18))

    def test_annual_panel_enforces_common_origin_count_at_twelve_month_boundary(self):
        almost = audit_series(KEY, recent_rows(52), CUTOFF, CATALOG)
        self.assertEqual(almost["supported_horizons"], [3, 6])
        audit = audit_series(KEY, recent_rows(53), CUTOFF, CATALOG)
        self.assertEqual(audit["status"], "eligible")
        self.assertEqual(audit["annual_model_horizons"], [3, 6, 12])
        plan = audit["horizons"]["12"]
        self.assertEqual(plan["models"], list(CATALOG["models"]))
        self.assertEqual(plan["training_minimum_months"], 36)
        self.assertEqual(plan["origin_count"], 6)
        self.assertEqual(plan["origin_step_months"], 1)
        first_origin = month_index(date.fromisoformat(plan["first_origin"]))
        last_origin = month_index(date.fromisoformat(plan["last_origin"]))
        self.assertEqual(last_origin - first_origin + 1, plan["origin_count"])
        self.assertEqual(plan["first_target"], month_date(first_origin + 12))
        self.assertEqual(plan["last_target"], month_date(last_origin + 12))
        self.assertEqual(plan["forecast_target"], month_date(LAST + 12))

    def test_missing_month_breaks_run_and_excludes_earlier_training(self):
        rows = recent_rows(66)
        gap = rows.pop(-28)["month_start"].isoformat()
        audit = audit_series(KEY, list(reversed(rows)), CUTOFF, CATALOG)
        self.assertEqual(audit["missing_months"], [gap])
        self.assertEqual(audit["longest_consecutive_valid_months"], 38)
        self.assertEqual(audit["trailing_consecutive_valid_months"], 27)
        self.assertEqual(audit["supported_horizons"], [3])
        self.assertEqual(audit["horizons"]["3"]["training_start"], rows[-27]["month_start"].isoformat())

    def test_duplicates_bad_prices_and_invalid_dates_block_forecast(self):
        rows = recent_rows(40)
        rows.append(rows[0].copy())
        for bad_row, price in zip(rows[1:7], [None, 0, -2, Decimal("NaN"), float("inf"), "bad"]):
            bad_row["price_value"] = price
        rows.extend([row(CUTOFF), row(None), row(date(2026, 12, 1))])
        audit = audit_series(KEY, rows, CUTOFF, CATALOG)
        self.assertEqual(audit["status"], "unsuitable")
        self.assertFalse(audit["supported_horizons"])
        self.assertEqual(audit["duplicate_monthly_keys"], {rows[0]["month_start"].isoformat(): 2})
        self.assertEqual(audit["price_issues"], dict(missing_price=1, zero_price=1, negative_price=1,
                                                    non_finite_price=2, invalid_price=1))
        self.assertEqual(audit["valid_monthly_observations"], 33)
        self.assertEqual((audit["malformed_month_rows"], audit["post_cutoff_rows"]), (2, 1))

    def test_stale_and_parent_only_series_are_unsuitable(self):
        rows = recent_rows(60)
        stale = audit_series(KEY, rows[:-3], CUTOFF, CATALOG)
        self.assertEqual((stale["freshness"], stale["months_from_cutoff"]), ("stale", 3))
        self.assertEqual(stale["status"], "unsuitable")
        lagged = audit_series(KEY, rows[:-1], CUTOFF, CATALOG)
        self.assertEqual(lagged["status"], "conditionally eligible")
        self.assertEqual(lagged["horizons"]["3"]["forecast_reference_month"], "2026-10-01")
        excluded = audit_series(KEY, rows, CUTOFF, CATALOG, candidate=False)
        self.assertEqual(excluded["status"], "unsuitable")
        self.assertFalse(excluded["supported_horizons"])

    def test_diagnostics_keep_spikes_and_report_sustained_level_shifts(self):
        rows = recent_rows(60)
        rows[10]["price_value"] = 20
        for record in rows[30:]:
            record["price_value"] = 6
        audit = audit_series(KEY, rows, CUTOFF, CATALOG)
        self.assertEqual(audit["trailing_consecutive_valid_months"], 60)
        self.assertEqual(audit["supported_horizons"], [3, 6, 12])
        outlier_months = {flag["month"] for flag in audit["outliers"]}
        break_indices = [month_index(date.fromisoformat(flag["month"])) for flag in audit["structural_breaks"]]
        self.assertIn(rows[10]["month_start"].isoformat(), outlier_months)
        shift_index = month_index(rows[30]["month_start"])
        self.assertTrue(any(abs(index - shift_index) <= 2 for index in break_indices))
        self.assertEqual(rows[10]["price_value"], 20)

    def test_prior_reconciliation_detects_changed_coverage_and_market(self):
        record = dict(table="stanford_memory_consumer", dimensions=["RAM", "DDR4 (Keepa)", "keepa", "USD", "USD/GB"],
                      measure="analytical_price", frequency="month", status="coverage_candidate",
                      first_period="2024-08", last_period="2026-11", distinct_observed_periods=28,
                      missing_periods=0, longest_consecutive_periods=28)
        prior = {"series": [record]}
        self.assertEqual(prior_identity(record), KEY)
        rows = recent_rows(28)
        matched, errors = reconcile(prior, [audit_series(KEY, rows, CUTOFF, CATALOG)], 1)
        self.assertTrue(matched[0]["coverage_matches"])
        self.assertFalse(errors)
        matched, errors = reconcile(prior, [audit_series(KEY, rows[1:], CUTOFF, CATALOG)], 1)
        self.assertFalse(matched[0]["coverage_matches"])
        self.assertEqual(len(errors), 1)
        different_market = (*KEY[:3], "United States", *KEY[4:])
        matched, errors = reconcile(prior, [audit_series(different_market, rows, CUTOFF, CATALOG)], 1)
        self.assertFalse(matched)
        self.assertEqual(len(errors), 2)


if __name__ == "__main__":
    unittest.main()
