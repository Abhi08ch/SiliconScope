"""Regression coverage for production decisions, forecast exports, and uncertainty."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
import unittest

from etl.mysql_warehouse import ROOT
from forecasting.backtesting import expanding_window
from forecasting.data_loader import history_from_rows
from forecasting.forecast_readiness import IDENTITY, audit_series, load_json, month_date, month_index
from forecasting.generate_forecasts import (
    actuals_fingerprint, export_history, make_exports, make_forecasts, validate_exports,
)
from forecasting.models import Forecast
from forecasting.production_selection import build_production_selections, production_choice, stable_series_id
from forecasting.run_backtests import prediction_row
from forecasting.uncertainty import index_backtest_residuals, uncertainty_diagnostic

CATALOG = load_json(ROOT / "config/forecasting_catalog.json")
CUTOFF = date.fromisoformat(CATALOG["as_of"])
KEY = ("memory_prices", "DDR3 (Keepa)", "keepa", "unknown", "USD", "USD per GB")
CHALLENGER = "Linear regression"


def month(index):
    return date.fromisoformat(month_date(index))


def setup_history(count=28):
    start = month_index(CUTOFF) - count + 1
    rows = [dict(zip(IDENTITY, KEY), month_start=month(start + i), price_value=Decimal(i + 20)) for i in range(count)]
    rows[-1]["price_value"] = Decimal("47.00000000000000000031") if count == 28 else Decimal(count + 19)
    audit = audit_series(KEY, rows, CUTOFF, CATALOG)
    return {KEY: history_from_rows(KEY, rows, audit, CUTOFF)}


def choice(**updates):
    fields = dict(
        **dict(zip(IDENTITY, KEY)), horizon=3, readiness_status="conditionally eligible",
        projection_status="conditionally eligible", selected_model=CHALLENGER, selection_reason="Fixture provisional choice.",
        selection_mae=1.25, selection_naive_mae=1.5, selection_origins=8,
        assessment_origins=0, assessment_mae=None, assessment_naive_mae=None, assessment_skill=None,
    )
    fields.update(updates)
    return fields


def archive_as_csv(row):
    return {name: str(value) if value is not None else "" for name, value in row.items()}


def setup_decisions(histories):
    report = dict(validation_errors=[], combinations=1, selected_models=[choice()])
    return build_production_selections(report, [archive_as_csv(choice())], histories)


def fixture_performance():
    return {
        (KEY, 3, "full", model): dict(mae=error, rmse=2.1, smape=5, mase=1,
                                     scheduled_origins=8, successful_origins=8)
        for model, error in (("Naive", 1.5), (CHALLENGER, 1.25))
    }


def setup_exports(histories, decisions, runs):
    records = {(KEY, 3, "Naive"): [(date(2026, 5, 1), 2.0, "selection")],
               (KEY, 3, CHALLENGER): [(date(2026, 5, 1), -3.0, "selection")]}
    return make_exports(histories, decisions, runs, records, fixture_performance(),
                        {"generation_id": "fixture", "generated_at_utc": "fixture", "historical_cutoff": CATALOG["as_of"]})


class ProductionPolicyTests(unittest.TestCase):
    def test_retains_naive_and_downgrades_missing_or_worse_assessment(self):
        self.assertEqual(production_choice(choice(selected_model="Naive"))[0], "Naive")
        primary, reason, usable = production_choice(choice())
        self.assertEqual((primary, usable), ("Naive", False))
        self.assertIn("unavailable", reason)
        primary, reason, usable = production_choice(choice(assessment_origins=6, assessment_mae=2.0, assessment_naive_mae=1.0))
        self.assertEqual((primary, usable), ("Naive", True))
        self.assertIn("underperformed", reason)

    def test_supports_strictly_better_assessment_and_preserves_exclusion(self):
        better = choice(assessment_origins=6, assessment_mae=0, assessment_naive_mae=1)
        self.assertEqual(production_choice(better)[0], CHALLENGER)
        self.assertEqual(production_choice(dict(better, assessment_naive_mae=0))[0], "Naive")
        self.assertEqual(production_choice(dict(better, projection_status="unsuitable"))[0], None)
        self.assertEqual(production_choice(dict(better, assessment_origins=5))[0], "Naive")

    def test_archived_choices_are_reconciled_and_conditional_status_is_preserved(self):
        histories = setup_history()
        decisions = setup_decisions(histories)
        decision = decisions[KEY, 3]
        self.assertEqual(decision["production_model"], "Naive")
        self.assertEqual(decision["provisional_model"], CHALLENGER)
        self.assertTrue(decision["conditional_eligibility"])
        self.assertFalse(decision["policy_independently_validated"])
        report = dict(validation_errors=[], combinations=1, selected_models=[choice()])
        with self.assertRaisesRegex(ValueError, "disagree"):
            build_production_selections(report, [archive_as_csv(choice(selection_mae=15))], histories)
        with self.assertRaisesRegex(ValueError, "schedules do not reconcile"):
            build_production_selections(report, [archive_as_csv(choice(horizon=6))], histories)


class ForecastExportTests(unittest.TestCase):
    def setUp(self):
        self.histories = setup_history()
        self.decisions = setup_decisions(self.histories)
        self.runs = make_forecasts(self.histories, self.decisions, CATALOG)
        self.paths, self.diagnostics, self.summaries = setup_exports(self.histories, self.decisions, self.runs)

    def test_paths_have_exact_calendar_steps_distinct_scenarios_and_scope_metrics(self):
        self.assertEqual(len(self.paths), 6)
        primary = [row for row in self.paths if row["scenario_type"] == "primary"]
        self.assertEqual([row["forecast_target_month"] for row in primary], ["2026-12-01", "2027-01-01", "2027-02-01"])
        self.assertEqual([row["forecast_step"] for row in primary], [1, 2, 3])
        self.assertTrue(all(row["forecast_price"] == row["latest_actual_price"] and row["projected_percentage_change"] == 0
                            for row in primary))
        self.assertTrue(all(row["scenario_model"] == CHALLENGER and row["production_model"] == "Naive"
                            for row in self.paths if row["scenario_type"] == "challenger"))
        self.assertEqual(self.summaries[0]["backtest_mae"], 1.5)
        self.assertEqual(self.summaries[1]["backtest_mae"], 1.25)
        self.assertIsNone(self.summaries[0]["assessment_mae"])
        validate_exports(self.histories, self.decisions, self.runs, self.paths, self.diagnostics, self.summaries, CUTOFF)

    def test_validation_rejects_duplicate_short_early_or_incompatible_paths(self):
        for paths in (
            [*self.paths, self.paths[0]], self.paths[1:],
            [dict(self.paths[0], forecast_target_month="2026-11-01"), *self.paths[1:]],
            [dict(self.paths[0], currency="EUR"), *self.paths[1:]],
            [dict(self.paths[0], latest_actual_price=1.0), *self.paths[1:]],
            [dict(self.paths[0], projected_percentage_change=100), *self.paths[1:]],
        ):
            with self.subTest(paths=paths[0]), self.assertRaises(ValueError):
                validate_exports(self.histories, self.decisions, self.runs, paths, self.diagnostics, self.summaries, CUTOFF)

    def test_failed_challenger_keeps_a_diagnostic_and_no_substituted_path(self):
        runs = dict(self.runs)
        challenger = runs[KEY, 3, "challenger"]
        runs[KEY, 3, "challenger"] = replace(challenger, predictions=(None,) * 3, fit_status="failed",
                                             diagnostics={"reason": "No convergence"})
        paths, diagnostics, summaries = setup_exports(self.histories, self.decisions, runs)
        self.assertEqual(len(paths), 3)
        self.assertTrue(all(row["scenario_type"] == "primary" for row in paths))
        self.assertEqual(self.decisions[KEY, 3]["challenger_fit_reason"], "No convergence")
        self.assertEqual(summaries[-1]["scenario_model"], CHALLENGER)
        self.assertIsNone(summaries[-1]["terminal_forecast_price"])
        validate_exports(self.histories, self.decisions, runs, paths, diagnostics, summaries, CUTOFF)

    def test_series_ids_preserve_identity_and_decimal_actuals_are_exact(self):
        self.assertEqual(stable_series_id(KEY), stable_series_id(tuple(KEY)))
        for i in range(len(KEY)):
            self.assertNotEqual(stable_series_id(KEY), stable_series_id((*KEY[:i], "variant", *KEY[i + 1:])))
        catalog, actuals = export_history(self.histories)
        self.assertEqual(catalog[0]["forecast_series_id"], actuals[-1]["forecast_series_id"])
        self.assertEqual(actuals[-1]["actual_price"], Decimal("47.00000000000000000031"))
        revised = replace(self.histories[KEY], actuals=(*self.histories[KEY].actuals[:-1],
                          (self.histories[KEY].actuals[-1][0], Decimal("47"))))
        self.assertNotEqual(actuals_fingerprint(self.histories), actuals_fingerprint({KEY: revised}))


class UncertaintyTests(unittest.TestCase):
    def test_uses_only_terminal_same_model_residuals_including_bias(self):
        histories = setup_history()
        decisions = setup_decisions(histories)
        paths, diagnostics, _ = setup_exports(histories, decisions, make_forecasts(histories, decisions, CATALOG))
        self.assertTrue(all(row["lower_bound"] is None and row["upper_bound"] is None for row in paths))
        terminals = {row["scenario_type"]: row for row in diagnostics if row["forecast_step"] == 3}
        self.assertEqual(terminals["primary"]["historical_forecast_bias"], -2)
        self.assertEqual(terminals["challenger"]["historical_forecast_bias"], 3)
        self.assertTrue(all(row["residual_horizon"] is None and row["residual_count"] == 0
                            for row in diagnostics if row["forecast_step"] < 3))

    def test_insufficient_spaced_origins_withhold_bounds(self):
        origin = month_index(date(2000, 1, 1))
        adjacent = [(month(origin + i), float(i % 5), "selection") for i in range(40)]
        diag = uncertainty_diagnostic(adjacent, 12, 12, 100)
        self.assertEqual(diag["residual_count"], 40)
        self.assertEqual(diag["horizon_spaced_origins"], 4)
        self.assertIsNone(diag["lower_bound"])
        self.assertFalse(diag["uncertainty_available"])

    def test_exploratory_bounds_require_exact_step_and_positive_finite_bounds(self):
        origin = month_index(date(2000, 1, 1))
        spaced = [(month(origin + i * 3), float(i % 5 - 2), "assessment") for i in range(40)]
        enough = uncertainty_diagnostic(spaced, 3, 3, 100)
        self.assertEqual(enough["uncertainty_method"], "exploratory_uncalibrated_empirical_p10_p90")
        self.assertEqual(enough["assessment_residual_count"], 40)
        self.assertLess(enough["lower_bound"], enough["upper_bound"])
        self.assertIsNone(uncertainty_diagnostic(spaced, 3, 3, 1)["lower_bound"])
        self.assertEqual(uncertainty_diagnostic(spaced, 3, 2, 100)["residual_count"], 0)

    def test_archive_requires_complete_exact_matched_outcomes(self):
        histories = setup_history()
        decisions = setup_decisions(histories)
        comparison = expanding_window(histories[KEY], 3, CATALOG)
        rows = []
        for fold in comparison.folds:
            dates = tuple(month(month_index(fold.origin) + offset) for offset in (1, 2, 3))
            for model in comparison.models:
                result = Forecast(model, dates, (1, 2, fold.actual + 1), {}, "ok")
                rows.append(dict(archive_as_csv(prediction_row(comparison, fold, result)), evaluation_stage="selection"))
        index = index_backtest_residuals(rows, histories, CATALOG, decisions)
        self.assertEqual(len(index[KEY, 3, CHALLENGER]), len(comparison.folds))
        with self.assertRaisesRegex(ValueError, "missing scheduled"):
            index_backtest_residuals(rows[1:], histories, CATALOG, decisions)
        with self.assertRaisesRegex(ValueError, "live historical target"):
            index_backtest_residuals([dict(rows[0], actual="300"), *rows[1:]], histories, CATALOG, decisions)


if __name__ == "__main__":
    unittest.main()
