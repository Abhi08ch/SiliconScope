"""Reconcile published ETL outputs and describe their MySQL import contract."""
from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
from time import perf_counter
from zipfile import ZipFile

if __package__:
    from .core.archive import archive_lineage, fingerprint
    from .core.records import lineage, positive_decimal, write_json
    from .clean_batch3 import load_rows, period_in_window
    from .validate_registry import load_registry
else:
    from core.archive import archive_lineage, fingerprint
    from core.records import lineage, positive_decimal, write_json
    from clean_batch3 import load_rows, period_in_window
    from validate_registry import load_registry

ROOT = Path(__file__).resolve().parents[1]
BASELINE = 1434548
DRIFT = "pricedrift"
HD = "gpu_deals_main"
PC = "pc_hardware_prices_main"
FLAGS = ("headline_eligible","series_eligible","reference_eligible","quantity_eligible","in_analytical_window")
CATEGORIES = {"CPU","GPU","RAM","SSD","HDD","out_of_scope"}
HD_BLOCKERS = {"possible_bundle","possible_accessory","ambiguous_title","parts_only_condition",
               "unknown_condition","incomplete_key","unverified_currency","outside_window","unresolved_conflict"}
PRICE_FIELDS = {"pricedrift_cleaned":"price","hardwaredeals_cleaned":"price",
                "pricify_daily":"price","pricify_weekly":"week_close"}
DAILY_KEY = ("category","product_id","observation_date","currency")
DAILY_VALUE = ("market","price","retailer","retailers_in_stock","shops_in_stock","name","maker","model","part_number")
# Grain, role and measurement contract for the published staging tables.
CONTRACT = {
    "pricedrift_cleaned": ("dataset/product/retailer/condition/archive citation and day","price_fact","AUD per item; optional AUD/GB by capacity basis"),
    "hardwaredeals_cleaned": ("dated snapshot and listing","price_fact","listing currency per offer; reported/calculated per GB of VRAM"),
    "pricify_weekly": ("tracker site/product/week","price_fact","USD retail summary per product"),
    "pricify_daily": ("Pricify product/day/currency","price_fact","USD per product, daily lowest offer"),
    "pricify_launch_reference": ("tracker site/product/release week","reference","USD launch price per product"),
    "pricify_indices": ("index/day/unit","index","chained index level or source-defined unit"),
    "stanford_memory_consumer": ("category/series/methodology/date","price_fact","USD/GB"),
    "stanford_memory_context": ("HBM series/source/metric/date","context","per-row original USD, bandwidth, or percent basis"),
    "memradar_monthly_levels": ("segment/month","price_fact","USD per product and USD/GB medians"),
    "memradar_matched_yoy": ("segment/current month/base month/version","index","percentage changes as published"),
    "ratiodb_ram_capacity_prices": ("RAM segment/day","price_fact","unverified source dollars per GB"),
    "ratiodb_ssd_capacity_prices": ("SSD segment/day","price_fact","unverified source dollars per TB"),
    "gpu_asking_prices": ("listing/product/seller/capture day","price_fact","USD per listing, separate reference MSRP"),
    "hdd_asking_prices": ("listing/product/seller/capture day","price_fact","USD per listing and USD/TB"),
    "logicalincrements_builds": ("snapshot date/build tier","recommendation","unverified source dollars per build or component"),
    "ebay_gpu_sold_statistics": ("GPU model/month","price_fact","unverified source dollars per sold-price statistic and quantity"),
    "cpu_benchmark_reference": ("CPU model/snapshot","reference","CPU Mark score"),
    "gpu_benchmark_reference": ("GPU model/snapshot","reference","PassMark G3D score"),
    "gpu_launch_reference": ("GPU model/OEM/launch month/source row","reference","USD launch MSRP per product"),
    "gpu_stock_context": ("GPU source row/stock date","context","unverified stock-price unit"),
}


def read_json(path):
    return json.loads(path.read_bytes())


def counts_equal(actual, expected, label):
    if Counter(actual) != Counter(expected):
        raise ValueError(f"{label}: observed {dict(actual)}, expected {dict(expected)}")


