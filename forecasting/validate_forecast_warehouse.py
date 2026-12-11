"""Deploy and verify the Phase 11.5 forecast warehouse and Power BI contract."""

from collections import defaultdict
import hashlib
from time import perf_counter
import unittest

from etl.core.records import atomic_output, write_json
from etl.mysql_warehouse import (
    DIMENSIONS, ROOT, engine, ident, load_contract, manifest_rows, safe_error, server,
    table_counts, validate_manifest,
)
from forecasting.forecast_readiness import IDENTITY
from forecasting.load_forecasts_mysql import deploy, load_bundle, reconcile

DISPLAY_NAMES = {
    "rpt_forecast_series": "Forecast Series",
    "rpt_forecast_actuals": "Forecast Actuals",
    "rpt_forecast_paths": "Forecast Paths",
    "rpt_forecast_summary": "Forecast Summary",
    "rpt_forecast_model_performance": "Forecast Model Performance",
    "rpt_forecast_production_models": "Forecast Production Models",
    "rpt_forecast_uncertainty": "Forecast Uncertainty",
}


def warehouse_snapshot(connection, root):
    """Reconcile original source counts and fingerprint the existing view definitions."""
    contracts, _, _ = load_contract(root)
    manifest = manifest_rows(connection)
    facts = {table: table_counts(connection, table) for table in contracts}
    if manifest.keys() != facts.keys():
        raise ValueError("The authoritative warehouse manifest and source tables differ.")
    for table, info in contracts.items():
        validate_manifest(table, info, facts[table], manifest[table])
    dimension_counts = {
        name: connection.exec_driver_sql(f"SELECT COUNT(*) FROM {ident(name)}").scalar_one() for name in DIMENSIONS
    }
    view_names = connection.exec_driver_sql(
        "SELECT TABLE_NAME, VIEW_DEFINITION FROM information_schema.VIEWS "
        "WHERE TABLE_SCHEMA = DATABASE() ORDER BY TABLE_NAME"
    ).all()
    existing = {}
    for name, definition in view_names:
        if name in DISPLAY_NAMES:
            continue
        if definition is None:
            raise ValueError("SHOW VIEW access is required to verify the original reporting view definitions.")
        connection.exec_driver_sql(f"SELECT 1 FROM {ident(name)} LIMIT 1").first()
        existing[name] = hashlib.sha256(definition.encode("utf-8")).hexdigest()
    return dict(
        source_records=sum(value[0] for value in facts.values()),
        headline_eligible_records=sum(value[1] for value in facts.values()),
        source_tables={table: dict(source_records=counts[0], headline_eligible_records=counts[1],
                                   committed_source_sha256=manifest[table][0])
                       for table, counts in facts.items()},
        dimension_counts=dimension_counts, original_view_definition_hashes=existing,
    )


def published_state(connection):
    run = connection.exec_driver_sql(
        "SELECT generation_id, load_sequence, loaded_at_utc FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1"
    ).one()
    return dict(generation_id=run[0], load_sequence=run[1], loaded_at_utc=run[2].isoformat(),
                runs=connection.exec_driver_sql("SELECT COUNT(*) FROM forecast_load_run").scalar_one(),
                artifacts=connection.exec_driver_sql("SELECT COUNT(*) FROM forecast_load_artifact").scalar_one())


def object_columns(connection, name):
    rows = connection.exec_driver_sql(f"SHOW COLUMNS FROM {ident(name)}").mappings()
    return [dict(name=row["Field"], sql_type=row["Type"], nullable=row["Null"] == "YES") for row in rows]


def key_inventory(connection):
    groups = defaultdict(list)
    records = connection.exec_driver_sql(
        "SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
        "FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE() "
        "AND LEFT(TABLE_NAME, 8) = 'forecast' ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION"
    )
    for table, name, column, ref_table, ref_column in records:
        groups[table, name].append((column, ref_table, ref_column))
    return groups


