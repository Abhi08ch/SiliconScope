"""Regression coverage for Phase 11.2 model, loader, and evaluation contracts."""

from dataclasses import replace
from datetime import date
from unittest.mock import patch
import unittest
import warnings

import numpy as np
from statsmodels.tools.sm_exceptions import ConvergenceWarning

from etl.mysql_warehouse import ROOT
from forecasting.backtesting import DAMPED_HOLT, expanding_window, score_fold
from forecasting.data_loader import TrainingSeries, history_from_rows
from forecasting.forecast_readiness import IDENTITY, audit_series, load_json, month_date, month_index
from forecasting.metrics import mae, mase, rmse, smape
from forecasting.models import forecast


CATALOG = load_json(ROOT / "config/forecasting_catalog.json")
CUTOFF = date.fromisoformat(CATALOG["as_of"])
KEY = ("fixture", "DDR4", "market sample", "United States", "USD", "USD per GB")


def training(count):
    first = month_index(date(2020, 1, 1))
    return TrainingSeries(tuple(date.fromisoformat(month_date(first + i)) for i in range(count)),
                          tuple(float(20 + 2 * i) for i in range(count)))


def history_rows(sample):
    return [dict(zip(IDENTITY, KEY), month_start=month, price_value=price)
            for month, price in zip(sample.months, sample.prices)]


def loaded(sample):
    rows = history_rows(sample)
    # The fixture cutoff is its final observed month, making eligibility comparable to current warehouse series.
    cutoff = sample.months[-1]
    return history_from_rows(KEY, rows, audit_series(KEY, rows, cutoff, CATALOG), cutoff)


class HistoricalDataTests(unittest.TestCase):
    def test_loader_orders_keeps_spikes_and_preserves_identity(self):
        sample = training(60)
        rows = history_rows(sample)
        rows[3]["price_value"] = 1000.0
        audit = audit_series(KEY, rows, sample.months[-1], CATALOG)
        result = history_from_rows(KEY, list(reversed(rows)), audit, sample.months[-1])
        self.assertEqual(result.identity, KEY)
        self.assertEqual(result.monthly_history.months, sample.months)
        self.assertEqual(result.monthly_history.prices[3], 1000.0)

    def test_loader_rejects_incompatible_duplicate_invalid_and_future_rows(self):
        sample = training(60)
        rows = history_rows(sample)
        audit = audit_series(KEY, rows, sample.months[-1], CATALOG)
        cases = (
            ([*rows, rows[0]], "Duplicate"),
            ([dict(rows[0], currency="EUR"), *rows[1:]], "incompatible"),
            ([dict(rows[0], price_value=float("nan")), *rows[1:]], "Historical price"),
            ([dict(rows[0], month_start=date(2026, 12, 1)), *rows[1:]], "after the cutoff"),
        )
        for invalid, reason in cases:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                history_from_rows(KEY, invalid, audit, sample.months[-1])

    def test_loader_explicitly_rejects_unsuitable_series(self):
        actual = loaded(training(60))
        excluded = dict(actual.readiness, status="unsuitable")
        with self.assertRaisesRegex(ValueError, "Unsuitable"):
            history_from_rows(KEY, history_rows(actual.monthly_history), excluded, CUTOFF)
        with self.assertRaisesRegex(ValueError, "unsuitable"):
            expanding_window(replace(actual, readiness=excluded), 3, CATALOG)

    def test_loader_retains_only_the_audited_run_when_earlier_months_are_missing(self):
        sample = training(60)
        rows = history_rows(sample)
        rows.pop(30)
        audit = audit_series(KEY, rows, sample.months[-1], CATALOG)
        result = history_from_rows(KEY, rows, audit, sample.months[-1])
        self.assertEqual(result.monthly_history.months, sample.months[31:])
        self.assertEqual(result.monthly_history.prices, sample.prices[31:])


