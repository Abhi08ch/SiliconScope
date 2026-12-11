"""Run the twelve Batch 3 sources without rewriting earlier ETL outputs."""
import calendar
from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from time import perf_counter

import pandas as pd

if __package__:
    from .clean_memory import clean_memory
    from .core import archive
    from .core.records import parse_date, reconcile, within_window, write_json
    from .validate_registry import load_registry
else:
    from clean_memory import clean_memory
    from core import archive
    from core.records import parse_date, reconcile, within_window, write_json
    from validate_registry import load_registry

ROOT = Path(__file__).resolve().parents[1]
FORMATS = archive.ISO + [(r"[0-9]{2}-[0-9]{2}-[0-9]{4}", "%d-%m-%Y")]
PRICE_CURRENCIES = {"USD", "AUD"}
MEMRADAR_SCALE = "https://memradar.com/price-index/2026-11/"


def day(value, formats=FORMATS):
    return parse_date(archive.as_text(value), formats)[0]


def month(value):
    text = archive.as_text(value)
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", text):
        return text if day(text+"-01") else ""
    if re.fullmatch(r"[A-Za-z]+ [0-9]{4}", text):
        try:
            return datetime.strptime(text,"%B %Y").strftime("%Y-%m")
        except ValueError:
            pass
    return ""


def period_in_window(value, precision, window):
    if not value or precision == "none":
        return False
    if precision == "month":
        first = date.fromisoformat(value+"-01")
        last = first.replace(day=calendar.monthrange(first.year,first.month)[1])
        return window[0] <= first and last <= window[1]
    return within_window(date.fromisoformat(value),window)


def signed(value):
    try:
        parsed = Decimal(archive.as_text(value))
        return parsed if parsed.is_finite() else None
    except InvalidOperation:
        return None


def count(value):
    text = archive.as_text(value)
    return int(text) if re.fullmatch(r"[0-9]+",text) else None


def measured(value, field, flags):
    parsed,error = archive.positive(value)
    if error:
        flags.append(f"{error}_{field}")
    return parsed


def result(table, raw, *, observed="", precision="day", flags=(), disposition="cleaned",
           price=None, price_candidate=False, reference=False, analysis=False, **fields):
    return dict(table=table,raw=raw,observation_period=str(observed or ""),date_precision=precision,
                quality_flags=list(flags),disposition=disposition,analytical_price=price,
                price_candidate=price_candidate,reference_eligible=reference,analysis_candidate=analysis,**fields)


def memory(rows, entry, window):
    if tuple(map(str,window)) != ("2021-01-01","2026-11-30"):
        raise ValueError("Registry and legacy Stanford memory windows differ")
    # Normalize ISO dates for the established legacy parser without altering the source field.
    records = [dict(row,date=parsed.strftime("%d-%m-%Y") if (parsed:=day(row["date"])) else row["date"])
               for row in rows]
    cleaned,audit = clean_memory(pd.DataFrame(records))
    mapped = cleaned["hardware_category"].to_dict()
    for i,(raw,item) in enumerate(zip(rows,audit["source_row_audit"],strict=True),1):
        reason = item["disposition"]
        flags = item.get("numeric_flags",[])[:]
        observed = day(raw["date"])
        if reason == "retained":
            yield i,"",result("stanford_memory_consumer",raw,observed=observed,flags=flags,
                price=archive.positive(raw["value"])[0],price_candidate=True,
                category=mapped[i],currency="USD",measurement_unit="USD/GB")
        elif reason in ("non_price_measurement","hbm_outside_consumer_scope"):
            yield i,"",result("stanford_memory_context",raw,observed=observed,flags=[reason,*flags],
                currency="USD" if raw["unit"].startswith("USD") else "not applicable",
                measurement_unit=raw["unit"],price_type=f'HBM contextual metric ({raw["metric"]})',reference=True)
        else:
            status = "excluded" if reason in ("before_window","after_window") else "quarantined"
            yield i,"",result("stanford_memory_consumer",raw,observed=observed,flags=[reason,*flags],
                disposition=status,currency="USD",measurement_unit=raw["unit"])