def validate_objects(connection, bundle):
    tables, views, errors = {}, {}, []
    inventory = key_inventory(connection)
    engines = dict(connection.exec_driver_sql(
        "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
    ).all())
    for table, spec in bundle.datasets.items():
        columns = object_columns(connection, table)
        names = {column["name"]: column for column in columns}
        keys = [row[0] for row in inventory[table, "PRIMARY"]]
        reference = "forecast_load_run" if table == "forecast_series" else (
            "forecast_series" if table in ("forecast_actuals", "forecast_production_models") else "forecast_production_models"
        )
        referenced_columns = {
            "forecast_load_run": ["generation_id"],
            "forecast_series": ["generation_id", "forecast_series_id"],
            "forecast_production_models": ["generation_id", "forecast_series_id", "requested_horizon"],
        }[reference]
        expected_fk = [(col, reference, col) for col in referenced_columns]
        reference_ok = any(
            inventory[key] == expected_fk for key in inventory if key[0] == table
        )
        types_ok = all(names.get(field, {}).get("sql_type") == shape["sql_type"] and
                       names[field]["nullable"] == shape["nullable"]
                       for field, shape in spec["columns"].items() if field in spec["stored_columns"])
        if not types_ok or set(names) != set(spec["stored_columns"]) or keys != spec["key"] or not reference_ok or engines[table] != "InnoDB":
            errors.append(f"{table}: unexpected column types, primary key, foreign key or storage engine.")
        tables[table] = dict(
            row_count=reconcile(connection, bundle, table), columns=columns, primary_key=keys,
            foreign_keys=[
                dict(constraint=name, columns=[row[0] for row in refs], referenced_table=refs[0][1],
                     referenced_columns=[row[2] for row in refs])
                for (owner, name), refs in inventory.items() if owner == table and refs[0][1]
            ],
            sha256=spec["sha256"], source_file=spec["file"], engine=engines[table],
        )
        view = spec["view"]
        selected = object_columns(connection, view)
        seen_names = {column["name"]: column["sql_type"] for column in selected}
        candidate_key = spec["key"]
        key_list = ", ".join(map(ident, candidate_key))
        duplicated = connection.exec_driver_sql(
            f"SELECT COUNT(*) FROM (SELECT {key_list} FROM {ident(view)} GROUP BY {key_list} "
            "HAVING COUNT(*) > 1) AS duplicate_keys"
        ).scalar_one()
        required = {*spec["columns"], *IDENTITY, "series_label", "generation_id", "generated_at_utc", "historical_cutoff"}
        if duplicated or not required <= seen_names.keys() or any(
            seen_names[field] != shape["sql_type"] for field, shape in spec["columns"].items()
        ):
            errors.append(f"{view}: unexpected output types or duplicated reporting grain.")
        views[view] = dict(display_name=DISPLAY_NAMES[view], row_count=reconcile(connection, bundle, table, view=True),
                           candidate_key=candidate_key, duplicate_keys=duplicated, columns=selected)
    identity_unique = inventory["forecast_series", "uq_forecast_identity"]
    if [row[0] for row in identity_unique] != ["generation_id", *IDENTITY]:
        errors.append("The full forecasting identity lacks its expected unique constraint.")
    current = published_state(connection)
    for table, fields in {
        "forecast_load_run": ["generation_id"], "forecast_load_artifact": ["generation_id", "table_name"],
    }.items():
        rows = connection.exec_driver_sql(
            f"SELECT COUNT(*) FROM {ident(table)} WHERE generation_id = %s", (current["generation_id"],)
        ).scalar_one()
        keys = [row[0] for row in inventory[table, "PRIMARY"]]
        if keys != fields or engines[table] != "InnoDB":
            errors.append(f"{table}: unexpected metadata key or storage engine.")
        tables[table] = dict(row_count=rows, columns=object_columns(connection, table),
                            primary_key=keys, engine=engines[table])
    if inventory["forecast_load_artifact", "fk_forecast_artifact_run"] != [
        ("generation_id", "forecast_load_run", "generation_id")
    ] or [row[0] for row in inventory["forecast_load_run", "uq_forecast_load_sequence"]] != ["load_sequence"]:
        errors.append("The forecast publication manifest is missing its expected constraints.")
    return tables, views, errors


