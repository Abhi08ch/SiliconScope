"""Run registry-selected adapters and publish summary-only quality reports."""
from datetime import datetime, timezone
import json
import zipfile
import platform
import time

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .sources import profile_source
from validate_registry import load_registry, fingerprint, metadata_errors, inspect_structure


def profile_one(root, entry, window, previous):
    path = root / entry["relative_file_path"]
    result = dict(source_file=entry["relative_file_path"],source_methodology=entry["price_type"],
                  limitations=entry["known_limitations"],failures=[],tables={},raw_records=None)
    try:
        result["sha256"] = fingerprint(path)
        result["fingerprint_status"] = ("no prior fingerprint" if previous is None else
                                        "unchanged" if previous==result["sha256"] else "changed since inventory")
        issues = metadata_errors(entry)
        if issues:
            raise ValueError(f"Invalid metadata: {issues}")
        schema_failures = []
        try:
            inspect_structure(path,entry)
        except (ValueError, KeyError) as exc:
            if entry["file_format"] != "zip":
                raise
            schema_failures.append(dict(error=f"Archive structure: {exc}"))
        result.update(profile_source(entry,path,window))
        result["failures"].extend(schema_failures)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, zipfile.BadZipFile) as exc:
        result["failures"].append(dict(error=str(exc)))
    return result


def workbook(path, sources):
    book=Workbook()
    book.remove(book.active)
    headers={
        "Executive Summary":["Dataset","Raw records","Logical tables","Failures","Fingerprint check"],
        "Dataset Inventory":["Dataset","File","SHA-256","Role","Market","Currency"],
        "Data Quality":["Dataset","Table","Records","Columns","Invalid dates","Malformed numerics","Nonfinite numerics"],
        "Missing Values":["Dataset","Table","Column","Inferred types","Missing","Missing %"],
        "Duplicate Analysis":["Dataset","Table","Exact repeats","Key repeats","Conflicting keys","Incomplete keys"],
        "Date Coverage":["Dataset","Table","First","Last","Distinct dates","Inside","Outside","Invalid","Missing","Undated reference","Missing months","Longest monthly run"],
        "Monthly Coverage":["Dataset","Table","Month","Records"],
        "Numerical Validation":["Dataset","Table","Field","Valid","Missing","Malformed","Nonfinite","Nonpositive","Invalid quantities"],
        "Source Methodology":["Dataset","Price type","Source","Attribution URL","Limitations"],
        "Archive Summary":["Dataset","Summary","Group or member","Count"],
        "Forecast Readiness":["Dataset","Table","Series dimensions","Measure","Currency","Unit","Rows","Valid in window","Distinct usable dates","Longest monthly run","Longest daily run","Backtest screen","Two-year monthly history","Min","Median","Mean","Max","P05","P95","Quantile method"],
        "Issues and Actions":["Dataset","Table","Issue","Count or detail","Action"],
    }
    for title,columns in headers.items():
        book.create_sheet(title).append(columns)
    for name,r in sources.items():
        e=r["registry"]
        def add(sheet,*values):
            book[sheet].append([name,*values])
        add("Executive Summary",r["raw_records"],len(r["tables"]),len(r["failures"]),r.get("fingerprint_status"))
        add("Dataset Inventory",r["source_file"],r.get("sha256"),e["dataset_role"],e["market"],e["currency"])
        add("Source Methodology",e["price_type"],e["source_name"],e["source_url"]," ".join(e["known_limitations"]))
        for f in r["failures"]:
            add("Issues and Actions",None,"Processing failure",str(f),"Inspect source/member.")
        for group,counts in r.get("source_details",{}).items():
            if isinstance(counts,dict) and e["file_format"]=="zip":
                for member,n in counts.items():
                    add("Archive Summary",group,member,n)
        for table,t in r["tables"].items():
            nums=t["numerical_validation"]
            dates=t["dates"]
            c=t["coverage"]
            malformed=sum(n.get("malformed",0) for n in nums.values())
            add("Data Quality",table,t["rows"],len(t["columns"]),dates.get("invalid",0),malformed,sum(n.get("nonfinite",0) for n in nums.values()))
            for k,v in t["columns"].items():
                add("Missing Values",table,k,", ".join(v["inferred_types"]),v["missing"],v["missing_pct"])
            add("Duplicate Analysis",table,t["exact_duplicates"],t["key_duplicates"],t["conflicting_keys"],t["incomplete_keys"])
            add("Date Coverage",table,c.get("first"),c.get("last"),c.get("distinct_dates"),*[dates.get(k,0) for k in ("inside","outside","invalid","missing","not_applicable")],len(c.get("missing_months",[])),c.get("longest_month_run"))
            for month,count in c.get("monthly",{}).items():
                add("Monthly Coverage",table,month,count)
            for field,n in nums.items():
                add("Numerical Validation",table,field,*[n.get(k,0) for k in ("valid","missing","malformed","nonfinite","nonpositive","invalid_quantity")])
            for label,n in [("Invalid date",dates.get("invalid")),("Numerical parse failure",malformed),("Conflicting business keys",t["conflicting_keys"])]:
                if n:
                    add("Issues and Actions",table,label,n,"Review affected source observations before modelling.")
            for s in t["series"]:
                u=s["usable_window_coverage"]
                stats=s["statistics"] or {}
                add("Forecast Readiness",table,json.dumps(s["group"],ensure_ascii=False),s["field"],s["currency"],s["unit"],s["rows"],s["valid_in_window"],u.get("distinct_dates",0),u.get("longest_month_run",0),u.get("longest_daily_run",0),s["backtest_screen"],s["annual_seasonality_history"],*[stats.get(k) for k in ("min","median","mean","max","p05","p95")],stats.get("quantile_method"))
    for sheet in book:
        sheet.freeze_panes="C2"
        sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]:
            cell.font=Font(bold=True,color="FFFFFF")
            cell.fill=PatternFill("solid",fgColor="184862")
        for i,title in enumerate(headers[sheet.title],1):
            width=max([len(title)]+[len(str(row[i-1].value or "")) for row in sheet.iter_rows(min_row=2,max_row=min(25,sheet.max_row))])
            sheet.column_dimensions[get_column_letter(i)].width=min(65,width+3)
    book.save(path)


