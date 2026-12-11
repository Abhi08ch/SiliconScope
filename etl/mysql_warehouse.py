"""MySQL connection, schema contract and lossless CSV conversion."""
from collections import Counter
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re

from dotenv import dotenv_values
from sqlalchemy import URL, create_engine, text

ROOT = Path(__file__).resolve().parents[1]
DIMENSIONS = ("dim_date","dim_source","dim_hardware","dim_market","dim_currency","dim_condition","dim_product")
LINKS = dict(date_key=("dim_date","day"), hardware_key=("dim_hardware","hardware_key"),
             product_key=("dim_product","product_key"))
WEEKLY_DECIMALS = {"week_low","week_high","week_open","week_close","prev_week_close"}
PAIRED_DECIMALS = {"source_median","source_p25","source_p75","source_rose_share","source_loo_low","source_loo_high"}
PAIRED_COUNTS = {"source_n","source_pair_count","source_metric_version"}
HARDWARE = {"hardwaredeals_cleaned":"GPU","gpu_asking_prices":"GPU","hdd_asking_prices":"HDD",
            "ratiodb_ram_capacity_prices":"RAM","ratiodb_ssd_capacity_prices":"SSD","gpu_launch_reference":"GPU",
            "gpu_stock_context":"GPU","gpu_benchmark_reference":"GPU","cpu_benchmark_reference":"CPU",
            "ebay_gpu_sold_statistics":"GPU","stanford_memory_context":"HBM","logicalincrements_builds":"PC-build"}


def engine(root=ROOT):
    config = dotenv_values(root/".env")
    keys=("DB_HOST","DB_PORT","DB_USER","DB_PASSWORD","DB_NAME")
    if not all(config.get(k) for k in keys) or config["DB_NAME"]!="siliconscope":
        raise ValueError("Set the dedicated siliconscope connection fields in .env")
    if config["DB_HOST"] not in ("localhost","127.0.0.1","::1"):
        raise ValueError("Phase 7 targets the local MySQL instance")
    return create_engine(URL.create("mysql+pymysql",username=config["DB_USER"],password=config["DB_PASSWORD"],
                         host=config["DB_HOST"],port=int(config["DB_PORT"]),database=config["DB_NAME"],
                         query={"charset":"utf8mb4"}),pool_pre_ping=True,hide_parameters=True)


def server(connection):
    version,database = connection.execute(text("SELECT VERSION(), DATABASE()")).one()
    if database!="siliconscope" or not version.startswith("8."):
        raise ValueError("Expected the local siliconscope database on MySQL 8")
    return version


def safe_error(exc):
    original=getattr(exc,"orig",None)
    code=original.args[0] if original and original.args and isinstance(original.args[0],int) else None
    return f"{type(exc).__name__} (MySQL error {code})" if code else type(exc).__name__


def load_contract(root=ROOT):
    catalog=json.loads((root/"config/processed_catalog.json").read_bytes())
    entries=json.loads((root/"config/dataset_registry.json").read_bytes())["datasets"]
    tables={k:v for k,v in catalog["tables"].items() if v["role"] not in ("quarantine","audit_review")}
    if len(tables)!=20:
        raise ValueError("Expected 20 authoritative tables")
    return tables,{e["dataset_id"]:e for e in entries},catalog["window"]


def ident(name):
    # Catalogue headers contain spaces, but never identifier delimiters.
    if not re.fullmatch(r"[A-Za-z0-9_ ]{1,64}",name):
        raise ValueError("Unsupported SQL identifier")
    return f"\u0060{name}\u0060"


def columns(key,table):
    return {c["name"]:column_type(key,c["name"],c["sql_type"]) for c in table["columns"]}


def column_type(key,name,kind):
    if name=="dataset_id":
        return "VARCHAR(64)"
    if name in ("market","currency","condition"):
        return "VARCHAR(24)"
    if name in ("product_id","source_product_id"):
        return "VARCHAR(191)"
    if name in ("observation_period","observation_date"):
        return "VARCHAR(10)" if name=="observation_period" else "DATE"
    if name=="category":
        return "VARCHAR(32)"
    if key=="pricify_weekly" and name in WEEKLY_DECIMALS or key=="memradar_matched_yoy" and name in PAIRED_DECIMALS:
        return "DECIMAL(60,30)"
    if key=="memradar_matched_yoy" and name in PAIRED_COUNTS:
        return "BIGINT UNSIGNED"
    if kind.startswith("VARCHAR"):
        size=int(kind[8:-1])
        return "TEXT" if size>255 else f"VARCHAR({max(32,size)})"
    return kind


