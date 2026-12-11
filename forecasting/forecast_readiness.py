"""Run the Phase 11.1 forecasting readiness audit against read-only MySQL views."""

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from math import isfinite, log
from statistics import median
import json

from etl.core.records import atomic_output, write_json
from etl.mysql_warehouse import ROOT, engine, ident, manifest_rows, safe_error, server

IDENTITY = ("dataset_id", "series_id", "methodology", "market", "currency", "measurement_unit")
MONTHLY_KEY = (*IDENTITY, "month_start")
ROW_FIELDS = (*MONTHLY_KEY, "price_value", "source_observations", "product_count")
PRICE_ISSUES = ("missing_price", "zero_price", "negative_price", "non_finite_price", "invalid_price")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def month_index(day):
    return day.year * 12 + day.month - 1


def month_date(index):
    year, month = divmod(index, 12)
    return date(year, month + 1, 1).isoformat()


def grouped_rows(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[field] for field in IDENTITY)].append(row)
    return groups


def price_issue(value):
    if value is None or value == "":
        return "missing_price"
    if isinstance(value, Decimal) and not value.is_finite():
        return "non_finite_price"
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return "invalid_price"
    if not isfinite(value):
        return "non_finite_price"
    if value == 0:
        return "zero_price"
    if value < 0:
        return "negative_price"
    return None


def diagnostics(values, policy):
    """Flag abrupt monthly moves and sustained shifts without editing prices."""
    outliers, breaks = [], []
    if not values:
        return dict(outliers=outliers, structural_breaks=breaks)
    indices = sorted(values)
    levels = {index: log(values[index]) for index in indices}
    changes = {index: levels[index] - levels[index - 1] for index in indices if index - 1 in levels}
    if len(changes) >= policy["outlier_minimum_changes"]:
        center = median(changes.values())
        mad = median(abs(change - center) for change in changes.values())
        floor = log(policy["outlier_minimum_price_ratio"])
        for index, change in changes.items():
            deviation = abs(change - center)
            if deviation >= floor and (mad == 0 or 0.67449 * deviation / mad >= policy["outlier_mad_threshold"]):
                outliers.append(dict(month=month_date(index), change_pct=round(100 * (values[index] / values[index - 1] - 1), 2)))
    width = policy["break_window_months"]
    shifts = {}
    for index in indices:
        if all(month in levels for month in range(index - width, index + width)):
            shift = median(levels[month] for month in range(index, index + width)) - median(
                levels[month] for month in range(index - width, index)
            )
            if abs(shift) >= log(policy["break_minimum_price_ratio"]):
                shifts[index] = shift
    # Keep the largest candidate in a local window to avoid flagging one shift repeatedly.
    for index, shift in shifts.items():
        peers = (other for other in shifts if abs(other - index) < width)
        if index == max(peers, key=lambda other: (abs(shifts[other]), -other)):
            breaks.append(dict(month=month_date(index), log_median_shift=round(shift, 4)))
    return dict(outliers=outliers, structural_breaks=breaks)


def horizon_plan(first, last, rules, models):
    """Return an inclusive, one-month-step origin schedule shared by each model."""
    plans = {}
    length = 0 if first is None else last - first + 1
    for horizon_key, base in rules["minimum_training_by_horizon"].items():
        horizon = int(horizon_key)
        maximum_training = length - horizon - rules["minimum_origins"] + 1
        if maximum_training < base:
            plans[horizon_key] = dict(
                supported=False,
                reason=f"Requires at least {base + horizon + rules['minimum_origins'] - 1} consecutive valid months.",
            )
            continue
        seasonal = maximum_training >= max(base, rules["full_seasonal_training_months"])
        included = [
            model for model, spec in models.items()
            if spec["minimum_training_months"] <= maximum_training and (seasonal or not spec.get("annual"))
        ]
        training = max(base, *(models[model]["minimum_training_months"] for model in included))
        plans[horizon_key] = dict(
            supported=True,
            models=included,
            annual_models=seasonal,
            training_start=month_date(first),
            training_minimum_months=training,
            first_origin=month_date(first + training - 1),
            last_origin=month_date(last - horizon),
            origin_step_months=1,
            origin_count=length - training - horizon + 1,
            first_target=month_date(first + training - 1 + horizon),
            last_target=month_date(last),
            forecast_reference_month=month_date(last),
            forecast_target=month_date(last + horizon),
        )
    return plans