def identity(row):
    position = int(row["source_row_number"])
    if position < 1:
        raise ValueError("Source positions must be one-based")
    args = row["dataset_id"],row["source_fingerprint"]
    if "archive_member" in row:
        return archive_lineage(*args,row["archive_member"],position,row["nested_position"])["record_id"]
    return lineage(*args,position)["record_id"]


def check_row(row, table, window):
    flags = set(row.get("quality_flags","").split("|"))
    for key in FLAGS:
        if key in row and row[key] not in ("True","False"):
            raise ValueError(f"Invalid boolean {key}")
    currency, market = row["currency"],row["market"]
    if currency not in {"USD","AUD","unknown","not applicable",""} or market not in {"United States","Australia","unknown"}:
        raise ValueError("Unsupported market or currency")
    if not currency and not (table=="pricify_indices" or row.get("table")=="indices"):
        raise ValueError("Currency unavailable without explicit context")
    if row.get("category") and row["category"] not in CATEGORIES:
        raise ValueError("Unsupported category")
    fixed_attribution = {
        "memradar_monthly_levels": ("United States","USD"),
        "memradar_matched_yoy": ("unknown","not applicable"),
        "stanford_memory_consumer": ("unknown","USD"),
        "gpu_asking_prices": ("unknown","USD"),
        "hdd_asking_prices": ("unknown","USD"),
        "ebay_gpu_sold_statistics": ("unknown","unknown"),
        "logicalincrements_builds": ("unknown","unknown"),
        "gpu_launch_reference": ("unknown","USD"),
        "gpu_stock_context": ("unknown","unknown"),
    }
    if table in fixed_attribution and (market,currency)!=fixed_attribution[table]:
        raise ValueError("Market or currency differs from source attribution")
    measure = row.get("measurement_unit")
    expected_units = {"stanford_memory_consumer":"USD/GB","memradar_matched_yoy":"percent as published",
                      "gpu_asking_prices":"USD per listing","hdd_asking_prices":"USD per listing",
                      "memradar_monthly_levels":"USD per product"}
    if table in expected_units and measure!=expected_units[table]:
        raise ValueError("Unexpected measurement basis")
    if table.startswith("ratiodb_"):
        units = {"ram":("GB",{"DDR4","DDR5"}),"ssd":("TB",{"NVMe SSD","SATA SSD","External SSD"})}
        denominator,segments = units[table.split("_")[1]]
        if row["segment"] not in segments or row["capacity_denominator"]!=denominator or currency!="unknown" or measure!=f"source dollars per {denominator}":
            raise ValueError("Unexpected ratioDB segment, currency or capacity basis")
    period = row.get("observation_period",row.get("observation_date",""))
    precision = row.get("date_precision","day")
    if precision not in {"day","month","none"}:
        raise ValueError("Unknown observation precision")
    if period and not re.fullmatch(r"[0-9]{4}-[0-9]{2}"+(r"-[0-9]{2}" if precision=="day" else ""),period):
        raise ValueError("Period differs from source precision")
    inside = period_in_window(period,precision,window)
    if (row["in_analytical_window"]=="True") != inside:
        raise ValueError("Analytical window flag differs from observed date")
    cleaned = row["disposition"]=="cleaned"
    price = positive_decimal(row.get(PRICE_FIELDS.get(table,"analytical_price"),""))[0]
    eligible = row["headline_eligible"]=="True"
    if any(row.get(k)=="True" for k in ("series_eligible","quantity_eligible")) and not (inside and cleaned):
        raise ValueError("Invalid source-series or quantity eligibility")
    if eligible and (not cleaned or not inside or price is None or currency not in {"USD","AUD"} or row.get("reference_eligible")=="True"):
        raise ValueError("Invalid headline price, currency, disposition or period")
    if row["dataset_id"]==HD:
        if market!="unknown" or row["condition"] not in {"new","used","open_box","refurbished","unknown"}:
            raise ValueError("HardwareDeals market or condition mismatch")
        expected = cleaned and inside and price is not None and row["condition"]!="unknown" and not flags.intersection(HD_BLOCKERS)
    elif table.startswith("pricedrift_"):
        source_availability = {"instock":"in_stock","outofstock":"out_of_stock"}.get(row["source_availability"].strip().casefold(),"unknown")
        if row["availability"]!=source_availability or (market,currency)!=("Australia","AUD"):
            raise ValueError("PriceDrift availability, currency or market mismatch")
        allowed_segments = {"CPU":{"Intel CPU","AMD CPU"},"GPU":{"NVIDIA GPU","AMD GPU"},"RAM":{"DDR4","DDR5"},"SSD":{"SSD"}}
        if row["segment"] not in allowed_segments.get(row["category"],set()) or row["condition"]!="new":
            raise ValueError("Unexpected PriceDrift segment or condition")
        expected = cleaned and inside and price is not None and row["source_counted"].strip().casefold()=="yes" and "unresolved_business_key_conflict" not in flags
    elif table.startswith("pricify_") and table!="pricify_quarantine":
        if market!="United States" or (table!="pricify_indices" and currency!="USD"):
            raise ValueError("Pricify market or original currency mismatch")
        expected = table in {"pricify_daily","pricify_weekly"} and cleaned and inside and price is not None
    elif table in {"gpu_asking_prices","hdd_asking_prices"}:
        expected = cleaned and inside and price is not None and row["source_verification_status"]=="retailer_feed"
    else:
        expected = table in {"stanford_memory_consumer","memradar_monthly_levels"} and cleaned and inside and price is not None
    if eligible != expected:
        raise ValueError("Headline flag differs from source-specific rule")
    return eligible


