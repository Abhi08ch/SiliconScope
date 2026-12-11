"""Load one immutable Phase 11.4 forecast generation in a MySQL transaction."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import csv
import hashlib
import io
import json
import re
from time import perf_counter

from sqlalchemy import text

from etl.load_mysql import insert
from etl.mysql_warehouse import ROOT, engine, execute_sql, ident, safe_error, server
from forecasting.forecast_readiness import IDENTITY, load_json, month_date, month_index
from forecasting.production_selection import stable_series_id

LOCK = "siliconscope.phase11.forecast_load"
REPORT_LOCATION = "reports/forecasting"
RUN_FIELDS = ("generation_id", "historical_cutoff", "generated_at_utc", "loaded_at_utc", "generation_report_sha256")
ARTIFACT_FIELDS = ("generation_id", "table_name", "source_file", "file_sha256", "row_count")
RUN_COLUMNS = {"generated_at_utc", "historical_cutoff"}


@dataclass(frozen=True)
class Bundle:
    report: dict
    report_sha256: str
    datasets: dict
    rows: dict
    headers: dict

    @property
    def generation(self):
        return self.report["generation_id"]


def verified_bytes(folder, specification):
    name = specification["file"]
    if folder.joinpath(name).name != name or "/" in name or "\\" in name:
        raise ValueError("Forecast artifacts must be direct children of the report folder.")
    content = (folder / name).read_bytes()
    if hashlib.sha256(content).hexdigest() != specification["sha256"]:
        raise ValueError(f"{name}: SHA-256 differs from the pinned integration manifest.")
    return content


def json_text(value):
    parsed = json.loads(value) if isinstance(value, str) else value
    return json.dumps(parsed, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def cast_csv(value, shape):
    sql_type = shape["sql_type"]
    if value == "":
        if not shape["nullable"]:
            raise ValueError("Missing value in a required column.")
        return None
    if sql_type == "date":
        typed = date.fromisoformat(value)
        if typed.isoformat() != value:
            raise ValueError("Expected an ISO date.")
        return typed
    if sql_type == "datetime":
        typed = datetime.fromisoformat(value)
        if typed.utcoffset() != timedelta(0) or typed.microsecond:
            raise ValueError("Expected second-precision UTC release metadata.")
        return typed.replace(tzinfo=None)
    if sql_type == "tinyint unsigned":
        if value not in ("True", "False"):
            raise ValueError("Invalid CSV boolean.")
        return int(value == "True")
    if sql_type == "smallint unsigned":
        if not re.fullmatch(r"[0-9]+", value) or not 0 <= int(value) <= 65535:
            raise ValueError("Invalid unsigned small integer.")
        return int(value)
    if sql_type.startswith("decimal"):
        precision, scale = map(int, re.findall(r"\d+", sql_type))
        number = Decimal(value)
        if not number.is_finite() or number.as_tuple().exponent < -scale or number.adjusted() >= precision - scale:
            raise ValueError("Decimal cannot be represented exactly at warehouse precision.")
        return number
    if sql_type == "json":
        return json_text(value)
    if sql_type.startswith("char("):
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Stable identifiers must be lowercase SHA-256 hex strings.")
    elif sql_type.startswith("varchar(") and len(value) > int(re.search(r"\d+", sql_type)[0]):
        raise ValueError("Text exceeds the warehouse column size.")
    return value


def load_bundle(root=ROOT):
    manifest = load_json(root / "config/forecast_warehouse_manifest.json")
    folder = root / REPORT_LOCATION
    report = json.loads(verified_bytes(folder, manifest["generation_report"]))
    spec = manifest["datasets"]
    rows, headers = {}, {}
    if report["validation_errors"] or report["fit_failures"] or report["phase"] != "11.4":
        raise ValueError("The pinned release lacks a complete, validated Phase 11.4 generation.")
    cutoff = date.fromisoformat(report["as_of"])
    generated = cast_csv(report["generated_at_utc"], {"sql_type": "datetime", "nullable": False})
    for table, item in spec.items():
        reader = csv.DictReader(io.StringIO(verified_bytes(folder, item).decode("utf-8-sig"), newline=""))
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)) or set(reader.fieldnames) != set(item["columns"]):
            raise ValueError(f"{table}: CSV header does not match the forecast warehouse contract.")
        headers[table] = tuple(reader.fieldnames)
        parsed, keys = [], set()
        for number, raw in enumerate(reader, 2):
            try:
                if None in raw or None in raw.values():
                    raise ValueError("CSV row has the wrong number of fields.")
                row = {column: cast_csv(value, item["columns"][column]) for column, value in raw.items()}
                if "generation_id" in row and row["generation_id"] != report["generation_id"]:
                    raise ValueError("Unexpected forecast generation.")
                if "generated_at_utc" in row and (row["generated_at_utc"] != generated or row["historical_cutoff"] != cutoff):
                    raise ValueError("Unexpected forecast release dates.")
                row["generation_id"] = report["generation_id"]
                key = tuple(row[column] for column in item["key"])
                if None in key or key in keys:
                    raise ValueError("Missing or duplicate forecast primary key.")
                keys.add(key)
                parsed.append(row)
            except (ValueError, ArithmeticError) as exc:
                raise ValueError(f"{table} CSV record {number}: {exc}") from None
        if len(parsed) != item["row_count"] or len(parsed) != report["dataset_row_counts"][item["file"]]:
            raise ValueError(f"{table}: row counts differ from the validated release.")
        rows[table] = parsed
    bundle = Bundle(report, manifest["generation_report"]["sha256"], spec, rows, headers)
    validate_bundle(bundle)
    return bundle


def validate_bundle(bundle):
    """Reject unsupported schedules or incompatible normalized identity before SQL writes."""
    series = {row["forecast_series_id"]: row for row in bundle.rows["forecast_series"]}
    schedules = {(row["forecast_series_id"], row["requested_horizon"]): row
                 for row in bundle.rows["forecast_production_models"]}
    expected = {(key, h) for key, row in series.items() for h in (3, 6, 12) if row[f"horizon_{h}_supported"]}
    if schedules.keys() != expected:
        raise ValueError("Production schedules do not match supported series and horizons.")
    for key, row in series.items():
        if stable_series_id(tuple(row[field] for field in IDENTITY)) != key:
            raise ValueError("A stable series identifier does not match its source identity.")
    cutoff = date.fromisoformat(bundle.report["as_of"])
    actuals = {(r["forecast_series_id"], r["observation_month"]): r["actual_price"] for r in bundle.rows["forecast_actuals"]}
    for table, rows in bundle.rows.items():
        for row in rows:
            catalog = series.get(row["forecast_series_id"])
            if not catalog or any(row[field] != catalog[field] for field in IDENTITY if field in row):
                raise ValueError(f"{table}: unknown or incompatible series identity.")
            if "conditional_eligibility" in row and row["conditional_eligibility"] != catalog["conditional_eligibility"]:
                raise ValueError(f"{table}: conditional eligibility changed.")
            horizon = row.get("requested_horizon")
            if horizon is not None and (row["forecast_series_id"], horizon) not in schedules:
                raise ValueError(f"{table}: unsupported forecast schedule.")
            if "observation_month" in row and (row["observation_month"] > cutoff or row["actual_price"] <= 0):
                raise ValueError(f"{table}: invalid historical observation.")
            if "forecast_origin_month" in row:
                origin = row["forecast_origin_month"]
                decision = schedules[row["forecast_series_id"], horizon]
                scenario = row["scenario_type"]
                name = {"primary": "production_model", "challenger": "challenger_model"}.get(scenario)
                if (not name or not decision[name] or row["scenario_model"] != decision[name] or
                        any(row[field] != decision[field] for field in ("production_model", "provisional_model")) or
                        origin != catalog["latest_observation_month"]):
                    raise ValueError(f"{table}: incompatible forecast scenario or origin.")
                if "forecast_step" in row and (
                    not 1 <= row["forecast_step"] <= horizon or
                    row["forecast_target_month"].isoformat() != month_date(month_index(origin) + row["forecast_step"]) or
                    row["forecast_target_month"] <= cutoff
                ):
                    raise ValueError(f"{table}: forecast target does not match the exact requested step.")
                if "latest_actual_price" in row and row["latest_actual_price"] != actuals.get((row["forecast_series_id"], origin)):
                    raise ValueError(f"{table}: latest actual does not match the monthly history.")
                if "forecast_price" in row and (
                    row["forecast_price"] <= 0 or (scenario == "primary" and row["forecast_price"] != row["latest_actual_price"])
                ):
                    raise ValueError(f"{table}: invalid forecast price or primary naive price mismatch.")
            if "uncertainty_available" in row and (
                row["uncertainty_available"] or row["lower_bound"] is not None or row["upper_bound"] is not None
            ):
                raise ValueError(f"{table}: unsupported bounds must remain null for this release.")


    def path_key(row):
        return tuple(row[field] for field in ("forecast_series_id", "forecast_origin_month", "requested_horizon", "scenario_type"))

    paths = defaultdict(dict)
    for row in bundle.rows["forecast_paths"]:
        paths[path_key(row)][row["forecast_step"]] = row
    expected_paths = {
        (series_id, series[series_id]["latest_observation_month"], horizon, scenario)
        for (series_id, horizon), schedule in schedules.items()
        for scenario, field in (("primary", "production_model"), ("challenger", "challenger_model"))
        if schedule[field]
    }
    terminals = {path_key(row): row for row in bundle.rows["forecast_summary"]}
    diagnostics = {(*path_key(row), row["forecast_step"]): row for row in bundle.rows["forecast_uncertainty"]}
    if (paths.keys() != expected_paths or terminals.keys() != paths.keys() or
            diagnostics.keys() != {(*key, step) for key, steps in paths.items() for step in steps}):
        raise ValueError("Forecast paths, summaries and uncertainty diagnostics do not reconcile.")
    for key, steps in paths.items():
        horizon = key[2]
        if set(steps) != set(range(1, horizon + 1)):
            raise ValueError("A forecast path is missing expected monthly steps.")
        terminal = terminals[key]
        if (terminal["terminal_forecast_price"] != steps[horizon]["forecast_price"] or
                terminal["terminal_forecast_month"] != steps[horizon]["forecast_target_month"]):
            raise ValueError("A forecast summary does not reconcile to its terminal path row.")


def artifact_rows(bundle):
    return [(bundle.generation, table, item["file"], item["sha256"], item["row_count"])
            for table, item in bundle.datasets.items()]


def normalized_query(table, columns, generation_filter=True):
    joins = []
    if table != "forecast_series" and any(field in IDENTITY for field in columns):
        joins.append("JOIN forecast_series AS s USING (generation_id, forecast_series_id)")
    if RUN_COLUMNS.intersection(columns):
        joins.append("JOIN forecast_load_run AS r USING (generation_id)")
    names = ", ".join(
        f"{'r' if col in RUN_COLUMNS else 's' if table != 'forecast_series' and col in IDENTITY else 't'}.{ident(col)}"
        for col in columns
    )
    where = "WHERE t.generation_id = %s" if generation_filter else ""
    return f"SELECT {names} FROM {ident(table)} AS t {' '.join(joins)} {where}"


def reconcile(connection, bundle, table, view=False):
    spec = bundle.datasets[table]
    columns = bundle.headers[table]
    generation = bundle.generation
    if view:
        column_list = ", ".join(map(ident, columns))
        sql = f"SELECT {column_list} FROM {ident(spec['view'])}"
        records = connection.exec_driver_sql(sql)
    else:
        records = connection.exec_driver_sql(normalized_query(table, columns), (generation,))
    shapes = spec["columns"]
    normalized = lambda row: tuple(json_text(row[c]) if shapes[c]["sql_type"] == "json" and row[c] is not None else row[c]
                                   for c in columns)
    actual = Counter(normalized(row) for row in records.mappings())
    expected = Counter(normalized(row) for row in bundle.rows[table])
    if actual != expected:
        raise ValueError(f"{spec['view'] if view else table}: typed reconciliation failed "
                         f"({sum((expected - actual).values())} missing, {sum((actual - expected).values())} unexpected).")
    if not view:
        count = connection.exec_driver_sql(
            f"SELECT COUNT(*) FROM {ident(table)} WHERE generation_id = %s", (generation,)
        ).scalar_one()
        if count != sum(expected.values()):
            raise ValueError(f"{table}: stored and reconstructed row counts differ.")
    return sum(actual.values())


def commit_generation(connection, root, bundle):
    saved = connection.exec_driver_sql(
        "SELECT historical_cutoff, generated_at_utc, generation_report_sha256 FROM forecast_load_run WHERE generation_id = %s",
        (bundle.generation,),
    ).one_or_none()
    cutoff = date.fromisoformat(bundle.report["as_of"])
    generated = datetime.fromisoformat(bundle.report["generated_at_utc"]).replace(tzinfo=None)
    expected = (cutoff, generated, bundle.report_sha256)
    artifacts = artifact_rows(bundle)
    if saved:
        registered = connection.exec_driver_sql(
            "SELECT generation_id, table_name, source_file, file_sha256, row_count "
            "FROM forecast_load_artifact WHERE generation_id = %s", (bundle.generation,),
        ).all()
        if tuple(saved) != expected or set(registered) != set(artifacts):
            raise ValueError("Existing forecast generation has different provenance. An immutable generation cannot be overwritten.")
        status = "verified_existing"
    else:
        loaded = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        insert(connection, "forecast_load_run", RUN_FIELDS,
               [(bundle.generation, cutoff, generated, loaded, bundle.report_sha256)])
        for table, spec in bundle.datasets.items():
            fields = spec["stored_columns"]
            insert(connection, table, fields, [tuple(row[c] for c in fields) for row in bundle.rows[table]])
        insert(connection, "forecast_load_artifact", ARTIFACT_FIELDS, artifacts)
        status = "loaded"
    table_counts = {table: reconcile(connection, bundle, table) for table in bundle.datasets}
    active = connection.exec_driver_sql(
        "SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1"
    ).scalar_one()
    if active != bundle.generation:
        raise ValueError("The pinned forecast generation differs from the active publication.")
    view_counts = {spec["view"]: reconcile(connection, bundle, table, view=True) for table, spec in bundle.datasets.items()}
    for spec in bundle.datasets.values():
        verified_bytes(root / REPORT_LOCATION, spec)
    report_path = dict(file="forecast_generation.json", sha256=bundle.report_sha256)
    verified_bytes(root / REPORT_LOCATION, report_path)
    return status, table_counts, view_counts


def deploy(root=ROOT, bundle=None):
    started = perf_counter()
    bundle = load_bundle(root) if bundle is None else bundle
    with engine(root).connect() as connection:
        version = server(connection)
        if connection.execute(text("SELECT GET_LOCK(:name, 20)"), {"name": LOCK}).scalar_one() != 1:
            raise ValueError("Another forecast publication holds the MySQL application lock.")
        try:
            mode, foreign_keys = connection.exec_driver_sql("SELECT @@SESSION.sql_mode, @@SESSION.foreign_key_checks").one()
            if not {"STRICT_TRANS_TABLES", "STRICT_ALL_TABLES"}.intersection(mode.split(",")) or foreign_keys != 1:
                raise ValueError("Strict mode and foreign key enforcement are required.")
            objects = dict(connection.exec_driver_sql(
                "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
            ).all())
            table_names = {"forecast_load_run", "forecast_load_artifact", *bundle.datasets}
            view_names = {spec["view"] for spec in bundle.datasets.values()}
            if any(name in objects and objects[name] != "BASE TABLE" for name in table_names) or any(
                name in objects and objects[name] != "VIEW" for name in view_names
            ):
                raise ValueError("A forecasting object name is already in use by an incompatible object type.")
            if table_names - objects.keys():
                try:
                    execute_sql(connection, root / "sql/06_forecasting_schema.sql")
                except Exception as exc:
                    raise ValueError(f"Forecast table creation requires CREATE and REFERENCES on the forecast tables. {safe_error(exc)}") from None
            if view_names - objects.keys():
                try:
                    execute_sql(connection, root / "sql/07_forecasting_reporting_views.sql")
                except Exception as exc:
                    raise ValueError(f"Forecast view creation requires CREATE VIEW, SELECT on underlying forecast tables, "
                                     f"and DROP to replace an existing forecast view. {safe_error(exc)}") from None
            connection.commit()
            with connection.begin():
                status, counts, views = commit_generation(connection, root, bundle)
        finally:
            connection.rollback()
            connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK})
            connection.commit()
    return dict(status=status, server_version=version, table_counts=counts, view_counts=views,
                execution_seconds=round(perf_counter() - started, 3))


if __name__ == "__main__":
    try:
        result = deploy()
        print(f"{result['status']}. {sum(result['table_counts'].values()):,} forecast records reconciled.")
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else safe_error(exc)
        raise SystemExit(f"Forecast warehouse load failed. {detail}") from None