def audit_series(identity, rows, cutoff, catalog, *, candidate=True):
    issues = Counter({name: 0 for name in PRICE_ISSUES})
    by_month = defaultdict(list)
    malformed_months = post_cutoff_rows = 0
    for row in rows:
        month, price = row["month_start"], row["price_value"]
        if issue := price_issue(price):
            issues[issue] += 1
        if not isinstance(month, date) or isinstance(month, datetime) or month.day != 1:
            malformed_months += 1
        elif month > cutoff:
            post_cutoff_rows += 1
        else:
            by_month[month_index(month)].append(price)
    months = sorted(by_month)
    first, last = (months[0], months[-1]) if months else (None, None)
    missing = [month_date(i) for i in range(first, last + 1) if i not in by_month] if months else []
    duplicates = {month_date(i): len(prices) for i, prices in sorted(by_month.items()) if len(prices) > 1}
    good = {i: float(prices[0]) for i, prices in by_month.items() if len(prices) == 1 and not price_issue(prices[0])}
    longest = run = 0
    previous = None
    for index in sorted(good):
        run = run + 1 if previous == index - 1 else 1
        longest = max(run, longest)
        previous = index
    trailing = run if months and previous == last else 0
    age = month_index(cutoff) - last if months else None
    rules = catalog["history_policy"]
    freshness = "absent" if age is None else (
        "stale" if age > rules["stale_after_months"] else "lagged" if age > rules["fresh_max_lag_months"] else "current"
    )
    flags = diagnostics(good, catalog["diagnostics"])
    errors, warnings = [], []
    if any(not isinstance(value, str) or not value.strip() for value in identity):
        errors.append("Incomplete forecasting identity.")
    if malformed_months or post_cutoff_rows:
        errors.append("Invalid monthly dates or dates after the historical cutoff.")
    if duplicates:
        errors.append("Duplicate monthly keys.")
    if any(issues.values()):
        errors.append("Missing, non-positive, non-finite or invalid prices.")
    if missing:
        warnings.append(f"{len(missing)} missing months within observed coverage.")
    if flags["outliers"]:
        warnings.append(f"Potential price outliers flagged ({len(flags['outliers'])}).")
    if flags["structural_breaks"]:
        warnings.append(f"Potential level shifts flagged ({len(flags['structural_breaks'])}).")
    plans = horizon_plan(last - trailing + 1 if trailing else None, last, rules, catalog["models"])
    reasons = list(errors)
    if not candidate:
        reasons.append("Historical methodology outside the prior candidate screen.")
    if freshness in ("absent", "stale"):
        reasons.append(f"Series freshness is {freshness} relative to cutoff.")
    if reasons:
        plans = {h: dict(supported=False, reason="Series excluded by readiness checks.") for h in plans}
    supported = [int(h) for h, plan in plans.items() if plan["supported"]]
    annual = [int(h) for h, plan in plans.items() if plan.get("annual_models")]
    if not supported:
        if not reasons:
            reasons.append("Trailing valid history cannot support six origins at any requested horizon.")
        status = "unsuitable"
    else:
        if freshness == "lagged":
            reasons.append("Recent reporting lag. Forecast dates are anchored to the latest observation.")
        if missing:
            reasons.append("Use only the latest complete run after the last gap.")
        if not annual:
            reasons.append("Short history limits the model panel to nonseasonal models.")
        status = "conditionally eligible" if reasons else "eligible"
        if not reasons:
            reasons.append("Current, valid history supports a shared backtest with annual model candidates.")
    return dict(
        identity=dict(zip(IDENTITY, identity)), status=status, reasons=reasons, errors=errors, warnings=warnings,
        first_observation=month_date(first) if months else None, last_observation=month_date(last) if months else None,
        reporting_rows=len(rows), monthly_observations=len(months), valid_monthly_observations=len(good),
        longest_consecutive_valid_months=longest, trailing_consecutive_valid_months=trailing,
        missing_months=missing, duplicate_monthly_keys=duplicates, price_issues=dict(issues),
        malformed_month_rows=malformed_months, post_cutoff_rows=post_cutoff_rows,
        freshness=freshness, months_from_cutoff=age, **flags,
        annual_cycle_history=trailing // rules["annual_period"], annual_model_horizons=annual,
        supported_horizons=supported, horizons=plans,
    )


