"""Summarise matching historical errors without inventing prediction bounds."""

from collections import defaultdict
from datetime import date
from math import isclose, isfinite
from statistics import mean, median, quantiles, stdev

from forecasting.backtesting import expanding_window
from forecasting.forecast_readiness import month_index
from forecasting.model_selection import INTERVAL_SCREEN_MIN_RESIDUALS, INTERVAL_SCREEN_MIN_SPACED, stages
from forecasting.production_selection import schedule_key


def index_backtest_residuals(rows, histories, catalog, decisions):
    """Verify the archived targets against the actuals used for production."""
    plans = {}
    for identity, horizon in decisions:
        comparison = expanding_window(histories[identity], horizon, catalog)
        labels = stages(comparison, catalog["history_policy"]["minimum_origins"])
        for fold, label in zip(comparison.folds, labels, strict=True):
            plans[(identity, horizon, fold.origin.isoformat())] = comparison.models, fold, label
    expected_count = sum(len(panel) for panel, _, _ in plans.values())
    residuals = defaultdict(list)
    seen = set()
    for row in rows:
        identity, horizon = schedule_key(row)
        key = identity, horizon, row["origin"]
        if key not in plans:
            raise ValueError("Archived backtest origin is outside the live audited schedules.")
        panel, fold, stage = plans[key]
        model = row["model"]
        model_key = (*key, model)
        if model_key in seen or model not in panel:
            raise ValueError("Archived backtest contains a duplicate result or incompatible model.")
        seen.add(model_key)
        if (row["target"] != fold.target.isoformat() or float(row["actual"]) != fold.actual or
                row["training_start"] != fold.training.months[0].isoformat() or
                row["training_end"] != fold.origin.isoformat() or int(row["training_count"]) != len(fold.training.months) or
                row["evaluation_stage"] != stage):
            raise ValueError("Archived backtest is inconsistent with the live historical target or audited fold.")
        if row["fit_status"] != "ok":
            if row["prediction"] or row["residual"]:
                raise ValueError("Failed historical forecasts must have null predictions and residuals.")
            continue
        prediction, residual = float(row["prediction"]), float(row["residual"])
        if not isfinite(prediction) or prediction <= 0 or not isfinite(residual) or not isclose(
            residual, fold.actual - prediction, rel_tol=1e-12, abs_tol=1e-12
        ):
            raise ValueError("Archived residual does not reconcile to its exact target and model prediction.")
        residuals[(identity, horizon, model)].append((fold.origin, residual, stage))
    if len(seen) != expected_count:
        raise ValueError("Archived backtest is missing scheduled model evaluations.")
    return residuals


def uncertainty_diagnostic(records, horizon, step, price):
    """Use exact-horizon errors for the terminal step of that same requested path."""
    ordered = sorted(records, key=lambda item: item[0]) if step == horizon else []
    values = [item[1] for item in ordered]
    spaced, last = 0, None
    for origin, _, _ in ordered:
        index = month_index(origin)
        if last is None or index - last >= horizon:
            spaced += 1
            last = index
    enough = len(values) >= INTERVAL_SCREEN_MIN_RESIDUALS and spaced >= INTERVAL_SCREEN_MIN_SPACED
    lower, upper = None, None
    method = "unsupported"
    if step != horizon:
        reason = "The archived backtest scores only the terminal step for this requested horizon."
    elif price is None:
        reason = "The model produced no valid forecast path."
    elif not enough:
        reason = "Too few exact-horizon residuals or horizon-spaced origins for exploratory forecast bounds."
    else:
        deciles = quantiles(values, n=10, method="inclusive")
        candidate_lower, candidate_upper = price + deciles[0], price + deciles[-1]
        if (isfinite(candidate_lower) and isfinite(candidate_upper) and
                0 < candidate_lower <= candidate_upper):
            lower, upper = candidate_lower, candidate_upper
            method = "exploratory_uncalibrated_empirical_p10_p90"
            reason = "Descriptive exact-horizon historical errors added to the model forecast."
        else:
            reason = "The empirical range did not give finite, ordered, positive bounds."
    return dict(
        residual_horizon=horizon if step == horizon else None, residual_count=len(values),
        horizon_spaced_origins=spaced, assessment_residual_count=sum(item[2] == "assessment" for item in ordered),
        historical_error_std=stdev(values) if len(values) >= 2 else None,
        historical_error_median=median(values) if values else None,
        historical_error_min=min(values) if values else None, historical_error_max=max(values) if values else None,
        historical_forecast_bias=-mean(values) if values else None,
        minimum_residuals=INTERVAL_SCREEN_MIN_RESIDUALS, minimum_horizon_spaced=INTERVAL_SCREEN_MIN_SPACED,
        uncertainty_method=method, uncertainty_reason=reason, lower_bound=lower, upper_bound=upper,
        uncertainty_available=lower is not None,
    )
