-- Publish only the most recently committed complete generation. Each view exposes explicit fields.
CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_series AS
SELECT t.`forecast_series_id`,
       t.`dataset_id`,
       t.`series_id`,
       t.`methodology`,
       t.`market`,
       t.`currency`,
       t.`measurement_unit`,
       t.`readiness_status`,
       t.`conditional_eligibility`,
       t.`first_observation_month`,
       t.`latest_observation_month`,
       t.`actual_months`,
       t.`fit_months`,
       t.`horizon_3_supported`,
       t.`horizon_6_supported`,
       t.`horizon_12_supported`,
       t.`readiness_reasons`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       CONCAT_WS(' | ', t.dataset_id, t.series_id, t.methodology, t.market, t.currency, t.measurement_unit) AS series_label
FROM forecast_series AS t
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_actuals AS
SELECT t.`forecast_series_id`,
       t.`observation_month`,
       t.`actual_price`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_actuals AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_production_models AS
SELECT t.`forecast_series_id`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`requested_horizon`,
       t.`readiness_status`,
       t.`projection_status`,
       t.`conditional_eligibility`,
       t.`provisional_model`,
       t.`production_model`,
       t.`challenger_model`,
       t.`production_selection_reason`,
       t.`provisional_selection_reason`,
       t.`provisional_selection_mae`,
       t.`selection_naive_mae`,
       t.`selection_origins`,
       t.`independent_assessment_available`,
       t.`independent_comparison_usable`,
       t.`assessment_origins`,
       t.`provisional_assessment_mae`,
       t.`naive_assessment_mae`,
       t.`provisional_assessment_skill`,
       t.`policy_independently_validated`,
       t.`primary_fit_status`,
       t.`primary_fit_warnings`,
       t.`primary_fit_reason`,
       t.`primary_fit_diagnostics`,
       t.`primary_fit_configuration`,
       t.`primary_fit_converged`,
       t.`challenger_fit_status`,
       t.`challenger_fit_warnings`,
       t.`challenger_fit_reason`,
       t.`challenger_fit_diagnostics`,
       t.`challenger_fit_configuration`,
       t.`challenger_fit_converged`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_production_models AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_model_performance AS
SELECT t.`forecast_series_id`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`scope`,
       t.`model`,
       t.`scheduled_origins`,
       t.`successful_origins`,
       t.`failed_origins`,
       t.`fit_success_rate`,
       t.`complete`,
       t.`convergence_failures`,
       t.`warning_origins`,
       t.`mae`,
       t.`rmse`,
       t.`smape`,
       t.`mase`,
       t.`mase_defined_origins`,
       t.`mean_forecast_bias`,
       t.`naive_mae`,
       t.`skill`,
       t.`skill_undefined_reason`,
       t.`requested_horizon`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_model_performance AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_paths AS
SELECT t.`forecast_series_id`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`forecast_origin_month`,
       t.`requested_horizon`,
       t.`scenario_type`,
       t.`scenario_model`,
       t.`production_model`,
       t.`provisional_model`,
       t.`conditional_eligibility`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       t.`forecast_target_month`,
       t.`forecast_step`,
       t.`forecast_price`,
       t.`latest_actual_price`,
       t.`latest_actual_observation_month`,
       t.`projected_absolute_change`,
       t.`projected_percentage_change`,
       t.`fit_status`,
       t.`converged`,
       t.`model_configuration`,
       t.`lower_bound`,
       t.`upper_bound`,
       t.`uncertainty_available`,
       t.`uncertainty_method`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_paths AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_uncertainty AS
SELECT t.`forecast_series_id`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`forecast_origin_month`,
       t.`requested_horizon`,
       t.`scenario_type`,
       t.`scenario_model`,
       t.`production_model`,
       t.`provisional_model`,
       t.`conditional_eligibility`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       t.`forecast_target_month`,
       t.`forecast_step`,
       t.`fit_status`,
       t.`residual_horizon`,
       t.`residual_count`,
       t.`horizon_spaced_origins`,
       t.`assessment_residual_count`,
       t.`historical_error_std`,
       t.`historical_error_median`,
       t.`historical_error_min`,
       t.`historical_error_max`,
       t.`historical_forecast_bias`,
       t.`minimum_residuals`,
       t.`minimum_horizon_spaced`,
       t.`uncertainty_method`,
       t.`uncertainty_reason`,
       t.`lower_bound`,
       t.`upper_bound`,
       t.`uncertainty_available`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_uncertainty AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);

CREATE OR REPLACE SQL SECURITY INVOKER VIEW rpt_forecast_summary AS
SELECT t.`forecast_series_id`,
       s.`dataset_id`,
       s.`series_id`,
       s.`methodology`,
       s.`market`,
       s.`currency`,
       s.`measurement_unit`,
       t.`forecast_origin_month`,
       t.`requested_horizon`,
       t.`scenario_type`,
       t.`scenario_model`,
       t.`production_model`,
       t.`provisional_model`,
       t.`conditional_eligibility`,
       t.`generation_id`,
       r.`generated_at_utc`,
       r.`historical_cutoff`,
       t.`latest_actual_price`,
       t.`latest_actual_observation_month`,
       t.`terminal_forecast_price`,
       t.`terminal_forecast_month`,
       t.`projected_percentage_change`,
       t.`fit_status`,
       t.`fit_failure_reason`,
       t.`backtest_mae`,
       t.`backtest_rmse`,
       t.`backtest_smape`,
       t.`backtest_mase`,
       t.`naive_backtest_mae`,
       t.`naive_backtest_rmse`,
       t.`naive_backtest_smape`,
       t.`naive_backtest_mase`,
       t.`selection_mae`,
       t.`selection_rmse`,
       t.`selection_smape`,
       t.`selection_mase`,
       t.`assessment_mae`,
       t.`assessment_rmse`,
       t.`assessment_smape`,
       t.`assessment_mase`,
       t.`backtest_metric_scope`,
       t.`selection_metric_scope`,
       t.`comparable_backtest_origins`,
       t.`successful_backtest_origins`,
       t.`selection_metrics_independent`,
       t.`assessment_model_origins`,
       t.`assessment_model_mae_available`,
       t.`independent_assessment_available`,
       t.`provisional_assessment_mae`,
       t.`naive_assessment_mae`,
       t.`policy_independently_validated`,
       t.`exact_horizon_residuals`,
       t.`horizon_spaced_residual_origins`,
       t.`lower_bound`,
       t.`upper_bound`,
       t.`uncertainty_available`,
       t.`uncertainty_method`,
       t.`uncertainty_reason`,
       t.`limitations`,
       CONCAT_WS(' | ', s.dataset_id, s.series_id, s.methodology, s.market, s.currency, s.measurement_unit) AS series_label
FROM forecast_summary AS t
JOIN forecast_series AS s ON s.generation_id = t.generation_id AND s.forecast_series_id = t.forecast_series_id
JOIN forecast_load_run AS r ON r.generation_id = t.generation_id
WHERE t.generation_id = (
    SELECT generation_id FROM forecast_load_run ORDER BY load_sequence DESC LIMIT 1
);
