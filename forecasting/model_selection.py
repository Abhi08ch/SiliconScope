"""Aggregate complete comparison groups and select provisional price models."""

from collections import defaultdict
from datetime import date
from math import isfinite, sqrt
from statistics import correlation, mean, median, stdev

from forecasting.backtesting import DAMPED_HOLT, HOLT
from forecasting.forecast_readiness import IDENTITY, month_index

BASELINE = "Naive"
PRACTICAL_TIE = 0.01
MIN_SELECTION = 12
MIN_ASSESSMENT = 6
INTERVAL_SCREEN_MIN_RESIDUALS = 40
INTERVAL_SCREEN_MIN_SPACED = 20
COMPLEXITY = {
    BASELINE: 0, "Seasonal naive": 1, "Linear regression": 2, HOLT: 3, DAMPED_HOLT: 4,
    "Holt-Winters": 5, "ARIMA": 6, "SARIMA": 7,
}


def stages(comparison, minimum_origins):
    """Benchmark on the last origins only when enough earlier targets were already observable."""
    folds = comparison.folds
    assessment_count = max(MIN_ASSESSMENT, minimum_origins)
    if len(folds) >= assessment_count:
        start = folds[-assessment_count].origin
        selection_count = sum(fold.target <= start for fold in folds[:-assessment_count])
        if selection_count >= max(MIN_SELECTION, minimum_origins):
            return tuple(
                "assessment" if i >= len(folds) - assessment_count else
                "selection" if i < selection_count else "boundary_gap"
                for i in range(len(folds))
            )
    return ("selection",) * len(folds)


def validate_comparable(comparison, rows, minimum_origins):
    """Match every result to its complete identity, model and exact scheduled fold."""
    if len(comparison.folds) < minimum_origins:
        raise ValueError("Insufficient comparable origins.")
    fold_keys = [(fold.origin.isoformat(), fold.target.isoformat()) for fold in comparison.folds]
    if len(set(fold_keys)) != len(fold_keys):
        raise ValueError("Duplicate evaluation dates in schedule.")
    indexed = {}
    for row in rows:
        if (tuple(row.get(field) for field in IDENTITY) != comparison.identity or
                row.get("horizon") != comparison.horizon or row.get("model") not in comparison.models):
            raise ValueError("Incompatible identity, units, model or horizon in comparison.")
        key = row["model"], row["origin"], row["target"]
        if key in indexed:
            raise ValueError("Duplicate model result for a scheduled origin.")
        indexed[key] = row
    expected = {(model, origin, target) for model in comparison.models for origin, target in fold_keys}
    if expected != indexed.keys():
        raise ValueError("Model results must match every scheduled origin and exact target.")
    by_model = {}
    for model in comparison.models:
        ordered = [indexed[(model, origin, target)] for origin, target in fold_keys]
        for row, fold in zip(ordered, comparison.folds, strict=True):
            if (row["actual"] != fold.actual or row["training_start"] != fold.training.months[0].isoformat() or
                    row["training_end"] != fold.origin.isoformat() or row["training_count"] != len(fold.training.months)):
                raise ValueError("Models used different target values or training windows.")
        by_model[model] = ordered
    return by_model


def forecast_skill(model_mae, baseline_mae):
    if baseline_mae == 0:
        return None, "Naive baseline MAE is zero."
    if baseline_mae is None or model_mae is None:
        return None, "Complete MAE is unavailable on the shared origin set."
    return 1 - model_mae / baseline_mae, None


def aggregate(by_model, indices, scope):
    """Only publish scores with complete support. RMSE is rooted after pooling squared errors."""
    performance = []
    for model, rows in by_model.items():
        group = [rows[index] for index in indices]
        scored = [row for row in group if row["fit_status"] == "ok" and row["absolute_error"] is not None]
        n = len(group)
        complete = len(scored) == n and n > 0

        def average(field):
            if complete and all(row[field] is not None for row in scored):
                return mean(row[field] for row in scored)
            return None

        squared = average("squared_error")
        performance.append(dict(
            **{field: rows[0][field] for field in IDENTITY}, horizon=rows[0]["horizon"], scope=scope, model=model,
            scheduled_origins=n, successful_origins=len(scored), failed_origins=n - len(scored),
            fit_success_rate=len(scored) / n if n else None, complete=complete,
            convergence_failures=sum(row["converged"] is False for row in group),
            warning_origins=sum(bool(row["warnings"]) for row in group),
            mae=average("absolute_error"), rmse=sqrt(squared) if squared is not None else None,
            smape=average("smape"), mase=average("scaled_error"),
            mase_defined_origins=sum(row["scaled_error"] is not None for row in group),
            mean_forecast_bias=-value if (value := average("residual")) is not None else None,
        ))
    baseline_mae = next(row["mae"] for row in performance if row["model"] == BASELINE)
    for row in performance:
        skill, reason = forecast_skill(row["mae"], baseline_mae)
        row.update(naive_mae=baseline_mae, skill=skill, skill_undefined_reason=reason)
    return performance


def simplest_near_best(rows):
    best = min(row["mae"] for row in rows)
    near = [row for row in rows if row["mae"] <= best * (1 + PRACTICAL_TIE)]

    def sort_key(row):
        diagnostics = tuple(row[field] if row[field] is not None else float("inf") for field in ("rmse", "mase", "smape"))
        return COMPLEXITY[row["model"]], *diagnostics, row["warning_origins"], row["model"]

    return min(near, key=sort_key)


