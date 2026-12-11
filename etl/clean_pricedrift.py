"""Profile duplicate candidates and stage all seven PriceDrift exports for analysis."""
import csv
from collections import Counter
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from time import perf_counter

if __package__:
    from .core.records import duplicate_groups, lineage, parse_date, positive_decimal, reconcile, within_window, write_csv, write_json
    from .validate_registry import fingerprint, load_registry
else:
    from core.records import duplicate_groups, lineage, parse_date, positive_decimal, reconcile, within_window, write_csv, write_json
    from validate_registry import fingerprint, load_registry


ROOT = Path(__file__).resolve().parents[1]
SEGMENTS = {
    "cpu_intel": ("CPU", "Intel CPU", "not_applicable"),
    "cpu_amd": ("CPU", "AMD CPU", "not_applicable"),
    "gpu_nvidia": ("GPU", "NVIDIA GPU", "GPU VRAM"),
    "gpu_amd": ("GPU", "AMD GPU", "GPU VRAM"),
    "ram_ddr4": ("RAM", "DDR4", "RAM capacity"),
    "ram_ddr5": ("RAM", "DDR5", "RAM capacity"),
    "storage_ssd": ("SSD", "SSD", "SSD capacity"),
}
FORMATS = [(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "%Y-%m-%d"), (r"[0-9]{2}-[0-9]{2}-[0-9]{4}", "%d-%m-%Y")]
FIELDS = """record_id dataset_id source_row_number source_fingerprint observation_date category segment
product_id product_name brand retailer market currency condition capacity_gb capacity_basis price price_per_gb
availability source_availability source_counted source_url in_analytical_window headline_eligible
disposition quality_status quality_flags""".split()


def normalize_label(value):
    return " ".join(value.split())


def transform(raw, entry, digest, row_number, window):
    dataset = entry["dataset_id"]
    category, segment, basis = SEGMENTS[dataset]
    day, date_error = parse_date(raw["observed_at"], FORMATS)
    price, price_error = positive_decimal(raw["price_aud"])
    capacity, capacity_error = (None, None) if category == "CPU" else positive_decimal(raw["capacity_gb"])
    counted = raw["counted"].strip().casefold()
    flags = set()
    for field, error in (("date", date_error), ("price", price_error), ("capacity", capacity_error)):
        if error:
            flags.add(f"{error}_{field}")
    if counted != "yes":
        flags.add("source_counted_no" if counted == "no" else "unknown_source_counted")
    inside = within_window(day, window)
    if day and not inside:
        flags.add("outside_window")
    availability = {"instock": "in_stock", "outofstock": "out_of_stock"}.get(
        raw["availability"].strip().casefold(), "unknown")
    if availability == "unknown":
        flags.add("unknown_availability")
    row = dict(lineage(dataset, digest, row_number), observation_date=day.isoformat() if day else "",
               category=category, segment=segment, product_id=raw["product_id"], product_name=raw["product"],
               brand=normalize_label(raw["brand"]), retailer=normalize_label(raw["retailer"]),
               market=entry["market"], currency=entry["currency"], condition=normalize_label(raw["condition"]).lower(),
               capacity_gb=capacity, capacity_basis=basis, price=price,
               price_per_gb=round(price / capacity, 8) if price is not None and capacity is not None else None,
               availability=availability, source_availability=raw["availability"], source_counted=raw["counted"],
               source_url=raw["source_url"], in_analytical_window=inside)
    return row, flags


def process_source(path, entry, digest, window):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != entry["expected_columns"]:
            raise ValueError(f"{path}: unexpected header")
        raw = list(reader)
    if any(None in row or None in row.values() for row in raw):
        raise ValueError(f"{path}: record width differs from header")
    transformed = [transform(row, entry, digest, i, window) for i, row in enumerate(raw, 1)]
    keys = entry["candidate_business_keys"]
    aliases = {"observed_at": "observation_date"}
    def key(item):
        return tuple(str(item[0][aliases.get(k, k)]).strip().casefold()
                     if k in ("retailer", "condition") else str(item[0][aliases.get(k, k)]).strip()
                     for k in keys)

    exact, repeated = duplicate_groups(list(range(len(raw))),
        lambda i: key(transformed[i]), lambda i: tuple(raw[i].items()))
    changed_fields, patterns, unresolved = Counter(), Counter(), set()
    examples = []
    for indices in repeated.values():
        differences = [k for k in raw[indices[0]] if len({raw[i][k] for i in indices}) > 1]
        if "observed_at" in differences:
            differences.remove("observed_at")  # Already equal after strict date parsing.
        if not differences:
            continue
        changed_fields.update(differences)
        patterns[", ".join(differences)] += 1
        unresolved.update(indices)
        if len(examples) < 3:
            examples.append(dict(source_rows=[i+1 for i in indices], differing_fields=differences))
    dispositions, flags_summary = Counter(), Counter()
    for i, (row, flags) in enumerate(transformed):
        if not all(key((row, flags))):
            flags.add("incomplete_business_key")
        if i in unresolved:
            flags.add("unresolved_business_key_conflict")
        if i in exact:
            flags.add("exact_repeat")
        if not row["observation_date"] or row["price"] is None or "incomplete_business_key" in flags:
            disposition = "invalid_required_field"
        elif i in unresolved:
            disposition = "unresolved_conflict"
        elif i in exact:
            disposition = "exact_repeat"
        else:
            disposition = "cleaned"
        row.update(disposition=disposition, headline_eligible=(disposition == "cleaned"
            and row["in_analytical_window"] and row["source_counted"].strip().casefold() == "yes"),
            quality_status="quarantined" if disposition != "cleaned" else "flagged" if flags else "valid",
            quality_flags="|".join(sorted(flags)))
        dispositions[disposition] += 1
        flags_summary.update(flags)
    reconcile(len(raw), dispositions)
    rows = [row for row, _ in transformed]
    return rows, dict(raw_records=len(raw), dispositions=dispositions, quality_flags=flags_summary,
                      source_counted=Counter(r["counted"] for r in raw),
                      exact_repeat_occurrences=len(exact),
                      repeated_business_key_occurrences=sum(len(g)-1 for g in repeated.values()),
                      conflicting_keys=sum(patterns.values()), conflicting_rows=len(unresolved),
                      conflict_fields=changed_fields, conflict_patterns=patterns, conflict_examples=examples,
                      out_of_window=flags_summary["outside_window"], headline_eligible=sum(r["headline_eligible"] for r in rows))


