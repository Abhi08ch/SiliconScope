"""Build the Phase 3.1 consumer memory-price CSV and its source-row audit."""

import json
import math
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
RAW_PATH = ROOT / "data" / "raw" / "memory-prices.csv"
CLEAN_PATH = ROOT / "data" / "processed" / "memory_prices_cleaned.csv"
REPORT_PATH = ROOT / "reports" / "memory_cleaning_report.json"
START = pd.Timestamp("2021-01-01")
END = pd.Timestamp("2026-11-30")
DATE_FORMAT = "%d-%m-%Y"

TEXT_COLUMNS = (
    "date", "category", "series", "metric", "unit", "source",
    "representative", "notes", "generation",
)
NUMERIC_COLUMNS = ("value", "n_samples", "capacity_gb", "unit_price_usd")
CATEGORY_MAPPINGS = {
    "DRAM": {
        "hardware_category": "RAM",
        "series": [
            "McCallum DRAM (historical)", "DRAM cheapest (Keepa)",
            "DDR3 (Keepa)", "DDR4 (Keepa)", "DDR5 (Keepa)",
        ],
    },
    "NAND": {
        "hardware_category": "SSD",
        "series": ["NAND cheapest (Keepa)", "NAND SSD (anchor)"],
    },
    "HDD": {
        "hardware_category": "HDD",
        "series": ["McCallum HDD (historical)", "HDD cheapest (Keepa)"],
    },
    "HBM": {
        "hardware_category": None,
        "series": [
            "HBM $/GB", "HBM $/TBps", "HBM cost share", "HBM spend",
            "Auxiliary cost share", "Auxiliary spend", "Logic cost share",
            "Logic spend", "Packaging cost share", "Packaging spend",
        ],
    },
}
PRICE_METRIC = "usd_per_gb"
PRICE_UNIT = "USD/GB"
SERIES_KEY = ["hardware_category", "series", "source", "metric", "unit"]
OBSERVATION_KEY = ["observation_date", *SERIES_KEY]
PRICE_RATIO_TOLERANCE = 0.05


def normalize_source(raw):
    """Normalize whitespace only and treat empty or whitespace-only fields as missing."""
    data = raw.copy()
    for column in TEXT_COLUMNS:
        data[column] = data[column].str.replace(r"\s+", " ", regex=True).str.strip()
    for column in NUMERIC_COLUMNS:
        data[column] = data[column].str.strip()
    return data.mask(data.eq(""))


def parse_observation_dates(values):
    """Require the source's two-digit day and month and a valid calendar date."""
    matches_format = values.str.fullmatch(r"[0-9]{2}-[0-9]{2}-[0-9]{4}", na=False)
    return pd.to_datetime(values.where(matches_format), format=DATE_FORMAT, errors="coerce")


def validate_numeric_fields(data, prices_per_gb):
    """Parse numbers and return row flags separately from valid values."""
    numbers = {}
    flags = {}
    for column in NUMERIC_COLUMNS:
        source = data[column]
        parsed = pd.to_numeric(source, errors="coerce")
        finite = parsed.notna() & ~parsed.isin([math.inf, -math.inf])
        flags[f"{column}_non_numeric_or_non_finite"] = source.notna() & ~finite
        positive_required = prices_per_gb if column == "value" else True
        flags[f"{column}_nonpositive"] = finite & parsed.le(0) & positive_required
        valid = finite & ~flags[f"{column}_nonpositive"]
        if column == "n_samples":
            fractional = finite & parsed.mod(1).ne(0)
            flags["n_samples_fractional"] = fractional
            valid &= ~fractional
        numbers[column] = parsed.where(valid)

    flags["value_missing"] = data["value"].isna()
    share = data["metric"].eq("percent_share").fillna(False)
    flags["percent_share_outside_0_to_100"] = share & ~numbers["value"].between(0, 100) & numbers["value"].notna()
    ratio = numbers["unit_price_usd"] / numbers["capacity_gb"] / numbers["value"].where(prices_per_gb)
    flags["price_capacity_ratio_discrepancy"] = ratio.sub(1).abs().gt(PRICE_RATIO_TOLERANCE)
    return pd.DataFrame(numbers), pd.DataFrame(flags)


