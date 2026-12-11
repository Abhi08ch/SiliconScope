"""Load all catalogue facts in a single recoverable MySQL 8 transaction."""
import argparse
import json
from time import perf_counter

from sqlalchemy import text

if __package__:
    from .mysql_warehouse import (
        ROOT,DIMENSIONS,LINKS,columns,csv_chunks,dimensions,engine,execute_sql,ident,
        load_contract,manifest_rows,safe_error,server,table_counts,validate_manifest,
    )
    from .validate_registry import fingerprint
    from .core.records import write_json
else:
    from mysql_warehouse import (
        ROOT,DIMENSIONS,LINKS,columns,csv_chunks,dimensions,engine,execute_sql,ident,
        load_contract,manifest_rows,safe_error,server,table_counts,validate_manifest,
    )
    from validate_registry import fingerprint
    from core.records import write_json

LOCK = "siliconscope.phase7.load"


def insert(connection, table, fields, rows):
    if rows:
        names=", ".join(map(ident,fields))
        placeholders=", ".join(["%s"]*len(fields))
        connection.exec_driver_sql(f"INSERT INTO {ident(table)} ({names}) VALUES ({placeholders})", list(rows))


def verified_paths(root,tables):
    paths={}
    for key,info in tables.items():
        path=root/info["path"]
        if not path.resolve().is_relative_to((root/"data/processed/staging").resolve()) or fingerprint(path)!=info["sha256"]:
            raise ValueError(f"{key}: staging location or fingerprint mismatch")
        paths[key]=path
    return paths


def preflight(root,tables,paths):
    report={}
    for key,info in tables.items():
        total=headline=0
        names=columns(key,info)
        for chunk in csv_chunks(paths[key],names):
            total+=len(chunk)
            headline+=sum(row["headline_eligible"] is True for row in chunk)
            for row in chunk:
                dimensions(key,row)
        if (total,headline)!=(info["row_count"],info["eligibility_counts"].get("headline_eligible",0)):
            raise ValueError(f"{key}: CSV counts differ from catalogue")
        report[key]=dict(records=total,headline_eligible=headline)
    return report


def load_rows(connection,tables,entries,paths):
    existing=manifest_rows(connection)
    if existing:
        if existing.keys()!=tables.keys():
            raise ValueError("Database manifest incomplete; inspect before reloading")
        for key,info in tables.items():
            validate_manifest(key,info,table_counts(connection,key),existing[key])
        return "verified_existing",existing
    for key in (*DIMENSIONS,*tables):
        if connection.exec_driver_sql(f"SELECT 1 FROM {ident(key)} LIMIT 1").first():
            raise ValueError(f"{key}: existing data without manifest; refusing overwrite")
    insert(connection,"dim_source",["dataset_id","source_name","attribution_url","redistribution_status"],
           [(k,e["source_name"],e["source_url"],e["redistribution_status"]) for k,e in entries.items()])
    dim_fields={
        "dim_date":("day",),"dim_market":("market",),"dim_currency":("currency",),
        "dim_condition":("condition",),"dim_hardware":("hardware_key","category","segment"),
        "dim_product":("product_key","dataset_id","source_product_id"),
    }
    seen={key:set() for key in dim_fields}
    manifest={}
    for key,info in tables.items():
        kinds=columns(key,info)
        total=headline=0
        for chunk in csv_chunks(paths[key],kinds):
            pending={dim:set() for dim in dim_fields}
            fact=[]
            for row in chunk:
                observed,hardware,product=dimensions(key,row)
                for dim,value in (("dim_date",(observed,) if observed else None),("dim_hardware",hardware),
                                  ("dim_product",product),("dim_market",(row["market"],) if row["market"] else None),
                                  ("dim_currency",(row["currency"],) if row["currency"] else None),
                                  ("dim_condition",(row["condition"],) if row.get("condition") else None)):
                    if value is not None and value not in seen[dim]:
                        pending[dim].add(value)
                fact.append(tuple(row.values())+(observed,hardware[0] if hardware else None,product[0] if product else None))
                headline+=row["headline_eligible"] is True
            for dim,records in pending.items():
                insert(connection,dim,dim_fields[dim],sorted(records))
                seen[dim].update(records)
            insert(connection,key,(*kinds,*LINKS),fact)
            total+=len(fact)
        candidate=(info["sha256"],total,headline)
        validate_manifest(key,info,table_counts(connection,key),candidate)
        if fingerprint(paths[key])!=info["sha256"]:
            raise ValueError(f"{key}: staging bytes changed during load")
        manifest[key]=candidate
        print(f"{key}: {total:,} records",flush=True)
    insert(connection,"etl_load_manifest",("table_id","file_sha256","loaded_records","headline_records"),
           [(key,*data) for key,data in manifest.items()])
    return "loaded",manifest


def run(root=ROOT,dry_run=False):
    started=perf_counter()
    tables,entries,_=load_contract(root)
    paths=verified_paths(root,tables)
    if dry_run:
        data=preflight(root,tables,paths)
        print(f"Offline preflight: {len(data)} tables, {sum(t['records'] for t in data.values()):,} typed records")
        return
    db=engine(root)
    with db.connect() as connection:
        version=server(connection)
        if connection.execute(text("SELECT GET_LOCK(:name, 20)"),{"name":LOCK}).scalar_one()!=1:
            raise ValueError("Another Phase 7 loader holds the database lock")
        try:
            mode=connection.exec_driver_sql("SELECT @@SESSION.sql_mode").scalar_one()
            if not {"STRICT_TRANS_TABLES","STRICT_ALL_TABLES"}.intersection(mode.split(",")):
                raise ValueError("MySQL strict mode is required")
            if connection.exec_driver_sql("SELECT @@SESSION.foreign_key_checks").scalar_one()!=1:
                raise ValueError("Enable foreign key enforcement before loading")
            execute_sql(connection,root/"sql/01_create_schema.sql")
            connection.commit()
            with connection.begin():
                status,manifest=load_rows(connection,tables,entries,paths)
            execute_sql(connection,root/"sql/02_analytical_views.sql")
            connection.commit()
        finally:
            connection.rollback()
            connection.execute(text("SELECT RELEASE_LOCK(:name)"),{"name":LOCK})
            connection.commit()
    report=dict(status=status,server_version=version,
                tables={key:dict(source_file=tables[key]["path"],sha256=data[0],records=data[1],headline_eligible=data[2])
                        for key,data in manifest.items()},
                records=sum(v[1] for v in manifest.values()),headline_eligible=sum(v[2] for v in manifest.values()),
                execution_seconds=round(perf_counter()-started,3))
    report_path=root/"reports/mysql_load_report.json"
    if status=="verified_existing" and report_path.exists():
        prior=json.loads(report_path.read_bytes())
        if prior.get("status")=="loaded" and prior.get("tables")==report["tables"]:
            prior["idempotency_check"]=dict(status=status,execution_seconds=report["execution_seconds"])
            report=prior
    write_json(report_path,report)
    print(f"{status}: {report['records']:,} records, {report['headline_eligible']:,} source headline rows")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--dry-run",action="store_true")
    args=parser.parse_args()
    try:
        run(dry_run=args.dry_run)
    except Exception as exc:
        if not args.dry_run:
            write_json(ROOT/"reports/mysql_load_report.json",
                       dict(status="failed",error=safe_error(exc),records=None,headline_eligible=None))
        # SQLAlchemy exception strings can include credentials, parameters or SQL.
        detail=str(exc) if isinstance(exc,ValueError) else safe_error(exc)
        raise SystemExit(f"Warehouse load failed: {detail}") from None