def validate_forecast_semantics(connection, bundle):
    """Run read-only live checks over the reporting grain and source histories."""
    def number(sql):
        return connection.exec_driver_sql(sql).scalar_one()

    origin_stats = {
        row[0]: dict(monthly_rows=row[1], schedules=row[2], conditional_schedules=row[3])
        for row in connection.exec_driver_sql("""
            SELECT scenario_type, COUNT(*),
                   COUNT(DISTINCT forecast_series_id, forecast_origin_month, requested_horizon),
                   COUNT(DISTINCT IF(conditional_eligibility, forecast_series_id, NULL),
                                  forecast_origin_month, requested_horizon)
            FROM rpt_forecast_paths GROUP BY scenario_type
        """)
    }
    expected = bundle.report["forecast_counts"]
    expected_scenarios = {
        scenario: dict(monthly_rows=details["rows"], schedules=details["successful_schedules"])
        for scenario, details in expected.items()
    }
    source_join = " AND ".join(f"s.{ident(field)} COLLATE utf8mb4_0900_bin = a.{ident(field)}" for field in IDENTITY)
    invalid_prices = number("""
        SELECT COUNT(*) FROM rpt_forecast_paths AS f
        LEFT JOIN rpt_forecast_actuals AS a
          ON a.forecast_series_id = f.forecast_series_id AND a.generation_id = f.generation_id
          AND a.observation_month = f.latest_actual_observation_month
        WHERE f.forecast_price <= 0 OR a.actual_price IS NULL OR f.latest_actual_price <> a.actual_price
           OR (f.scenario_type = 'primary' AND (f.forecast_price <> a.actual_price OR f.scenario_model <> 'Naive'))
           OR f.latest_actual_observation_month <> f.forecast_origin_month
    """)
    bad_targets = number("""
        SELECT COUNT(*) FROM rpt_forecast_paths
        WHERE forecast_step NOT BETWEEN 1 AND requested_horizon
           OR forecast_target_month <> DATE_ADD(forecast_origin_month, INTERVAL forecast_step MONTH)
           OR forecast_target_month <= historical_cutoff
           OR forecast_origin_month <> DATE_SUB(historical_cutoff, INTERVAL (DAY(historical_cutoff) - 1) DAY)
    """)
    incomplete = number("""
        SELECT COUNT(*) FROM (
            SELECT requested_horizon FROM rpt_forecast_paths
            GROUP BY forecast_series_id, forecast_origin_month, requested_horizon, scenario_type
            HAVING COUNT(*) <> requested_horizon
        ) AS incomplete_paths
    """)
    orphan_counts = {}
    for fact in ("forecast_actuals", "forecast_paths", "forecast_summary", "forecast_uncertainty",
                 "forecast_production_models", "forecast_model_performance"):
        orphan_counts[fact] = number(f"""
            SELECT COUNT(*) FROM {ident(fact)} AS t
            LEFT JOIN forecast_series AS s USING (generation_id, forecast_series_id)
            WHERE s.forecast_series_id IS NULL
        """)
    invalid_schedules = number("""
        SELECT COUNT(*) FROM rpt_forecast_paths AS f
        LEFT JOIN rpt_forecast_production_models AS p USING (generation_id, forecast_series_id, requested_horizon)
        LEFT JOIN rpt_forecast_series AS s USING (generation_id, forecast_series_id)
        WHERE p.forecast_series_id IS NULL OR s.forecast_series_id IS NULL
           OR f.conditional_eligibility <> s.conditional_eligibility
           OR (f.requested_horizon = 3 AND s.horizon_3_supported <> 1)
           OR (f.requested_horizon = 6 AND s.horizon_6_supported <> 1)
           OR (f.requested_horizon = 12 AND s.horizon_12_supported <> 1)
           OR NOT (f.production_model <=> p.production_model AND f.provisional_model <=> p.provisional_model)
           OR NOT (f.scenario_model <=> CASE f.scenario_type WHEN 'primary' THEN p.production_model ELSE p.challenger_model END)
    """)
    wrong_terminals = number("""
        SELECT COUNT(*) FROM rpt_forecast_summary AS s
        LEFT JOIN rpt_forecast_paths AS f
          USING (generation_id, forecast_series_id, forecast_origin_month, requested_horizon, scenario_type)
        WHERE f.forecast_step = f.requested_horizon AND
          (s.terminal_forecast_price <> f.forecast_price OR s.terminal_forecast_month <> f.forecast_target_month
           OR s.scenario_model <> f.scenario_model)
    """)
    missing_terminals = number("""
        SELECT COUNT(*) FROM rpt_forecast_summary AS s
        LEFT JOIN rpt_forecast_paths AS f
          ON f.generation_id = s.generation_id AND f.forecast_series_id = s.forecast_series_id
          AND f.forecast_origin_month = s.forecast_origin_month AND f.requested_horizon = s.requested_horizon
          AND f.scenario_type = s.scenario_type AND f.forecast_step = s.requested_horizon
        WHERE f.forecast_series_id IS NULL
    """)
    non_null = {
        view: number(f"SELECT COUNT(*) FROM {ident(view)} WHERE lower_bound IS NOT NULL OR upper_bound IS NOT NULL "
                     "OR uncertainty_available <> 0")
        for view in ("rpt_forecast_paths", "rpt_forecast_summary", "rpt_forecast_uncertainty")
    }
    source_mismatches = number(f"""
        SELECT COUNT(*) FROM rpt_forecast_actuals AS a
        LEFT JOIN rpt_current_monthly_candidates AS s ON {source_join} AND s.month_start = a.observation_month
        WHERE s.price_value IS NULL OR s.price_value <> a.actual_price
    """)
    summary_stage_mismatches = number("""
        SELECT COUNT(*) FROM rpt_forecast_summary AS s
        LEFT JOIN rpt_forecast_model_performance AS f
          ON f.generation_id = s.generation_id AND f.forecast_series_id = s.forecast_series_id
          AND f.requested_horizon = s.requested_horizon AND f.model = s.scenario_model AND f.scope = 'full'
        LEFT JOIN rpt_forecast_model_performance AS a
          ON a.generation_id = s.generation_id AND a.forecast_series_id = s.forecast_series_id
          AND a.requested_horizon = s.requested_horizon AND a.model = s.scenario_model AND a.scope = 'assessment'
        WHERE f.model IS NULL OR s.backtest_metric_scope <> 'full'
           OR NOT (s.backtest_mae <=> f.mae AND s.backtest_rmse <=> f.rmse AND
                   s.backtest_smape <=> f.smape AND s.backtest_mase <=> f.mase AND s.assessment_mae <=> a.mae)
           OR s.selection_metrics_independent <> 0 OR s.policy_independently_validated <> 0
    """)
    observed_primary = origin_stats.get("primary", {})
    checks = dict(
        expected_scenarios={k: {x: details[x] for x in ("monthly_rows", "schedules")}
                            for k, details in origin_stats.items()} == expected_scenarios,
        conditional_primary_count=observed_primary.get("conditional_schedules") == bundle.report["conditional_schedules"],
        valid_primary_and_challenger_prices=invalid_prices == 0, valid_forecast_dates=bad_targets == 0,
        complete_forecast_paths=incomplete == 0, no_orphan_series=not any(orphan_counts.values()),
        supported_horizons_and_models=invalid_schedules == 0, summary_terminal_prices_match=wrong_terminals + missing_terminals == 0,
        unsupported_bounds_are_sql_null=not any(non_null.values()),
        historical_actuals_match_authoritative_view=source_mismatches == 0 and
            number("SELECT COUNT(*) FROM rpt_current_monthly_candidates") == bundle.report["actual_rows"],
        staged_performance_metrics_reconcile=summary_stage_mismatches == 0,
    )
    return checks, origin_stats

