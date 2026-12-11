"""Generate and validate the Phase 11.4 dashboard datasets from live audited data."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone
import hashlib
import json
from math import isclose, isfinite
from time import perf_counter
import unittest

from etl.core.records import atomic_output, write_json
from etl.mysql_warehouse import ROOT, safe_error
from forecasting.data_loader import load_history
from forecasting.forecast_readiness import IDENTITY, load_json, month_date, month_index
from forecasting.model_selection import BASELINE
from forecasting.models import fit_key, forecast
from forecasting.production_selection import (
    identity_of, load_production_selections, read_csv, schedule_key, stable_series_id,
)
from forecasting.run_backtests import write_csv
from forecasting.uncertainty import index_backtest_residuals, uncertainty_diagnostic

PRIMARY_ROW_LIMIT = 180
PHASE_113_FILES = ("selected_models.csv", "model_performance.csv", "backtest_predictions.csv",
                   "backtest_summary.json", "backtest_summary.md")
METRICS = ("mae", "rmse", "smape", "mase")


def source_hashes(folder):
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in PHASE_113_FILES}


def actuals_fingerprint(histories):
    items = [(identity, [(month.isoformat(), str(price)) for month, price in series.actuals])
             for identity, series in sorted(histories.items())]
    return hashlib.sha256(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def export_history(histories):
    series_rows, actual_rows = [], []
    for identity, series in histories.items():
        series_id = stable_series_id(identity)
        scoped = dict(forecast_series_id=series_id, **dict(zip(IDENTITY, identity)))
        audit = series.readiness
        series_rows.append(dict(
            **scoped, readiness_status=audit["status"], conditional_eligibility=audit["status"] == "conditionally eligible",
            first_observation_month=audit["first_observation"], latest_observation_month=audit["last_observation"],
            actual_months=len(series.actuals), fit_months=len(series.monthly_history.months),
            horizon_3_supported=3 in audit["supported_horizons"], horizon_6_supported=6 in audit["supported_horizons"],
            horizon_12_supported=12 in audit["supported_horizons"], readiness_reasons=" ".join(audit["reasons"]),
        ))
        actual_rows.extend(dict(forecast_series_id=series_id, observation_month=month.isoformat(), actual_price=price)
                           for month, price in series.actuals)
    return series_rows, actual_rows


def index_performance(rows, decisions):
    """Attach the dashboard key to the unchanged Phase 11.3 performance scopes."""
    records, index = [], {}
    for row in rows:
        identity, horizon = schedule_key(row)
        key = identity, horizon, row["scope"], row["model"]
        if (identity, horizon) not in decisions or key in index:
            raise ValueError("Archived performance contains a duplicate or unsupported record.")
        record = dict(forecast_series_id=stable_series_id(identity), **row)
        for field in (*METRICS, "naive_mae", "skill", "mean_forecast_bias", "fit_success_rate"):
            record[field] = float(row[field]) if row[field] else None
        for field in ("scheduled_origins", "successful_origins", "failed_origins", "mase_defined_origins",
                      "warning_origins", "convergence_failures"):
            record[field] = int(row[field])
        record["complete"] = row["complete"] == "True"
        record.pop("horizon")
        record["requested_horizon"] = horizon
        records.append(record)
        index[key] = record
    for key, selection in decisions.items():
        model = selection["provisional_model"]
        audit_scope = "selection" if selection["independent_assessment_available"] else "full"
        if any((*key, audit_scope, name) not in index for name in (BASELINE, model)):
            raise ValueError("Archived model metrics are missing a selection benchmark.")
        available = selection["independent_assessment_available"]
        if available and any((*key, "assessment", name) not in index for name in (BASELINE, model)):
            raise ValueError("Archived model metrics are missing the independent assessment.")
        winner = index[(*key, audit_scope, model)]
        baseline = index[(*key, audit_scope, BASELINE)]
        if (winner["mae"] != selection["provisional_selection_mae"] or
                baseline["mae"] != selection["selection_naive_mae"] or
                winner["scheduled_origins"] != selection["selection_origins"]):
            raise ValueError("Archived model performance differs from the frozen selection evidence.")
        if available and (index[(*key, "assessment", model)]["mae"] != selection["provisional_assessment_mae"] or
                          index[(*key, "assessment", BASELINE)]["mae"] != selection["naive_assessment_mae"]):
            raise ValueError("Archived performance differs from independent assessment evidence.")
    return records, index


def requested_scenarios(decision):
    for scenario, field in (("primary", "production_model"), ("challenger", "challenger_model")):
        if decision[field]:
            yield scenario, decision[field]


def make_forecasts(histories, decisions, catalog):
    spans, cache = {}, {}
    for (identity, horizon), decision in decisions.items():
        history = histories[identity].monthly_history
        for _, model in requested_scenarios(decision):
            key = identity, fit_key(model, history, horizon, catalog)
            spans[key] = max(spans.get(key, 0), horizon)
    runs = {}
    for (identity, horizon), decision in decisions.items():
        history = histories[identity].monthly_history
        for scenario, model in requested_scenarios(decision):
            scoped = replace(history, allowed_models=(model,), allowed_horizon=horizon)
            span = spans[(identity, fit_key(model, history, horizon, catalog))]
            result = forecast(model, scoped, horizon, catalog, fit_cache=cache.setdefault(identity, {}),
                              forecast_span=span)
            runs[(identity, horizon, scenario)] = result
    return runs


def metric_columns(performance, key, model, split):
    full = performance[(*key, "full", model)]
    selection = performance.get((*key, "selection", model)) if split else full
    assessment = performance.get((*key, "assessment", model))
    benchmark = performance[(*key, "full", BASELINE)]
    columns = {
        **{f"backtest_{field}": full[field] for field in METRICS},
        **{f"naive_backtest_{field}": benchmark[field] for field in METRICS},
        **{f"selection_{field}": (selection or {}).get(field) for field in METRICS},
        **{f"assessment_{field}": (assessment or {}).get(field) for field in METRICS},
    }
    columns.update(backtest_metric_scope="full", selection_metric_scope="selection" if split else "full_used_for_selection",
                   comparable_backtest_origins=full["scheduled_origins"],
                   successful_backtest_origins=full["successful_origins"],
                   selection_metrics_independent=False, assessment_model_origins=(assessment or {}).get("scheduled_origins"),
                   assessment_model_mae_available=(assessment or {}).get("mae") is not None)
    return columns


def make_exports(histories, decisions, runs, residuals, performance, metadata):
    paths, diagnostics, summaries = [], [], []
    for (identity, horizon), decision in decisions.items():
        historical = histories[identity].monthly_history
        origin, latest = historical.months[-1].isoformat(), historical.prices[-1]
        for scenario, model in requested_scenarios(decision):
            result = runs[(identity, horizon, scenario)]
            success = result.fit_status == "ok"
            decision[f"{scenario}_fit_status"] = result.fit_status
            decision[f"{scenario}_fit_warnings"] = result.warnings
            decision[f"{scenario}_fit_reason"] = result.diagnostics.get("reason")
            decision[f"{scenario}_fit_diagnostics"] = result.diagnostics
            decision[f"{scenario}_fit_configuration"] = result.configuration
            decision[f"{scenario}_fit_converged"] = result.converged
            physical = dict(forecast_series_id=decision["forecast_series_id"], **dict(zip(IDENTITY, identity)),
                            forecast_origin_month=origin, requested_horizon=horizon, scenario_type=scenario,
                            scenario_model=model, production_model=decision["production_model"],
                            provisional_model=decision["provisional_model"],
                            conditional_eligibility=decision["conditional_eligibility"], **metadata)
            scenario_key = identity, horizon, model
            for step, (target, price) in enumerate(zip(result.dates, result.predictions, strict=True), 1):
                uncertainty = uncertainty_diagnostic(residuals.get(scenario_key, ()), horizon, step, price)
                bounds = dict(lower_bound=uncertainty["lower_bound"], upper_bound=uncertainty["upper_bound"],
                              uncertainty_available=uncertainty["uncertainty_available"],
                              uncertainty_method=uncertainty["uncertainty_method"])
                position = dict(forecast_target_month=target.isoformat(), forecast_step=step)
                diagnostics.append(dict(**physical, **position, fit_status=result.fit_status, **uncertainty))
                if success:
                    paths.append(dict(
                        **physical, **position, forecast_price=price, latest_actual_price=latest,
                        latest_actual_observation_month=origin, projected_absolute_change=price - latest,
                        projected_percentage_change=100 * (price - latest) / latest,
                        fit_status=result.fit_status, converged=result.converged,
                        model_configuration=result.configuration, **bounds,
                    ))
            terminal = result.predictions[-1] if success else None
            summaries.append(dict(
                **physical, latest_actual_price=latest, latest_actual_observation_month=origin,
                terminal_forecast_price=terminal, terminal_forecast_month=result.dates[-1].isoformat() if success else None,
                projected_percentage_change=100 * (terminal - latest) / latest if success else None,
                fit_status=result.fit_status, fit_failure_reason=result.diagnostics.get("reason"),
                **metric_columns(performance, (identity, horizon), model, decision["independent_assessment_available"]),
                independent_assessment_available=decision["independent_assessment_available"],
                provisional_assessment_mae=decision["provisional_assessment_mae"],
                naive_assessment_mae=decision["naive_assessment_mae"],
                policy_independently_validated=False, exact_horizon_residuals=uncertainty["residual_count"],
                horizon_spaced_residual_origins=uncertainty["horizon_spaced_origins"], **bounds,
                uncertainty_reason=uncertainty["uncertainty_reason"],
                limitations=("Exploratory challenger scenario." if scenario == "challenger" else
                             "Primary uses the conservative deployment policy.") +
                (" Short-history series. Three-month schedule only." if decision["conditional_eligibility"] else ""),
            ))
        for scenario in ("primary", "challenger"):
            for field in ("fit_status", "fit_warnings", "fit_reason", "fit_diagnostics", "fit_configuration", "fit_converged"):
                decision.setdefault(f"{scenario}_{field}", None)
    return paths, diagnostics, summaries


def validate_exports(histories, decisions, runs, paths, diagnostics, summaries, cutoff):
    def grain(row):
        return identity_of(row), row["requested_horizon"], row["scenario_type"]
    expected = {(identity, horizon, scenario): (decision, model)
                for (identity, horizon), decision in decisions.items()
                for scenario, model in requested_scenarios(decision)}
    if set(runs) != set(expected) or sum(h for (_, h, scenario) in expected if scenario == "primary") > PRIMARY_ROW_LIMIT:
        raise ValueError("The forecast run does not match the supported production and challenger schedules.")
    grouped = defaultdict(dict)
    diagnostic_index = {}
    for row in diagnostics:
        key = (*grain(row), row["forecast_step"])
        if key in diagnostic_index:
            raise ValueError("Duplicate uncertainty step key.")
        diagnostic_index[key] = row
    for row in paths:
        key = grain(row)
        step = row["forecast_step"]
        if key not in expected or step in grouped[key]:
            raise ValueError("Duplicate or unsupported forecast step.")
        grouped[key][step] = row
    if len(diagnostic_index) != sum(key[1] for key in expected):
        raise ValueError("Uncertainty diagnostics do not cover the requested steps.")
    summary_index = {grain(row): row for row in summaries}
    if set(summary_index) != set(expected) or len(summaries) != len(expected):
        raise ValueError("Forecast summary does not reconcile to the attempted scenarios.")
    origin = month_index(cutoff)
    origin_iso = month_date(origin)
    for key, (decision, model) in expected.items():
        identity, horizon, scenario = key
        result = runs[key]
        expected_steps = set(range(1, horizon + 1))
        success = result.fit_status == "ok"
        if result.model != model or len(result.dates) != horizon or len(result.predictions) != horizon or (
            not success and any(price is not None for price in result.predictions)
        ) or set(grouped[key]) != (expected_steps if success else set()):
            raise ValueError("Fit outcome or forecast path length does not match the approved model and horizon.")
        summary = summary_index[key]
        expected_latest = histories[identity].monthly_history.prices[-1]
        terminal = result.predictions[-1] if success else None
        if (summary["terminal_forecast_price"] != terminal or summary["scenario_model"] != model or
                summary["forecast_origin_month"] != origin_iso or summary["fit_status"] != result.fit_status or
                summary["latest_actual_price"] != expected_latest or summary["latest_actual_observation_month"] != origin_iso or
                summary["conditional_eligibility"] != decision["conditional_eligibility"] or
                summary["projected_percentage_change"] != (100 * (terminal - expected_latest) / expected_latest if success else None) or
                summary["terminal_forecast_month"] != (month_date(origin + horizon) if success else None)):
            raise ValueError("Forecast summary disagrees with its fitted path.")
        for step in range(1, horizon + 1):
            target_iso = month_date(origin + step)
            diag = diagnostic_index.get((*key, step))
            if (diag is None or result.dates[step - 1].isoformat() != target_iso or
                    diag["forecast_target_month"] != target_iso or diag["forecast_series_id"] != stable_series_id(identity) or
                    diag["scenario_model"] != model or diag["forecast_origin_month"] != origin_iso or
                    diag["fit_status"] != result.fit_status or
                    diag["residual_horizon"] != (horizon if step == horizon else None) or
                    (step < horizon and diag["residual_count"]) or
                    not 0 <= diag["horizon_spaced_origins"] <= diag["residual_count"] or
                    not 0 <= diag["assessment_residual_count"] <= diag["residual_count"]):
                raise ValueError("Uncertainty diagnostics use incompatible identity, model or historical step.")
            low, high = diag["lower_bound"], diag["upper_bound"]
            if diag["uncertainty_available"]:
                if (not success or step != horizon or low is None or high is None or
                        not (isfinite(low) and isfinite(high) and 0 < low <= high) or
                        diag["residual_count"] < diag["minimum_residuals"] or
                        diag["horizon_spaced_origins"] < diag["minimum_horizon_spaced"] or
                        diag["uncertainty_method"] != "exploratory_uncalibrated_empirical_p10_p90"):
                    raise ValueError("Reported uncertainty bounds are inconsistent with the evidence.")
            elif low is not None or high is not None or diag["uncertainty_method"] != "unsupported":
                raise ValueError("Unsupported uncertainty must retain null bounds.")
            if step == horizon and any(summary[field] != diag[field] for field in (
                "lower_bound", "upper_bound", "uncertainty_available", "uncertainty_method"
            )):
                raise ValueError("Forecast summary disagrees with its terminal uncertainty diagnostics.")
            if success:
                row = grouped[key][step]
                latest, price = row["latest_actual_price"], row["forecast_price"]
                if (row["forecast_target_month"] != target_iso or date.fromisoformat(target_iso) <= cutoff or
                        row["forecast_origin_month"] != origin_iso or row["latest_actual_observation_month"] != origin_iso or
                        row["forecast_series_id"] != decision["forecast_series_id"] or row["scenario_model"] != model or
                        row["production_model"] != decision["production_model"] or
                        row["provisional_model"] != decision["provisional_model"] or
                        row["conditional_eligibility"] != decision["conditional_eligibility"] or
                        row["fit_status"] != "ok" or price != result.predictions[step - 1] or
                        not isfinite(price) or price <= 0 or latest != expected_latest or latest <= 0 or
                        not isclose(row["projected_absolute_change"], price - latest, abs_tol=1e-12) or
                        not isclose(row["projected_percentage_change"], 100 * (price - latest) / latest, abs_tol=1e-12) or
                        any(row[field] != diag[field] for field in ("lower_bound", "upper_bound", "uncertainty_available",
                                                                   "uncertainty_method"))):
                    raise ValueError("Forecast row does not reconcile to its scenario, model, target or price change.")

def render_markdown(report):
    counts = report["forecast_counts"]
    lines = [
        "# Phase 11.4 Future Price Projections and Uncertainty",
        "",
        f"Source live MySQL {report['server_version']}. Historical cutoff {report['as_of']}. "
        f"Projected {report['series']} series across {report['schedules']} audited schedules.",
        "",
        "## Deployment policy",
        "",
        "Primary model counts. " + ", ".join(f"{name} ({count})" for name, count in report["production_counts"].items()) + ".",
        f"The primary differed from the provisional winner on {report['primary_changes']} schedules. "
        f"{report['choices_after_underperformance']} changes followed worse independent assessment MAE, and "
        f"{report['choices_without_assessment']} used naive because independent assessment was unavailable.",
        "The holdouts informed the deployment policy. Independent validation of the revised policy remains pending. "
        "Challenger scenarios retain the original provisional model and are exploratory.",
        "",
        "## Forecast paths",
        "",
        f"- Primary. {counts['primary']['successful_schedules']}/{counts['primary']['attempted_schedules']} schedules "
        f"and {counts['primary']['rows']} monthly rows.",
        f"- Challenger. {counts['challenger']['successful_schedules']}/{counts['challenger']['attempted_schedules']} schedules "
        f"and {counts['challenger']['rows']} monthly rows.",
        "- The five short-history Keepa series remain conditional at three months. Their later horizons, both MemRadar "
        "NVMe 12-month horizons and all McCallum horizons remain excluded.",
        "",
        "| Example primary series | Market | Unit | Horizon | Latest actual | Terminal projection | Target month | Change |",
        "|---|---|---|---:|---:|---:|---|---:|",
    ]
    for example in report["examples"]:
        lines.append(f"| {example['dataset_id']} / {example['series_id']} | {example['market']} | "
                     f"{example['measurement_unit']} | {example['requested_horizon']} | {example['latest_actual_price']:.6g} | "
                     f"{example['terminal_forecast_price']:.6g} | {example['terminal_forecast_month']} | "
                     f"{example['projected_percentage_change']:+.1f}% |")
    lines.extend(["", "### Fit failures and warnings", ""])
    for failed in report["fit_failures"]:
        lines.append(f"- {failed['series_id']} ({failed['measurement_unit']}), {failed['requested_horizon']} months, "
                     f"{failed['scenario_type']}, {failed['scenario_model']}. {failed['fit_failure_reason']}")
    if not report["fit_failures"]:
        lines.append("- Every attempted forecast fit succeeded.")
    for message, count in report["fit_warning_messages"].items():
        lines.append(f"- {message} ({count} scenario fits).")
    uncertainty = report["uncertainty"]
    lines.extend([
        "",
        "## Uncertainty",
        "",
        f"- Primary schedules have {uncertainty['primary_min_residuals']}–{uncertainty['primary_max_residuals']} "
        f"matching exact-horizon residuals, with {uncertainty['primary_min_spaced']}–{uncertainty['primary_max_spaced']} "
        "horizon-spaced origins. The diagnostics give the historical error range, dispersion and bias for the actual "
        "scenario model.",
        "- Adjacent expanding windows and forecast targets can produce dependent errors. The exploratory screen inherits "
        "Phase 11.3's diagnostic thresholds of 40 residuals and 20 horizon-spaced origins. Even when the screen passes, "
        "empirical 10th and 90th error percentiles provide only descriptive bounds.",
        f"- {uncertainty['forecast_rows_with_bounds']} forecast rows have supported bounds. The archived backtests supply "
        "same-horizon terminal errors. Intermediate steps have null bounds. Calibrated 95% coverage remains unverified.",
        "",
        "## Dataset grains",
        "",
        "| Dataset | Grain |",
        "|---|---|",
        "| forecast_series.csv | Forecast series ID, derived from the full six-field source identity |",
        "| forecast_actuals.csv | Forecast series ID and observed month |",
        "| future_forecasts.csv | Forecast series ID, origin, requested horizon, step and scenario |",
        "| production_models.csv | Forecast series ID and requested horizon |",
        "| forecast_model_performance.csv | Forecast series ID, horizon, model and evaluation scope |",
        "| uncertainty_diagnostics.csv | Forecast series ID, origin, requested horizon, step and scenario |",
        "| forecast_summary.csv | Forecast series ID, origin, horizon and scenario |",
        "",
        "Join on the stable forecast series ID and the other keys appropriate to each grain. Keep requested horizon "
        "in the forecast key because different paths share target months. The performance scope fields distinguish "
        "full-history scores, selection scores and independent assessment scores.",
        "",
        "## Verification",
        "",
        f"- {len(report['validation_errors'])} validation errors, {report['readiness_warning_count']} existing readiness "
        f"warnings and {report['fit_warning_scenarios']} forecast fits with warnings.",
        f"- {report['actual_rows']} observed monthly rows were exported. A second read-only query confirmed the "
        "same historical price fingerprint. Phase 11.3 artifact hashes were also verified.",
        f"- {report['regression']['passed']}/{report['regression']['total']} regression tests passed, including "
        f"{report['regression']['new_tests']} new tests. Runtime {report['execution_seconds']:.3f} seconds.",
        "- Naive paths remain flat at the most recent observed price. They reflect the deployment policy and the observed "
        "source series. Keepa's market remains unknown. Historical release vintages remain unavailable.",
        "",
    ])
    return "\n".join(lines)


def run(root=ROOT):
    started = perf_counter()
    output = root / "reports/forecasting"
    old_hashes = source_hashes(output)
    catalog, histories = load_history(root)
    cutoff = date.fromisoformat(catalog["as_of"])
    if any(series.monthly_history.months[-1].isoformat() != month_date(month_index(cutoff)) for series in histories.values()):
        raise ValueError("All schedules must use the audited cutoff month as forecast origin.")
    backtest, decisions = load_production_selections(root, catalog, histories)
    history_hash = actuals_fingerprint(histories)
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    generation_id = hashlib.sha256(json.dumps([catalog["as_of"], history_hash, old_hashes],
                                               sort_keys=True).encode("utf-8")).hexdigest()
    ready = load_json(output / "forecast_readiness.json")
    historical_predictions = read_csv(output / "backtest_predictions.csv")
    if len(historical_predictions) != backtest["completed_evaluations"]:
        raise ValueError("The archived prediction count differs from its summary.")
    residuals = index_backtest_residuals(historical_predictions, histories, catalog, decisions)
    performance_rows, performance = index_performance(read_csv(output / "model_performance.csv"), decisions)
    series_rows, actual_rows = export_history(histories)
    runs = make_forecasts(histories, decisions, catalog)
    paths, diagnostics, summaries = make_exports(histories, decisions, runs, residuals, performance, dict(
        generation_id=generation_id, generated_at_utc=generated, historical_cutoff=catalog["as_of"],
    ))
    validate_exports(histories, decisions, runs, paths, diagnostics, summaries, cutoff)
    _, observed_after = load_history(root)
    if actuals_fingerprint(observed_after) != history_hash or source_hashes(output) != old_hashes:
        raise ValueError("An archived evaluation or observed monthly price changed during production.")
    test_file = "test_production_forecasts.py"
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    new_count = unittest.defaultTestLoader.discover(str(root / "tests"), pattern=test_file).countTestCases()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    regression = dict(total=result.testsRun, passed=result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
                      new_tests=new_count, failures=len(result.failures), errors=len(result.errors), skipped=len(result.skipped))
    if not result.wasSuccessful():
        return 1
    changes = [row for row in decisions.values() if row["production_model"] != row["provisional_model"]]
    failures = [row for row in summaries if row["fit_status"] != "ok"]
    primary_failures = [row for row in failures if row["scenario_type"] == "primary"]
    validations = [f"{len(primary_failures)} primary schedules did not generate complete paths."] if primary_failures else []
    if not primary_failures and sum(row["scenario_type"] == "primary" for row in paths) != PRIMARY_ROW_LIMIT:
        raise ValueError("Successful primary paths do not match the audited total of 180 monthly steps.")
    counts = {}
    for scenario in ("primary", "challenger"):
        relevant = [row for row in summaries if row["scenario_type"] == scenario]
        counts[scenario] = dict(attempted_schedules=len(relevant),
                                successful_schedules=sum(row["fit_status"] == "ok" for row in relevant),
                                rows=sum(row["scenario_type"] == scenario for row in paths))
    primary = [row for row in summaries if row["scenario_type"] == "primary"]
    examples = [
        row for row in primary if row["fit_status"] == "ok" and
        (row["series_id"], row["measurement_unit"], row["requested_horizon"]) in {
            ("DDR4 (Keepa)", "USD per GB", 3), ("ddr4", "median USD per product", 6),
            ("sata_ssd", "median USD per GB", 12),
        }
    ]
    dataset_rows = {
        "production_models.csv": list(decisions.values()), "forecast_series.csv": series_rows,
        "forecast_actuals.csv": actual_rows, "future_forecasts.csv": paths, "forecast_summary.csv": summaries,
        "uncertainty_diagnostics.csv": diagnostics, "forecast_model_performance.csv": performance_rows,
    }
    for name, rows in dataset_rows.items():
        write_csv(output / name, rows)
    report = dict(
        phase="11.4", as_of=catalog["as_of"], server_version=ready["server_version"], warehouse_manifest=ready["warehouse_manifest"],
        generation_id=generation_id, generated_at_utc=generated, series=len(series_rows), schedules=len(decisions),
        actual_rows=len(actual_rows), actuals_sha256=history_hash, preserved_phase_113_sha256=old_hashes,
        production_counts=dict(Counter(row["production_model"] for row in decisions.values())),
        provisional_counts=dict(Counter(row["provisional_model"] for row in decisions.values())), primary_changes=len(changes),
        choices_after_underperformance=sum(row["independent_comparison_usable"] and
                                            row["provisional_assessment_mae"] > row["naive_assessment_mae"] for row in changes),
        choices_without_assessment=sum(not row["independent_comparison_usable"] for row in changes),
        policy_independently_validated=False, conditional_schedules=sum(row["conditional_eligibility"] for row in primary),
        supported_horizons=dict(Counter(row["requested_horizon"] for row in primary)),
        forecast_counts=counts, examples=examples, fit_failures=failures,
        fit_warning_scenarios=sum(bool(fit.warnings) for fit in runs.values()),
        fit_warning_messages=dict(Counter(message for fit in runs.values() for message in fit.warnings)),
        excluded_schedules=backtest["excluded_schedules"], uncertainty=dict(
            forecast_rows_with_bounds=sum(row["uncertainty_available"] for row in paths),
            primary_min_residuals=min(row["exact_horizon_residuals"] for row in primary),
            primary_max_residuals=max(row["exact_horizon_residuals"] for row in primary),
            primary_min_spaced=min(row["horizon_spaced_residual_origins"] for row in primary),
            primary_max_spaced=max(row["horizon_spaced_residual_origins"] for row in primary),
            calibration_claimed=False,
        ),
        validation_errors=validations, readiness_warning_count=len(ready["warnings"]), regression=regression,
        dataset_row_counts={name: len(rows) for name, rows in dataset_rows.items()},
        execution_seconds=round(perf_counter() - started, 3),
    )
    write_json(output / "forecast_generation.json", report)
    atomic_output(output / "forecast_generation.md", lambda stream: stream.write(render_markdown(report)))
    print(f"{counts['primary']['rows']} primary and {counts['challenger']['rows']} challenger rows. "
          f"{len(failures)} unsuccessful scenarios. Elapsed {report['execution_seconds']:.3f} seconds.", flush=True)
    return int(bool(validations))


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except ValueError as exc:
        raise SystemExit(f"Forecast generation failed. {exc}") from None
    except Exception as exc:
        raise SystemExit(f"Forecast generation failed. {safe_error(exc)}") from None
