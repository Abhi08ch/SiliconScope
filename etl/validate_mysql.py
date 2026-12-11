"""Check committed warehouse rows against the authoritative CSV catalogue."""
import json
from time import perf_counter

from sqlalchemy import text

if __package__:
    from .mysql_warehouse import (ROOT,DIMENSIONS,engine,server,safe_error,load_contract,ident,manifest_rows,
                                  table_counts,validate_manifest)
    from .core.records import write_json
else:
    from mysql_warehouse import (ROOT,DIMENSIONS,engine,server,safe_error,load_contract,ident,manifest_rows,
                                 table_counts,validate_manifest)
    from core.records import write_json

PRICE = {"pricedrift_cleaned":"price","hardwaredeals_cleaned":"price","pricify_daily":"price",
         "pricify_weekly":"week_close","stanford_memory_consumer":"analytical_price",
         "memradar_monthly_levels":"analytical_price","gpu_asking_prices":"analytical_price",
         "hdd_asking_prices":"analytical_price"}


def expected_values(info):
    nulls={c["name"]:c["observed_blanks"] for c in info["columns"]}
    currencies=set(info["currencies"])
    if nulls["currency"] and "not applicable" in currencies:
        currencies.remove("not applicable")
    return nulls,currencies,set(info["markets"])


def violations(connection,key,info,window):
    errors=[]
    nulls,currencies,markets=expected_values(info)
    table=ident(key)
    aggregate=", ".join(f"SUM({ident(name)} IS NULL)" for name in nulls)
    actual=connection.exec_driver_sql(f"SELECT {aggregate} FROM {table}").one()
    for (name,expected),number in zip(nulls.items(),actual,strict=True):
        if int(number or 0)!=expected:
            errors.append(f"{key}.{name}: NULL count differs")
    for column,expected in (("currency",currencies),("market",markets)):
        values={v for (v,) in connection.exec_driver_sql(f"SELECT DISTINCT {ident(column)} FROM {table}") if v is not None}
        if values!=expected:
            errors.append(f"{key}.{column}: observed attribution differs")
    joins = [
        ("dataset_id","dim_source","dataset_id"),
        ("date_key","dim_date","day"),
        ("hardware_key","dim_hardware","hardware_key"),
        ("product_key","dim_product","product_key"),
        ("market","dim_market","market"),
        ("currency","dim_currency","currency"),
    ]
    if "condition" in nulls:
        joins.append(("condition","dim_condition","condition"))
    for field,dimension,target in joins:
        column=ident(field)
        target_column=ident(target)
        source_scope=" AND d.dataset_id=t.dataset_id" if field=="product_key" else ""
        orphan=connection.exec_driver_sql(
            f"SELECT 1 FROM {table} t LEFT JOIN {ident(dimension)} d ON d.{target_column}=t.{column}{source_scope} "
            f"WHERE t.{column} IS NOT NULL AND d.{target_column} IS NULL LIMIT 1").first()
        if orphan:
            errors.append(f"{key}.{field}: orphan reference")
    invalid_dates=connection.exec_driver_sql(
        f"SELECT 1 FROM {table} WHERE date_key IS NOT NULL AND "
        + ("(observation_date IS NULL OR date_key<>observation_date)" if "observation_date" in nulls else
           "(observation_period IS NULL OR CHAR_LENGTH(observation_period)<>10 OR observation_period<>CAST(date_key AS CHAR))")
        + " LIMIT 1").first()
    if invalid_dates:
        errors.append(f"{key}: date key disagrees with source precision")
    if key in PRICE:
        price=ident(PRICE[key])
        if "observation_date" in nulls:
            period="observation_date"
            start,end=window
        elif key=="memradar_monthly_levels":
            period="observation_period"
            start,end=[d[:7] for d in window]
        else:
            period="observation_period"
            start,end=window
        invalid=connection.execute(text(
            f"SELECT 1 FROM {table} WHERE headline_eligible=1 AND ({price} IS NULL OR {price}<=0 "
            f"OR in_analytical_window<>1 OR {period} IS NULL OR {period} NOT BETWEEN :start AND :end "
            "OR currency IS NULL OR currency NOT IN ('USD','AUD')) LIMIT 1"),{"start":start,"end":end}).first()
    else:
        invalid=connection.exec_driver_sql(f"SELECT 1 FROM {table} WHERE headline_eligible=1 LIMIT 1").first()
    if invalid:
        errors.append(f"{key}: invalid headline record")
    return errors