def memradar_level(raw):
    flags = []
    observed = month(raw["month"])
    price = measured(raw["median_price_usd"],"median_price",flags)
    rate = measured(raw["median_usd_per_gb"],"median_per_gb",flags)
    products = count(raw["product_count"])
    if not products:
        flags.append("invalid_product_count")
    if not observed:
        flags.append("invalid_month")
    valid = bool(observed and raw["segment"] and price is not None and rate is not None and products)
    return result("memradar_monthly_levels",raw,observed=observed,precision="month",flags=flags,
                  disposition="cleaned" if valid else "quarantined",price=price,price_candidate=valid,
                  measurement_unit="USD per product",median_usd_per_gb_validated=rate,validated_product_count=products)


def memradar_change(raw):
    observed,base = month(raw["month"]),month(raw["base_month"])
    fields = ["median","p25","p75","rose_share","loo_low","loo_high"]
    values = {k:signed(raw[k]) for k in fields}
    median,low,high,share = (values[k] for k in fields[:4])
    pairs,n = count(raw["pair_count"]),count(raw["n"])
    valid = bool(observed and base and base < observed and pairs and n == pairs and
                 None not in values.values() and low <= median <= high and 0 <= share <= 100)
    return result("memradar_matched_yoy", raw, observed=observed,precision="month",
                  flags=[] if valid else ["invalid_paired_summary"],disposition="cleaned" if valid else "quarantined",
                  analysis=valid,measurement_unit="percent as published",scale_evidence_url=MEMRADAR_SCALE)


def ratio_rows(raw, table):
    observed = day(raw["Date"])
    for column,value in raw.items():
        if column == "Date":
            continue
        segment,denominator = column.split(" ($/")
        flags = [] if observed else ["invalid_date"]
        price = measured(value,"capacity_price",flags)
        yield column,result(table,{"source_date":raw["Date"],"source_value":value},observed=observed,
            flags=flags,disposition="quarantined" if flags else "cleaned",price=price,
            analysis=not flags,segment=segment,capacity_denominator=denominator.rstrip(")"),
            measurement_unit=f"source dollars per {denominator.rstrip(')')}")


def listing(raw,gpu):
    flags = []
    observed = day(raw["capture_date_utc"])
    if not observed:
        flags.append("invalid_capture_date")
    price = measured(raw["price_usd"],"asking_price",flags)
    verified = raw["verification_status"] == "retailer_feed"
    if not verified:
        flags.append("not_retailer_feed")
    fields = {}
    if gpu:
        reference = measured(raw["msrp_usd"],"reference_msrp",flags)
        computed = (price/reference-1)*100 if price is not None and reference is not None else None
        reported = signed(raw["premium_pct"])
        if computed is not None and reported is not None and abs(computed-reported) > Decimal("0.11"):
            flags.append("msrp_premium_discrepancy")
        fields.update(validated_reference_msrp_usd=reference,calculated_msrp_premium_pct=computed)
    else:
        capacity = measured(raw["capacity_tb"],"capacity_tb",flags)
        reported = measured(raw["usd_per_tb"],"reported_usd_per_tb",flags)
        computed = price/capacity if price is not None and capacity is not None else None
        if computed is not None and reported is not None and abs(computed-reported) > Decimal("0.011"):
            flags.append("usd_per_tb_discrepancy")
        fields.update(validated_capacity_tb=capacity,validated_reported_usd_per_tb=reported,calculated_usd_per_tb=computed)
    valid = observed is not None and price is not None
    return result("gpu_asking_prices" if gpu else "hdd_asking_prices",raw,observed=observed,flags=flags,
                  disposition="cleaned" if valid else "quarantined",price=price,price_candidate=valid and verified,
                  price_type="retail asking price",measurement_unit="USD per listing",**fields)


BUILD_FIELDS = ("gpu","cpu","motherboard","ram","total")