class ModelTests(unittest.TestCase):
    def test_naive_interface_and_calendar_dates(self):
        sample = training(24)
        result = forecast("Naive", sample, 3, CATALOG)
        self.assertEqual(result.model, "Naive")
        self.assertEqual(result.dates, (date(2022, 1, 1), date(2022, 2, 1), date(2022, 3, 1)))
        self.assertEqual(result.predictions, (sample.prices[-1],) * 3)
        self.assertEqual(result.fit_status, "ok")
        self.assertIsNone(result.converged)
        self.assertEqual(result.configuration, {})
        self.assertEqual(result.warnings, ())

    def test_seasonal_naive_repeats_matching_calendar_months(self):
        sample = training(36)
        result = forecast("Seasonal naive", sample, 12, CATALOG)
        self.assertEqual(result.predictions, sample.prices[-12:])
        self.assertEqual(result.configuration["seasonal_period"], 12)

    def test_linear_trend_is_exact_and_reproducible(self):
        sample = training(36)
        first = forecast("Linear regression", sample, 6, CATALOG)
        self.assertEqual(first, forecast("Linear regression", sample, 6, CATALOG))
        np.testing.assert_allclose(first.predictions, [92, 94, 96, 98, 100, 102])

    def test_short_history_panel_and_horizon_are_enforced(self):
        series = loaded(training(28))
        comparison = expanding_window(series, 3, CATALOG)
        self.assertEqual(comparison.models, ("Naive", "Linear regression", "Holt exponential smoothing", DAMPED_HOLT))
        for name in ("Seasonal naive", "Holt-Winters", "SARIMA", "ARIMA"):
            self.assertEqual(forecast(name, comparison.folds[-1].training, 3, CATALOG).fit_status, "not_eligible")
        self.assertEqual(forecast("Naive", comparison.folds[-1].training, 6, CATALOG).fit_status, "not_eligible")
        with self.assertRaisesRegex(ValueError, "consecutive"):
            expanding_window(series, 6, CATALOG)

    def test_model_input_rejects_missing_months(self):
        sample = training(36)
        with self.assertRaisesRegex(ValueError, "consecutive"):
            forecast("Naive", TrainingSeries(sample.months[:-2] + sample.months[-1:], sample.prices[:-1]), 3, CATALOG)

    def test_invalid_prices_are_rejected_without_clipping(self):
        for price in (0.0, -1.0, float("nan"), float("inf")):
            with self.subTest(price=price), patch("forecasting.models.fit_standard", return_value=([4, price, 5], None)):
                result = forecast("Naive", training(36), 3, CATALOG)
                self.assertEqual(result.fit_status, "invalid_prediction")
                self.assertEqual(result.diagnostics["invalid_steps"], [2])
                self.assertEqual(result.predictions, (None,) * 3)

    def test_model_failure_and_convergence_warning_are_visible(self):
        with patch("forecasting.models.fit_standard", side_effect=np.linalg.LinAlgError("singular")):
            result = forecast(DAMPED_HOLT, training(36), 3, CATALOG)
        self.assertEqual(result.fit_status, "failed")
        self.assertEqual(result.model, DAMPED_HOLT)
        self.assertIn("singular", result.diagnostics["reason"])

        def no_convergence(*args):
            warnings.warn("optimizer stopped", ConvergenceWarning)
            return [1, 2, 3], True

        with patch("forecasting.models.fit_standard", side_effect=no_convergence):
            result = forecast("Holt exponential smoothing", training(36), 3, CATALOG)
        self.assertFalse(result.converged)
        self.assertEqual(result.fit_status, "failed")
        self.assertIn("optimizer stopped", result.warnings[0])

    def test_arima_order_selection_uses_only_earlier_inner_months_then_refits(self):
        lengths = []

        def record(series, horizon, configuration):
            lengths.append((len(series), horizon))
            return np.repeat(series.iloc[-1], horizon), True

        with patch("forecasting.models.sarimax_fit", side_effect=record):
            result = forecast("ARIMA", training(36), 3, CATALOG)
        self.assertEqual(lengths, [(34, 1), (35, 1)] * 3 + [(36, 3)])
        self.assertEqual(result.configuration["order"], (1, 1, 0))
        self.assertEqual(result.fit_status, "ok")
        self.assertTrue(result.converged)

    def test_all_inner_orders_failing_prevents_refit_or_substitution(self):
        with patch("forecasting.models.sarimax_fit", return_value=([20.0], False)) as fit:
            result = forecast("SARIMA", training(38), 3, CATALOG)
        self.assertEqual(fit.call_count, 4)
        self.assertTrue(all(call.args[1] == 1 for call in fit.call_args_list))
        self.assertEqual(result.model, "SARIMA")
        self.assertEqual(result.fit_status, "failed")
        self.assertFalse(result.converged)
        self.assertEqual(result.predictions, (None,) * 3)
        self.assertTrue(all(trial["mae"] is None for trial in result.diagnostics["inner_trials"]))