def choose_model(performance):
    """Choose using one comparison scope and guard the naive benchmark."""
    groups = {tuple(row[field] for field in IDENTITY) + (row["horizon"], row["scope"]) for row in performance}
    if len(groups) != 1:
        raise ValueError("Rank only models from a single identity, horizon and evaluation scope.")
    valid = [row for row in performance if row["complete"] and row["mae"] is not None]
    baseline = next((row for row in valid if row["model"] == BASELINE), None)
    if baseline is None:
        return None, None, "No complete naive baseline on the shared selection origins."
    improved = [row for row in valid if row["mae"] < baseline["mae"]]
    if improved:
        winner = simplest_near_best([baseline, *improved])
        reason = ("Retained naive within 1% of the lowest selection MAE." if winner is baseline else
                  "Improved on naive and was the simplest model within 1% of the lowest selection MAE.")
    else:
        winner = baseline
        reason = "Retained naive because no complete competitor improved its selection MAE."
    runners = [row for row in valid if row is not winner]
    return winner, simplest_near_best(runners) if runners else None, reason


def residual_audit(rows, horizon, phases):
    """Describe selected-model errors; horizon-spaced origins are a dependence proxy."""
    selected = [row for row in rows if row["residual"] is not None]
    residuals = [row["residual"] for row in selected]
    n = len(residuals)
    spaced = 0
    last_spaced = None
    adjacent = []
    previous = None
    for row in selected:
        origin = month_index(date.fromisoformat(row["origin"]))
        if last_spaced is None or origin - last_spaced >= horizon:
            spaced += 1
            last_spaced = origin
        if previous is not None and previous[0] == origin - 1:
            adjacent.append((previous[1], row["residual"]))
        previous = origin, row["residual"]
    lag1 = None
    if len(adjacent) >= 3:
        left, right = zip(*adjacent)
        if min(stdev(left), stdev(right)) > 0:
            value = correlation(left, right)
            lag1 = value if isfinite(value) else None
    return dict(
        residual_count=n, assessment_residual_count=sum(
            label == "assessment" and row["residual"] is not None for label, row in zip(phases, rows)
        ),
        residual_std=stdev(residuals) if n >= 2 else None,
        residual_median=median(residuals) if n else None,
        residual_mean=mean(residuals) if n else None,
        residual_lag1_correlation=lag1,
        adjacent_residual_pairs=len(adjacent), horizon_spaced_residuals=spaced,
        interval_screen_passed=n >= INTERVAL_SCREEN_MIN_RESIDUALS and spaced >= INTERVAL_SCREEN_MIN_SPACED,
    )


def evaluate_comparison(comparison, rows, readiness_status, minimum_origins):
    by_model = validate_comparable(comparison, rows, minimum_origins)
    phases = stages(comparison, minimum_origins)
    phase_indices = defaultdict(list)
    for i, phase in enumerate(phases):
        phase_indices[phase].append(i)
    for model_rows in by_model.values():
        for row, phase in zip(model_rows, phases, strict=True):
            row["evaluation_stage"] = phase
    full = aggregate(by_model, range(len(comparison.folds)), "full")
    assessment = phase_indices["assessment"]
    selection = aggregate(by_model, phase_indices["selection"], "selection") if assessment else full
    winner, runner, reason = choose_model(selection)
    summary = dict(
        **dict(zip(IDENTITY, comparison.identity)), horizon=comparison.horizon, readiness_status=readiness_status,
        selected_model=winner["model"] if winner else None, runner_up=runner["model"] if runner else None,
        selection_reason=reason, selection_origins=len(phase_indices["selection"]), assessment_origins=len(assessment),
        boundary_gap_origins=len(phase_indices["boundary_gap"]), selection_mae=winner["mae"] if winner else None,
        runner_up_selection_mae=runner["mae"] if runner else None,
        selection_naive_mae=next(row["mae"] for row in selection if row["model"] == BASELINE),
        selection_skill=winner["skill"] if winner else None,
    )
    chosen_model = summary["selected_model"]
    full_winner = next((row for row in full if row["model"] == chosen_model), None)
    summary.update(
        projection_status="unsuitable" if not full_winner or not full_winner["complete"] else readiness_status,
        projection_reason=("No selected model completed the full scheduled origins." if not full_winner or not full_winner["complete"]
                           else "Selected model completed every scheduled origin."),
        full_mae=full_winner["mae"] if full_winner else None, full_skill=full_winner["skill"] if full_winner else None,
        full_rmse=full_winner["rmse"] if full_winner else None, full_smape=full_winner["smape"] if full_winner else None,
        full_mase=full_winner["mase"] if full_winner else None,
        full_naive_mae=next(row["mae"] for row in full if row["model"] == BASELINE),
        full_forecast_bias=full_winner["mean_forecast_bias"] if full_winner else None,
        assessment_mae=None, assessment_naive_mae=None, assessment_skill=None,
        first_assessment_origin=comparison.folds[assessment[0]].origin.isoformat() if assessment else None,
        last_selection_target=comparison.folds[phase_indices["selection"][-1]].target.isoformat(),
    )
    assessed = []
    if assessment:
        frozen = {name: by_model[name] for name in (BASELINE, chosen_model) if name is not None}
        assessed = aggregate(frozen, assessment, "assessment")
        assessment_winner = next((row for row in assessed if row["model"] == chosen_model), None)
        summary.update(
            assessment_mae=assessment_winner["mae"] if assessment_winner else None,
            assessment_skill=assessment_winner["skill"] if assessment_winner else None,
            assessment_naive_mae=next(row["mae"] for row in assessed if row["model"] == BASELINE),
        )
    summary.update(residual_audit(by_model.get(chosen_model, []), comparison.horizon, phases))
    return summary, full + (selection if assessment else []) + assessed