def builds(rows):
    snapshot = None
    for i,row in enumerate(rows,1):
        if not any(row):
            yield i,"",result("logicalincrements_builds",{"raw_csv":row},disposition="excluded",flags=["empty_record"])
            continue
        if len(row)!=7:
            snapshot = None
            yield i,"",result("logicalincrements_builds",{"raw_csv":row},disposition="quarantined",flags=["invalid_record_width"])
            continue
        if row[0]:
            snapshot = None
            label = "invalid_header"
            parsed = day(row[0],[(r"[0-9]{8}","%Y%m%d")])
            if parsed and row[1:] == ["Tier","Graphics","CPU","Motherboard","RAM","Total"]:
                snapshot,label = parsed,"valid_dated_header"
            elif parsed and "FAILED" in row[1]:
                label = "failed_collection_marker"
            yield i,"",result("logicalincrements_builds",{"raw_csv":row},observed=parsed,
                              disposition="quarantined" if label=="invalid_header" else "excluded",flags=[label])
            continue
        flags = []
        fields = {}
        if not snapshot or not row[1].strip():
            flags.append("unassociated_build")
        for field,value in zip(BUILD_FIELDS,row[2:]):
            match = re.fullmatch(r"(.*?)\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*",value)
            amount = archive.positive(match[2].replace(",",""))[0] if match else None
            fields[field+"_price"] = amount
            if field!="total":
                fields[field+"_description"] = match[1].strip() if match else value
            if amount is None:
                flags.append(f"{field}_price_parse_failure")
        parts = [fields[f+"_price"] for f in BUILD_FIELDS[:-1]]
        total = fields["total_price"]
        difference = total-sum(parts) if total is not None and None not in parts else None
        if difference:
            flags.append("total_differs_from_listed_components")
        yield i,"",result("logicalincrements_builds",{"raw_csv":row},observed=snapshot,flags=flags,
            disposition="quarantined" if "unassociated_build" in flags else "cleaned",
            tier=row[1],analysis=bool(snapshot and total is not None),measurement_unit="source dollars per build or component",
            total_minus_listed_components=difference,**fields)


def ebay(raw):
    observed = month(raw["Month"])
    amount = raw["eBay Price"].strip()
    flags = [] if observed else ["invalid_month"]
    if amount in ("-","—"):
        flags.append("missing_price_placeholder")
        amount = ""
    if re.fullmatch(r"\$?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?",amount):
        amount = amount.lstrip("$").replace(",","")
    price = measured(amount,"sold_price",flags)
    qty = count(raw["QTY Sold"])
    if qty is None:
        flags.append("invalid_quantity")
    return result("ebay_gpu_sold_statistics",raw,observed=observed,precision="month",flags=flags,
                  disposition="cleaned" if observed and (price is not None or qty is not None) else "quarantined",
                  price=price,analysis=price is not None,quantity_candidate=qty is not None,
                  quantity_sold=qty,estimator="unknown",measurement_unit="source dollars per sold-price statistic")


def benchmark(raw,entry):
    name_field,score_field = entry["expected_columns"]
    normalized = " ".join(raw[name_field].split())
    flags = []
    score = measured(raw[score_field],"benchmark_score",flags)
    valid = score is not None and bool(normalized)
    return result("cpu_benchmark_reference" if name_field=="CPU Name" else "gpu_benchmark_reference",raw,
                  precision="none",flags=flags,disposition="cleaned" if valid else "quarantined",
                  reference=valid,normalized_model_name=normalized,score=score,measurement_unit=score_field,
                  snapshot_date=day(Path(entry["relative_file_path"]).stem.rsplit("_",1)[-1],[(r"[0-9]{8}","%Y%m%d")]))


