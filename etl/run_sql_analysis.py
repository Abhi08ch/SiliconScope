"""Execute Phase 8 SQL, validate reporting grains and capture reproducible results."""
from decimal import Decimal
import json
import re
from time import perf_counter

from sqlalchemy import text

if __package__:
    from .mysql_warehouse import ROOT,engine,ident,load_contract,server,table_counts,safe_error
    from .core.records import write_json
else:
    from mysql_warehouse import ROOT,engine,ident,load_contract,server,table_counts,safe_error
    from core.records import write_json

SERIES_KEY = "dataset_id series_id methodology market currency measurement_unit month_start"
MARTS = {
    "rpt_table_coverage": ("table_id","Committed source and headline coverage","One warehouse source table",
        "ETL manifest","QA scorecard","Headline shares reflect source-specific rules and distinct grains."),
    "rpt_gpu_condition_month": ("dataset_id month_start chipset brand product_condition marketplace market currency",
        "GPU asking-price cohorts","Source/month/chipset/brand/condition/marketplace/market/currency",
        "HardwareDeals eligible listing observations grouped by UPPER(TRIM(chipset)); pooled directly from listing rows","Condition and volatility comparisons",
        "No seller geography inferred. Repeat appearances on different days can contribute. October ends on the 21st."),
    "rpt_aud_retailer_daily_spread": ("dataset_id product_id observation_date market currency product_condition",
        "Same-day price spreads","Source product/day/market/currency/condition",
        "PriceDrift eligible in-stock comparable retailer observations","Retailer spread drilldown",
        "Require two known in-stock retailers. Drop unresolved inconsistent prices within the same retailer/day."),
    "rpt_pricify_latest_available": ("dataset_id category product_id market currency",
        "Latest verified available US price","Source category/product/market/currency",
        "Pricify daily lowest offer when known in stock","Product price lookup",
        "Latest captured date can vary by product. Daily lows do not represent all offers."),
    "rpt_gpu_msrp_premium": ("record_id","Observed asking premium to cited reference","Verified retailer-feed offer",
        "GPU listing feed's own model and VRAM reference MSRP","Offer/MSRP comparison",
        "Reference MSRP can be a chip-family starting price. Market is unverified. Board-level variants may carry different premiums."),
    "rpt_monthly_memory_series": (SERIES_KEY,"Monthly RAM and storage prices","Source/series/method/market/currency/unit/month",
        "MemRadar reported monthly levels and Stanford average of eligible source prices within month","Time-series reporting",
        "USD per product and price per GB are separate measures. Historical methods and catalog composition vary."),
    "rpt_current_monthly_candidates": (SERIES_KEY,"Current monthly screening candidates","Source/series/method/market/currency/unit/month",
        "Eligible MemRadar monthly levels and Stanford Keepa series identified in post-ETL readiness","Model input screening",
        "November 2026 assessment. Coverage screen alone does not establish forecast accuracy."),
    "rpt_pricify_published_indices": ("dataset_id index_id observation_date","Published index levels","Source index/day",
        "Pricify daily chained values or published levels","Index charts with separate units",
        "Unitless values and launch-premium percentages have no currency. Do not aggregate incompatible indices."),
    "rpt_memradar_matched_changes": ("dataset_id segment comparison_month base_month metric_id metric_version",
        "Same-product year-over-year changes","Source/segment/month/base month/metric/version",
        "MemRadar median paired-product change and quartiles","Matched-change scorecard",
        "Values are percentages as published. Preserve matched counts and kept catalog limits."),
}


CPU_MARTS = {
    "rpt_cpu_brand_price_panel": (
        "dataset_id segment brand market currency product_condition period_start period_end",
        "Compare equal-product asking-price means for sampled Australian CPU assortments",
        "Source/segment/brand/market/currency/condition/inclusive reporting period",
        "PriceDrift headline-eligible CPU offers. Average each source product first, then weight products equally.",
        "Power BI CPU brand and segment comparison",
        "Fixed Sep–Nov 2026 panel. Different products and performance tiers prevent an estimate of like-for-like brand premium.",
    ),
    "rpt_cpu_performance_value": (
        "dataset_id product_id market currency",
        "Compare CPU Mark points per USD for uniquely matched CPUs",
        "One latest Pricify CPU quote per source-scoped product/market/currency",
        "Latest priced in-stock Pricify low and unique full-name CPU Mark match after case folding and outer trimming.",
        "Power BI CPU performance and captured retail value",
        "Manufacturer comes from Pricify. Scores are from February 2024. Pricing dates vary by CPU. Results describe matched products only.",
    ),
    "rpt_cpu_benchmark_coverage": (
        "dataset_id market currency",
        "Disclose the coverage and vintage of the CPU exact-match comparison",
        "One Pricify priced CPU scope per source/market/currency for the fixed CPU Mark reference",
        "All eligible latest Pricify CPU lows compared with the same unique exact matches as rpt_cpu_performance_value.",
        "Power BI benchmark coverage KPI and vintage annotation",
        "Coverage is stored as percentage points (32.90 means 32.90%). Unmatched includes ambiguous names. Match coverage is not market coverage.",
    ),
}


