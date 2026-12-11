# SiliconScope Power BI forecasting model guide

Connect to the existing `siliconscope` database on MySQL 8.0.46 and import the seven views below. They expose the current committed forecast generation with cutoff 2026-11-30. Use the view's SQL column names for relationships. The views use invoker security. The import identity needs SELECT on the forecast views and their underlying forecast tables.

| Import view | Power BI display name | Rows | SQL reporting candidate key |
|---|---|---:|---|
| `rpt_forecast_series` | Forecast Series | 14 | `generation_id`, `forecast_series_id` |
| `rpt_forecast_actuals` | Forecast Actuals | 695 | `generation_id`, `forecast_series_id`, `observation_month` |
| `rpt_forecast_production_models` | Forecast Production Models | 30 | `generation_id`, `forecast_series_id`, `requested_horizon` |
| `rpt_forecast_model_performance` | Forecast Model Performance | 316 | `generation_id`, `forecast_series_id`, `requested_horizon`, `scope`, `model` |
| `rpt_forecast_paths` | Forecast Paths | 255 | `generation_id`, `forecast_series_id`, `forecast_origin_month`, `requested_horizon`, `scenario_type`, `forecast_step` |
| `rpt_forecast_uncertainty` | Forecast Uncertainty | 255 | `generation_id`, `forecast_series_id`, `forecast_origin_month`, `requested_horizon`, `scenario_type`, `forecast_step` |
| `rpt_forecast_summary` | Forecast Summary | 44 | `generation_id`, `forecast_series_id`, `forecast_origin_month`, `requested_horizon`, `scenario_type` |

`generation_id` is part of every SQL fact key. The views return one publication at a time, so `forecast_series_id` alone is unique in Forecast Series and is the relationship key in Power BI.

## Relationships and slicers

| One side | Many side | Key | Filter direction |
|---|---|---|---|
| Forecast Series | All six forecast facts | forecast_series_id | Single, series to facts |
| Month calendar | Forecast Actuals | month_start → observation_month | Single, calendar to actuals |
| Month calendar | Forecast Paths and Forecast Uncertainty | month_start → forecast_target_month | Single, calendar to facts |
| Month calendar (optional) | Forecast Summary | month_start → terminal_forecast_month | Single, calendar to summary |
| Forecast Horizon | Paths, Summary, Model Performance, Production Models and Uncertainty | months → requested_horizon | Single, horizon to facts |
| Forecast Scenario | Paths, Summary and Uncertainty | scenario_type | Single, scenario to facts |

Create a unique month-start calendar covering actuals and all projected target months. Use two small slicer dimensions for cross-page filtering. Horizon values are 3, 6 and 12. Scenario values are primary and challenger. A single fact-only page can use its own horizon and scenario columns. Leave Actuals unrelated to Horizon and Scenario so historical prices stay visible when either slicer changes. Use single-select slicers, default scenario to primary, and label series with `series_label`. Keep all relationships one-to-many and single direction.

## Chart and KPI design

- Put month-start on the line chart axis and use separate actual and forecast measures. Set price columns to Don't summarize. A forecast point needs one series, one requested horizon, one scenario and one target row. Repeated target months across horizons are separate forecasts. Series selection also preserves market, currency, measurement unit and methodology. Use small multiples or separate charts for cross-series viewing.
- Return blank for mixed-series, mixed-horizon or mixed-scenario totals. For example, guard the forecast measure with `HASONEVALUE('Forecast Series'[forecast_series_id])`, `HASONEVALUE('Forecast Horizon'[months])`, `HASONEVALUE('Forecast Scenario'[scenario_type])` and `COUNTROWS('Forecast Paths') = 1` before using `SELECTEDVALUE('Forecast Paths'[forecast_price])`. The actual measure needs one series and one actual row.
- Use Forecast Summary for `latest_actual_price`, `latest_actual_observation_month`, `terminal_forecast_price`, `terminal_forecast_month`, `projected_percentage_change` and `conditional_eligibility`. Show `production_model`, `provisional_model` and `scenario_model` as separate labels. Projected change and sMAPE are already scaled to percent. Forecast skill is a fraction suitable for percentage formatting.
- Use Model Performance `scope` to distinguish `full`, `selection` and `assessment`. Forecast Summary `backtest_*`, `selection_*` and `assessment_*` use the scenario model. Its `naive_backtest_*` fields identify the full-history benchmark. Compare series, horizon and scope on matched evaluation origins. Keep MAE, RMSE and bias within a single price unit and identity. Use the assessment fields for held-out scores only when available. The reused holdouts informed the production policy, whose independent validation is pending.
- Show an interval only if `uncertainty_available` is true and both bounds are present. All current bounds are SQL NULL. Show an 'Interval unavailable' state and use the uncertainty reason, residual count and horizon-spaced origin count in tooltips.