def gpu_reference(raw,repeated):
    launch_raw = {k:v for k,v in raw.items() if k not in ("Stock_Date","Stock_Price")}
    launch = month(f'{raw["Released_Year"]}-{raw["Released_Month"].zfill(2)}')
    flags = ["repeated_model_name"] if repeated else []
    msrp = measured(raw["MSRP_USD"],"msrp",flags)
    if not launch:
        flags.append("invalid_launch_month")
    yield "",result("gpu_launch_reference",launch_raw,observed=launch,precision="month",flags=flags,
                    disposition="cleaned" if launch else "quarantined",price=msrp,reference=bool(launch and msrp),
                    measurement_unit="USD launch MSRP")
    flags = []
    stock_day = day(raw["Stock_Date"])
    stock = measured(raw["Stock_Price"],"stock_price",flags)
    if not stock_day:
        flags.append("invalid_stock_date")
    yield "stock",result("gpu_stock_context",{k:raw[k] for k in ("GPU_Name","Manufacturer","OEM","Stock_Date","Stock_Price")},
        observed=stock_day,flags=flags,disposition="cleaned" if stock_day else "quarantined",
        reference=bool(stock_day and stock),stock_value=stock,currency="unknown",measurement_unit="source stock price unit unverified")


SIMPLE = {
    "memradar_price_index_monthly": memradar_level,
    "2026_11": memradar_change,
    "gpu_price_observations": lambda row: listing(row,True),
    "hdd_price_observations": lambda row: listing(row,False),
    "gpu_time_series": ebay,
}
RATIO = {
    "ratiodb_ram_price_history_type_2026_12_04": "ratiodb_ram_capacity_prices",
    "ratiodb_ssd_price_history_type_2026_12_04": "ratiodb_ssd_capacity_prices",
}
BENCHMARKS = {"cpumark_20240222","gpumark_20240222"}
SOURCES = set(SIMPLE) | set(RATIO) | BENCHMARKS | {
    "memory_prices","logicalincrements_history_2013_to_2024","gpu_26_years"}


def load_rows(path,entry):
    if entry["file_format"] == "json":
        doc = json.loads(path.read_text(encoding="utf-8-sig"), parse_float=str)
        return [dict(row,source_segment_key=key,source_url=doc["source"])
                for key,row in doc["records"].items()], {k:v for k,v in doc.items() if k!="records"}
    with path.open(encoding="utf-8-sig",newline="") as stream:
        if "expected_columns" not in entry:
            return list(csv.reader(stream,strict=True)), {}
        prefix = entry.get("comment_prefix")
        lines = (line for line in stream if not line.startswith(prefix)) if prefix else stream
        reader = csv.DictReader(lines,strict=True)
        if reader.fieldnames != entry["expected_columns"]:
            raise ValueError(f"{path}: wrong columns")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError(f"{path}: invalid record width")
    return rows,{}


def transform(rows,entry,window):
    dataset = entry["dataset_id"]
    if dataset=="memory_prices":
        yield from memory(rows,entry,window)
        return
    if dataset=="logicalincrements_history_2013_to_2024":
        yield from builds(rows)
        return
    names = Counter(" ".join(row["GPU_Name"].split()).casefold() for row in rows) if dataset=="gpu_26_years" else {}
    for i,row in enumerate(rows,1):
        if dataset in RATIO:
            for nested,item in ratio_rows(row,RATIO[dataset]):
                yield i,nested,item
        elif dataset=="gpu_26_years":
            repeated = names[" ".join(row["GPU_Name"].split()).casefold()] > 1
            for nested,item in gpu_reference(row,repeated):
                yield i,nested,item
        elif dataset in BENCHMARKS:
            yield i,"",benchmark(row,entry)
        else:
            yield i,"",SIMPLE[dataset](row)


