"""Read and validate the audited monthly price histories."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from etl.mysql_warehouse import ROOT, engine, manifest_rows, server
from forecasting.forecast_readiness import (
    IDENTITY, assemble_report, grouped_rows, load_json, month_index, price_issue, read_view,
)


@dataclass(frozen=True)
class TrainingSeries:
    """Explicit monthly model input. Warehouse folds carry their audited model panel."""

    months: tuple[date, ...]
    prices: tuple[float, ...]
    allowed_models: tuple[str, ...] | None = None
    allowed_horizon: int | None = None

    def validate(self):
        if not self.months or len(self.months) != len(self.prices):
            raise ValueError("Training requires one price per month in a nonempty history.")
        if any(not isinstance(month, date) or isinstance(month, datetime) or month.day != 1 for month in self.months):
            raise ValueError("Training dates must be monthly date keys.")
        if any(month_index(right) - month_index(left) != 1 for left, right in zip(self.months, self.months[1:])):
            raise ValueError("Training months must be ascending, unique, and consecutive.")
        if any(price_issue(price) for price in self.prices):
            raise ValueError("Training prices must be positive and finite.")


@dataclass(frozen=True)
class HistoricalSeries:
    identity: tuple[str, ...]
    monthly_history: TrainingSeries
    readiness: dict
    actuals: tuple[tuple[date, Decimal | float | int | str], ...] = ()


def history_from_rows(identity, rows, readiness, cutoff):
    """Keep the audited trailing run, preserving its original monthly prices."""
    if readiness["status"] not in ("eligible", "conditionally eligible"):
        raise ValueError(f"Unsuitable series: {identity}")
    if identity != tuple(readiness["identity"][field] for field in IDENTITY):
        raise ValueError("History and readiness contain different forecasting identities.")
    keys = []
    for row in rows:
        if tuple(row[field] for field in IDENTITY) != identity:
            raise ValueError("A monthly row belongs to an incompatible series.")
        month = row["month_start"]
        if (not isinstance(month, date) or isinstance(month, datetime) or month.day != 1 or month > cutoff):
            raise ValueError("Invalid historical month or month after the cutoff.")
        if price_issue(row["price_value"]):
            raise ValueError("Historical price is missing, invalid, or nonpositive.")
        keys.append(month)
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate monthly keys in historical series.")
    trailing = readiness["trailing_consecutive_valid_months"]
    if not 0 < trailing <= len(rows):
        raise ValueError("Audited training history is unavailable.")
    ordered = sorted(rows, key=lambda row: row["month_start"])
    retained = ordered[-trailing:]
    history = TrainingSeries(
        tuple(row["month_start"] for row in retained),
        tuple(float(row["price_value"]) for row in retained),
    )
    history.validate()
    if history.months[-1].isoformat() != readiness["last_observation"]:
        raise ValueError("Latest observation differs from the audit.")
    actuals = tuple((row["month_start"], row["price_value"]) for row in ordered)
    return HistoricalSeries(identity, history, readiness, actuals)


def load_history(root=ROOT):
    """Return the catalog and all current, audited histories from one read-only snapshot."""
    catalog = load_json(root / "config/forecasting_catalog.json")
    saved = load_json(root / "reports/forecasting/forecast_readiness.json")
    if saved["errors"] or saved["source"] != "live MySQL" or saved["as_of"] != catalog["as_of"]:
        raise ValueError("A passing live readiness report for the configured cutoff is required.")
    reporting_catalog = load_json(root / catalog["reporting_catalog"])
    prior = load_json(root / catalog["prior_readiness"])
    validation = load_json(root / "reports/mysql_validation_report.json")
    with engine(root).connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        connection.exec_driver_sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        version = server(connection)
        candidates = read_view(connection, catalog["candidate_view"], reporting_catalog)
        parent = read_view(connection, catalog["parent_view"], reporting_catalog)
        manifest = manifest_rows(connection)
        counts = sum(row[1] for row in manifest.values()), sum(row[2] for row in manifest.values())
    live = assemble_report(catalog, prior, candidates, parent, version, counts, validation)
    if live["errors"] or any(live[key] != saved[key] for key in (
        "views", "warehouse_manifest", "candidates", "parent_only_series", "history_policy", "models",
    )):
        raise ValueError("Live reporting data or model rules differ from the saved readiness audit.")
    cutoff = date.fromisoformat(catalog["as_of"])
    groups = grouped_rows(candidates)
    histories = {}
    for item in live["candidates"]:
        if item["status"] in ("eligible", "conditionally eligible"):
            identity = tuple(item["identity"][field] for field in IDENTITY)
            histories[identity] = history_from_rows(identity, groups[identity], item, cutoff)
    return catalog, histories