def json_value(value):
    if isinstance(value,Decimal):
        return format(value,"f")
    if hasattr(value,"isoformat"):
        return value.isoformat()
    return value


def statements(sql):
    """Strip standalone comments from project-owned scripts with simple statements."""
    clean="\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    return [part.strip() for part in clean.split(";") if part.strip()]


def named_queries(folder):
    queries={}
    for path in sorted(folder.glob("*.sql")):
        sql=path.read_text(encoding="utf-8-sig")
        pieces=re.split(r"^-- query: ([a-z0-9_]+)\s*$",sql,flags=re.M)
        if pieces[0].strip() or len(pieces)==1:
            raise ValueError(f"Missing query identifier in {path.name}")
        for name,body in zip(pieces[1::2],pieces[2::2],strict=True):
            query,=statements(body)
            if name in queries or not query.startswith(("SELECT","WITH")):
                raise ValueError(f"Invalid analysis query {name}")
            queries[name]=(path.name,query)
    return queries


def counts(connection,tables):
    return {name:table_counts(connection,name) for name in tables}


def temporal_fixture(connection,queries):
    """Exercise the actual change and rolling SQL on intentionally gapped periods."""
    fixture="""fixture AS (
 SELECT 'fixture' AS dataset_id,'series' AS series_id,'method' AS methodology,'unknown' AS market,
        'USD' AS currency,'per item' AS measurement_unit,CAST('2025-11-01' AS DATE) AS month_start,5 AS price_value
 UNION ALL SELECT 'fixture','series','method','unknown','USD','per item','2026-09-01',8
 UNION ALL SELECT 'fixture','series','method','unknown','USD','per item','2026-11-01',10
)"""
    change=queries["month_and_year_changes"][1].replace("rpt_current_monthly_candidates","fixture")
    rolling=queries["consecutive_rolling_memory"][1].replace("rpt_monthly_memory_series","fixture")
    actual=[]
    for query in (change,rolling):
        actual.append(connection.execute(text(query.replace("WITH ","WITH "+fixture+", ",1))).mappings().one())
    return dict(gapped_mom_is_null=actual[0]["mom_pct"] is None,
                exact_prior_year_matches=actual[0]["yoy_pct"]==100,
                gapped_rolls_are_null=actual[1]["rolling_3_month"] is None and actual[1]["rolling_12_month"] is None)


def mart_catalog(connection,marts=MARTS):
    result={}
    for view,(key,purpose,grain,method,usage,limits) in marts.items():
        key=key.split()
        columns=[dict(name=r["Field"],data_type=r["Type"],nullable=r["Null"]=="YES")
                 for r in connection.exec_driver_sql(f"SHOW COLUMNS FROM {ident(view)}").mappings()]
        names={c["name"] for c in columns}
        key_sql=",".join(map(ident,key))
        null_key=" OR ".join(f"{ident(col)} IS NULL" for col in key)
        start=perf_counter()
        extra = (",SUM(observations),SUM(CASE WHEN market<>'unknown' THEN observations ELSE 0 END)"
                 if view=="rpt_gpu_condition_month" else "")
        stats = connection.exec_driver_sql(
            f"SELECT COUNT(*),COUNT(DISTINCT {key_sql}),COALESCE(SUM({null_key}),0){extra} FROM {ident(view)}").one()
        number,distinct_keys,nulls = stats[:3]
        result[view]=dict(purpose=purpose,grain=grain,columns=columns,candidate_key=key,
            row_count=number,distinct_keys=distinct_keys,null_key_rows=int(nulls),
            supported_filters=sorted(names.intersection(set(key)|{"market","currency","category","brand","observation_date",
                "month_start","product_condition","measurement_unit","marketplace","segment","methodology",
                "manufacturer","period_start","period_end","benchmark_snapshot_date"})),
            currency_market_rules=("Use recorded market/currency and keep them in grouping keys. Blank index currency is nonmonetary."
                                   if "market" in names else "Manifest coverage counts contain no monetary measures."),
            methodology=method,intended_use=usage,known_limitations=limits,
            grain_check_seconds=round(perf_counter()-start,3))
        if extra:
            result[view]["listing_observations"] = int(stats[3] or 0)
            result[view]["listings_with_assigned_market"] = int(stats[4] or 0)
        print(view,number,flush=True)
    return result