def review_keys(records,dataset):
    fields = {
        "logicalincrements_history_2013_to_2024": ("tier",),
        "memradar_price_index_monthly": ("segment",),
        "2026_11": ("segment","metric_id","metric_version"),
        "gpu_time_series": ("GPU",),
        "gpu_price_observations": ("product_id","seller","title"),
        "hdd_price_observations": ("product_id","seller","title"),
    }.get(dataset)
    if not fields and dataset not in RATIO:
        return 0
    groups = defaultdict(list)
    for _,_,item in records:
        if item["disposition"]!="cleaned":
            continue
        key = tuple(item.get(k,item["raw"].get(k)) for k in (fields or ("segment",)))
        groups[(item["observation_period"],*key)].append(item)
    duplicates = 0
    for group in groups.values():
        if len(group)>1:
            duplicates += 1
            for item in group:
                item["disposition"] = "quarantined"
                item["quality_flags"].append("repeated_observation_key")
    return duplicates


def prepare_row(entry,digest,position,nested,item,window):
    values = item.copy()
    raw = values.pop("raw")
    if not isinstance(raw,dict):
        raise ValueError("Expected mapping of original source fields")
    clean = values["disposition"] == "cleaned"
    inside = period_in_window(values["observation_period"],values["date_precision"],window)
    currency = values.get("currency",entry["currency"])
    price_candidate = values.pop("price_candidate")
    headline = clean and inside and price_candidate and currency in PRICE_CURRENCIES
    analysis = values.pop("analysis_candidate")
    quantity = values.pop("quantity_candidate",False)
    values.update(in_analytical_window=inside,headline_eligible=bool(headline),
                  series_eligible=bool(clean and inside and (analysis or headline)),
                  quantity_eligible=bool(clean and inside and quantity),
                  reference_eligible=bool(clean and values["reference_eligible"]))
    flags = values["quality_flags"]
    if values["observation_period"] and not inside:
        flags.append("outside_window")
    values["quality_flags"] = "|".join(sorted(set(flags)))
    values.setdefault("currency",currency)
    values.setdefault("price_type",entry["price_type"])
    original = {f"source_{k}":json.dumps(v,ensure_ascii=False,separators=(",",":")) if isinstance(v,(list,dict)) else v
                for k,v in raw.items()}
    return dict(archive.archive_lineage(entry["dataset_id"],digest,"",position,nested),
                source_file=entry["relative_file_path"],source_name=entry["source_name"],
                source_documentation_url=entry["source_url"],market=entry["market"],**values,**original)