def classify_records(data, dates, price_pair, primary_price_valid):
    """Assign one disposition per row in the order reported in the audit."""
    category = data["category"].map({
        label: mapping["hardware_category"] for label, mapping in CATEGORY_MAPPINGS.items()
    })
    allowed_pairs = {
        (label, series)
        for label, mapping in CATEGORY_MAPPINGS.items()
        if mapping["hardware_category"] is not None
        for series in mapping["series"]
    }
    allowed = pd.Series(
        [(label, series) in allowed_pairs for label, series in zip(data["category"], data["series"])],
        index=data.index,
    )
    reasons = {
        "invalid_date": dates.isna(),
        "non_price_measurement": data["metric"].eq("percent_share"),
        "hbm_outside_consumer_scope": data["category"].eq("HBM"),
        "unmapped_category_or_series": ~allowed,
        "unsupported_metric_or_unit": ~price_pair,
        "before_window": dates.lt(START),
        "after_window": dates.gt(END),
        "missing_series_source": data["source"].isna(),
        "invalid_or_missing_primary_price": ~primary_price_valid,
    }
    disposition = pd.Series("retained", index=data.index)
    for reason, matches in reasons.items():
        disposition.loc[disposition.eq("retained") & matches.fillna(False)] = reason
    counts = disposition.value_counts()
    return category, disposition, {reason: int(counts.get(reason, 0)) for reason in reasons}


def duplicate_check(frame, key):
    """Report all key collisions without removing any observation."""
    repeated = frame.duplicated(key, keep=False)
    duplicate_rows = frame.loc[repeated]
    return {
        "key": key,
        "groups": int(len(duplicate_rows.drop_duplicates(key))),
        "rows_in_groups": int(repeated.sum()),
        "repeat_occurrences": int(frame.duplicated(key).sum()),
        "source_row_numbers": duplicate_rows.index.tolist(),
    }


def date_coverage(data, keys):
    """Summarize observed dates and months without filling calendar gaps."""
    records = []
    for key, group in data.groupby(keys, sort=True, dropna=False):
        labels = (key,) if len(keys) == 1 else key
        dates = group["observation_date"]
        first = dates.min()
        last = dates.max()
        observed = dates.dt.to_period("M").nunique()
        span = (last.year - first.year) * 12 + last.month - first.month + 1
        records.append({
            **dict(zip(keys, labels)),
            "rows": len(group),
            "first_date": first.date().isoformat(),
            "last_date": last.date().isoformat(),
            "distinct_dates": int(dates.nunique()),
            "observed_months": int(observed),
            "unobserved_months_between_first_and_last": int(span - observed),
        })
    return records