def prior_identity(record):
    if record["table"] == "memradar_monthly_levels":
        series, currency = record["dimensions"]
        unit = {
            "analytical_price": "median USD per product",
            "median_usd_per_gb_validated": "median USD per GB",
        }[record["measure"]]
        return "memradar_price_index_monthly", series, "MemRadar tracked catalog", "United States", currency, unit
    if record["table"] == "stanford_memory_consumer":
        _, series, method, currency, unit = record["dimensions"]
        if method == "keepa" and record["measure"] == "analytical_price" and unit == "USD/GB":
            return "memory_prices", series, method, "unknown", currency, "USD per GB"
    raise ValueError(f"Unsupported prior candidate definition: {record['table']}")


def reconcile(prior, candidates, expected_count):
    expected = [record for record in prior["series"] if record["status"] == "coverage_candidate" and record["frequency"] == "month"]
    keys = Counter(prior_identity(record) for record in expected)
    audited = {tuple(item["identity"][key] for key in IDENTITY): item for item in candidates}
    errors, matched = [], []
    if len(keys) != expected_count:
        errors.append(f"Expected {expected_count} prior candidate identities, found {len(keys)}.")
    for record in expected:
        identity = prior_identity(record)
        if keys[identity] > 1:
            errors.append(f"Duplicate prior candidate: {identity}.")
            continue
        if identity not in audited:
            errors.append(f"Prior candidate missing from live view: {identity}.")
            continue
        item = audited[identity]
        observed = (item["first_observation"], item["last_observation"], item["monthly_observations"],
                    len(item["missing_months"]), item["longest_consecutive_valid_months"])
        original = (record["first_period"] + "-01", record["last_period"] + "-01", record["distinct_observed_periods"],
                    record["missing_periods"], record["longest_consecutive_periods"])
        matches = observed == original
        if not matches:
            errors.append(f"Historical coverage differs from prior screen: {identity}.")
        matched.append(dict(identity=item["identity"], prior_record=record, coverage_matches=matches))
    for identity in sorted(audited.keys() - keys.keys(), key=str):
        errors.append(f"Unexpected live candidate: {identity}.")
    return matched, errors


def read_view(connection, view, reporting_catalog):
    entry = reporting_catalog["views"][view]
    fields = {column["name"] for column in entry["columns"]}
    if tuple(entry["candidate_key"]) != MONTHLY_KEY or not set(ROW_FIELDS) <= fields:
        raise ValueError(f"Unexpected reporting catalog contract for {view}")
    columns = ", ".join(map(ident, ROW_FIELDS))
    return connection.exec_driver_sql(f"SELECT {columns} FROM {ident(view)}").mappings().all()