def process(entry,root,window,expected_digest):
    dataset = entry["dataset_id"]
    path = root / entry["relative_file_path"]
    digest = archive.fingerprint(path)
    if digest!=expected_digest:
        raise ValueError(f"{dataset}: raw fingerprint differs from Phase 3 inventory")
    raw,metadata = load_rows(path,entry)
    records = list(transform(raw,entry,window))
    duplicate_groups = review_keys(records,dataset)
    outputs = defaultdict(list)
    by_position = defaultdict(list)
    tables = defaultdict(Counter)
    flags = Counter()
    ids = set()
    for position,nested,item in records:
        row = prepare_row(entry,digest,position,nested,item,window)
        table,status = row["table"],row["disposition"]
        expected = archive.archive_lineage(dataset,digest,"",position,nested)["record_id"]
        if row["record_id"] != expected or expected in ids:
            raise ValueError(f"{dataset}: invalid deterministic lineage")
        ids.add(expected)
        if row["headline_eligible"]:
            price = row["analytical_price"]
            if not (row["in_analytical_window"] and row["currency"] in PRICE_CURRENCIES
                    and price is not None and price.is_finite() and price>0 and not row["reference_eligible"]):
                raise ValueError(f"{dataset}: invalid headline observation")
        for eligibility in ("series_eligible","quantity_eligible"):
            if row[eligibility] and not row["in_analytical_window"]:
                raise ValueError(f"{dataset}: out-of-window analytical observation")
        if dataset in RATIO or not nested:
            by_position[position].append(status)
        tables[table][status] += 1
        for field in ("headline_eligible","series_eligible","quantity_eligible","reference_eligible"):
            tables[table][field] += row[field]
        flags.update(filter(None,row["quality_flags"].split("|")))
        output = table if status=="cleaned" else "review"
        outputs[output].append(row)
    if set(by_position) != set(range(1,len(raw)+1)):
        raise ValueError(f"{dataset}: missing physical row disposition")
    if dataset in RATIO:
        if any(len(items)!=len(entry["expected_columns"])-1 for items in by_position.values()):
            raise ValueError(f"{dataset}: wrong segment expansion")
    elif any(len(items)!=1 for items in by_position.values()):
        raise ValueError(f"{dataset}: multiple primary physical outcomes")
    physical = Counter()
    for statuses in by_position.values():
        if len(set(statuses))==1:
            physical[statuses[0]] += 1
        else:
            physical["mixed_logical_outcomes"] += 1
    reconcile(len(raw),physical)
    logical = Counter(item["disposition"] for _,_,item in records)
    reconcile(len(records),logical)
    if sum(map(len,outputs.values())) != len(records):
        raise ValueError(f"{dataset}: output reconciliation failed")
    specs = {}
    for key,rows in outputs.items():
        folder = "staging" if key!="review" else "quarantine"
        name = key if key!="review" else f"{dataset}_review"
        columns = list(dict.fromkeys(k for row in rows for k in row))
        specs[key] = (f"data/processed/{folder}/batch3_{name}.csv",columns)
    with archive.staged_csvs(root,specs) as writers:
        for key,rows in outputs.items():
            writers[key].writerows(rows)
        if archive.fingerprint(path)!=digest:
            raise ValueError(f"{dataset}: raw source changed during ETL")
    audit = dict(dataset_id=dataset,source_file=entry["relative_file_path"],source_fingerprint=digest,
                 window=list(map(str,window)),raw_records=len(raw),physical_dispositions=physical,
                 logical_records=len(records),logical_dispositions=logical,tables=tables,
                 repeated_observation_keys=duplicate_groups,quality_flags=flags,
                 methodology=entry["price_type"],source_metadata=metadata,limitations=entry["known_limitations"],
                 validation=dict(matches_phase3_fingerprint=True,raw_unchanged=True,physical_reconciled=True,
                                 logical_reconciled=True,unique_deterministic_ids=True,
                                 headline_price_currency_and_window=True),
                 outputs=archive.output_hashes(root,specs))
    if dataset=="2026_11":
        audit["percentage_scale_evidence"] = dict(url=MEMRADAR_SCALE,example="DDR5 median 142.42 is published as +142.42%. No rescaling applied.")
    write_json(root/f"reports/etl/batch3_{dataset}_etl_report.json",audit)
    return audit


def run(root=ROOT):
    start = perf_counter()
    registry = root/"config/dataset_registry.json"
    entries = {e["dataset_id"]:e for e in load_registry(registry) if e["dataset_id"] in SOURCES}
    if entries.keys()!=SOURCES:
        raise ValueError("Batch 3 source registry is incomplete")
    window = tuple(map(date.fromisoformat,json.loads(registry.read_bytes())["analytical_window"]))
    inventory = json.loads((root/"reports/dataset_inventory.json").read_bytes())
    prior = {row["dataset_id"]:row["sha256"] for row in inventory["files"]}
    audits = {}
    for dataset,entry in entries.items():
        audit = process(entry,root,window,prior[dataset])
        audits[dataset] = audit
        print(dataset,audit["raw_records"],audit["logical_records"],dict(audit["logical_dispositions"]))
    write_json(root/"reports/etl/batch3_etl_report.json",dict(
        window=list(map(str,window)),datasets=audits,raw_records=sum(a["raw_records"] for a in audits.values()),
        logical_records=sum(a["logical_records"] for a in audits.values()),
        lineage="One-based source data record, excluding CSV header/preamble. Logical Increments includes structural records. Expanded rows carry their source segment or contextual measure as nested_position.",
        eligibility="Headline is in-window established USD/AUD consumer price data or retailer-feed listings. Unknown-currency observations may qualify only for their own source series. Reference eligibility is independent of the historical window.",
        execution_seconds=round(perf_counter()-start,3)))


if __name__=="__main__":
    run()