def sql_type(column, max_length):
    if column in ("record_id","source_fingerprint"):
        return "CHAR(64)"
    if column in FLAGS:
        return "BOOLEAN"
    if column in {"observation_date","snapshot_date","week_start","week_end"}:
        return "DATE"
    if column=="observation_period":
        return "VARCHAR(10)"
    if column in {"source_row_number","quantity_sold","validated_product_count","measured","retailers_in_stock",
                   "shops_in_stock","days_in_stock","retailers_in_stock_end","shops_in_stock_end"}:
        return "BIGINT UNSIGNED"
    if not column.startswith("source_") and (column in {"price","analytical_price","score","level","chained_value","capacity_gb","vram_gb","stock_value","total_minus_listed_components"} or
        any(word in column for word in ("price","msrp","usd_per","capacity_tb","_pct")) and column!="price_type"):
        return "DECIMAL(60,30)"
    if max_length>512:
        return "TEXT" if max_length*4<65535 else "MEDIUMTEXT"
    return f"VARCHAR({max(16,max_length)})"


def read_audits(root):
    folder = root/"reports/etl"
    drift,hd,pc = [read_json(folder/f"{stem}_etl_report.json") for stem in (DRIFT,"hardwaredeals","pricify")]
    source = {}
    def add(dataset,path,digest,physical,dispositions):
        if dataset in source:
            raise ValueError(f"Duplicate source audit {dataset}")
        source[dataset]=dict(path=path,sha256=digest,physical=physical,physical_dispositions=dispositions)
        counts_equal({"all":sum(dispositions.values())},{"all":physical},dataset)
    jobs = []
    def job(output,datasets,counts,headline=None):
        jobs.append((output, set(datasets), Counter(counts), headline))
    for k,r in drift["datasets"].items():
        add(k,r["source_file"],r["sha256"],r["raw_records"],r["dispositions"])
    drift_totals = sum((Counter(a["dispositions"]) for a in drift["datasets"].values()),Counter())
    counts_equal({"all":drift["raw_records"]},{"all":sum(drift_totals.values())},"PriceDrift total")
    clean = drift_totals.pop("cleaned")
    job(drift["outputs"]["cleaned"],drift["datasets"],{"cleaned":clean},drift["headline_eligible"])
    job(drift["outputs"]["quarantined"],drift["datasets"],drift_totals,0)
    add(HD,hd["source_file"],hd["source_fingerprint"],hd["raw_listing_observations"],hd["dispositions"])
    hd_held = Counter(hd["dispositions"])
    hd_held.pop("exact_repeat_removed",None)
    job(hd["outputs"]["cleaned"],[HD],{"cleaned":hd_held.pop("cleaned")},hd["headline_eligible"])
    job(hd["outputs"]["quarantine"],[HD],hd_held,0)
    add(PC,pc["source_file"],pc["source_fingerprint"],pc["counts"]["weekly_products"],pc["dispositions"]["weekly"])
    counts_equal({"daily":sum(pc["dispositions"]["daily"].values()) + pc["counts"]["nested_daily_out_of_scope"],
                  "indices":sum(pc["dispositions"]["indices"].values()),"launch":sum(pc["dispositions"]["launch_reference"].values())},
                 {"daily":pc["counts"]["nested_daily_all_categories"],"indices":pc["published_index_records"],
                  "launch":pc["counts"]["launch_reference_fields"]},"Pricify expansion")
    held = Counter()
    for table,c in pc["dispositions"].items():
        table_counts = Counter(c)
        job(pc["outputs"][table],[PC],{"cleaned":table_counts.pop("cleaned")},pc["headline_eligible"].get(table,0))
        held.update(table_counts)
    job(pc["outputs"]["quarantine"],[PC],held,0)
    batch3 = read_json(folder/"batch3_etl_report.json")
    for k,copy in batch3["datasets"].items():
        r = read_json(folder/f"batch3_{k}_etl_report.json")
        if r!=copy:
            raise ValueError(f"{k}: source audit differs from batch rollup")
        add(k,r["source_file"],r["source_fingerprint"],r["raw_records"],r["physical_dispositions"])
        logical = Counter()
        for t,c in r["tables"].items():
            logical.update({k:v for k,v in c.items() if k not in FLAGS})
        counts_equal(logical,r["logical_dispositions"],k)
        if sum(logical.values())!=r["logical_records"]:
            raise ValueError(f"{k}: logical total mismatch")
        logical.pop("cleaned",None)
        for table,o in r["outputs"].items():
            d = r["tables"][table] if table!="review" else {}
            job(o,[k],logical if table=="review" else {"cleaned":d["cleaned"]},d.get("headline_eligible",0))
    return source,jobs,hd,pc,batch3