class BacktestMetricTests(unittest.TestCase):
    def test_common_chronological_origins_and_exact_targets(self):
        sample = training(60)
        for h in (3, 6, 12):
            with self.subTest(horizon=h):
                comparison = expanding_window(loaded(sample), h, CATALOG)
                self.assertEqual(len(comparison.models), 8)
                self.assertEqual(len(comparison.folds), 60 - 36 - h + 1)
                for i, fold in enumerate(comparison.folds, 36):
                    self.assertEqual(fold.training.allowed_models, comparison.models)
                    self.assertEqual(fold.training.months, sample.months[:i])
                    self.assertEqual(fold.origin, sample.months[i - 1])
                    self.assertEqual(fold.target, sample.months[i + h - 1])
                    self.assertEqual(fold.actual, sample.prices[i + h - 1])

    def test_future_actuals_cannot_change_training_forecasts_or_mase_scale(self):
        sample = training(60)
        altered = replace(sample, prices=(*sample.prices[:36], *(p + 400 for p in sample.prices[36:])))
        first, changed = [expanding_window(loaded(data), 3, CATALOG).folds[0] for data in (sample, altered)]
        self.assertEqual(first.training, changed.training)
        self.assertNotEqual(first.actual, changed.actual)
        result = forecast("Naive", first.training, 3, CATALOG)
        self.assertEqual(result, forecast("Naive", changed.training, 3, CATALOG))
        self.assertEqual(score_fold(first, result)["MASE"].value, 3)
        self.assertEqual(score_fold(changed, result)["MASE"].value, 203)

    def test_fold_scores_exact_target_step_and_reports_unscorable_fit(self):
        fold = expanding_window(loaded(training(60)), 3, CATALOG).folds[0]
        result = forecast("Naive", fold.training, 3, CATALOG)
        scored = score_fold(fold, replace(result, predictions=(2, 4, fold.actual)))
        self.assertEqual(scored["MAE"].value, 0)
        with self.assertRaisesRegex(ValueError, "scheduled target"):
            score_fold(fold, replace(result, dates=result.dates[::-1]))
        self.assertIsNone(score_fold(fold, replace(result, fit_status="failed"))["MAE"].value)
        with self.assertRaisesRegex(ValueError, "audited panel"):
            score_fold(fold, replace(result, model="Outside panel"))

    def test_metric_formulas_and_undefined_values(self):
        self.assertEqual(mae([2, 6], [1, 3]).value, 2)
        self.assertAlmostEqual(rmse([2, 6], [1, 3]).value, np.sqrt(5))
        self.assertAlmostEqual(smape([2, 6], [1, 3]).value, 200 / 3)
        self.assertEqual(mase([2, 6], [1, 3], [2, 4, 8]).value, 2 / 3)
        self.assertIn("zero", smape([0], [0]).reason)
        self.assertIn("zero", mase([1], [2], [3, 3, 3]).reason)
        self.assertIsNone(mase([1], [2], [3, None]).value)
        self.assertIsNone(mae([None], [1]).value)


if __name__ == "__main__":
    unittest.main()