def run(root=ROOT):
    start=perf_counter()
    tables,_,window=load_contract(root)
    source_audit=json.loads((root/"reports/etl/consolidated_etl_report.json").read_bytes())
    results,errors={},[]
    with engine(root).connect() as connection:
        version=server(connection)
        manifest=manifest_rows(connection)
        if manifest.keys()!=tables.keys():
            errors.append("Manifest does not cover the 20 authoritative tables")
        for key,info in tables.items():
            observed=table_counts(connection,key)
            try:
                validate_manifest(key,info,observed,manifest.get(key))
            except ValueError as exc:
                errors.append(str(exc))
            errors.extend(violations(connection,key,info,window))
            results[key]=dict(records=observed[0],headline_eligible=observed[1],source_file=info["path"],role=info["role"])
        union=" UNION ALL ".join(f"SELECT record_id FROM {ident(key)}" for key in tables)
        if connection.exec_driver_sql(f"SELECT record_id FROM ({union}) warehouse_ids GROUP BY record_id HAVING COUNT(*)>1 LIMIT 1").first():
            errors.append("Repeated deterministic ID across warehouse facts")
        dimensions={k:int(connection.exec_driver_sql(f"SELECT COUNT(*) FROM {ident(k)}").scalar_one()) for k in DIMENSIONS}
        stored={r[0]:int(r[1]) for r in connection.execute(text(
            "SELECT TABLE_NAME,COALESCE(DATA_LENGTH,0)+COALESCE(INDEX_LENGTH,0) FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'"))}
        views=sorted(r[0] for r in connection.execute(text(
            "SELECT TABLE_NAME FROM information_schema.VIEWS WHERE TABLE_SCHEMA=DATABASE()")))
        expected_views={line.split()[4] for line in (root/"sql/02_analytical_views.sql").read_text(encoding="utf-8-sig").splitlines()
                        if line.startswith("CREATE OR REPLACE VIEW ")}
        if not expected_views.issubset(views):
            errors.append("Missing required analytical views")
        for view in expected_views.intersection(views):
            connection.exec_driver_sql(f"SELECT * FROM {ident(view)} LIMIT 1").first()
    total=sum(v["records"] for v in results.values())
    headline=sum(v["headline_eligible"] for v in results.values())
    if total!=source_audit["logical_dispositions"]["cleaned"] or headline!=source_audit["eligible_rows_by_flag"]["headline_eligible"]:
        errors.append("Warehouse totals differ from consolidated ETL audit")
    storage={k:stored.get(k,0) for k in (*tables,*DIMENSIONS,"etl_load_manifest")}
    report=dict(status="failed" if errors else "passed",server_version=version,tables=results,dimensions=dimensions,
                views=sorted(expected_views.intersection(views)),records=total,headline_eligible=headline,
                estimated_storage_bytes=sum(storage.values()),storage_bytes_by_table=storage,
                storage_basis="MySQL information_schema estimated allocated data and index bytes",
                errors=errors,warnings=source_audit["warnings"],execution_seconds=round(perf_counter()-start,3))
    write_json(root/"reports/mysql_validation_report.json",report)
    print(f"{report['status']}: {total:,} records, {headline:,} source headline rows, {len(errors)} errors")
    return int(bool(errors))


if __name__=="__main__":
    try:
        raise SystemExit(run())
    except Exception as exc:
        error=safe_error(exc)
        write_json(ROOT/"reports/mysql_validation_report.json",dict(status="blocked",errors=[error],records=None,
                   estimated_storage_bytes=None,views=None))
        raise SystemExit(f"Warehouse validation failed: {error}") from None