The semantic model uses separate historical and future facts. It keeps one real actual per observed month and introduces no historical bridge points.

## Live SQL column types

Base-table primary keys and foreign keys are listed in the machine-readable integration report. The types below come from live MySQL metadata.

### Forecast Series · `rpt_forecast_series`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit` |
| `varchar(8)` | `currency` |
| `varchar(32)` | `readiness_status` |
| `tinyint unsigned` | `conditional_eligibility`, `horizon_3_supported`, `horizon_6_supported`, `horizon_12_supported` |
| `date` | `first_observation_month`, `latest_observation_month`, `historical_cutoff` |
| `smallint unsigned` | `actual_months`, `fit_months` |
| `text` | `readiness_reasons` |
| `datetime` | `generated_at_utc` |
| `varchar(295)` | `series_label` |

### Forecast Actuals · `rpt_forecast_actuals`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `date` | `observation_month`, `historical_cutoff` |
| `decimal(64,30)` | `actual_price` |
| `varchar(64)` | `dataset_id`, `series_id` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit` |
| `varchar(8)` | `currency` |
| `datetime` | `generated_at_utc` |
| `varchar(295)` | `series_label` |

### Forecast Production Models · `rpt_forecast_production_models`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit`, `provisional_model`, `production_model`, `challenger_model` |
| `varchar(8)` | `currency` |
| `smallint unsigned` | `requested_horizon`, `selection_origins`, `assessment_origins` |
| `varchar(32)` | `readiness_status`, `projection_status` |
| `tinyint unsigned` | `conditional_eligibility`, `independent_assessment_available`, `independent_comparison_usable`, `policy_independently_validated`, `primary_fit_converged`, `challenger_fit_converged` |
| `text` | `production_selection_reason`, `provisional_selection_reason`, `primary_fit_reason`, `challenger_fit_reason` |
| `decimal(50,24)` | `provisional_selection_mae`, `selection_naive_mae`, `provisional_assessment_mae`, `naive_assessment_mae`, `provisional_assessment_skill` |
| `varchar(24)` | `primary_fit_status`, `challenger_fit_status` |
| `json` | `primary_fit_warnings`, `primary_fit_diagnostics`, `primary_fit_configuration`, `challenger_fit_warnings`, `challenger_fit_diagnostics`, `challenger_fit_configuration` |
| `datetime` | `generated_at_utc` |
| `date` | `historical_cutoff` |
| `varchar(295)` | `series_label` |

### Forecast Model Performance · `rpt_forecast_model_performance`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit`, `model` |
| `varchar(8)` | `currency` |
| `varchar(16)` | `scope` |
| `smallint unsigned` | `scheduled_origins`, `successful_origins`, `failed_origins`, `convergence_failures`, `warning_origins`, `mase_defined_origins`, `requested_horizon` |
| `decimal(50,24)` | `fit_success_rate`, `mae`, `rmse`, `smape`, `mase`, `mean_forecast_bias`, `naive_mae`, `skill` |
| `tinyint unsigned` | `complete` |
| `text` | `skill_undefined_reason` |
| `datetime` | `generated_at_utc` |
| `date` | `historical_cutoff` |
| `varchar(295)` | `series_label` |

