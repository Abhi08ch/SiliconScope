"""Generate the Phase 11.1 shared expanding-window schedules."""

from dataclasses import dataclass
from datetime import date

from forecasting.data_loader import HistoricalSeries, TrainingSeries
from forecasting.forecast_readiness import horizon_plan, month_date, month_index
from forecasting.metrics import Metric, mae, mase, rmse, smape

HOLT = "Holt exponential smoothing"
DAMPED_HOLT = "Damped Holt exponential smoothing"


@dataclass(frozen=True)
class Fold:
    training: TrainingSeries
    origin: date
    target: date
    actual: float


@dataclass(frozen=True)
class Comparison:
    identity: tuple[str, ...]
    horizon: int
    models: tuple[str, ...]
    folds: tuple[Fold, ...]


def expanding_window(series: HistoricalSeries, horizon, catalog):
    """Build one comparison whose exact date pairs are shared by its full model panel."""
    if series.readiness["status"] not in ("eligible", "conditionally eligible"):
        raise ValueError("Cannot schedule an unsuitable series.")
    history = series.monthly_history
    history.validate()
    months, prices = history.months, history.prices
    key = str(horizon)
    rules = catalog["history_policy"]
    if not isinstance(horizon, int) or isinstance(horizon, bool) or key not in rules["minimum_training_by_horizon"]:
        raise ValueError(f"Unsupported evaluation horizon: {horizon}")
    plan = horizon_plan(month_index(months[0]), month_index(months[-1]), rules, catalog["models"])[key]
    if plan != series.readiness["horizons"][key]:
        raise ValueError("Computed comparison schedule differs from the readiness report.")
    if not plan["supported"]:
        raise ValueError(plan["reason"])
    panel = []
    for model in plan["models"]:
        panel.append(model)
        if model == HOLT:
            panel.append(DAMPED_HOLT)
    models = tuple(panel)
    folds = tuple(
        Fold(TrainingSeries(months[:i], prices[:i], models, horizon), months[i - 1], months[i + horizon - 1], prices[i + horizon - 1])
        for i in range(plan["training_minimum_months"], len(months) - horizon + 1)
    )
    if len(folds) != plan["origin_count"] or len(folds) < rules["minimum_origins"]:
        raise ValueError("Comparison does not have the required shared origins.")
    return Comparison(series.identity, horizon, models, folds)


def score_fold(fold, result):
    """Score only the exact target month using this fold's training-only MASE scale."""
    if fold.training.allowed_models is not None and result.model not in fold.training.allowed_models:
        raise ValueError("Forecast model is outside the fold's audited panel.")
    if result.fit_status != "ok":
        return {name: Metric(None, f"Forecast status is {result.fit_status}.") for name in ("MAE", "RMSE", "sMAPE", "MASE")}
    horizon = month_index(fold.target) - month_index(fold.origin)
    origin = month_index(fold.origin)
    expected_dates = tuple(date.fromisoformat(month_date(origin + step)) for step in range(1, horizon + 1))
    if result.dates != expected_dates or len(result.predictions) != horizon:
        raise ValueError("Forecast dates do not match the fold's scheduled target.")
    actual, prediction = [fold.actual], [result.predictions[-1]]
    return dict(MAE=mae(actual, prediction), RMSE=rmse(actual, prediction),
                sMAPE=smape(actual, prediction), MASE=mase(actual, prediction, fold.training.prices))
