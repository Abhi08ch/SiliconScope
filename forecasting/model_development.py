"""Run and publish the bounded Phase 11.2 model smoke checks and regression suite."""

from time import perf_counter

STARTED = perf_counter()

from collections import Counter
from dataclasses import asdict
from datetime import date
from importlib.metadata import version
from pathlib import Path
import unittest

import numpy as np

from etl.core.records import atomic_output, write_json
from etl.mysql_warehouse import ROOT, safe_error
from forecasting.backtesting import expanding_window, score_fold
from forecasting.data_loader import history_from_rows, load_history
from forecasting.forecast_readiness import IDENTITY, audit_series, month_date, month_index
from forecasting.models import forecast

DEPENDENCIES = ("numpy", "pandas", "scikit-learn", "statsmodels")
SEED = 1729
REPRESENTATIVES = {
    ("memradar_price_index_monthly", "ddr4", "MemRadar tracked catalog", "United States", "USD", "median USD per GB"),
    ("memory_prices", "NAND cheapest (Keepa)", "keepa", "unknown", "USD", "USD per GB"),
    ("memory_prices", "HDD cheapest (Keepa)", "keepa", "unknown", "USD", "USD per GB"),
}


def synthetic_history(catalog):
    cutoff = date.fromisoformat(catalog["as_of"])
    identity = ("synthetic", "Positive trend and annual pattern", "seeded simulation", "synthetic", "USD", "USD per GB")
    t = np.arange(60)
    rng = np.random.default_rng(SEED)
    prices = 50 + 0.16 * t + 5 * np.sin(2 * np.pi * t / 12) + rng.normal(0, 0.65, len(t))
    start = month_index(cutoff) - len(t) + 1
    rows = [dict(zip(IDENTITY, identity), month_start=date.fromisoformat(month_date(start + i)), price_value=price)
            for i, price in enumerate(prices)]
    audit = audit_series(identity, rows, cutoff, catalog)
    return history_from_rows(identity, rows, audit, cutoff)


def smoke_case(series, catalog):
    started = perf_counter()
    comparison = expanding_window(series, 3, catalog)
    # One prespecified interior origin gives longer panels room for two inner training-only folds.
    fold = comparison.folds[2]
    results = {}
    for model in comparison.models:
        result = forecast(model, fold.training, comparison.horizon, catalog)
        results[model] = dict(
            fit_status=result.fit_status, converged=result.converged, warnings=result.warnings,
            configuration=result.configuration, diagnostics=result.diagnostics,
            scores={name: asdict(metric) for name, metric in score_fold(fold, result).items()},
        )
    seasonal_diagnostic = None
    if "Seasonal naive" in comparison.models:
        prices = np.asarray(fold.training.prices)
        months = np.arange(len(prices))
        residuals = prices - np.polyval(np.polyfit(months, prices, 1), months)
        period = catalog["history_policy"]["annual_period"]
        previous, current = residuals[:-period], residuals[period:]
        if np.std(previous) > 0 and np.std(current) > 0:
            seasonal_diagnostic = float(np.corrcoef(previous, current)[0, 1])
    return dict(identity=dict(zip(IDENTITY, comparison.identity)), horizon=comparison.horizon, origin=fold.origin.isoformat(),
                target=fold.target.isoformat(), training_months=len(fold.training.months),
                detrended_training_lag12_correlation=seasonal_diagnostic, models=results,
                execution_seconds=round(perf_counter() - started, 3))