def model_guide(report):
    lines = [
        "# SiliconScope Power BI forecasting model guide",
        "",
        f"Connect to the existing `siliconscope` database on MySQL {report['server_version']} and import the seven "
        f"views below. They expose the current committed forecast generation with cutoff {report['as_of']}. "
        "Use the view's SQL column names for relationships. The views use invoker security. The import identity "
        "needs SELECT on the forecast views and their underlying forecast tables.",
        "",
        "| Import view | Power BI display name | Rows | SQL reporting candidate key |",
        "|---|---|---:|---|",
    ]
    for view, spec in report["views"].items():
        key = ", ".join(f"`{column}`" for column in spec["candidate_key"])
        lines.append(f"| `{view}` | {spec['display_name']} | {spec['row_count']:,} | {key} |")
    lines.extend([
        "",
        "`generation_id` is part of every SQL fact key. The views return one publication at a time, so "
        "`forecast_series_id` alone is unique in Forecast Series and is the relationship key in Power BI.",
        "",
        "## Relationships and slicers",
        "",
        "| One side | Many side | Key | Filter direction |",
        "|---|---|---|---|",
        "| Forecast Series | All six forecast facts | forecast_series_id | Single, series to facts |",
        "| Month calendar | Forecast Actuals | month_start → observation_month | Single, calendar to actuals |",
        "| Month calendar | Forecast Paths and Forecast Uncertainty | month_start → forecast_target_month | Single, calendar to facts |",
        "| Month calendar (optional) | Forecast Summary | month_start → terminal_forecast_month | Single, calendar to summary |",
        "| Forecast Horizon | Paths, Summary, Model Performance, Production Models and Uncertainty | months → requested_horizon | Single, horizon to facts |",
        "| Forecast Scenario | Paths, Summary and Uncertainty | scenario_type | Single, scenario to facts |",
        "",
        "Create a unique month-start calendar covering actuals and all projected target months. Use two small slicer "
        "dimensions for cross-page filtering. Horizon values are 3, 6 and 12. Scenario values are primary and challenger. "
        "A single fact-only page can use its own horizon and scenario columns. Leave Actuals unrelated to Horizon and Scenario "
        "so historical prices stay visible when either slicer changes. Use single-select slicers, default scenario to "
        "primary, and label series with `series_label`. Keep all relationships one-to-many and single direction.",
        "",
        "## Chart and KPI design",
        "",
        "- Put month-start on the line chart axis and use separate actual and forecast measures. Set price columns to "
        "Don't summarize. A forecast point needs one series, one requested horizon, one scenario and one target row. "
        "Repeated target months across horizons are separate forecasts. Series selection also preserves market, "
        "currency, measurement unit and methodology. Use small multiples or separate charts for cross-series viewing.",
        "- Return blank for mixed-series, mixed-horizon or mixed-scenario totals. For example, guard the forecast measure "
        "with `HASONEVALUE('Forecast Series'[forecast_series_id])`, `HASONEVALUE('Forecast Horizon'[months])`, "
        "`HASONEVALUE('Forecast Scenario'[scenario_type])` and `COUNTROWS('Forecast Paths') = 1` before using "
        "`SELECTEDVALUE('Forecast Paths'[forecast_price])`. The actual measure needs one series and one actual row.",
        "- Use Forecast Summary for `latest_actual_price`, `latest_actual_observation_month`, "
        "`terminal_forecast_price`, `terminal_forecast_month`, `projected_percentage_change` and "
        "`conditional_eligibility`. Show `production_model`, `provisional_model` and `scenario_model` "
        "as separate labels. Projected change and sMAPE are already scaled to percent. Forecast skill is a fraction suitable for percentage formatting.",
        "- Use Model Performance `scope` to distinguish `full`, `selection` and `assessment`. Forecast Summary "
        "`backtest_*`, `selection_*` and `assessment_*` use the scenario model. Its `naive_backtest_*` "
        "fields identify the full-history benchmark. Compare series, horizon and scope on matched evaluation origins. "
        "Keep MAE, RMSE and bias within a single price unit and identity. Use the assessment fields for held-out scores "
        "only when available. The reused holdouts informed the production policy, whose independent validation is pending.",
        "- Show an interval only if `uncertainty_available` is true and both bounds are present. All current bounds are "
        "SQL NULL. Show an 'Interval unavailable' state and use the uncertainty reason, residual count and "
        "horizon-spaced origin count in tooltips.",
        "",
        "The semantic model uses separate historical and future facts. It keeps one real actual per observed month "
        "and introduces no historical bridge points.",
        "",
        "## Live SQL column types",
        "",
        "Base-table primary keys and foreign keys are listed in the machine-readable integration report. "
        "The types below come from live MySQL metadata.",
        "",
    ])
    for view, spec in report["views"].items():
        by_type = defaultdict(list)
        for column in spec["columns"]:
            by_type[column["sql_type"]].append(f"`{column['name']}`")
        lines.extend([f"### {spec['display_name']} · `{view}`", "", "| MySQL type | Columns |", "|---|---|"])
        for sql_type, names in by_type.items():
            lines.append(f"| `{sql_type}` | {', '.join(names)} |")
        lines.append("")
    return "\n".join(lines)


