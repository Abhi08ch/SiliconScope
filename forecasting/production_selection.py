"""Reconcile the frozen Phase 11.3 choices and make separate deployment decisions."""

import csv
import hashlib
import json
from math import isfinite

from forecasting.backtesting import DAMPED_HOLT, HOLT
from forecasting.forecast_readiness import IDENTITY, load_json
from forecasting.model_selection import BASELINE, MIN_ASSESSMENT


def stable_series_id(identity):
    """Hash the ordered six-field identity without collapsing separators or text case."""
    if len(identity) != len(IDENTITY):
        raise ValueError("A six-field forecasting identity is required.")
    payload = json.dumps(tuple(identity), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def identity_of(row):
    return tuple(row[field] for field in IDENTITY)


def schedule_key(row):
    return identity_of(row), int(row["horizon"])


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def production_choice(selection):
    winner = selection["selected_model"]
    origins = int(selection["assessment_origins"])
    model_mae, naive_mae = selection["assessment_mae"], selection["assessment_naive_mae"]
    usable = origins >= MIN_ASSESSMENT and all(value is not None and isfinite(value) and value >= 0
                                           for value in (model_mae, naive_mae))
    if selection["projection_status"] == "unsuitable" or not winner:
        return None, "Excluded by Phase 11.3 projection coverage.", usable
    if winner == BASELINE:
        return BASELINE, "Retained the Phase 11.3 provisional naive winner.", usable
    if not usable:
        return BASELINE, "Independent assessment scores are unavailable. Used naive as the conservative primary.", usable
    if model_mae >= naive_mae:
        comparison = "underperformed" if model_mae > naive_mae else "tied"
        return BASELINE, f"The provisional challenger {comparison} naive on the independent assessment.", usable
    return winner, "The provisional winner had strictly lower MAE on the independent assessment.", usable


def build_production_selections(summary, archived_rows, histories):
    """Preserve prior selection evidence while binding production to the audited schedule."""
    errors = summary["validation_errors"]
    if errors:
        raise ValueError("A passing Phase 11.3 backtest summary is required.")
    expected = {
        (identity, horizon): series.readiness["horizons"][str(horizon)]
        for identity, series in histories.items() for horizon in series.readiness["supported_horizons"]
    }
    frozen = {schedule_key(row): row for row in summary["selected_models"]}
    archived = {schedule_key(row): row for row in archived_rows}
    if (len(expected) != summary["combinations"] or set(frozen) != set(expected) or set(archived) != set(expected) or
            len(frozen) != len(summary["selected_models"]) or len(archived) != len(archived_rows)):
        raise ValueError("Production, readiness and Phase 11.3 schedules do not reconcile.")

    decisions = {}
    for key, choice in frozen.items():
        saved = archived[key]
        if any(saved.get(field) != ("" if value is None else str(value)) for field, value in choice.items()):
            raise ValueError("The archived selection CSV and Phase 11.3 summary disagree.")
        identity, horizon = key
        status, winner = choice["projection_status"], choice["selected_model"]
        if choice["readiness_status"] != histories[identity].readiness["status"]:
            raise ValueError("Production selection changed the audited readiness classification.")
        if winner and winner not in expected[key]["models"] and not (
            winner == DAMPED_HOLT and HOLT in expected[key]["models"]
        ):
            raise ValueError("The frozen provisional model is outside the audited panel.")
        primary, reason, usable = production_choice(choice)
        decisions[key] = dict(
            forecast_series_id=stable_series_id(identity), **dict(zip(IDENTITY, identity)),
            requested_horizon=horizon, readiness_status=choice["readiness_status"], projection_status=status,
            conditional_eligibility=choice["readiness_status"] == "conditionally eligible",
            provisional_model=winner, production_model=primary,
            challenger_model=winner if primary and winner != primary else None,
            production_selection_reason=reason, provisional_selection_reason=choice["selection_reason"],
            provisional_selection_mae=choice["selection_mae"], selection_naive_mae=choice["selection_naive_mae"],
            selection_origins=choice["selection_origins"], independent_assessment_available=bool(choice["assessment_origins"]),
            independent_comparison_usable=usable, assessment_origins=choice["assessment_origins"],
            provisional_assessment_mae=choice["assessment_mae"], naive_assessment_mae=choice["assessment_naive_mae"],
            provisional_assessment_skill=choice["assessment_skill"],
            policy_independently_validated=False,
        )
    return decisions


def load_production_selections(root, catalog, histories):
    folder = root / "reports/forecasting"
    summary = load_json(folder / "backtest_summary.json")
    if summary["as_of"] != catalog["as_of"]:
        raise ValueError("Phase 11.3 and production use different historical cutoffs.")
    return summary, build_production_selections(summary, read_csv(folder / "selected_models.csv"), histories)