def run(root=ROOT):
    start = perf_counter()
    registry = root / "config/dataset_registry.json"
    entries = {r["dataset_id"]: r for r in load_registry(registry) if r["dataset_id"] in SEGMENTS}
    if entries.keys() != SEGMENTS.keys():
        raise ValueError("Expected all seven PriceDrift registry entries")
    window = tuple(map(date.fromisoformat, json.loads(registry.read_text())["analytical_window"]))
    details, all_rows = {}, []
    for name, entry in entries.items():
        path = root / entry["relative_file_path"]
        digest = fingerprint(path)
        if (entry["market"], entry["currency"]) != ("Australia", "AUD"):
            raise ValueError(f"{name}: expected Australia and AUD")
        rows, detail = process_source(path, entry, digest, window)
        details[name] = dict(detail, source_file=entry["relative_file_path"], sha256=digest)
        all_rows.extend(rows)
    cleaned = [r for r in all_rows if r["disposition"] == "cleaned"]
    held = [r for r in all_rows if r["disposition"] != "cleaned"]
    eligible = [r for r in all_rows if r["headline_eligible"]]
    total = sum(d["raw_records"] for d in details.values())
    reconcile(total, {"cleaned":len(cleaned), "quarantined":len(held)})
    checks = dict(
        seven_sources=len(details) == 7,
        output_counts_reconciled=total == len(all_rows) == len(cleaned)+len(held),
        unique_record_ids=len({r["record_id"] for r in all_rows}) == total,
        deterministic_record_ids=all(lineage(r["dataset_id"],r["source_fingerprint"],r["source_row_number"])["record_id"] == r["record_id"] for r in all_rows),
        eligible_in_window=all(r["in_analytical_window"] for r in eligible),
        eligible_counted_yes=all(r["source_counted"].strip().casefold() == "yes" for r in eligible),
        eligible_free_of_unresolved_conflicts=all("unresolved_business_key_conflict" not in r["quality_flags"].split("|") for r in eligible),
        eligible_positive_finite_price=all(r["price"] is not None and r["price"].is_finite() and r["price"] > 0 for r in eligible),
        currency_and_market={(r["currency"],r["market"]) for r in all_rows} == {("AUD","Australia")},
        raw_fingerprints_unchanged=all(fingerprint(root/d["source_file"]) == d["sha256"] for d in details.values()),
    )
    if not all(checks.values()):
        raise ValueError(f"ETL validation failed: {checks}")
    categories = {}
    for name in sorted({r["category"] for r in all_rows}):
        categories[name] = dict(raw=sum(r["category"] == name for r in all_rows),
            cleaned=sum(r["category"] == name for r in cleaned), quarantined=sum(r["category"] == name for r in held),
            headline_eligible=sum(r["category"] == name for r in eligible))
    paths = {"cleaned":"data/processed/staging/pricedrift_cleaned.csv",
             "quarantined":"data/processed/quarantine/pricedrift_quarantine.csv"}
    write_csv(root/paths["cleaned"], FIELDS, cleaned)
    write_csv(root/paths["quarantined"], FIELDS, held)
    sums = {k: sum(d[k] for d in details.values()) for k in (
        "exact_repeat_occurrences","repeated_business_key_occurrences","conflicting_keys","conflicting_rows","out_of_window")}
    report = dict(window=[d.isoformat() for d in window], raw_records=total, cleaned_records=len(cleaned),
                  quarantined_records=len(held), headline_eligible=len(eligible), **sums,
                  categories=categories, datasets=details, validation=checks,
                  outputs={k:dict(path=p, sha256=fingerprint(root/p)) for k,p in paths.items()},
                  rules=dict(source_row_number="One-based data record excluding header. Row number and source fingerprint recover original fields.",
                    classification_order=["invalid_required_field","unresolved_conflict","exact_repeat","cleaned"],
                    conflicts="Compare registry keys within each export using normalized dates, retailer and condition. Differences may reflect distinct observations, but evidence is insufficient to select a winner. All group members are quarantined.",
                    eligibility="Staging, in window, and source counted=yes. Unknown stock is preserved and is not assumed to be in stock.",
                    precision="Prices are parsed as Decimal. AUD per GB is rounded to eight decimal places."),
                  execution_seconds=round(perf_counter()-start,3))
    write_json(root/"reports/etl/pricedrift_etl_report.json", report)
    print(f"PriceDrift: {total} raw, {len(cleaned)} cleaned, {len(held)} quarantined, {len(eligible)} headline eligible")
    return report


if __name__ == "__main__":
    run()
