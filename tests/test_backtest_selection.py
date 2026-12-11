"""Regression checks for shared coverage, ranking and residual traceability."""

from dataclasses import replace
from datetime import date
from unittest.mock import patch
import unittest

from etl.mysql_warehouse import ROOT
from forecasting.backtesting import expanding_window
from forecasting.data_loader import TrainingSeries, history_from_rows
from forecasting.forecast_readiness import IDENTITY, audit_series, load_json, month_date, month_index
from forecasting.model_selection import choose_model, evaluate_comparison, forecast_skill, stages
from forecasting.models import Forecast, fit_key, forecast
from forecasting.run_backtests import prediction_row

CATALOG = load_json(ROOT / "config/forecasting_catalog.json")
KEY = ("fixture", "price", "retail", "United States", "USD", "USD per GB")
MODELS = ("Naive", "Linear regression", "Holt exponential smoothing")


def series(count):
    start = month_index(date(2020, 1, 1))
    rows = [
        dict(zip(IDENTITY, KEY), month_start=date.fromisoformat(month_date(start + i)), price_value=30.0 + 2 * i)
        for i in range(count)
    ]
    cutoff = rows[-1]["month_start"]
    return history_from_rows(KEY, rows, audit_series(KEY, rows, cutoff, CATALOG), cutoff)


def comparison(count=71, horizon=3):
    plan = expanding_window(series(count), horizon, CATALOG)
    return replace(plan, models=MODELS)


def records(comp, default_errors):
    rows = []
    for i, fold in enumerate(comp.folds):
        origin = month_index(fold.origin)
        dates = tuple(date.fromisoformat(month_date(origin + step)) for step in range(1, comp.horizon + 1))
        for model in comp.models:
            error = default_errors[model]
            error = error(i) if callable(error) else error
            if error is None:
                result = Forecast(model, dates, (None,) * comp.horizon, {}, "failed", False, ("optimizer",),
                                  {"reason": "No convergence"})
            else:
                result = Forecast(model, dates, (1.0,) * (comp.horizon - 1) + (fold.actual + error,),
                                  {}, "ok")
            rows.append(prediction_row(comp, fold, result))
    return rows


def summary(comp, rows):
    return evaluate_comparison(comp, rows, "eligible", CATALOG["history_policy"]["minimum_origins"])


class ScheduleIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.plan = comparison(54)
        self.rows = records(self.plan, dict(zip(MODELS, (3, 2, 4))))

    def test_exact_origin_target_and_actuals_are_enforced(self):
        for patch_values, message in (
            ({"target": "2026-01-01"}, "exact target"),
            ({"origin": "2026-01-01"}, "scheduled origin"),
            ({"actual": 999}, "target values"),
            ({"training_count": 1}, "training windows"),
        ):
            with self.subTest(patch_values=patch_values), self.assertRaisesRegex(ValueError, message):
                summary(self.plan, [dict(self.rows[0], **patch_values), *self.rows[1:]])

    def test_missing_or_duplicate_evaluations_are_errors(self):
        with self.assertRaisesRegex(ValueError, "every scheduled origin"):
            summary(self.plan, self.rows[1:])
        with self.assertRaisesRegex(ValueError, "Duplicate model result"):
            summary(self.plan, [*self.rows, self.rows[0]])
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            summary(replace(self.plan, folds=self.plan.folds[:5]), self.rows[:15])

    def test_cross_unit_pooling_is_rejected_in_aggregation_and_ranking(self):
        with self.assertRaisesRegex(ValueError, "units"):
            summary(self.plan, [dict(self.rows[0], measurement_unit="USD per product"), *self.rows[1:]])
        _, performance = summary(self.plan, self.rows)
        with self.assertRaisesRegex(ValueError, "single identity"):
            choose_model([*performance, dict(performance[0], currency="EUR")])

    def test_exact_target_residual_and_fold_scale_are_reproducible(self):
        row = self.rows[0]
        fold = self.plan.folds[0]
        self.assertEqual(row["training_end"], row["origin"])
        self.assertEqual(row["target"], fold.target.isoformat())
        self.assertEqual(row["prediction"], fold.actual + 3)
        self.assertEqual(row["residual"], -3)
        self.assertEqual(row["absolute_error"], 3)
        self.assertEqual(row["squared_error"], 9)
        self.assertEqual(row["scaled_error"], 1.5)
        chosen, performance = summary(self.plan, self.rows)
        self.assertEqual(chosen["residual_count"], len(self.plan.folds))
        self.assertEqual(chosen["residual_std"], 0)
        self.assertEqual(chosen["full_forecast_bias"], 2)
        self.assertIsNone(chosen["residual_lag1_correlation"])
        self.assertTrue(all(row["scheduled_origins"] == len(self.plan.folds) for row in performance))


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.plan = comparison(54)

    def test_failed_fit_is_counted_and_excluded(self):
        rows = records(self.plan, dict(zip(MODELS, (5, lambda i: None if i == 3 else 0.01, 3))))
        chosen, performance = summary(self.plan, rows)
        linear = next(row for row in performance if row["model"] == "Linear regression")
        self.assertEqual(chosen["selected_model"], MODELS[2])
        self.assertEqual(linear["failed_origins"], 1)
        self.assertEqual(linear["convergence_failures"], 1)
        self.assertIsNone(linear["mae"])
        self.assertIsNone(linear["skill"])
        self.assertFalse(linear["complete"])

    def test_skill_uses_matched_naive_and_handles_zero(self):
        self.assertEqual(forecast_skill(1, 2), (0.5, None))
        self.assertEqual(forecast_skill(3, 2), (-0.5, None))
        self.assertIn("zero", forecast_skill(2, 0)[1])
        self.assertIsNone(forecast_skill(None, 2)[0])
        rows = records(self.plan, dict(zip(MODELS, (0, 1, 2))))
        chosen, performance = summary(self.plan, rows)
        self.assertEqual(chosen["selected_model"], "Naive")
        self.assertTrue(all(row["skill"] is None for row in performance))

    def test_deterministic_near_tie_prefers_simpler_winner_and_runner(self):
        rows = records(self.plan, dict(zip(MODELS, (5, 3.02, 3))))
        first, _ = summary(self.plan, rows)
        second, _ = summary(self.plan, list(reversed(rows)))
        self.assertEqual(first, second)
        self.assertEqual(first["selected_model"], MODELS[1])
        self.assertEqual(first["runner_up"], MODELS[2])
        self.assertIn("simplest", first["selection_reason"])

    def test_naive_fallback_and_practical_equivalence(self):
        for errors in ((3, 4, 5), (3, 2.99, 4)):
            chosen, _ = summary(self.plan, records(self.plan, dict(zip(MODELS, errors))))
            self.assertEqual(chosen["selected_model"], "Naive")
        chosen, _ = summary(self.plan, records(self.plan, dict(zip(MODELS, (None, 4, 5)))))
        self.assertEqual(chosen["projection_status"], "unsuitable")
        self.assertIsNone(chosen["selected_model"])

    def test_assessment_targets_do_not_choose_model(self):
        plan = comparison(71, 6)
        phases = stages(plan, 6)
        last_selection = max(fold.target for fold, phase in zip(plan.folds, phases) if phase == "selection")
        first_assessment = min(fold.origin for fold, phase in zip(plan.folds, phases) if phase == "assessment")
        self.assertLessEqual(last_selection, first_assessment)
        self.assertEqual(phases.count("boundary_gap"), 5)
        self.assertEqual(phases.count("assessment"), 6)
        rows = records(plan, dict(zip(MODELS, (5, lambda i: 50 if phases[i] != "selection" else 1, 2))))
        chosen, scores = summary(plan, rows)
        self.assertEqual(chosen["selected_model"], MODELS[1])
        self.assertEqual(chosen["assessment_mae"], 50)
        self.assertEqual(chosen["assessment_skill"], -9)
        self.assertEqual(chosen["assessment_residual_count"], 6)
        self.assertEqual({row["model"] for row in scores if row["scope"] == "assessment"}, {"Naive", MODELS[1]})

    def test_assessment_failure_cannot_be_used_to_replace_selection(self):
        plan = comparison(71, 6)
        phases = stages(plan, 6)
        rows = records(plan, dict(zip(MODELS, (5, lambda i: None if phases[i] == "assessment" else 1, 2))))
        chosen, _ = summary(plan, rows)
        self.assertEqual(chosen["selected_model"], MODELS[1])
        self.assertIsNone(chosen["assessment_mae"])
        self.assertEqual(chosen["projection_status"], "unsuitable")


class FitCacheTests(unittest.TestCase):
    def test_cached_long_path_retains_valid_short_forecast(self):
        source = series(60).monthly_history
        short = replace(source, allowed_horizon=3)
        long = replace(source, allowed_horizon=6)
        cache = {}
        with patch("forecasting.models.fit_standard", return_value=([10, 11, 12, -1, 14, 15], None)) as fit:
            result_3 = forecast("Naive", short, 3, CATALOG, fit_cache=cache, forecast_span=6)
            result_6 = forecast("Naive", long, 6, CATALOG, fit_cache=cache, forecast_span=6)
        self.assertEqual(fit.call_count, 1)
        self.assertEqual(result_3.predictions, (10, 11, 12))
        self.assertEqual(result_6.fit_status, "invalid_prediction")

    def test_cache_separates_order_selection_profiles_and_exact_training_values(self):
        sample = series(36).monthly_history
        self.assertNotEqual(fit_key("ARIMA", sample, 3, CATALOG), fit_key("ARIMA", sample, 12, CATALOG))
        self.assertEqual(fit_key("SARIMA", sample, 3, CATALOG), fit_key("SARIMA", sample, 12, CATALOG))
        changed = TrainingSeries(sample.months, (*sample.prices[:-1], sample.prices[-1] + 1))
        self.assertNotEqual(fit_key("SARIMA", sample, 3, CATALOG), fit_key("SARIMA", changed, 3, CATALOG))


if __name__ == "__main__":
    unittest.main()