def run(root):
    start=time.monotonic()
    registry=root/"config/dataset_registry.json"
    entries=load_registry(registry)
    window=json.loads(registry.read_text())["analytical_window"]
    inventory=json.loads((root/"reports/dataset_inventory.json").read_text())
    previous={f["dataset_id"]:f["sha256"] for f in inventory["files"]}
    sources={}
    for e in entries:
        name=e["dataset_id"]
        r=profile_one(root,e,window,previous.get(name))
        r["reconciliation"] = {"physical_source_records": r["raw_records"],
                               "logical_table_records": {table: t["rows"] for table,t in r["tables"].items()}}
        warnings = []
        for table,t in r["tables"].items():
            for issue,count in [("exact duplicate occurrences", t["exact_duplicates"]),
                                ("conflicting business keys", t["conflicting_keys"]),
                                ("invalid dates", t["dates"].get("invalid")),
                                ("malformed numeric fields", sum(n.get("malformed",0) for n in t["numerical_validation"].values()))]:
                if count:
                    warnings.append(dict(table=table,issue=issue,count=count))
        if r.get("fingerprint_status") != "unchanged":
            warnings.append(dict(issue=r.get("fingerprint_status")))
        for table,t in r["tables"].items():
            for metric,n in t["numerical_validation"].items():
                if n.get("invalid_quantity"):
                    warnings.append(dict(table=table,field=metric,issue="invalid quantity",count=n["invalid_quantity"]))
        r["quality_warnings"] = warnings
        sources[name]=r
        r["registry"]=e
        print(name,r["raw_records"],len(r["failures"]),flush=True)
    result=dict(generated_utc=datetime.now(timezone.utc).isoformat(),python=platform.python_version(),window=window,
                profiling_seconds=round(time.monotonic()-start,2),sources=sources,
                method="Exact full-source counts; archive keys compared within historical snapshot/release only. Null key components excluded from collision counts. Counts, minima, maxima and arithmetic means use all finite parsed values. Quantiles use all values up to 8192 per group, then a seeded uniform reservoir explicitly labeled approximate; 3-IQR fences are investigation flags. Coverage counts dates at source resolution (month labels represented by month start).",
                readiness_method="Independent field, currency, unit and series dimensions. In-window positive finite prices or finite change metrics. Coverage screen: 24 consecutive observed months or 90 consecutive days. Two years is a history screen only; seasonality, stable basket composition and predictive performance remain untested.",
                reconciliation="Physical CSV records exclude headers and documented preambles; Logical Increments includes structural records. GPU archive counts only dated listings; Pricify counts weekly product records across categories. Daily child records and alternative table views are not additive. JSON index counts segment records.")
    with (root/"reports/comprehensive_data_profile.json").open("w",encoding="utf-8") as stream:
        json.dump(result,stream,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    workbook(root/"excel/Comprehensive_Data_Quality_Report.xlsx",sources)
    return int(any(s["failures"] for s in sources.values()))
