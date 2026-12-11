# Phase 11.5 MySQL Forecasting Integration

Loaded the 2026-11-30 forecast generation into the live MySQL 8.0.46 `siliconscope` database. Generation `fa35efd0c696a0b9c734d4908cbaf38419a34245f184be320874e67062bfb652`.

| Forecast table | Rows in generation | Reporting view | Rows |
|---|---:|---|---:|
| `forecast_series` | 14 | `rpt_forecast_series` | 14 |
| `forecast_actuals` | 695 | `rpt_forecast_actuals` | 695 |
| `forecast_production_models` | 30 | `rpt_forecast_production_models` | 30 |
| `forecast_model_performance` | 316 | `rpt_forecast_model_performance` | 316 |
| `forecast_paths` | 255 | `rpt_forecast_paths` | 255 |
| `forecast_uncertainty` | 255 | `rpt_forecast_uncertainty` | 255 |
| `forecast_summary` | 44 | `rpt_forecast_summary` | 44 |
| `forecast_load_run` | 1 | — | — |
| `forecast_load_artifact` | 7 | — | — |

The forecast paths contain 180 primary rows across 30 schedules and 75 challenger rows across 14 schedules. 5 primary schedules remain conditional. Every primary price matches its November 2026 actual. All uncertainty bounds are SQL NULL.

Source preservation checks reconciled 931,621 source records and 894,532 headline-eligible records, 7 original dimension counts and 28 original operational views.
Repeated-load status `verified_existing`. The active generation, provenance rows, load timestamp and reconciled row counts stayed unchanged. Seven pinned CSVs reconciled field by field to the committed tables and the published views.

## Live checks

- Passed. expected scenarios.
- Passed. conditional primary count.
- Passed. valid primary and challenger prices.
- Passed. valid forecast dates.
- Passed. complete forecast paths.
- Passed. no orphan series.
- Passed. supported horizons and models.
- Passed. summary terminal prices match.
- Passed. unsupported bounds are sql null.
- Passed. historical actuals match authoritative view.
- Passed. staged performance metrics reconcile.
- Passed. original warehouse preserved.
- Passed. all csvs exactly reconciled to tables and views.
- Passed. row counts match generation.
- Passed. table and view schema and keys valid.
- Passed. idempotency verified.

## Verification and limits

- 0 validation errors and 0 integration warnings.
- 116/116 regression tests passed, including 8 new Phase 11.5 tests. Runtime 40.825 seconds.
- The published views keep actuals and forecasts separate. The Power BI guide documents fields, keys, relationships, aggregation rules, and uncertainty display.
- Forecast uncertainty remains uncalibrated, challenger forecasts remain exploratory, and independent validation of the production selection policy remains pending.
