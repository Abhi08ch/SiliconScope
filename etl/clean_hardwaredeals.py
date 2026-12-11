"""Clean historical HardwareDeals GPU listings one snapshot at a time."""
from collections import Counter
from decimal import Decimal
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
from time import perf_counter

if __package__:
    from .core import archive as io
    from .core.records import duplicate_groups, reconcile, within_window, write_json
else:
    from core import archive as io
    from core.records import duplicate_groups, reconcile, within_window, write_json

ROOT = Path(__file__).resolve().parents[1]
DATASET = "gpu_deals_main"
FIELDS = io.COMMON + """title link brand chipset source market currency condition source_condition
vram_gb source_vram_gb price source_price reported_price_per_gb source_price_per_gb calculated_price_per_gb
price_type""".split()
SPECS = {
    "cleaned": ("data/processed/staging/hardwaredeals_cleaned.csv", FIELDS),
    "quarantine": ("data/processed/quarantine/hardwaredeals_quarantine.csv", FIELDS),
}


def condition_label(value):
    label = re.sub(r"[\s_-]+", " ", io.as_text(value).lower().strip())
    if label in {"open box", "openbox"}:
        return "open_box"
    if label == "gebraucht":
        return "used"
    if "refurbished" in label:
        return "refurbished"
    return label if label in {"new", "used"} else "unknown"


def clean_snapshot(rows, member, day, digest, window, stats):
    """Keep one copy of an exact row and quarantine all distinct versions of a conflicting key."""
    def signature(row):
        return json.dumps(row, sort_keys=True, separators=(",", ":"))

    def listing_key(row):
        return (io.as_text(row.get("link")).strip(), io.as_text(row.get("condition")).strip().casefold())

    repeats, groups = duplicate_groups(rows, listing_key, signature)
    conflicts = [group for group in groups.values() if sum(i not in repeats for i in group) > 1]
    conflict_rows = {i for group in conflicts for i in group}
    stats["conflicting_keys"] += len(conflicts)
    stats["repeated_business_key_occurrences"] += sum(len(g)-1 for g in groups.values())
    inside = within_window(day, window)
    for i, raw in enumerate(rows):
        title = io.as_text(raw.get("title"))
        flags = set()
        if re.search(r"\bbundle\b|\bset of\b|\blot of\b", title, re.I):
            flags.add("possible_bundle")
        if re.search(r"\b(backplate|waterblock|water block|cooler only|box only|heatsink)\b", title, re.I):
            flags.add("possible_accessory")
        if not title.strip() or not raw.get("chipset") or re.search(r"\b(for parts|not working|read description|compatible with|want to buy)\b", title, re.I):
            flags.add("ambiguous_title")
        price, price_error = io.positive(raw.get("price"))
        vram, vram_error = io.positive(raw.get("vram_gb"))
        reported, rate_error = io.positive(raw.get("$/gb"))
        for field, error in (("price", price_error), ("vram", vram_error), ("reported_rate", rate_error)):
            if error:
                flags.add(f"{error}_{field}")
        calculated = price / vram if price is not None and vram is not None else None
        if calculated and reported and abs(reported/calculated-1) > Decimal("0.01"):
            flags.add("reported_rate_discrepancy")
        source_condition = io.as_text(raw.get("condition"))
        if any(term in source_condition.casefold() for term in ("ricambio", "ersatzteil", "non fonctionnelles")):
            flags.add("parts_only_condition")
        condition = condition_label(source_condition)
        if condition == "unknown":
            flags.add("unknown_condition")
        currency = io.as_text(raw.get("currency"))
        if not all(listing_key(raw)):
            flags.add("incomplete_key")
        if not re.fullmatch(r"[A-Z]{3}", currency):
            flags.add("unverified_currency")
        if i in conflict_rows:
            flags.add("unresolved_conflict")
        if not inside:
            flags.add("outside_window")
        stats["flags"].update(flags)
        stats["raw_conditions"][io.as_text(raw.get("condition"))] += 1
        if i in repeats:
            stats["dispositions"]["exact_repeat_removed"] += 1
            continue
        if i in conflict_rows:
            disposition = "unresolved_conflict"
        elif price is None:
            disposition = "invalid_price"
        else:
            disposition = "cleaned"
        eligible = disposition == "cleaned" and not flags.intersection({
            "possible_bundle","possible_accessory","ambiguous_title","unknown_condition","parts_only_condition",
            "incomplete_key","unverified_currency","outside_window"})
        stats["dispositions"][disposition] += 1
        stats["headline_eligible"] += eligible
        if eligible:
            assert inside and price and price.is_finite() and price > 0
        yield dict(io.archive_lineage(DATASET,digest,member,i+1), observation_date=str(day),
                   in_analytical_window=inside, headline_eligible=eligible, disposition=disposition,
                   quality_flags="|".join(sorted(flags)), title=title, link=raw.get("link"),
                   brand=raw.get("brand"), chipset=raw.get("chipset"), source=raw.get("source"),
                   market="unknown", currency=currency, condition=condition, source_condition=raw.get("condition"),
                   vram_gb=vram, source_vram_gb=raw.get("vram_gb"), price=price, source_price=raw.get("price"),
                   reported_price_per_gb=reported, source_price_per_gb=raw.get("$/gb"),
                   calculated_price_per_gb=round(calculated,8) if calculated is not None else None,
                   price_type="marketplace asking price")


