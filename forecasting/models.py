"""Deterministic monthly model adapters with explicit fit and validity outcomes."""

from dataclasses import dataclass, field
from datetime import date
from math import isfinite
import warnings

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.statespace.sarimax import SARIMAX

from forecasting.backtesting import DAMPED_HOLT, HOLT
from forecasting.data_loader import TrainingSeries
from forecasting.forecast_readiness import month_date, month_index

ARIMA_ORDERS = ((1, 1, 0), (0, 1, 1), (1, 0, 0))
SARIMA_ORDERS = (((1, 1, 0), (0, 1, 1)), ((0, 1, 1), (1, 1, 0)))
INNER_ORIGINS = 2
MAX_ITERATIONS = 80
STANDARD_MODELS = ("Naive", "Seasonal naive", "Linear regression", HOLT, DAMPED_HOLT, "Holt-Winters")
ORDER_MODELS = ("ARIMA", "SARIMA")


@dataclass(frozen=True)
class Forecast:
    model: str
    dates: tuple[date, ...]
    predictions: tuple[float | None, ...]
    configuration: dict
    fit_status: str
    converged: bool | None = None
    warnings: tuple[str, ...] = ()
    diagnostics: dict = field(default_factory=dict)


def capture_fit(adapter):
    """Capture optimiser warnings and expected numerical failures from one fit."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            prediction, converged = adapter()
            error = None
        except (ValueError, RuntimeError, ArithmeticError, np.linalg.LinAlgError) as exc:
            prediction, converged = None, None
            error = f"{type(exc).__name__}: {exc}"
    if any(issubclass(entry.category, ConvergenceWarning) for entry in caught):
        converged = False
    messages = tuple(dict.fromkeys(f"{entry.category.__name__}: {entry.message}" for entry in caught))
    return prediction, converged, messages, error


def invalid_indices(prediction, horizon):
    if prediction is None:
        return list(range(1, horizon + 1))
    values = np.asarray(prediction, dtype=float)
    if values.shape != (horizon,):
        return list(range(1, horizon + 1))
    return [step for step, value in enumerate(values, 1) if not isfinite(value) or value <= 0]


def fit_standard(model, series, horizon, period):
    values = series.to_numpy()
    if model == "Naive":
        return np.repeat(values[-1], horizon), None
    if model == "Seasonal naive":
        return np.resize(values[-period:], horizon), None
    if model == "Linear regression":
        elapsed = np.arange(len(values) + horizon).reshape(-1, 1)
        model_fit = LinearRegression().fit(elapsed[:len(values)], values)
        return model_fit.predict(elapsed[len(values):]), None
    if model not in (HOLT, DAMPED_HOLT, "Holt-Winters"):
        raise ValueError(f"Unsupported smoothing model: {model}")
    seasonal = model == "Holt-Winters"
    fitted = ExponentialSmoothing(
        series, trend="add", damped_trend=model == DAMPED_HOLT,
        seasonal="add" if seasonal else None, seasonal_periods=period if seasonal else None,
        initialization_method="estimated",
    ).fit(use_brute=False, method="L-BFGS-B", minimize_kwargs={"options": {"maxiter": MAX_ITERATIONS}})
    return fitted.forecast(horizon), bool(fitted.mle_retvals.success)


def sarimax_fit(series, horizon, configuration):
    # A zero seasonal order gives the same state-space form for nonseasonal ARIMA.
    fitted = SARIMAX(series, order=configuration["order"], seasonal_order=configuration["seasonal_order"],
                     trend="n", enforce_stationarity=True, enforce_invertibility=True).fit(
        maxiter=MAX_ITERATIONS, disp=False,
    )
    return fitted.forecast(horizon), bool(fitted.mle_retvals["converged"])


def arima_configurations(model, period):
    if model == "ARIMA":
        return [dict(order=order, seasonal_order=(0, 0, 0, 0)) for order in ARIMA_ORDERS]
    return [dict(order=order, seasonal_order=(*seasonal, period)) for order, seasonal in SARIMA_ORDERS]


def select_order(series, grid, minimum, diagnostic, warning_messages):
    if len(series) < minimum + INNER_ORIGINS:
        diagnostic["order_selection"] = "Prespecified first grid order. Two inner origins would violate minimum history."
        return grid[0]
    diagnostic["order_selection"] = "Lowest inner one-step MAE on two chronological training-only origins."
    diagnostic["inner_trials"] = []
    scores = []
    for index, configuration in enumerate(grid):
        trials, errors = [], []
        for origin in range(len(series) - INNER_ORIGINS, len(series)):
            inner = series.iloc[:origin]
            prediction, converged, messages, error = capture_fit(lambda: sarimax_fit(inner, 1, configuration))
            bad = invalid_indices(prediction, 1) if error is None and converged is not False else []
            trials.append(dict(origin=inner.index[-1].date().isoformat(), target=series.index[origin].date().isoformat(),
                               converged=converged, warnings=messages, error=error, invalid_prediction=bool(bad)))
            warning_messages.extend(messages)
            if error is None and converged is True and not bad:
                errors.append(abs(float(np.asarray(prediction)[0]) - float(series.iloc[origin])))
        score = float(np.mean(errors)) if len(errors) == INNER_ORIGINS else None
        diagnostic["inner_trials"].append(dict(configuration=configuration, folds=trials, mae=score))
        if score is not None:
            scores.append((score, index))
    return grid[min(scores)[1]] if scores else None


def model_configuration(model, period):
    if model == "Seasonal naive":
        return {"seasonal_period": period}
    if model == "Linear regression":
        return {"feature": "elapsed calendar months"}
    if model in (HOLT, DAMPED_HOLT, "Holt-Winters"):
        return dict(trend="add", damped=model == DAMPED_HOLT, max_iterations=MAX_ITERATIONS,
                    seasonal="add" if model == "Holt-Winters" else None,
                    seasonal_period=period if model == "Holt-Winters" else None)
    return {}


def minimum_history(model, horizon, catalog):
    rules = catalog["history_policy"]
    spec = catalog["models"][HOLT if model == DAMPED_HOLT else model]
    minimum = max(spec["minimum_training_months"], rules["minimum_training_by_horizon"][str(horizon)])
    return max(minimum, rules["full_seasonal_training_months"]) if spec.get("annual") else minimum


def fit_key(model, training, horizon, catalog):
    """The same training observations and order-selection mode share a fitted path."""
    tune = model in ORDER_MODELS and len(training.months) >= minimum_history(model, horizon, catalog) + INNER_ORIGINS
    return model, training.months, training.prices, tune, catalog["history_policy"]["annual_period"]


def fit_path(model, training, span, period, minimum):
    series = pd.Series(training.prices, index=pd.DatetimeIndex(training.months, freq="MS"), dtype=float)
    messages, diagnostic = [], {}
    configuration = model_configuration(model, period)
    if model in ORDER_MODELS:
        grid = arima_configurations(model, period)
        configuration = dict(candidate_grid=grid, max_iterations=MAX_ITERATIONS)
        selected = select_order(series, grid, minimum, diagnostic, messages)
        if selected is None:
            diagnostic["reason"] = "No order completed every inner origin with valid predictions."
            inner_folds = [fold for trial in diagnostic["inner_trials"] for fold in trial["folds"]]
            converged = False if any(fold["converged"] is False for fold in inner_folds) else None
            return configuration, None, converged, tuple(dict.fromkeys(messages)), diagnostic, diagnostic["reason"]
        configuration.update(selected, trend="n")
        prediction, converged, notices, error = capture_fit(lambda: sarimax_fit(series, span, configuration))
    else:
        prediction, converged, notices, error = capture_fit(lambda: fit_standard(model, series, span, period))
    messages = tuple(dict.fromkeys([*messages, *notices]))
    if prediction is not None:
        prediction = np.asarray(prediction, dtype=float)
        if prediction.shape != (span,):
            prediction = None
    return configuration, prediction, converged, messages, diagnostic, error


def forecast(model, training: TrainingSeries, horizon, catalog, *, fit_cache=None, forecast_span=None):
    """Fit a named model, optionally sharing its path with shorter comparable requests."""
    rules = catalog["history_policy"]
    specs = catalog["models"]
    if not isinstance(horizon, int) or isinstance(horizon, bool) or str(horizon) not in rules["minimum_training_by_horizon"]:
        raise ValueError("Forecast horizon must be 3, 6, or 12 months.")
    spec_key = HOLT if model == DAMPED_HOLT else model
    if model not in (*STANDARD_MODELS, *ORDER_MODELS) or spec_key not in specs:
        raise ValueError(f"Unknown forecasting model: {model}")
    training.validate()
    last = month_index(training.months[-1])
    dates = tuple(date.fromisoformat(month_date(last + step)) for step in range(1, horizon + 1))
    minimum = minimum_history(model, horizon, catalog)
    period = rules["annual_period"]
    configuration = model_configuration(model, period)
    diagnostic = dict(training_months=len(training.months), minimum_training_months=minimum)
    unavailable = (None,) * horizon
    if training.allowed_horizon is not None and training.allowed_horizon != horizon:
        diagnostic["reason"] = "The fold is bound to a different audited horizon."
        return Forecast(model, dates, unavailable, configuration, "not_eligible", diagnostics=diagnostic)
    if (len(training.months) < minimum or
            (training.allowed_models is not None and model not in training.allowed_models)):
        diagnostic["reason"] = "Insufficient training history or model outside the audited panel."
        return Forecast(model, dates, unavailable, configuration, "not_eligible", diagnostics=diagnostic)

    span = horizon if forecast_span is None else forecast_span
    if span < horizon or str(span) not in rules["minimum_training_by_horizon"]:
        raise ValueError("Shared forecast span must cover the requested audited horizon.")
    if fit_cache is None:
        fit = fit_path(model, training, span, period, minimum)
    else:
        key = (*fit_key(model, training, horizon, catalog), span)
        if key not in fit_cache:
            fit_cache[key] = fit_path(model, training, span, period, minimum)
        fit = fit_cache[key]
    configuration, prediction, converged, messages, details, error = fit
    diagnostic.update(details)
    if error or converged is False:
        diagnostic["reason"] = error or "The final fit did not converge."
        return Forecast(model, dates, unavailable, configuration, "failed", converged, messages, diagnostic)
    prediction = prediction[:horizon] if prediction is not None else None
    if bad := invalid_indices(prediction, horizon):
        diagnostic.update(reason="Forecast includes invalid price predictions.", invalid_steps=bad)
        return Forecast(model, dates, unavailable, configuration, "invalid_prediction", converged, messages, diagnostic)
    return Forecast(model, dates, tuple(map(float, prediction)), configuration, "ok", converged, messages, diagnostic)