def archive_counts(root,source,hd,pc):
    """Independently recount the archived grain and same-snapshot exact repeats."""
    retained = {}
    snapshot_counts = {}
    with ZipFile(root/source[HD]["path"]) as z:
        for member in z.namelist():
            match = re.fullmatch(r"[^/]+/historical-gpu-deals-data/GPU-(\d{4}-\d\d-\d\d)\.json",member)
            if not match:
                continue
            with z.open(member) as f:
                rows = json.load(f)
            snapshot_counts[match[1]] = len(rows)
            first = {}
            for i,row in enumerate(rows,1):
                # JSON scalar types are included so that, for example, strings and floats differ.
                key = tuple((k,type(v).__name__,v) for k,v in sorted(row.items()))
                first.setdefault(key,i)
            retained[member] = set(first.values())
    counts_equal(snapshot_counts,hd["snapshots"],"HardwareDeals snapshots")
    if sum(snapshot_counts.values())-sum(map(len,retained.values()))!=hd["dispositions"]["exact_repeat_removed"]:
        raise ValueError("HardwareDeals exact duplicates do not reconcile")
    counts,daily = Counter(),Counter()
    index_count = None
    with ZipFile(root/source[PC]["path"]) as z:
        schema = next(n for n in z.namelist() if n.endswith("/SCHEMA.md"))
        if "Stable across weeks and sites" not in z.read(schema).decode("utf-8"):
            raise ValueError("Pricify shared product IDs lack source confirmation")
        for member in z.namelist():
            if re.fullmatch(r"[^/]+/data/\d{4}/W\d{2}/json/[^/]+\.json",member):
                with z.open(member) as stream:
                    products=json.load(stream)["products"]
                counts[member] = len(products)
                for row in products:
                    scope = "in_scope" if row["category"] in {"cpu","gpu","ram","ecc","ssd","hdd"} else "out_of_scope"
                    daily[scope] += len(row["daily"])
            elif member.endswith("/indices/pricify-indices.csv"):
                with z.open(member) as stream:
                    index_count=sum(1 for _ in csv.DictReader(line.decode("utf-8") for line in stream))
    counts_equal(counts,pc["weekly_release_counts"],"Pricify historical releases")
    counts_equal(daily,{k:pc["counts"][f"nested_daily_{k}"] for k in daily},"Pricify nested rows")
    if index_count!=pc["published_index_records"]:
        raise ValueError("Pricify index count differs from source")
    return retained


