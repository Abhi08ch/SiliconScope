"""Stage Pricify weekly releases, nested daily lows, launch references and indices."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import csv
import io as streams
import json
from pathlib import Path
from time import perf_counter

if __package__:
    from .core import archive as io
    from .core.records import reconcile, within_window, write_json
    from .profilers.sources import historical_week
else:
    from core import archive as io
    from core.records import reconcile, within_window, write_json
    from profilers.sources import historical_week

ROOT = Path(__file__).resolve().parents[1]
DATASET = "pc_hardware_prices_main"
CATEGORY = dict(cpu="CPU", gpu="GPU", ram="RAM", ecc="RAM", ssd="SSD", hdd="HDD")
PRICES = "week_low week_high week_open week_close typical_price_end prev_week_close".split()
COUNTS = "days_in_stock retailers_in_stock_end shops_in_stock_end retailers_in_stock shops_in_stock measured".split()
PRODUCT = "site week week_start week_end market currency category source_category product_id name maker model part_number product_url price_type".split()
SCHEMAS = {
    "weekly": PRODUCT + PRICES + ["change_vs_prev_week_pct",*COUNTS[:3],"lowest_store_end"],
    "daily": PRODUCT + ["price","retailer",*COUNTS[3:5]],
    "launch_reference": PRODUCT + ["launch_price"],
    "indices": ["market","currency","index","name","unit","chained_value","level","measured","price_type"],
}
SPECS = {k:(f"data/processed/staging/pricify_{k}.csv",io.COMMON+v) for k,v in SCHEMAS.items()}
SPECS["quarantine"] = ("data/processed/quarantine/pricify_quarantine.csv",
                       list(dict.fromkeys(io.COMMON+["table","source_record_json"]+[f for cols in SCHEMAS.values() for f in cols])))


def numeric_fields(raw, fields, flags, *, mode="positive"):
    values = {}
    for field in fields:
        value = raw.get(field)
        if mode == "positive":
            parsed, error = io.positive(value)
        elif value is None or value == "":
            parsed, error = None, "missing"
        else:
            try:
                parsed = Decimal(str(value))
                error = None if parsed.is_finite() else "nonfinite"
                if not error and mode == "count" and (parsed < 0 or parsed != parsed.to_integral_value()):
                    error = "invalid"
            except InvalidOperation:
                parsed, error = None, "invalid"
        if error:
            flags.add(f"{error}_{field}")
        values[field] = parsed if not error else None
    return values


def observation(dataset_digest, member, position, nested, day, window, **fields):
    return dict(io.archive_lineage(DATASET,dataset_digest,member,position,nested), **fields,
                observation_date=str(day) if day else "", in_analytical_window=within_window(day,window),
                headline_eligible=False)


def expand_release(doc, member, digest, window, counts):
    """Return table records and preserve parent positions on each emitted daily record."""
    start, end = (io.parsed_date(doc[k]) for k in ("from","to"))
    for position, raw in enumerate(doc["products"],1):
        counts["weekly_products"] += 1
        cat = raw.get("category")
        base = dict(site=doc["site"],week=doc["week"],week_start=doc["from"],week_end=doc["to"],
                    market="United States",currency=doc["currency"],category=CATEGORY.get(cat,"out_of_scope"),
                    source_category=cat,product_id=raw.get("product_id"),name=raw.get("name"),maker=raw.get("maker"),
                    model=raw.get("model"),part_number=raw.get("part_number"),product_url=raw.get("url"))
        flags = set()
        prices = numeric_fields(raw,PRICES,flags)
        available = numeric_fields(raw,COUNTS[:3],flags,mode="count")
        change = numeric_fields(raw,["change_vs_prev_week_pct"],flags,mode="signed")
        low, high = prices["week_low"],prices["week_high"]
        if low is not None and high is not None and (low > high or any(
            prices[k] is not None and not low <= prices[k] <= high for k in ("week_open","week_close")
        )):
            flags.add("inconsistent_weekly_range")
        weekly = observation(digest,member,position,"",end,window,**base,**prices,**available,**change,
                             price_type="weekly retail summary",lowest_store_end=raw.get("lowest_store_end"))
        daily_records = raw.get("daily", [])
        if not isinstance(daily_records,list):
            raise ValueError(f"Invalid daily array at {member}:{position}")
        counts["nested_daily_all_categories"] += len(daily_records)
        if cat not in CATEGORY:
            counts[f"out_of_scope_category:{cat}"] += 1
            counts["nested_daily_out_of_scope"] += len(daily_records)
            yield "weekly",weekly,flags,"out_of_scope",raw
            continue
        counts["weekly_in_scope"] += 1
        required = not start or not end or start > end or raw.get("product_id") is None or not doc["currency"]
        broken_range = "inconsistent_weekly_range" in flags
        if required:
            flags.add("invalid_release_or_product_key")
        weekly["headline_eligible"] = bool(not required and not broken_range and weekly["in_analytical_window"]
                                           and prices["week_close"] is not None)
        yield "weekly",weekly,flags,"invalid_key" if required else "inconsistent_range" if broken_range else "cleaned",raw
        if raw.get("launch_price") not in (None,""):
            counts["launch_reference_fields"] += 1
            flags = set()
            value = numeric_fields(raw,["launch_price"],flags)
            row = observation(digest,member,position,"launch",None,window,**base,**value,
                              price_type="launch reference")
            yield "launch_reference",row,flags,"cleaned" if value["launch_price"] is not None else "invalid_price",raw
        for ordinal, daily in enumerate(daily_records,1):
            counts["nested_daily_in_scope"] += 1
            day = io.parsed_date(daily.get("date"))
            flags = set()
            value = numeric_fields(daily,["low"],flags)["low"]
            available = numeric_fields(daily,COUNTS[3:5],flags,mode="count")
            if "missing_low" in flags:
                counts["missing_daily_lows"] += 1
            valid_key = not required and day and start <= day <= end
            if not valid_key:
                flags.add("invalid_daily_date_or_key")
            status = "invalid_key" if not valid_key else "invalid_price" if value is None and "missing_low" not in flags else "cleaned"
            row = observation(digest,member,position,f"daily:{ordinal}",day,window,**base,**available,
                              price=value,retailer=daily.get("low_store"),price_type="daily retail low")
            row["headline_eligible"] = bool(status=="cleaned" and row["in_analytical_window"] and value is not None)
            yield "daily",row,flags,status,daily


def settle_duplicates(records, key_fields, comparison_fields):
    """Keep one equivalent row. Quarantine every variant when the key has conflicting prices."""
    groups = defaultdict(list)
    for i, (_,row,_,status,_) in enumerate(records):
        if status == "cleaned":
            groups[tuple(row[k] for k in key_fields)].append(i)
    results = Counter()
    for group in groups.values():
        if len(group) < 2:
            continue
        results["repeated_key_occurrences"] += len(group)-1
        signatures = {tuple(records[i][1][k] for k in comparison_fields) for i in group}
        conflict = len(signatures)>1
        results["conflicting_keys"] += conflict
        for i in group if conflict else group[1:]:
            table,row,flags,_,raw = records[i]
            status = "unresolved_conflict" if conflict else "equivalent_repeat"
            row["headline_eligible"] = False
            flags.add(status)
            records[i] = table,row,flags,status,raw
            results[status] += 1
    return results


def index_records(archive, member, digest, window):
    with archive.open(member) as raw_stream:
        for i, raw in enumerate(csv.DictReader(streams.TextIOWrapper(raw_stream,encoding="utf-8-sig")),1):
            flags = set()
            day = io.parsed_date(raw["day"])
            values = numeric_fields(raw,["value"],flags)
            level = numeric_fields(raw,["level"],flags,mode="signed")["level"]
            count = numeric_fields(raw,["measured"],flags,mode="count")["measured"]
            currency = "USD" if raw["unit"] in ("$/GB","$/TB") else ""
            row = observation(digest,member,i,"index",day,window,market="United States",currency=currency,
                              index=raw["index"],name=raw["name"],unit=raw["unit"],
                              chained_value=values["value"],level=level,measured=count,price_type="published index")
            valid = day and (values["value"] is not None or level is not None)
            yield "indices",row,flags,"cleaned" if valid else "invalid_index",raw


def run(root=ROOT):
    start = perf_counter()
    entry,window,path,digest = io.registry_source(root,DATASET)
    counts, releases, exclusions = Counter(), {}, Counter()
    tables = defaultdict(list)
    with io.members(path) as (archive,names):
        for member in sorted(names):
            if member.endswith("/indices/pricify-indices.csv"):
                tables["indices"].extend(index_records(archive,member,digest,window))
            elif historical_week(member):
                with archive.open(member) as stream:
                    doc = json.load(stream,parse_float=Decimal)
                releases[member] = len(doc["products"])
                counts["supplementary_model_records_not_processed"] += len(doc.get("models") or [])
                for item in expand_release(doc,member,digest,window,counts):
                    tables[item[0]].append(item)
            elif not member.endswith("/"):
                group = next((s for s in ("latest","forecasts","indices","quality") if f"/{s}/" in member),
                             "equivalent_excel" if member.endswith(".xlsx") else "other_metadata")
                exclusions[group] += 1
    if not releases or not tables["indices"]:
        raise ValueError("Missing historical releases or published indices")
    duplicates = {
        "weekly":settle_duplicates(tables["weekly"],["site","week","product_id","currency"],PRICES),
        "daily":settle_duplicates(tables["daily"],["category","product_id","observation_date","currency"],
                                  ["price","retailer",*COUNTS[3:5]]),
        "indices":settle_duplicates(tables["indices"],["index","observation_date","unit"],["level","chained_value"]),
    }
    dispositions, flag_counts, eligible = defaultdict(Counter), defaultdict(Counter), Counter()
    ids, daily_keys = set(), set()
    with io.staged_csvs(root,SPECS) as writers:
        for table, records in tables.items():
            for _,row,flags,status,raw in records:
                if row["record_id"] in ids:
                    raise ValueError("Duplicate lineage ID")
                ids.add(row["record_id"])
                if row["headline_eligible"]:
                    price = row["price"] if table=="daily" else row["week_close"]
                    if not row["in_analytical_window"] or not price.is_finite() or price <= 0:
                        raise ValueError("Invalid eligible price or date")
                    if table=="daily":
                        key=tuple(row[k] for k in ["category","product_id","observation_date","currency"])
                        if key in daily_keys:
                            raise ValueError("Duplicate eligible product-date")
                        daily_keys.add(key)
                    eligible[table] += 1
                dispositions[table][status] += 1
                flag_counts[table].update(flags)
                row.update(disposition=status,quality_flags="|".join(sorted(flags)))
                if status=="cleaned":
                    writers[table].writerow(row)
                else:
                    writers["quarantine"].writerow(dict(row,table=table,source_record_json=json.dumps(raw,default=str,ensure_ascii=False)))
            reconcile(len(records), dispositions[table])
        reconcile(sum(releases.values()),dispositions["weekly"])
        reconcile(counts["nested_daily_all_categories"],
                  {"in_scope":sum(dispositions["daily"].values()), "out_of_scope":counts["nested_daily_out_of_scope"]})
        reconcile(counts["launch_reference_fields"],dispositions["launch_reference"])
        if io.fingerprint(path)!=digest:
            raise ValueError("Raw archive changed during ETL")
    report = dict(source_file=entry["relative_file_path"],source_fingerprint=digest,physical_archive_members=len(names),
                  historical_json_releases=len(releases),weekly_release_counts=releases,excluded_members=exclusions,
                  counts=counts,published_index_records=len(tables["indices"]),dispositions=dispositions,
                  cleaned_records=sum(d["cleaned"] for d in dispositions.values()),
                  quarantined_records=sum(sum(d.values())-d["cleaned"] for d in dispositions.values()),
                  duplicate_checks=duplicates,quality_flags=flag_counts,headline_eligible=eligible,
                  window=list(map(str,window)),outputs=io.output_hashes(root,SPECS),
                  validation=dict(reconciled=True,unchanged_archive=True,unique_deterministic_ids=True,
                                  eligible_positive_finite_and_in_window=True,unique_eligible_daily_product_dates=True),
                  attribution="Pricify (https://pricify.ai), CC BY 4.0. Data transformed for SiliconScope.",
                  methodology="Weekly retail summaries, daily retailer lows, launch references and indices are separate grains. Daily keys span tracker sites. Missing lows stay blank and do not enter KPIs. Indices retain source level units and separate chained values.",
                  execution_seconds=round(perf_counter()-start,3))
    write_json(root/"reports/etl/pricify_etl_report.json",report)
    return report


if __name__ == "__main__":
    result = run()
    print({k:result[k] for k in ("historical_json_releases","counts","dispositions","headline_eligible","execution_seconds")})