def counters():
    return dict(dispositions=Counter(), flags=Counter(), raw_conditions=Counter(),
                conflicting_keys=0, repeated_business_key_occurrences=0, headline_eligible=0)


def run(root=ROOT):
    start = perf_counter()
    entry, window, path, digest = io.registry_source(root, DATASET)
    stats, snapshots = counters(), {}
    with io.members(path) as (archive, names), io.staged_csvs(root, SPECS) as writers:
        for member in sorted(names):
            if not fnmatchcase(member, entry["expected_structure"]["snapshot_pattern"]):
                continue
            day = io.parsed_date(Path(member).stem.removeprefix("GPU-"))
            if not day or str(day) in snapshots:
                raise ValueError(f"Invalid or overlapping historical snapshot {member}")
            with archive.open(member) as stream:
                rows = json.load(stream)
            if not isinstance(rows,list) or not all(isinstance(row,dict) for row in rows):
                raise ValueError(f"Invalid listings in {member}")
            snapshots[str(day)] = len(rows)
            for row in clean_snapshot(rows,member,day,digest,window,stats):
                target = "cleaned" if row["disposition"] == "cleaned" else "quarantine"
                writers[target].writerow(row)
        if not snapshots:
            raise ValueError("No historical snapshots found")
        reconcile(sum(snapshots.values()), stats["dispositions"])
        if io.fingerprint(path) != digest:
            raise ValueError("Raw archive changed during ETL")
    report = dict(stats, source_file=entry["relative_file_path"], source_fingerprint=digest,
                  physical_archive_members=len(names), historical_snapshots=len(snapshots),
                  raw_listing_observations=sum(snapshots.values()), snapshots=snapshots,
                  excluded_current_members=sum(n.endswith("/current-gpu-deals.json") for n in names),
                  cleaned_records=stats["dispositions"]["cleaned"],
                  quarantined_records=sum(v for k,v in stats["dispositions"].items() if k not in ("cleaned","exact_repeat_removed")),
                  window=list(map(str,window)), validation=dict(reconciled=True, unchanged_archive=True,
                  lineage="Unique member names and one-based positions; SHA-256 identity includes archive fingerprint.",
                  eligible_positive_finite_and_in_window=True), outputs=io.output_hashes(root,SPECS),
                  methodology="Asking prices in listing currency. Reported and calculated rates are per GB of listed VRAM. No seller geography inferred.",
                  execution_seconds=round(perf_counter()-start,3))
    write_json(root/"reports/etl/hardwaredeals_etl_report.json",report)
    return report


if __name__ == "__main__":
    result = run()
    print({k:result[k] for k in ("historical_snapshots","raw_listing_observations","dispositions","headline_eligible","execution_seconds")})