def table_id(path):
    return Path(path).stem.removeprefix("batch3_")


def readiness_add(groups,table,row):
    if table=="hardwaredeals_cleaned":
        if row["headline_eligible"]!="True":
            return
        period = row["observation_date"]
        dimensions = (row["chipset"],row["condition"],row["source"],row["currency"])
        for measure in ("price","calculated_price_per_gb"):
            if positive_decimal(row[measure])[0] is not None:
                groups[(table,dimensions,measure,"day")][period] += 1
    elif table in {"stanford_memory_consumer","memradar_monthly_levels","ebay_gpu_sold_statistics"}:
        if row["series_eligible"]!="True":
            return
        if table=="stanford_memory_consumer":
            dimensions=(row["category"],row["source_series"],row["source_source"],row["currency"],row["measurement_unit"])
            measures=("analytical_price",)
        elif table=="memradar_monthly_levels":
            dimensions=(row["source_segment"],row["currency"])
            measures=("analytical_price","median_usd_per_gb_validated")
        else:
            dimensions=(row["source_GPU"],row["currency"],row["estimator"])
            measures=("analytical_price",)
        for measure in measures:
            if positive_decimal(row[measure])[0] is not None:
                groups[(table,dimensions,measure,"month")][row["observation_period"][:7]] += 1


def readiness_summary(groups,cutoff):
    series=[]
    for (table,dimensions,measure,frequency),counts in sorted(groups.items()):
        def ordinal(period):
            if frequency=="day":
                return date.fromisoformat(period).toordinal()
            return int(period[:4])*12+int(period[5:7])
        periods=sorted(counts)
        indices=list(map(ordinal,periods))
        run=longest=1
        for before,after in zip(indices,indices[1:]):
            run = run+1 if after-before==1 else 1
            longest=max(longest,run)
        latest=indices[-1]
        age=ordinal(cutoff.isoformat())-latest
        stale = age > (30 if frequency=="day" else 2)
        sufficient = longest >= (90 if frequency=="day" else 24)
        status="stale" if stale else "coverage_candidate" if sufficient else "insufficient_contiguous_coverage"
        series.append(dict(table=table,dimensions=dimensions,measure=measure,frequency=frequency,
                           distinct_observed_periods=len(periods),observations=sum(counts.values()),
                           first_period=periods[0],last_period=periods[-1],missing_periods=latest-indices[0]+1-len(periods),
                           longest_consecutive_periods=longest,periods_from_cutoff=age,stale=stale,status=status))
    return dict(as_of=cutoff.isoformat(),series=series,summary=Counter(s["status"] for s in series),
                screening_policy="Evaluated at analytical-window close. Coverage requires 24 consecutive months or 90 consecutive days. Stale means more than 2 months or 30 days since the last period. Stanford is screened on observed calendar months without imputing or aggregating observations.",
                limitations={"hardwaredeals_cleaned":"Chipset, condition, marketplace, currency and measure cohorts are asking-price samples. Assortment, repeated offers and timing vary. No fixed product basket assumed.",
                             "ebay_gpu_sold_statistics":"Source estimator and currency are unverified. History ends in 2023.",
                             "memradar_monthly_levels":"Catalog composition and survivorship affect reported median levels.",
                             "stanford_memory_consumer":"Historical methodologies remain separate. No assumptions about continuity across sources."})