def cast(value,kind):
    if value=="":
        return None
    if kind=="BOOLEAN":
        if value not in ("True","False"):
            raise ValueError("Unknown boolean literal")
        return value=="True"
    if kind=="DATE":
        return date.fromisoformat(value)
    if kind.startswith("BIGINT"):
        if not re.fullmatch(r"[0-9]+",value) or int(value)>=2**64:
            raise ValueError("Unsigned integer outside SQL domain")
        return int(value)
    if kind.startswith("DECIMAL"):
        try:
            number=Decimal(value)
        except InvalidOperation:
            raise ValueError("Invalid SQL decimal") from None
        precision,scale=map(int,re.findall(r"\d+",kind))
        if not number.is_finite() or number.adjusted()>=precision-scale:
            raise ValueError("Decimal outside SQL domain")
        if number and -number.as_tuple().exponent>scale:
            coefficient=number.as_tuple().digits
            trailing=0
            for digit in reversed(coefficient):
                if digit:
                    break
                trailing+=1
            if -number.as_tuple().exponent-trailing>scale:
                raise ValueError("Decimal conversion would lose precision")
        return number
    if kind.startswith(("VARCHAR(","CHAR(")) and len(value)>int(kind.split("(")[1][:-1]):
        raise ValueError("Text exceeds SQL column width")
    return value


def digest_key(*values):
    return hashlib.sha256(json.dumps(values,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


def dimensions(table,row):
    """Use a date key only for observed days. Preserve month precision in the fact."""
    observed=row.get("observation_date") or row.get("observation_period")
    date_key=observed if isinstance(observed,date) else date.fromisoformat(observed) if observed and len(observed)==10 else None
    segment=row.get("segment") or row.get("source_segment") or ""
    category=row.get("category") or HARDWARE.get(table)
    if not category and table.startswith("memradar_"):
        category="RAM" if segment.startswith("ddr") else "SSD" if segment.endswith("_ssd") else None
    hardware=(digest_key(category,segment),category,segment) if category else None
    product_id=row.get("product_id") or row.get("source_product_id")
    product=(digest_key(row["dataset_id"],product_id),row["dataset_id"],product_id) if product_id else None
    return date_key,hardware,product


def csv_chunks(path,contract,size=1500):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        reader=csv.DictReader(stream,strict=True)
        if reader.fieldnames!=list(contract):
            raise ValueError(f"{path.name}: CSV header differs from schema")
        chunk=[]
        for position,raw in enumerate(reader,1):
            try:
                if None in raw or None in raw.values():
                    raise ValueError("Invalid CSV row width")
                chunk.append({name:cast(raw[name],kind) for name,kind in contract.items()})
            except (ValueError,TypeError) as exc:
                raise ValueError(f"{path.name} row {position}: {exc}") from None
            if len(chunk)==size:
                yield chunk
                chunk=[]
        if chunk:
            yield chunk


def execute_sql(connection,path):
    """Execute project-owned SQL scripts consisting of simple semicolon-delimited statements."""
    content=path.read_text(encoding="utf-8-sig")
    content="\n".join(line for line in content.splitlines() if not line.lstrip().startswith("--"))
    for statement in content.split(";"):
        if statement.strip():
            connection.exec_driver_sql(statement)


def table_counts(connection,table):
    row=connection.exec_driver_sql(f"SELECT COUNT(*), COALESCE(SUM(headline_eligible),0) FROM {ident(table)}").one()
    return int(row[0]),int(row[1])


def validate_manifest(table,info,count,manifest):
    expected=(info["row_count"],info["eligibility_counts"].get("headline_eligible",0))
    if count!=expected or manifest!=(info["sha256"],*expected):
        raise ValueError(f"{table}: committed manifest, catalogue and database counts differ")


def manifest_rows(connection):
    return {r[0]:tuple(r[1:]) for r in connection.execute(text(
        "SELECT table_id, file_sha256, loaded_records, headline_records FROM etl_load_manifest"))}