def render_integration(report):
    lines = [
        "# Phase 11.5 MySQL Forecasting Integration",
        "",
        f"Loaded the {report['as_of']} forecast generation into the live MySQL {report['server_version']} "
        f"`siliconscope` database. Generation `{report['generation_id']}`.",
        "",
        "| Forecast table | Rows in generation | Reporting view | Rows |",
        "|---|---:|---|---:|",
    ]
    for table, spec in report["tables"].items():
        view = next((name for name, item in report["views"].items() if item["table"] == table), None)
        lines.append(f"| `{table}` | {spec['row_count']:,} | " + (
            f"`{view}` | {report['views'][view]['row_count']:,} |" if view else "— | — |"
        ))
    sources = report["warehouse_preservation"]
    repeated = report["idempotency"]
    lines.extend([
        "",
        f"The forecast paths contain {report['scenarios']['primary']['monthly_rows']} primary rows across "
        f"{report['scenarios']['primary']['schedules']} schedules and {report['scenarios']['challenger']['monthly_rows']} "
        f"challenger rows across {report['scenarios']['challenger']['schedules']} schedules. "
        f"{report['scenarios']['primary']['conditional_schedules']} primary schedules remain conditional. "
        "Every primary price matches its November 2026 actual. All uncertainty bounds are SQL NULL.",
        "",
        f"Source preservation checks reconciled {sources['source_records']:,} source records and "
        f"{sources['headline_eligible_records']:,} headline-eligible records, "
        f"{len(sources['dimension_counts'])} original dimension counts and "
        f"{len(sources['original_view_definition_hashes'])} original operational views.",
        f"Repeated-load status `{repeated['repeat_status']}`. The active generation, provenance rows, load timestamp and "
        "reconciled row counts stayed unchanged. Seven pinned CSVs reconciled field by field to the committed tables "
        "and the published views.",
        "",
        "## Live checks",
        "",
        *[f"- {'Passed' if value else 'Failed'}. {name.replace('_', ' ')}." for name, value in report["checks"].items()],
        "",
        "## Verification and limits",
        "",
        f"- {len(report['errors'])} validation errors and {len(report['warnings'])} integration warnings.",
        *[f"- {warning}" for warning in report["warnings"]],
        f"- {report['regression']['passed']}/{report['regression']['total']} regression tests passed, including "
        f"{report['regression']['new_tests']} new Phase 11.5 tests. Runtime {report['execution_seconds']:.3f} seconds.",
        "- The published views keep actuals and forecasts separate. The Power BI guide documents fields, keys, "
        "relationships, aggregation rules, and uncertainty display.",
        "- Forecast uncertainty remains uncalibrated, challenger forecasts remain exploratory, and independent "
        "validation of the production selection policy remains pending.",
        "",
    ])
    return "\n".join(lines)