def scan_outputs(root,jobs,entries,source,window,retained):
    catalog, errors, ids = {}, [], set()
    groups=defaultdict(Counter)
    daily, daily_copies = {}, []
    listing_days = defaultdict(set)
    raw_status = defaultdict(Counter)
    physical_positions = defaultdict(set)
    logical_counts = Counter()
    eligibility_counts = Counter()
    pricify_table_counts = defaultdict(Counter)
    batch3_table_counts = defaultdict(Counter)
    conditions = Counter()
    for output,expected_sources,expected_counts,expected_eligible in jobs:
        relative=output["path"]
        path=root/relative
        table=table_id(relative)
        try:
            if table in catalog:
                raise ValueError("Duplicate table identity")
            if fingerprint(path)!=output["sha256"]:
                raise ValueError("Output fingerprint mismatch")
            nulls,lengths,statuses,eligibility = Counter(),Counter(),Counter(),Counter()
            currencies,markets,categories,measures,prices = set(),set(),set(),set(),set()
            with path.open(encoding="utf-8-sig",newline="") as stream:
                reader=csv.DictReader(stream,strict=True)
                if not reader.fieldnames or len(reader.fieldnames)!=len(set(reader.fieldnames)):
                    raise ValueError("Missing or duplicate CSV columns")
                for i,row in enumerate(reader,1):
                    if None in row or None in row.values():
                        raise ValueError(f"Row {i}: inconsistent column count")
                    dataset,record_id,status = row["dataset_id"],row["record_id"],row["disposition"]
                    position=int(row["source_row_number"])
                    try:
                        if dataset not in expected_sources or row["source_fingerprint"]!=source[dataset]["sha256"]:
                            raise ValueError("Source lineage mismatch")
                        if record_id in ids or record_id!=identity(row):
                            raise ValueError("Invalid or duplicate deterministic record ID")
                        ids.add(record_id)
                        member=row.get("archive_member","")
                        if dataset==HD:
                            retained[member].remove(position)
                        elif dataset!=PC:
                            if position > source[dataset]["physical"]:
                                raise ValueError("Source row exceeds physical record count")
                            physical_positions[dataset].add(position)
                        if check_row(row,table,window):
                            eligibility["headline_eligible"]+=1
                        if dataset==HD and status=="cleaned":
                            conditions[row["condition"]]+=1
                            if row["link"]:
                                listing_days[(row["link"],row["source_condition"])].add(row["observation_date"])
                        if table=="pricify_daily" or (table=="pricify_quarantine" and status=="equivalent_repeat"):
                            key=tuple(row[k] for k in DAILY_KEY)
                            value=tuple(row[k] for k in DAILY_VALUE)
                            if table=="pricify_daily":
                                if key in daily:
                                    raise ValueError("Repeated Pricify daily key")
                                daily[key]=value
                            else:
                                daily_copies.append((key,value))
                        if dataset == PC:
                            grain=row.get("table") or table.removeprefix("pricify_")
                            pricify_table_counts[grain][status]+=1
                        if relative.split("/")[-1].startswith("batch3_"):
                            batch3_table_counts[(dataset,row["table"])][status]+=1
                        if dataset not in (PC,HD) and not relative.split("/")[-1].startswith("batch3_"):
                            raw_status[dataset][status]+=1
                    except (ValueError,KeyError,ArithmeticError) as exc:
                        if len(errors)<100:
                            errors.append(f"{relative} record {i}: {exc}")
                    readiness_add(groups,table,row)
                    statuses[status]+=1
                    for flag in FLAGS[1:]:
                        eligibility[flag]+=row.get(flag)=="True"
                    currencies.add(row["currency"] or "not applicable")
                    markets.add(row["market"])
                    categories.add(row.get("category",""))
                    measures.add(row.get("measurement_unit") or row.get("unit",""))
                    prices.add(row.get("price_type",""))
                    for column,value in row.items():
                        if value:
                            lengths[column]=max(lengths[column],len(value))
                        else:
                            nulls[column]+=1
            counts_equal(statuses,expected_counts,relative)
            if eligibility["headline_eligible"]!=expected_eligible:
                raise ValueError("Headline count differs from audit")
            logical_counts.update(statuses)
            eligibility_counts.update(eligibility)
            role = CONTRACT.get(table,("source row or expanded audit record",
                "audit_review" if table.endswith("_review") else "quarantine","see source and record grain"))
            fallback_categories={c for k in expected_sources for c in entries[k]["hardware_categories"]}
            if table=="stanford_memory_context":
                fallback_categories={"HBM"}
            catalog[table]=dict(table_id=table,path=relative,source_dataset_ids=sorted(expected_sources),
                row_count=sum(statuses.values()),sha256=output["sha256"],grain=role[0],role=role[1],
                hardware_categories=sorted((categories-{""}) or fallback_categories),markets=sorted(markets),currencies=sorted(currencies),
                price_types=sorted(prices-{""}),measurement_units=sorted(measures-{""}) or [role[2]],measurement_contract=role[2],
                eligibility_fields=[f for f in FLAGS if f in reader.fieldnames],eligibility_counts=eligibility,dispositions=statuses,
                primary_key=["record_id"],candidate_keys=[list(DAILY_KEY)] if table=="pricify_daily" else [],
                product_identity_scope="dataset_id + source product_id (where supplied)",
                columns=[dict(name=k,sql_type=sql_type(k,lengths[k]),nullable=bool(nulls[k]),observed_blanks=nulls[k]) for k in reader.fieldnames],
                limitations=sorted({lim for k in expected_sources for lim in entries[k]["known_limitations"]}),
                redistribution_status={k:entries[k]["redistribution_status"] for k in sorted(expected_sources)})
        except (ValueError,KeyError,OSError,csv.Error,ArithmeticError) as exc:
            errors.append(f"{relative}: {exc}")
    if any(retained.values()):
        errors.append("HardwareDeals retained positions differ from first exact occurrence per snapshot")
    if any(daily.get(k)!=v for k,v in daily_copies):
        errors.append("Pricify equivalent repeat differs in product identity, market or retailer observation")
    for dataset,counts in raw_status.items():
        if counts!=Counter(source[dataset]["physical_dispositions"]):
            errors.append(f"{dataset}: PriceDrift per-source dispositions mismatch")
    for dataset,positions in physical_positions.items():
        if len(positions)!=source[dataset]["physical"]:
            errors.append(f"{dataset}: incomplete physical lineage")
    review=dict(hardwaredeals_recurring_listing_keys=sum(len(days)>1 for days in listing_days.values()),
                hardwaredeals_cleaned_conditions=conditions,pricify_daily_copies_compared=len(daily_copies),
                pricify_missing_daily_prices=catalog.get("pricify_daily",{}).get("columns",[]))
    review.update(notes=[
        "HardwareDeals retained positions match the first exact row of each snapshot; recurring listings remain.",
        "Pricify archive schema documents shared product IDs. All equivalent repeats matched retained product identity, market, currency, retailer, price and stock counts.",
        "PriceDrift counted exclusion, conflict exclusion and source availability normalization were checked per row.",
        "Stanford context, MemRadar matched changes, benchmark and launch references remain separate from headline prices.",
    ])
    review["pricify_missing_daily_prices"]=next((c["observed_blanks"] for c in review["pricify_missing_daily_prices"] if c["name"]=="price"),None)
    return catalog,errors,groups,logical_counts,eligibility_counts,review,pricify_table_counts,batch3_table_counts


