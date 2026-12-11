"""Source adapters keep physical records, logical observations and measurement bases explicit."""
from collections import Counter, defaultdict
from datetime import date, timedelta
import io
import csv
import json
import re
import zipfile

from .metrics import Table, number, parse_day


def csv_rows(path, prefix=None):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        lines = (line for line in stream if not line.startswith(prefix)) if prefix else stream
        return list(csv.DictReader(lines))


def build_blocks(records):
    counts, output = Counter(), []
    snapshot = None
    for row in records:
        if len(row)!=7:
            counts["invalid_width"] += 1
            snapshot = None
        elif row[0]:
            day = parse_day(row[0])
            snapshot = None
            if day and row[1:] == ["Tier","Graphics","CPU","Motherboard","RAM","Total"]:
                counts["valid_headers"] += 1
                snapshot = day
            elif day and "FAILED" in row[1]:
                counts["failed_headers"] += 1
            else:
                counts["invalid_headers"] += 1
        elif not any(row):
            counts["empty"] += 1
        elif snapshot and row[1]:
            item = dict(zip(("marker","tier","graphics","cpu","motherboard","ram","total"),row))
            item["snapshot"] = snapshot
            for field in ("graphics","cpu","motherboard","ram","total"):
                match = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s*$",item[field])
                item[field+"_amount"] = match[1] if match else ""
                if not match:
                    counts[field+"_parse_failures"] += 1
            output.append(item)
        else:
            counts["unassociated"] += 1
    return counts,output


def unpivot(rows):
    return [dict(Date=r["Date"],segment=k,value=v) for r in rows for k,v in r.items() if k!="Date"]


def historical_week(name):
    return bool(re.fullmatch(r"[^/]+/data/\d{4}/W\d{2}/json/[^/]+\.json",name))


