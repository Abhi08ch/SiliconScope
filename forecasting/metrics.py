"""Price-forecast metrics using fold-local scaling and explicit undefined values."""

from dataclasses import dataclass
from math import isfinite

import numpy as np


@dataclass(frozen=True)
class Metric:
    value: float | None
    reason: str | None = None


def pairs(actual, prediction):
    a, p = np.asarray(actual, dtype=float), np.asarray(prediction, dtype=float)
    if a.ndim != 1 or a.shape != p.shape or not a.size:
        raise ValueError("Metrics require nonempty, equally sized one-dimensional inputs.")
    return (a, p) if np.isfinite(a).all() and np.isfinite(p).all() else None


def finite_metric(value):
    return Metric(float(value)) if isfinite(value) else Metric(None, "Metric overflowed or became non-finite.")


def mae(actual, prediction):
    if (data := pairs(actual, prediction)) is None:
        return Metric(None, "Actual or forecast is missing or non-finite.")
    a, p = data
    with np.errstate(over="ignore", invalid="ignore"):
        return finite_metric(np.mean(np.abs(a - p)))


def rmse(actual, prediction):
    if (data := pairs(actual, prediction)) is None:
        return Metric(None, "Actual or forecast is missing or non-finite.")
    a, p = data
    with np.errstate(over="ignore", invalid="ignore"):
        return finite_metric(np.sqrt(np.mean(np.square(a - p))))


def smape(actual, prediction):
    if (data := pairs(actual, prediction)) is None:
        return Metric(None, "Actual or forecast is missing or non-finite.")
    a, p = data
    scale = np.maximum(np.abs(a), np.abs(p))
    if np.any(scale == 0):
        return Metric(None, "sMAPE denominator is zero for at least one pair.")
    a, p = a / scale, p / scale
    return finite_metric(200 * np.mean(np.abs(a - p) / (np.abs(a) + np.abs(p))))


def mase(actual, prediction, training_prices):
    """Scale by the mean lag-1 absolute difference in this fold's training prices."""
    error = mae(actual, prediction)
    if error.value is None:
        return error
    training = np.asarray(training_prices, dtype=float)
    if training.ndim != 1 or training.size < 2 or not np.isfinite(training).all():
        return Metric(None, "MASE needs complete finite lag-1 pairs from the training fold.")
    with np.errstate(over="ignore", invalid="ignore"):
        scale = float(np.mean(np.abs(np.diff(training))))
        if not isfinite(scale) or scale == 0:
            return Metric(None, "Training lag-1 scale is zero or non-finite.")
        return finite_metric(error.value / scale)