### Forecast Paths · `rpt_forecast_paths`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id`, `uncertainty_method` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit`, `scenario_model`, `production_model`, `provisional_model` |
| `varchar(8)` | `currency` |
| `date` | `forecast_origin_month`, `historical_cutoff`, `forecast_target_month`, `latest_actual_observation_month` |
| `smallint unsigned` | `requested_horizon`, `forecast_step` |
| `varchar(12)` | `scenario_type` |
| `tinyint unsigned` | `conditional_eligibility`, `converged`, `uncertainty_available` |
| `datetime` | `generated_at_utc` |
| `decimal(50,24)` | `forecast_price`, `latest_actual_price`, `projected_absolute_change`, `projected_percentage_change`, `lower_bound`, `upper_bound` |
| `varchar(24)` | `fit_status` |
| `json` | `model_configuration` |
| `varchar(295)` | `series_label` |

### Forecast Uncertainty · `rpt_forecast_uncertainty`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id`, `uncertainty_method` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit`, `scenario_model`, `production_model`, `provisional_model` |
| `varchar(8)` | `currency` |
| `date` | `forecast_origin_month`, `historical_cutoff`, `forecast_target_month` |
| `smallint unsigned` | `requested_horizon`, `forecast_step`, `residual_horizon`, `residual_count`, `horizon_spaced_origins`, `assessment_residual_count`, `minimum_residuals`, `minimum_horizon_spaced` |
| `varchar(12)` | `scenario_type` |
| `tinyint unsigned` | `conditional_eligibility`, `uncertainty_available` |
| `datetime` | `generated_at_utc` |
| `varchar(24)` | `fit_status` |
| `decimal(50,24)` | `historical_error_std`, `historical_error_median`, `historical_error_min`, `historical_error_max`, `historical_forecast_bias`, `lower_bound`, `upper_bound` |
| `text` | `uncertainty_reason` |
| `varchar(295)` | `series_label` |

### Forecast Summary · `rpt_forecast_summary`

| MySQL type | Columns |
|---|---|
| `char(64)` | `forecast_series_id`, `generation_id` |
| `varchar(64)` | `dataset_id`, `series_id`, `uncertainty_method` |
| `varchar(48)` | `methodology`, `market`, `measurement_unit`, `scenario_model`, `production_model`, `provisional_model` |
| `varchar(8)` | `currency` |
| `date` | `forecast_origin_month`, `historical_cutoff`, `latest_actual_observation_month`, `terminal_forecast_month` |
| `smallint unsigned` | `requested_horizon`, `comparable_backtest_origins`, `successful_backtest_origins`, `assessment_model_origins`, `exact_horizon_residuals`, `horizon_spaced_residual_origins` |
| `varchar(12)` | `scenario_type` |
| `tinyint unsigned` | `conditional_eligibility`, `selection_metrics_independent`, `assessment_model_mae_available`, `independent_assessment_available`, `policy_independently_validated`, `uncertainty_available` |
| `datetime` | `generated_at_utc` |
| `decimal(50,24)` | `latest_actual_price`, `terminal_forecast_price`, `projected_percentage_change`, `backtest_mae`, `backtest_rmse`, `backtest_smape`, `backtest_mase`, `naive_backtest_mae`, `naive_backtest_rmse`, `naive_backtest_smape`, `naive_backtest_mase`, `selection_mae`, `selection_rmse`, `selection_smape`, `selection_mase`, `assessment_mae`, `assessment_rmse`, `assessment_smape`, `assessment_mase`, `provisional_assessment_mae`, `naive_assessment_mae`, `lower_bound`, `upper_bound` |
| `varchar(24)` | `fit_status`, `backtest_metric_scope` |
| `text` | `fit_failure_reason`, `uncertainty_reason`, `limitations` |
| `varchar(32)` | `selection_metric_scope` |
| `varchar(295)` | `series_label` |