def run(root=ROOT):
    start=perf_counter()
    registry_path=root/"config/dataset_registry.json"
    entries={e["dataset_id"]:e for e in load_registry(registry_path)}
    window=tuple(map(date.fromisoformat,read_json(registry_path)["analytical_window"]))
    inventory={r["dataset_id"]:r for r in read_json(root/"reports/dataset_inventory.json")["files"]}
    phase4=read_json(root/"reports/comprehensive_data_profile.json")["sources"]
    sources,jobs,hd,pc,batch3=read_audits(root)
    if set(entries)!=set(sources) or set(entries)!=set(inventory) or set(entries)!=set(phase4):
        raise ValueError("Registered, inventoried, profiled and processed source IDs differ")
    for k,source in sources.items():
        path=root/source["path"]
        if source["path"]!=entries[k]["relative_file_path"] or source["path"]!=inventory[k]["path"]:
            raise ValueError(f"{k}: source path mismatch")
        if source["sha256"]!=inventory[k]["sha256"] or fingerprint(path)!=inventory[k]["sha256"]:
            raise ValueError(f"{k}: raw fingerprint mismatch")
        if k not in (HD,PC) and len(load_rows(path,entries[k])[0])!=source["physical"]:
            raise ValueError(f"{k}: physical source count mismatch")
        if source["physical"]!=phase4[k]["raw_records"]:
            raise ValueError(f"{k}: Phase 4 physical count mismatch")
    physical=sum(s["physical"] for s in sources.values())
    if physical!=BASELINE:
        raise ValueError("Phase 4 record baseline mismatch")
    retained=archive_counts(root,sources,hd,pc)
    catalog,errors,groups,rows,eligible,review,pc_counts,b3_counts=scan_outputs(root,jobs,entries,sources,window,retained)
    if pc_counts!=pc["dispositions"]:
        errors.append("Pricify published grain/disposition totals differ from audit")
    for dataset,audit in batch3["datasets"].items():
        for table,counts in audit["tables"].items():
            if b3_counts[(dataset,table)]!=Counter({k:v for k,v in counts.items() if k not in FLAGS}):
                errors.append(f"{dataset}/{table}: published dispositions differ from audit")
    physically_removed=hd["dispositions"]["exact_repeat_removed"]
    extra_daily=pc["counts"]["nested_daily_in_scope"]
    extra_launch=pc["counts"]["launch_reference_fields"]
    extra_indices=pc["published_index_records"]
    extra_b3=sum(a["logical_records"]-a["raw_records"] for a in batch3["datasets"].values())
    logical=physical+extra_daily+extra_launch+extra_indices+extra_b3
    if sum(rows.values())+physically_removed!=logical:
        errors.append("Integrated physical-to-logical record bridge does not reconcile")
    equivalent=rows["equivalent_repeat"]+rows["exact_repeat"]
    excluded=rows["excluded"]+rows["out_of_scope"]
    dispositions=dict(cleaned=rows["cleaned"],excluded=excluded,duplicates=equivalent+physically_removed,
                      quarantined=sum(rows.values())-rows["cleaned"]-equivalent-excluded)
    warnings=[
        "HardwareDeals asking prices use changing listing populations; absence of an offer is not a zero price.",
        "Pricify covers a short historical span, and its weekly, daily, launch, and index measures are separate.",
        "Pricify has out-of-scope nested daily records and supplementary model summaries outside the canonical count.",
        "PriceDrift has uneven historical sampling and unknown availability; counted=no and conflicts are excluded from headline KPIs.",
        "Unknown currencies and markets remain unverified. eBay and ratioDB can support source-specific series only.",
        "Stanford methodologies and MemRadar price levels and matched changes need independent series.",
        "The catalogue reports licensing metadata from the registry. Source redistribution checks remain outstanding where marked unverified.",
    ]
    forecast=readiness_summary(groups,window[1])
    report=dict(source_count=len(sources),sources=sources,physical_records=physical,logical_records=logical,
                logical_bridge=dict(pricify_daily=extra_daily,pricify_launch=extra_launch,pricify_indices=extra_indices,
                    batch3_expansion=extra_b3,pricify_out_of_scope_children_outside_bridge=pc["counts"]["nested_daily_out_of_scope"],
                    pricify_supplementary_model_records_outside_bridge=pc["counts"]["supplementary_model_records_not_processed"]),
                published_rows=sum(rows.values()),published_dispositions=rows,logical_dispositions=dispositions,
                output_count=len(catalog),staging_table_count=sum(t in CONTRACT for t in catalog),
                price_fact_count=sum(t["role"]=="price_fact" for t in catalog.values()),
                eligible_rows_by_flag=eligible,raw_fingerprints_verified=len(sources),output_fingerprints_verified=len(catalog),
                validation_errors=errors,warnings=warnings,critical_review=review,
                forecast_screen_summary=forecast["summary"],warning_count=len(warnings),outputs={k:dict(path=t["path"],sha256=t["sha256"],rows=t["row_count"]) for k,t in catalog.items()},
                execution_seconds=round(perf_counter()-start,3))
    if not errors:
        write_json(root/"config/processed_catalog.json",dict(window=list(map(str,window)),tables=catalog))
        write_json(root/"reports/etl/post_etl_forecast_readiness.json",forecast)
    write_json(root/"reports/etl/consolidated_etl_report.json",report)
    print(f"{len(sources)} sources | {physical:,} physical | {logical:,} logical | {len(catalog)} verified outputs | {len(errors)} errors | {report['execution_seconds']} seconds")
    for error in errors[:20]:
        print(error)
    return int(bool(errors))


if __name__=="__main__":
    try:
        raise SystemExit(run())
    except (ValueError,KeyError,OSError,csv.Error) as exc:
        write_json(ROOT/"reports/etl/consolidated_etl_report.json",dict(validation_errors=[str(exc)],status="failed"))
        raise SystemExit(f"Processed validation failed: {exc}") from None