def clean_memory(raw):
    """Return eligible rows and a reconciled audit keyed by raw CSV record number."""
    raw = raw.set_axis(pd.RangeIndex(1, len(raw) + 1, name="source_row_number"))
    data = normalize_source(raw)
    dates = parse_observation_dates(data["date"])
    price_pair = (data["metric"].eq(PRICE_METRIC) & data["unit"].eq(PRICE_UNIT)).fillna(False)
    numbers, flags = validate_numeric_fields(data, price_pair)
    category, disposition, exclusions = classify_records(data, dates, price_pair, numbers["value"].notna())
    retained = disposition.eq("retained")
    cleaned = data.loc[retained].copy()
    cleaned[list(NUMERIC_COLUMNS)] = numbers.loc[retained, list(NUMERIC_COLUMNS)]
    cleaned["hardware_category"] = category.loc[retained]
    cleaned["observation_date"] = dates.loc[retained]
    cleaned["year"] = cleaned["observation_date"].dt.year
    cleaned["month"] = cleaned["observation_date"].dt.month
    cleaned["year_month"] = cleaned["observation_date"].dt.strftime("%Y-%m")
    cleaned["currency"] = "USD"  # Eligibility requires the explicit USD/GB metric/unit pair.
    cleaned["price_per_gb_usd"] = numbers.loc[retained, "value"]

    audit = []
    for row_number, status in disposition.items():
        row_flags = flags.columns[flags.loc[row_number]].tolist()
        entry = {"source_row_number": row_number, "disposition": status}
        if row_flags:
            entry["numeric_flags"] = row_flags
        audit.append(entry)

    report = {
        "source_file": "data/raw/memory-prices.csv",
        "source_row_number_definition": "One-based CSV data record number, excluding the column header.",
        "window": {"start": START.date().isoformat(), "end": END.date().isoformat(), "inclusive": True},
        "source_date_format": "DD-MM-YYYY",
        "original_row_count": len(raw),
        "final_row_count": len(cleaned),
        "exclusion_precedence": list(exclusions),
        "exclusions_by_reason": exclusions,
        "excluded_rows_by_reason_and_metric": [
            {"reason": reason, "metric": metric if pd.notna(metric) else None, "rows": int(count)}
            for (reason, metric), count in pd.DataFrame({
                "reason": disposition, "metric": data["metric"],
            }).loc[~retained].value_counts(dropna=False).items()
        ],
        "invalid_dates": [
            {"source_row_number": row_number, "original_date": raw.at[row_number, "date"]}
            for row_number in dates.index[dates.isna()]
        ],
        "missing_values_before": data.isna().sum().to_dict(),
        "missing_values_after": cleaned.isna().sum().to_dict(),
        "category_mappings": CATEGORY_MAPPINGS,
        "eligible_metric_and_unit": {"metric": PRICE_METRIC, "unit": PRICE_UNIT, "currency": "USD"},
        "duplicate_checks": {
            "raw_exact_rows": duplicate_check(raw, list(raw.columns)),
            "analytical_business_key": duplicate_check(cleaned, OBSERVATION_KEY),
        },
        "date_coverage": {
            "by_category": date_coverage(cleaned, ["hardware_category"]),
            "by_series": date_coverage(cleaned, SERIES_KEY),
        },
        "validation_results": {
            "all_source_records_accounted_for": len(raw) == len(cleaned) + sum(exclusions.values()) == len(audit),
            "all_retained_dates_in_window": bool(cleaned["observation_date"].between(START, END).all()),
            "all_retained_prices_positive_and_finite": bool(cleaned["price_per_gb_usd"].gt(0).all() and cleaned["price_per_gb_usd"].map(math.isfinite).all()),
            "all_retained_prices_explicitly_usd_per_gb": bool(price_pair.loc[retained].all()),
            "price_capacity_ratio_relative_tolerance": PRICE_RATIO_TOLERANCE,
            "price_capacity_ratio_rule": "Flag when abs((unit_price_usd / capacity_gb) / value - 1) exceeds the tolerance. Compare only when the USD/GB metric and all three numbers are valid. Keep the reported primary price.",
            "numeric_flag_counts": {
                name: {"all_source_rows": int(mask.sum()), "retained_rows": int(mask.loc[retained].sum())}
                for name, mask in flags.items()
            },
            "optional_invalid_value_policy": "Set invalid optional numerics to missing and flag their source records. Leave original missing values missing.",
            "text_whitespace_changes": {
                column: int(raw[column].ne(data[column].fillna("")).sum())
                for column in TEXT_COLUMNS
            },
        },
        "source_row_audit": audit,
    }
    return cleaned, report


def main():
    raw = pd.read_csv(RAW_PATH, dtype=str, keep_default_na=False, skip_blank_lines=False)
    cleaned, report = clean_memory(raw)
    # Render both artifacts before writing so serialization errors leave previous outputs intact.
    report_text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    csv_text = cleaned.to_csv(date_format="%Y-%m-%d", lineterminator="\n")
    CLEAN_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CLEAN_PATH.write_text(csv_text, encoding="utf-8")
    REPORT_PATH.write_text(report_text, encoding="utf-8")
    print(f"Retained {len(cleaned)} of {len(raw)} source records.")
    print(CLEAN_PATH)
    print(REPORT_PATH)


if __name__ == "__main__":
    main()