def assemble_report(catalog, prior, candidates, parent, version, counts, validation):
    cutoff = date.fromisoformat(catalog["as_of"])
    candidate_groups, parent_groups = grouped_rows(candidates), grouped_rows(parent)
    audits = [
        audit_series(identity, rows, cutoff, catalog)
        for identity, rows in sorted(candidate_groups.items(), key=lambda pair: str(pair[0]))
    ]
    excluded = [
        audit_series(identity, parent_groups[identity], cutoff, catalog, candidate=False)
        for identity in sorted(parent_groups.keys() - candidate_groups.keys(), key=str)
    ]
    reconciliation, errors = reconcile(prior, audits, catalog["expected_candidate_count"])
    if prior["as_of"] != catalog["as_of"]:
        errors.append("Forecast catalog and prior readiness dates differ.")
    if counts != (validation["records"], validation["headline_eligible"]):
        errors.append("Live manifest totals differ from the warehouse validation report.")
    for identity, rows in candidate_groups.items():
        candidate_records = Counter(tuple(row[field] for field in ROW_FIELDS) for row in rows)
        parent_records = Counter(tuple(row[field] for field in ROW_FIELDS) for row in parent_groups.get(identity, []))
        if candidate_records != parent_records:
            errors.append(f"Candidate and parent view rows differ for {identity}.")
    warnings = []
    for item in audits + excluded:
        identity = " / ".join(map(str, item["identity"].values()))
        errors.extend(f"{identity}: {message}" for message in item["errors"])
        warnings.extend(f"{identity}: {message}" for message in item["warnings"])
    return dict(
        phase=catalog["phase"], as_of=cutoff.isoformat(), source="live MySQL", server_version=version,
        warehouse_manifest=dict(source_records=counts[0], headline_eligible_records=counts[1]),
        views={catalog["candidate_view"]: len(candidates), catalog["parent_view"]: len(parent)},
        summary=dict(candidates_audited=len(audits), reconciled=sum(row["coverage_matches"] for row in reconciliation),
                     candidate_status_counts=dict(Counter(row["status"] for row in audits)),
                     parent_only_excluded=len(excluded)),
        series_identity_fields=IDENTITY, reconciliation=reconciliation, candidates=audits,
        parent_only_series=excluded, errors=errors, warnings=warnings,
        history_policy=catalog["history_policy"], backtesting=catalog["backtesting"],
        models=catalog["models"], metrics=catalog["metrics"], diagnostics_policy=catalog["diagnostics"],
        limitations=[
            "The audit measures reporting-view month labels and values as of the historical cutoff. It does not establish release dates or point-in-time vintages, so retrospective folds may retain revision or reporting-delay bias.",
            "MemRadar medians reflect its changing tracked product catalog. Keepa monthly averages retain an unknown market and reflect its sampled products. Conclusions apply to each source series and measure.",
            "Outlier flags use robust scores on contiguous monthly log changes with a minimum deviation from the median change. Potential breaks use log-price medians from adjacent six-month windows. Flags are exploratory, can reflect market moves or catalog changes, and require review. Flagged shift dates are approximate. The break screen has limited sensitivity near series endpoints.",
            "Annual eligibility measures history and evaluation support. Evidence for repeatable annual patterns and model accuracy requires future validation.",
            "Missing months count gaps between first and last observed months. Freshness measures the separate distance from the last observation to the cutoff month.",
        ],
    )


