"""Execute the full audited rolling-origin model comparison against historical MySQL data."""

from time import perf_counter

STARTED = perf_counter()

from collections import Counter, defaultdict
import csv
from datetime import date
import json
import unittest

from etl.core.records import atomic_output, write_json
from etl.mysql_warehouse import ROOT, safe_error
from forecasting.backtesting import expanding_window, score_fold
from forecasting.data_loader import load_history
from forecasting.forecast_readiness import IDENTITY, load_json
from forecasting.model_selection import (
    BASELINE, INTERVAL_SCREEN_MIN_RESIDUALS, INTERVAL_SCREEN_MIN_SPACED, MIN_ASSESSMENT, MIN_SELECTION,
    PRACTICAL_TIE, evaluate_comparison,
)
from forecasting.models import fit_key, forecast

TEST_FILE = "test_backtest_selection.py"


def prediction_row(comparison, fold, result):
    metrics = score_fold(fold, result)
    if result.fit_status == "not_eligible":
        raise ValueError("A scheduled model did not satisfy audited eligibility.")
    prediction = result.predictions[-1] if result.fit_status == "ok" else None
    if prediction is not None and result.dates[-1] != fold.target:
        raise ValueError("Prediction does not correspond to the exact scheduled target.")
    return dict(
        **dict(zip(IDENTITY, comparison.identity)), horizon=comparison.horizon, model=result.model,
        training_start=fold.training.months[0].isoformat(), training_end=fold.training.months[-1].isoformat(),
        training_count=len(fold.training.months), origin=fold.origin.isoformat(), target=fold.target.isoformat(),
        actual=fold.actual, prediction=prediction, residual=fold.actual - prediction if prediction is not None else None,
        absolute_error=metrics["MAE"].value,
        squared_error=(fold.actual - prediction) ** 2 if prediction is not None else None,
        smape=metrics["sMAPE"].value, scaled_error=metrics["MASE"].value,
        scaled_error_undefined_reason=metrics["MASE"].reason, fit_status=result.fit_status,
        converged=result.converged, warnings=result.warnings, failure_reason=result.diagnostics.get("reason"),
        configuration=result.configuration, diagnostics=result.diagnostics,
    )


def evaluate_history(series, catalog, runtime):
    rules = catalog["history_policy"]
    comparisons = [expanding_window(series, horizon, catalog) for horizon in series.readiness["supported_horizons"]]
    spans, cache = {}, {}
    for comparison in comparisons:
        for fold in comparison.folds:
            for model in comparison.models:
                key = fit_key(model, fold.training, comparison.horizon, catalog)
                spans[key] = max(spans.get(key, 0), comparison.horizon)
    predictions, performance, selected = [], [], []
    for comparison in comparisons:
        rows = []
        for model in comparison.models:
            for fold in comparison.folds:
                key = fit_key(model, fold.training, comparison.horizon, catalog)
                span = spans[key]
                cached = (*key, span) in cache
                started = perf_counter()
                result = forecast(model, fold.training, comparison.horizon, catalog, fit_cache=cache, forecast_span=span)
                elapsed = perf_counter() - started
                timing = runtime[model]
                timing["cached_evaluations" if cached else "unique_fit_paths"] += 1
                timing["cache_seconds" if cached else "fit_seconds"] += elapsed
                rows.append(prediction_row(comparison, fold, result))
        selection, scores = evaluate_comparison(comparison, rows, series.readiness["status"], rules["minimum_origins"])
        if any(date.fromisoformat(row["target"]) > date.fromisoformat(catalog["as_of"]) for row in rows):
            raise ValueError("Backtesting encountered a target after the historical cutoff.")
        predictions.extend(rows)
        performance.extend(scores)
        selected.append(selection)
    return predictions, performance, selected