def render(report):
    reg = report["regression"]
    lines = [
        "# Phase 11.2 Forecasting Model Development",
        "",
        f"The read-only loader matched the live MySQL reporting views to Phase 11.1 at the {report['as_of']} cutoff. "
        f"It loaded {report['eligible_series']} eligible or conditionally eligible histories and "
        f"validated all {report['shared_schedules']} shared comparison schedules. "
        f"The two historical McCallum identities were excluded.",
        "",
        "## Model and evaluation rules",
        "",
        "- Models. " + ", ".join(report["implemented_models"]) + ". Damped Holt uses the same audited origins as Holt.",
        "- Use the full six-field identity and the latest audited contiguous run. Validate chronological monthly keys, "
        "prices, and cutoff. Preserve observed market moves and use original prices.",
        "- Build an expanding window with one-month steps, at least six shared origins per comparison, and exact 3-, 6-, "
        "or 12-month targets. The annual panel requires 36 training months plus evaluation support. The five short "
        "Keepa histories qualify for the nonseasonal three-month panel only.",
        "- ARIMA checks three fixed orders and SARIMA checks two. When history permits, select the order using two "
        "chronological one-step origins inside the supplied training data, then refit on that training data. "
        "At minimum history, the first grid order is prespecified. Fits use at most 80 optimizer iterations.",
        "- Reject failed optimizers or nonpositive and non-finite forecast prices. Capture warnings and errors with each fit. "
        "Invalid paths are unscorable.",
        "- Use MAE, RMSE, sMAPE, and fold-local lag-1 MASE. Undefined metrics carry a reason and a null value. "
        "Full comparisons should require the same complete origin set for each metric and model.",
        "",
        "## Smoke results",
        "",
        "Each case used one historical three-month target. Any detrended lag-12 correlation comes from the training fold "
        "and serves as a descriptive check.",
        "",
        "| Case | Origin | Target | Training months | Fits OK / attempted | Fits with warnings | Seconds |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for case in report["smoke_cases"]:
        models = case["models"]
        ok = sum(result["fit_status"] == "ok" for result in models.values())
        warned = sum(bool(result["warnings"]) for result in models.values())
        lines.append(f"| {case['identity']['series_id']} | {case['origin']} | {case['target']} | "
                     f"{case['training_months']} | {ok}/{len(models)} | {warned} | {case['execution_seconds']:.3f} |")
    lines.extend(["", "### Warnings and failures", ""])
    details = []
    for case in report["smoke_cases"]:
        for model, result in case["models"].items():
            label = f"{case['identity']['series_id']}, {model}"
            if result["fit_status"] != "ok":
                details.append(f"- {label}. {result['fit_status']}. {result['diagnostics'].get('reason', '')}")
            details.extend(f"- {label}. {warning}" for warning in result["warnings"])
    lines.extend(details or ["- No model fit warnings or failures were recorded."])
    timing = report["execution_seconds"]
    lines.extend([
        "",
        "## Verification and dependencies",
        "",
        f"- {reg['passed']}/{reg['total']} regression tests passed, including {reg['new_tests']} new Phase 11.2 tests.",
        f"- Measured runtime {timing['total']:.3f} s, including {timing['loader_and_schedule']:.3f} s for loading and "
        f"schedule validation, {timing['smoke']:.3f} s for fits, and {timing['regression']:.3f} s for regression discovery and execution.",
        "- The existing workspace requirements already pin " + ", ".join(
            f"{name} {value}" for name, value in report["dependencies"].items()
        ) + ". Dependency configuration was reused.",
        "",
        "## Limitations",
        "",
        *[f"- {limitation}" for limitation in report["limitations"]],
        "",
    ])
    return "\n".join(lines)


def run(root=ROOT):
    started = perf_counter()
    catalog, histories = load_history(root)
    schedules = sum(
        len(expanding_window(series, horizon, catalog).folds) > 0
        for series in histories.values() for horizon in series.readiness["supported_horizons"]
    )
    loader_seconds = perf_counter() - started
    started = perf_counter()
    cases = [smoke_case(synthetic_history(catalog), catalog), *[
        smoke_case(histories[identity], catalog) for identity in sorted(REPRESENTATIVES)
    ]]
    smoke_seconds = perf_counter() - started
    started = perf_counter()
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    new_count = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_forecasting_models.py").countTestCases()
    regression = unittest.TextTestRunner(verbosity=1).run(suite)
    regression_seconds = perf_counter() - started
    status_counts = Counter(model["fit_status"] for case in cases for model in case["models"].values())
    observed_models = {model for case in cases for model in case["models"]}
    report = dict(
        phase="11.2", as_of=catalog["as_of"], eligible_series=len(histories), shared_schedules=schedules,
        synthetic_seed=SEED, implemented_models=list(cases[0]["models"]), smoke_cases=cases,
        smoke_status_counts=dict(status_counts), dependencies={name: version(name) for name in DEPENDENCIES},
        regression=dict(total=regression.testsRun, passed=regression.testsRun - len(regression.failures) -
                        len(regression.errors) - len(regression.skipped), new_tests=new_count,
                        failures=len(regression.failures), errors=len(regression.errors), skipped=len(regression.skipped)),
        execution_seconds=dict(total=round(perf_counter() - STARTED, 3), loader_and_schedule=round(loader_seconds, 3),
                               smoke=round(smoke_seconds, 3), regression=round(regression_seconds, 3)),
        limitations=[
            "One target per smoke case verifies end-to-end mechanics. Full historical backtesting and model selection belong to Phase 11.3.",
            "Annual model eligibility reflects training length and origin coverage. Persistence of annual patterns remains unverified.",
            "Training uses the current warehouse snapshot. Point-in-time data vintages are unavailable. The saved readiness audit records coverage and diagnostics. Price revisions that preserve those fields can pass the readiness comparison.",
            "The small fixed grids and two inner origins limit tuning cost and the evidence for model order selection.",
        ],
    )
    output = Path(root) / "reports/forecasting"
    write_json(output / "model_development.json", report)
    atomic_output(output / "model_development.md", lambda stream: stream.write(render(report)))
    print(f"{schedules} schedules verified. Smoke outcomes {dict(status_counts)}. "
          f"Elapsed {report['execution_seconds']['total']:.3f} seconds.")
    return int(not regression.wasSuccessful() or len(observed_models) != 8 or
               any(case["models"]["Naive"]["fit_status"] != "ok" for case in cases))


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except ValueError as exc:
        raise SystemExit(f"Model development smoke run failed. {exc}") from None
    except Exception as exc:
        raise SystemExit(f"Model development smoke run failed. {safe_error(exc)}") from None