def render_markdown(report):
    summary = report["summary"]
    lines = [
        "# Phase 11.1 Forecast Readiness Audit",
        "",
        f"Historical cutoff **{report['as_of']}**. Source **{report['source']} {report['server_version']}**.",
        f"The live manifest records {report['warehouse_manifest']['source_records']:,} committed source records and "
        f"{report['warehouse_manifest']['headline_eligible_records']:,} headline-eligible records.",
        f"Audited **{summary['candidates_audited']}** candidates. Matched prior identities and coverage for "
        f"**{summary['reconciled']}**. Excluded **{summary['parent_only_excluded']}** additional historical series.",
        "",
        "## Coverage and eligibility",
        "",
        "Dates are reporting month starts. Origin counts are shown alongside supported horizons.",
        "",
        "| Dataset | Series | Methodology | Market | Currency | Unit | First | Last | Months | Longest / trailing valid | Missing | Freshness | Status | Horizons (origins) | Annual horizons |",
        "|---|---|---|---|---|---|---|---|---:|---:|---:|---|---|---|---|",
    ]
    all_series = report["candidates"] + report["parent_only_series"]
    for item in all_series:
        horizons = ", ".join(f"{h} ({item['horizons'][str(h)]['origin_count']})" for h in item["supported_horizons"])
        annual = ", ".join(map(str, item["annual_model_horizons"]))
        cells = [
            *item["identity"].values(), item["first_observation"], item["last_observation"], item["monthly_observations"],
            f"{item['longest_consecutive_valid_months']} / {item['trailing_consecutive_valid_months']}",
            len(item["missing_months"]), f"{item['freshness']} ({item['months_from_cutoff']} mo)",
            item["status"], horizons or "None", annual or "None",
        ]
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |")
    lines.extend(["", "## Classification reasons", ""])
    by_reason = defaultdict(list)
    for item in all_series:
        by_reason[tuple(item["reasons"])].append(f"{item['identity']['series_id']} ({item['identity']['measurement_unit']})")
    for reasons, names in by_reason.items():
        lines.append(f"- {', '.join(names)}. {' '.join(reasons)}")
    lines.extend(["", "## Validation", ""])
    for name, rows in report["views"].items():
        lines.append(f"- `{name}` returned {rows:,} monthly reporting rows.")
    price_total = sum(sum(item["price_issues"].values()) for item in all_series)
    duplicate_total = sum(len(item["duplicate_monthly_keys"]) for item in all_series)
    lines.append(f"- Across both scopes there were {price_total} invalid price rows and {duplicate_total} duplicate monthly keys.")
    for item in all_series:
        issues = item["price_issues"]
        if item["duplicate_monthly_keys"] or any(issues.values()):
            label = " / ".join(item["identity"].values())
            lines.append(f"- {label}. Price issues {issues}. Duplicate keys {item['duplicate_monthly_keys']}.")
    lines.extend([
        f"- **{len(report['errors'])} errors and {len(report['warnings'])} series warnings.**",
        *[f"- Error. {message}" for message in report["errors"]],
        *[f"- Warning. {message}" for message in report["warnings"]],
        "",
        "## Backtesting and model comparison",
        "",
        *[f"- {value}" for value in report["backtesting"].values()],
        "- Minimum base training is " + ", ".join(
            f"{minimum} months for {h}-month forecasts"
            for h, minimum in report["history_policy"]["minimum_training_by_horizon"].items()
        ) + ".",
        "- Model-specific minimum training in months. " + ", ".join(
            f"{name} ({model['minimum_training_months']})" for name, model in report["models"].items()
        ) + ".",
        *[f"- {name}. {model['specification']}" for name, model in report["models"].items() if "specification" in model],
        "- The JSON report records the first and last included origin, the first and last target, "
        "and the frozen model list for each supported series and horizon.",
        "",
        "## Evaluation metrics",
        "",
        *[f"- **{metric}**. {description}" for metric, description in report["metrics"].items()],
        "",
        "## Limitations",
        "",
        *[f"- {limitation}" for limitation in report["limitations"]],
        "",
    ])
    return "\n".join(lines)


def run(root=ROOT):
    catalog = load_json(root / "config/forecasting_catalog.json")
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
    report = assemble_report(catalog, prior, candidates, parent, version, counts, validation)
    output = root / "reports/forecasting"
    write_json(output / "forecast_readiness.json", report)
    atomic_output(output / "forecast_readiness.md", lambda stream: stream.write(render_markdown(report)))
    print(f"{report['summary']['candidates_audited']} candidates audited. "
          f"{len(report['errors'])} errors and {len(report['warnings'])} warnings.")
    return int(bool(report["errors"]))


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except ValueError as exc:
        raise SystemExit(f"Forecast readiness audit failed. {exc}") from None
    except Exception as exc:
        raise SystemExit(f"Forecast readiness audit failed. {safe_error(exc)}") from None