def check_marts(connection,catalog,fixture,before,after):
    checks=dict(fixture,
        unique_reporting_grains=all(m["row_count"]==m["distinct_keys"] and m["null_key_rows"]==0 for m in catalog.values()),
        source_counts_unchanged=before==after,
        manifest_reconciled=before=={
            row[0]:tuple(map(int,row[1:])) for row in connection.exec_driver_sql(
                "SELECT table_id,loaded_records,headline_records FROM etl_load_manifest")},
        hardwaredeals_eligible_rows_preserved=catalog["rpt_gpu_condition_month"]["listing_observations"]==before["hardwaredeals_cleaned"][1],
        hardwaredeals_market_remains_unknown=catalog["rpt_gpu_condition_month"]["listings_with_assigned_market"]==0,
        gpu_msrp_eligible=connection.exec_driver_sql(
            "SELECT COUNT(*) FROM rpt_gpu_msrp_premium m JOIN gpu_asking_prices p ON p.record_id=m.record_id "
            "WHERE p.headline_eligible<>1 OR p.source_verification_status<>'retailer_feed'").scalar_one()==0,
        aud_spreads_attributed=connection.exec_driver_sql(
            "SELECT COUNT(*) FROM rpt_aud_retailer_daily_spread WHERE market<>'Australia' OR currency<>'AUD'").scalar_one()==0,
        avail_prices_verified=connection.exec_driver_sql(
            "SELECT COUNT(*) FROM rpt_pricify_latest_available m JOIN pricify_daily d ON m.record_id=d.record_id "
            "WHERE d.headline_eligible<>1 OR m.market<>'United States' OR m.currency<>'USD' "
            "OR m.retailers_in_stock<=0 OR m.price IS NULL").scalar_one()==0,
        candidates_have_no_missing_prices=connection.exec_driver_sql(
            "SELECT COUNT(*) FROM rpt_current_monthly_candidates WHERE price_value IS NULL OR currency<>'USD'").scalar_one()==0)
    return checks


def run(root=ROOT):
    start=perf_counter()
    queries=named_queries(root/"sql/analysis")
    tables,_,window=load_contract(root)
    query_results={}
    with engine(root).connect() as connection:
        version=server(connection)
        before=counts(connection,tables)
        for script in ("04_reporting_views.sql","05_cpu_reporting_views.sql"):
            for statement in statements((root/"sql"/script).read_text(encoding="utf-8-sig")):
                connection.execute(text(statement))
        connection.commit()
        for key,(script,query) in queries.items():
            began=perf_counter()
            try:
                rows=connection.execute(text(query)).mappings().all()
                query_results[key]=dict(script=f"sql/analysis/{script}",status="passed",
                    rows_returned=len(rows),sample=[{k:json_value(v) for k,v in r.items()} for r in rows],
                    execution_seconds=round(perf_counter()-began,3))
                print(key,len(rows),query_results[key]["execution_seconds"],flush=True)
            except Exception as exc:
                native=getattr(exc,"orig",None)
                message=native.args[1] if native and len(native.args)>1 and isinstance(native.args[0],int) else safe_error(exc)
                query_results[key]=dict(script=f"sql/analysis/{script}",status="failed",error=message)
                print(key,safe_error(exc),flush=True)
        catalogue=mart_catalog(connection,MARTS | CPU_MARTS)
        plans={}
        for key in ("ddr4_ddr5_per_gb","recent_vs_historical_median","gpu_listing_percentiles"):
            start_plan=perf_counter()
            plan=connection.execute(text("EXPLAIN FORMAT=JSON "+queries[key][1])).scalar_one()
            plans[key]=dict(explain_seconds=round(perf_counter()-start_plan,3),
                query_execution_seconds=query_results[key].get("execution_seconds"),optimizer_plan=json.loads(plan))
        fixture=temporal_fixture(connection,queries)
        after=counts(connection,tables)
        checks=check_marts(connection,catalogue,fixture,before,after)
    source_audit=json.loads((root/"reports/mysql_validation_report.json").read_bytes())
    warnings=source_audit["warnings"]+[
        "HardwareDeals October statistics cover only October 1–21 and represent asking prices.",
        "Strict benchmark matching uses full names and a unique reference. The February 2024 benchmark snapshots limit comparisons with late 2026 prices.",
        "Latest published observations are archive snapshots and may differ from prices available today.",
    ]
    failures=[k for k,result in query_results.items() if result["status"]!="passed"]
    checks["business_queries_succeeded"]=not failures
    checks["validated_source_totals_match"]=sum(r[0] for r in after.values())==source_audit["records"] and sum(
        r[1] for r in after.values())==source_audit["headline_eligible"]
    errors=[key for key,passed in checks.items() if not passed]+failures
    report=dict(server_version=version,analytical_window=window,query_count=len(queries),
        queries_passed=len(queries)-len(failures),reporting_views={k:v["row_count"] for k,v in catalogue.items()},
        query_results=query_results,performance=plans,source_counts={k:dict(rows=r[0],headline=r[1]) for k,r in after.items()},
        checks=checks,errors=errors,warnings=warnings,execution_seconds=round(perf_counter()-start,3))
    write_json(root/"config/reporting_catalog.json",dict(analytical_window=window,views=catalogue))
    write_json(root/"reports/sql_analysis_summary.json",report)
    print(f"{report['queries_passed']}/{len(queries)} queries passed. {len(catalogue)} reporting views. {len(errors)} errors.",flush=True)
    return int(bool(errors))


if __name__=="__main__":
    try:
        raise SystemExit(run())
    except Exception as exc:
        raise SystemExit(f"Reporting run failed: {safe_error(exc)}") from None