def write_csv(path, records):
    def render(stream):
        writer = csv.DictWriter(stream, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        for record in records:
            writer.writerow({
                key: json.dumps(value, ensure_ascii=False, allow_nan=False) if isinstance(value, (dict, list, tuple))
                else value for key, value in record.items()
            })
    atomic_output(path, render)


def excluded_schedules(readiness):
    return [
        dict(**series["identity"], horizon=int(horizon), status=series["status"], reason=plan["reason"],
             series_reasons=series["reasons"])
        for series in readiness["candidates"] + readiness["parent_only_series"]
        for horizon, plan in series["horizons"].items() if not plan["supported"]
    ]


def build_summary(catalog, histories, readiness, development, predictions, performance, selected, runtime, regression,
                  timings):
    full = [row for row in performance if row["scope"] == "full"]
    selection = [row for row in performance if row["scope"] == "selection"]
    split_groups = {tuple(row[field] for field in IDENTITY) + (row["horizon"],) for row in selection}
    selection.extend(row for row in full if tuple(row[field] for field in IDENTITY) + (row["horizon"],) not in split_groups)
    comparable = [row for row in full if row["model"] != BASELINE and row["skill"] is not None]
    assessment = [row for row in selected if row["assessment_origins"]]
    coverage = Counter(row["fit_status"] for row in predictions)
    warnings = Counter(warning for row in predictions for warning in row["warnings"])
    failures = Counter(row["failure_reason"] for row in predictions if row["failure_reason"])
    schedule_count = sum(row["scheduled_origins"] for row in full)
    unique = sum(entry["unique_fit_paths"] for entry in runtime.values())
    cached = sum(entry["cached_evaluations"] for entry in runtime.values())
    expected_models = set(development["implemented_models"])
    if set(runtime) != expected_models or len(predictions) != schedule_count or len(predictions) != unique + cached:
        raise ValueError("Validated models, recorded fits and audited schedules do not reconcile.")
    if len(selected) != development["shared_schedules"] or len(histories) != development["eligible_series"]:
        raise ValueError("The completed series and schedules differ from Phase 11.2.")
    return dict(
        phase="11.3", as_of=catalog["as_of"], source=readiness["source"],
        server_version=readiness["server_version"], warehouse_manifest=readiness["warehouse_manifest"],
        series=len(histories), combinations=len(selected), model_combinations=len(full),
        scheduled_evaluations=schedule_count, completed_evaluations=len(predictions),
        successful_evaluations=coverage["ok"], failed_evaluations=len(predictions) - coverage["ok"],
        fit_status_counts=dict(coverage), unique_fit_paths=unique, cached_evaluations=cached,
        completed_model_comparisons=sum(row["complete"] for row in full),
        incomplete_model_comparisons=sum(not row["complete"] for row in full),
        convergence_failure_evaluations=sum(row["converged"] is False for row in predictions),
        failure_reasons=dict(failures), warning_evaluations=sum(bool(row["warnings"]) for row in predictions),
        warning_messages=dict(warnings), validation_errors=readiness["errors"],
        readiness_warnings=readiness["warnings"],
        winner_counts=dict(Counter(row["selected_model"] for row in selected if row["selected_model"] is not None)),
        projection_status_counts=dict(Counter(row["projection_status"] for row in selected)),
        outperforming_naive_full=sum(row["skill"] > 0 for row in comparable),
        outperforming_naive_selection=sum(row["skill"] is not None and row["skill"] > 0 for row in selection),
        best_full_relative=max(comparable, key=lambda row: row["skill"], default=None),
        worst_full_relative=min(comparable, key=lambda row: row["skill"], default=None),
        assessment=dict(combinations=len(assessment), selection_only=len(selected) - len(assessment),
                        winners_improving_on_naive=sum(row["assessment_skill"] is not None and row["assessment_skill"] > 0 for row in assessment),
                        worse_than_naive=sum(row["assessment_skill"] is not None and row["assessment_skill"] < 0 for row in assessment),
                        selected_naive=sum(row["selected_model"] == BASELINE for row in assessment),
                        unavailable_scores=sum(row["assessment_skill"] is None for row in assessment)),
        uncertainty=dict(
            selected_residuals=sum(row["residual_count"] for row in selected),
            assessment_residuals=sum(row["assessment_residual_count"] for row in selected),
            min_residuals=min(row["residual_count"] for row in selected), max_residuals=max(row["residual_count"] for row in selected),
            min_spaced=min(row["horizon_spaced_residuals"] for row in selected),
            max_spaced=max(row["horizon_spaced_residuals"] for row in selected),
            interval_screens_passed=sum(row["interval_screen_passed"] for row in selected),
            minimum_residuals=INTERVAL_SCREEN_MIN_RESIDUALS, minimum_horizon_spaced=INTERVAL_SCREEN_MIN_SPACED,
        ),
        execution_seconds=timings, model_runtime={
            name: {key: round(value, 4) if isinstance(value, float) else value for key, value in record.items()}
            for name, record in runtime.items()
        },
        policies=dict(practical_mae_tie_fraction=PRACTICAL_TIE, assessment_origins_floor=MIN_ASSESSMENT,
                      selection_origins_for_assessment=MIN_SELECTION),
        regression=regression, selected_models=selected, excluded_schedules=excluded_schedules(readiness),
    )


def display_number(value):
    return "—" if value is None else f"{value:.5g}"


def display_skill(value):
    return "—" if value is None else f"{value:+.1%}"


def label(row):
    return f"{row['series_id']} ({row['measurement_unit']})"


def render_markdown(report):
    intervals = report["uncertainty"]
    assessment = report["assessment"]
    lines = [
        "# Phase 11.3 Full Historical Backtesting and Model Selection",
        "",
        f"Source {report['source']} {report['server_version']}. Historical cutoff {report['as_of']}.",
        f"Evaluated {report['series']} series, {report['combinations']} series–horizon schedules and "
        f"{report['model_combinations']} model comparisons. Recorded all {report['completed_evaluations']:,} "
        f"scheduled model–origin outcomes. {report['successful_evaluations']:,} succeeded and "
        f"{report['failed_evaluations']:,} failed. {report['unique_fit_paths']:,} unique model paths served "
        f"the schedule and {report['cached_evaluations']:,} evaluations reused a path.",
        "",
        "## Provisional selections",
        "",
        "MAE and skill use the row's price unit and its matched naive benchmark. Selection MAE determines the choice. "
        "Full-history MAE is descriptive and includes the origins used for selection. Assessment skills use the "
        "frozen selection and the final six held-out origins, where available.",
        "",
        "| Series and unit | Months ahead | Winner | Runner-up | Selection MAE | Selection naive MAE | Full MAE | Full skill | Assessment skill | Residuals | Status |",
        "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in report["selected_models"]:
        status = row["projection_status"]
        lines.append(f"| {label(row)} | {row['horizon']} | {row['selected_model'] or '—'} | {row['runner_up'] or '—'} | "
                     f"{display_number(row['selection_mae'])} | {display_number(row['selection_naive_mae'])} | "
                     f"{display_number(row['full_mae'])} | {display_skill(row['full_skill'])} | "
                     f"{display_skill(row['assessment_skill'])} | {row['residual_count']} | {status} |")
    lines.extend([
        "",
        "Winner counts. " + ", ".join(f"{name} ({count})" for name, count in report["winner_counts"].items()) + ".",
        f"Complete full-history model comparisons beating naive strictly by MAE "
        f"{report['outperforming_naive_full']}. On selection origins the count was {report['outperforming_naive_selection']}.",
        "The selection first screens for complete results. Naive is retained when no complete competitor improves it. "
        "Within 1% of the lowest eligible MAE, the simpler model wins. "
        "Complexity increases from naive to seasonal naive, linear regression, Holt, damped Holt, Holt-Winters, ARIMA, "
        "and SARIMA. RMSE, MASE, sMAPE, coverage and warning counts are retained as diagnostics.",
        "The selected-model CSV gives a reason for each choice. The performance CSV retains full and selection scores "
        "and reports assessment scores for the frozen winner and naive. Failed model evaluations leave aggregate MAE "
        "and other unsupported metrics blank.",
        "",
        "## Relative performance and assessment",
        "",
    ])
    for direction, key in (("Best", "best_full_relative"), ("Worst", "worst_full_relative")):
        if row := report[key]:
            lines.append(f"- {direction} complete competing model. {label(row)}, {row['horizon']} months, "
                         f"{row['model']}, {display_skill(row['skill'])} skill.")
    lines.extend([
        f"- Skill is 1 − model MAE / naive MAE. A zero naive MAE makes skill undefined.",
        f"- {assessment['combinations']} schedules had a chronological assessment and {assessment['selection_only']} "
        "had only selection-stage estimates, which may be optimistic.",
        f"- On assessment origins, {assessment['winners_improving_on_naive']} frozen selections beat naive and "
        f"{assessment['worse_than_naive']} trailed it. Selection requires at least {MIN_SELECTION} earlier origins "
        f"whose target prices are observable by the first of the final {MIN_ASSESSMENT} assessment origins. "
        "Boundary-gap folds contribute to the full-history description only.",
        "- The five short-history Keepa series remain conditional at three months. Their six- and 12-month schedules, "
        "both MemRadar NVMe 12-month schedules, and all horizons for the two McCallum series remain excluded.",
        "",
        "## Residuals and uncertainty",
        "",
        f"- The predictions CSV preserves actual minus predicted residuals for every successful target. The selected CSV "
        f"tracks residual count, dispersion, lag-1 correlation, and forecast bias (predicted minus actual). "
        f"The {report['combinations']} selected schedules have {intervals['min_residuals']}–{intervals['max_residuals']} "
        f"residuals each ({intervals['selected_residuals']} total), including {intervals['assessment_residuals']} "
        "from held-out assessment targets.",
        f"- Horizon-spaced origin counts range from {intervals['min_spaced']} to {intervals['max_spaced']}. "
        "Adjacent training and forecast windows overlap, and spacing is only a dependence proxy.",
        f"- {intervals['interval_screens_passed']} schedules pass the exploratory interval screen of "
        f"{intervals['minimum_residuals']} valid residuals and {intervals['minimum_horizon_spaced']} horizon-spaced "
        "origins. The counts and dependence limit empirical tail estimation and 95% interval calibration.",
        "- Point-in-time data vintages remain unavailable. The audit retains historical price spikes and shifts in the "
        "warehouse snapshot.",
        "",
        "## Validation and runtime",
        "",
        f"- Validation errors {len(report['validation_errors'])}. Existing readiness warnings {len(report['readiness_warnings'])}. "
        f"Fit warnings affected {report['warning_evaluations']} scheduled outcomes. "
        f"{report['convergence_failure_evaluations']} outcomes recorded failed convergence.",
        f"- Regression tests {report['regression']['passed']}/{report['regression']['total']} passed, including "
        f"{report['regression']['new_tests']} focused backtest tests.",
        f"- Measured runtime {report['execution_seconds']['total']:.3f} s. Fit execution and reuse are broken out per model below.",
        "",
        "| Model | Unique paths | Cached evaluations | Fit seconds | Cache seconds |",
        "|---|---:|---:|---:|---:|",
    ])
    for name, timing in report["model_runtime"].items():
        lines.append(f"| {name} | {timing['unique_fit_paths']} | {timing['cached_evaluations']} | "
                     f"{timing['fit_seconds']:.3f} | {timing['cache_seconds']:.3f} |")
    return "\n".join([*lines, ""])


def run(root=ROOT):
    started = perf_counter()
    catalog, histories = load_history(root)
    output = root / "reports/forecasting"
    readiness = load_json(output / "forecast_readiness.json")
    development = load_json(output / "model_development.json")
    load_seconds = perf_counter() - started
    started = perf_counter()
    predictions, performance, selected = [], [], []
    runtime = defaultdict(Counter)
    for i, series in enumerate(histories.values(), 1):
        result = evaluate_history(series, catalog, runtime)
        predictions.extend(result[0])
        performance.extend(result[1])
        selected.extend(result[2])
        print(f"[{i}/{len(histories)}] {series.identity[1]} ({series.identity[-1]}): "
              f"{len(result[0])} evaluations in {len(result[2])} schedules.", flush=True)
    fit_seconds = perf_counter() - started

    started = perf_counter()
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    new_count = unittest.defaultTestLoader.discover(str(root / "tests"), pattern=TEST_FILE).countTestCases()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    regression = dict(total=result.testsRun, passed=result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
                      new_tests=new_count, failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped))
    test_seconds = perf_counter() - started
    timing = dict(load=round(load_seconds, 3), backtesting=round(fit_seconds, 3), regression=round(test_seconds, 3))
    report = build_summary(catalog, histories, readiness, development, predictions, performance, selected, runtime, regression, timing)
    write_csv(output / "backtest_predictions.csv", predictions)
    write_csv(output / "model_performance.csv", performance)
    write_csv(output / "selected_models.csv", selected)
    timing["total"] = round(perf_counter() - STARTED, 3)
    write_json(output / "backtest_summary.json", report)
    atomic_output(output / "backtest_summary.md", lambda stream: stream.write(render_markdown(report)))
    print(f"{report['completed_evaluations']}/{report['scheduled_evaluations']} evaluations recorded in {timing['total']:.3f} seconds.",
          flush=True)
    return int(not result.wasSuccessful())


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except ValueError as exc:
        raise SystemExit(f"Historical backtesting failed. {exc}") from None
    except Exception as exc:
        raise SystemExit(f"Historical backtesting failed. {safe_error(exc)}") from None