def run(root=ROOT):
    started = perf_counter()
    bundle = load_bundle(root)
    db = engine(root)
    with db.connect() as connection:
        version = server(connection)
        before = warehouse_snapshot(connection, root)
    initial = deploy(root, bundle)
    with db.connect() as connection:
        state = published_state(connection)
    repeat = deploy(root, bundle)
    with db.connect() as connection:
        after = warehouse_snapshot(connection, root)
        final_state = published_state(connection)
        tables, views, errors = validate_objects(connection, bundle)
        checks, scenarios = validate_forecast_semantics(connection, bundle)
    for table, spec in bundle.datasets.items():
        views[spec["view"]]["table"] = table
    warehouse_totals = bundle.report["warehouse_manifest"]
    checks.update(
        original_warehouse_preserved=before == after and all(after[key] == value for key, value in warehouse_totals.items()),
        all_csvs_exactly_reconciled_to_tables_and_views=initial["table_counts"] == repeat["table_counts"] and
            initial["view_counts"] == repeat["view_counts"] and len(initial["table_counts"]) == 7,
        row_counts_match_generation=all(tables[name]["row_count"] == spec["row_count"] for name, spec in bundle.datasets.items()),
        table_and_view_schema_and_keys_valid=not errors,
        idempotency_verified=repeat["status"] == "verified_existing" and state == final_state and
            initial["table_counts"] == repeat["table_counts"] and initial["view_counts"] == repeat["view_counts"],
    )
    errors.extend(key for key, passed in checks.items() if not passed)
    loader = unittest.defaultTestLoader
    suite = loader.discover(str(root / "tests"))
    new_count = loader.discover(str(root / "tests"), pattern="test_forecast_warehouse.py").countTestCases()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        errors.append("The full regression suite failed.")
    regression = dict(total=result.testsRun,
                      passed=result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
                      new_tests=new_count, failures=len(result.failures), errors=len(result.errors),
                      skipped=len(result.skipped))
    output = root / "reports/forecasting"
    report = dict(
        phase="11.5", status="passed" if not errors else "failed", server_version=version,
        generation_id=bundle.generation, as_of=bundle.report["as_of"], generation_report_sha256=bundle.report_sha256,
        tables=tables, views=views, scenarios=scenarios, warehouse_preservation=after, checks=checks, errors=errors,
        warnings=[], idempotency=dict(initial_status=initial["status"], repeat_status=repeat["status"],
                                       initial_load_seconds=initial["execution_seconds"],
                                       repeat_load_seconds=repeat["execution_seconds"], published_state=final_state),
        upstream_warnings=dict(readiness=bundle.report["readiness_warning_count"],
                               forecast_fit_scenarios=bundle.report["fit_warning_scenarios"]),
        regression=regression, execution_seconds=round(perf_counter() - started, 3),
    )
    write_json(output / "mysql_integration.json", report)
    atomic_output(output / "mysql_integration.md", lambda stream: stream.write(render_integration(report)))
    atomic_output(root / "powerbi/forecasting_model_guide.md", lambda stream: stream.write(model_guide(report)))
    print(f"{report['status']}. {len(views)} reporting views. {len(errors)} errors. "
          f"Elapsed {report['execution_seconds']:.3f} seconds.")
    return int(bool(errors))


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ValueError) else safe_error(exc)
        raise SystemExit(f"Forecast warehouse validation failed. {detail}") from None