def profile_source(entry, path, window):
    tables = defaultdict(lambda: Table(window))
    notes, failures = {}, []
    raw = 0
    name = entry["dataset_id"]
    keys = entry["candidate_business_keys"]
    cur = entry["currency"]
    if name == "logicalincrements_history_2013_to_2024":
        with path.open(encoding="utf-8-sig",newline="") as stream:
            rows = list(csv.reader(stream))
        raw = len(rows)
        fields = ["date_marker","tier","graphics","cpu","motherboard","ram","total"]
        tables["physical source rows"].batch(dict(zip(fields,row)) for row in rows)
        notes["record_classification"], builds = build_blocks(rows)
        tables["builds"].batch(builds,date_field="snapshot",keys=["snapshot","tier"],dimensions=["tier"],
                               groups=["tier"],measures=[k+"_amount" for k in ("graphics","cpu","motherboard","ram","total")],unit="source dollars")
    elif entry["file_format"] == "zip":
        with zipfile.ZipFile(path) as archive:
            notes["member_count"] = len(archive.infolist())
            processed = {}
            excluded = Counter()
            categories = Counter()
            out_of_scope = Counter()
            flags = Counter()
            for member in archive.namelist():
                if member.endswith("/"):
                    continue
                gpu = name == "gpu_deals_main"
                if gpu:
                    match = re.fullmatch(r"[^/]+/historical-gpu-deals-data/GPU-(.+)\.json",member)
                    if not match:
                        excluded["current snapshot" if member.endswith("current-gpu-deals.json") else "documentation or other"] += 1
                        continue
                elif member.endswith("/indices/pricify-indices.csv"):
                    with archive.open(member) as stream:
                        index_rows = list(csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")))
                    for record in index_rows:
                        record["level_unit"] = record.pop("unit")
                    tables["published indices"].batch(index_rows, date_field="day", keys=["index","day"],
                        groups=["index","level_unit"], dimensions=["index","level_unit"], measures=["value","level"],
                        numeric=["measured"], nonprice=["level"], currency="index-specific",
                        unit={"value":"chained index", "level":"see series level_unit"})
                    notes["index_records_separate_from_weekly_products"] = len(index_rows)
                    continue
                elif not historical_week(member):
                    role = next((s for s in ("latest","forecasts","indices","quality") if "/"+s+"/" in member),"Excel release" if member.endswith(".xlsx") else "ancillary")
                    excluded[role] += 1
                    continue
                try:
                    with archive.open(member) as f:
                        doc = json.load(f)
                    if gpu:
                        day = parse_day(match[1])
                        if not day or not isinstance(doc,list) or not all(isinstance(r,dict) for r in doc):
                            raise ValueError("Invalid dated listing snapshot")
                        for r in doc:
                            title = str(r.get("title","")).lower()
                            flags["possible_bundle"] += bool(re.search(r"\bbundle\b|\bset of\b|\blot of\b",title))
                            flags["possible_accessory"] += bool(re.search(r"\b(backplate|waterblock|cooler only|box only|heatsink)\b",title))
                            r["snapshot"] = day
                        raw += len(doc)
                        processed[day] = len(doc)
                        tables["historical listings"].batch(doc,date_field="snapshot",keys=keys,groups=["chipset","condition","source"],
                            dimensions=["currency","condition","source","brand","chipset","vram_gb"],measures=["price","$/gb"],numeric=["vram_gb"],
                            unit={"price":"per listing","$/gb":"per GB"})
                    else:
                        weekly, daily = [], []
                        products = doc["products"]
                        processed[member] = len(products)
                        raw += len(products)
                        for r in products:
                            cat = r.get("category")
                            categories[cat] += 1
                            if cat not in ("cpu","gpu","ram","ssd","hdd","ecc"):
                                out_of_scope[cat] += 1
                                continue
                            base = dict(site=doc["site"],week=doc["week"],currency=doc["currency"],
                                        category=cat,product_id=r["product_id"])
                            weekly.append({**r,**base,"week_end":doc["to"]})
                            daily.extend({**d,**base} for d in r.get("daily",[]))
                        group = ["site","category","product_id"]
                        tables["weekly products"].batch(weekly,date_field="week_end",keys=keys,groups=group,dimensions=["category","site","maker","product_id"],
                            measures=["week_low","week_open","week_close","week_high","typical_price_end","launch_price"],unit="per product")
                        tables["nested daily prices"].batch(daily,date_field="date",keys=["date","site","product_id"],groups=group,
                            dimensions=["category","site","low_store"],measures=["low"],unit="per product")
                except (ValueError,TypeError,KeyError,OSError,zipfile.BadZipFile) as exc:
                    failures.append(dict(member=member,error=str(exc)))
            notes.update(processed_members=processed,excluded_members=excluded,category_counts=categories,out_of_scope_weekly_products=out_of_scope,listing_flags=flags)
            if name=="gpu_deals_main" and processed:
                start,end = map(date.fromisoformat,[min(processed),max(processed)])
                notes["missing_snapshot_days"] = [str(start+timedelta(days=i)) for i in range((end-start).days+1) if str(start+timedelta(days=i)) not in processed]
    elif entry["file_format"]=="json":
        doc=json.loads(path.read_bytes())
        rows=list(doc["records"].values())
        raw=len(rows)
        tables["paired changes"].batch(rows,date_field="month",keys=keys,groups=["segment"],dimensions=["segment"],measures=["median","p25","p75"],
            numeric=["pair_count","n"],nonprice=["median","p25","p75"],currency="not applicable",unit="paired relative change (source scale)")
    else:
        rows=csv_rows(path,entry.get("comment_prefix"))
        raw=len(rows)
        options=dict(keys=keys,currency=cur)
        table="observations"
        if "counted" in entry["expected_columns"]:
            options.update(date_field="observed_at",groups=["product_id","retailer","condition","counted"],dimensions=["product_id","retailer","brand","condition","counted","availability"],
                           measures=["price_aud"],numeric=["capacity_gb"],unit="per product")
            notes["capacity_applicability"]="not applicable for CPU" if name.startswith("cpu") else "product capacity"
        elif name=="memory_prices":
            for r in rows:
                r["scope"]="HBM/context" if r["category"]=="HBM" else "consumer series"
                r["currency"]="USD" if r["unit"].startswith("USD") else "not applicable"
            options.update(date_field="date",groups=["scope","category","series","source","metric"],dimensions=["scope","category","series","source","unit","currency"],
                           measures=["value"],numeric=["n_samples","capacity_gb","unit_price_usd"],integers=["n_samples"])
        elif name.startswith("ratiodb"):
            tables["physical wide rows"].batch(rows,date_field="Date",keys=keys)
            rows=unpivot(rows)
            options.update(date_field="Date",keys=["Date","segment"],groups=["segment"],dimensions=["segment"],measures=["value"],unit="per TB" if "ssd" in name else "per GB")
            table="segment observations"
        elif name.startswith("memradar"):
            options.update(date_field="month",groups=["segment"],dimensions=["segment","product_count"],measures=["median_price_usd","median_usd_per_gb"],
                           numeric=["product_count"],integers=["product_count"],unit={"median_price_usd":"per product","median_usd_per_gb":"per GB"})
        elif name.endswith("mark_20240222"):
            options.update(dimensions=keys,numeric=entry["expected_columns"][1:])
            table="undated benchmark reference"
        elif name=="gpu_time_series":
            options.update(date_field="Month",groups=["GPU"],dimensions=["GPU"],measures=["eBay Price"],numeric=["QTY Sold"],integers=["QTY Sold"],unit="monthly sold-price statistic")
        elif name=="gpu_26_years":
            for r in rows:
                r["bus_width_bits"] = re.sub(r"-bit$", "", r["Memory_Bus_Width"])
                r["release_month"]=r["Released_Year"]+"-"+r["Released_Month"].zfill(2)
            options.update(date_field="release_month",groups=["Manufacturer","OEM","GPU_Name"],dimensions=["Manufacturer","GPU_Name"],measures=["MSRP_USD"],
                           numeric=[k for k in entry["expected_columns"] if k not in ("Manufacturer","OEM","GPU_Name","Architecture","Codename","Memory_Type","PCIe","Notes","Stock_Date","Stock_Price") and k not in ("MSRP_USD","Memory_Bus_Width")]+["bus_width_bits"],unit="launch MSRP")
            tables["stock reference"].batch(rows,date_field="Stock_Date",keys=keys,numeric=["Stock_Price"])
        else:
            options.update(date_field="capture_date_utc",groups=["product_id","seller","verification_status"],dimensions=["product_id","seller","verification_status"],
                           measures=entry["price_fields"],unit={k:("per TB" if k=="usd_per_tb" else "per product") for k in entry["price_fields"]},
                           numeric=["capacity_tb"] if name.startswith("hdd") else ["vram_gb","premium_pct"])
            if name.startswith("hdd"):
                discrepancies=0
                for row in rows:
                    price,cap,rate=[number(row[k])[0] for k in ("price_usd","capacity_tb","usd_per_tb")]
                    if None not in (price,cap,rate) and cap>0 and abs(price/cap-rate)>0.011:
                        discrepancies+=1
                notes["per_tb_discrepancies_over_0.011"]=discrepancies
            else:
                notes["capacity_price_consistency"]="No reported per-capacity price to compare."
        tables[table].batch(rows,**options)
        if "counted" in entry["expected_columns"]:
            counts = Counter()
            for r in rows:
                day = parse_day(r["observed_at"])
                if day:
                    counts[day[:4]] += 1
            notes["historical_sampling"] = {"rows_by_observed_year": counts,
                "least_sampled_observed_year": min(counts, key=counts.get) if counts else None,
                "most_sampled_observed_year": max(counts, key=counts.get) if counts else None}
    return dict(raw_records=raw,tables={k:v.report() for k,v in tables.items()},source_details=notes,failures=failures)
