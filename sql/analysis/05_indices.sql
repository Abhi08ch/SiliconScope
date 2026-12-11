-- query: matched_yoy_percentages
SELECT * FROM rpt_memradar_matched_changes ORDER BY median_change_pct DESC;

-- query: published_index_endpoints
WITH ranked AS (
 SELECT *,ROW_NUMBER() OVER (PARTITION BY dataset_id,index_id,market,currency,unit ORDER BY observation_date) AS start_rank,
          ROW_NUMBER() OVER (PARTITION BY dataset_id,index_id,market,currency,unit ORDER BY observation_date DESC) AS end_rank
 FROM rpt_pricify_published_indices
)
SELECT index_id,market,currency,unit,MIN(observation_date) AS first_date,MAX(observation_date) AS last_date,
 COUNT(*) AS observed_days,
 ROUND(MAX(CASE WHEN start_rank=1 THEN chained_value END),3) AS first_chain,
 ROUND(MAX(CASE WHEN end_rank=1 THEN chained_value END),3) AS last_chain,
 ROUND(MAX(CASE WHEN start_rank=1 THEN level END),3) AS first_level,
 ROUND(MAX(CASE WHEN end_rank=1 THEN level END),3) AS last_level
FROM ranked GROUP BY dataset_id,index_id,market,currency,unit ORDER BY index_id;

-- query: stanford_method_coverage
SELECT category,source_series,source_source,market,currency,measurement_unit,
 MIN(observation_period) AS first_date,MAX(observation_period) AS last_date,
 COUNT(*) AS records,COUNT(DISTINCT LEFT(observation_period,7)) AS months,
 ROUND(MIN(analytical_price),4) AS min_usd_per_gb,ROUND(MAX(analytical_price),4) AS max_usd_per_gb
FROM stanford_memory_consumer WHERE headline_eligible=1
GROUP BY category,source_series,source_source,market,currency,measurement_unit
ORDER BY category,source_source,source_series;

-- query: price_level_vs_per_gb
-- Compare each measure with itself one year earlier. This is not a matched-product index.
WITH changes AS (
 SELECT a.series_id,a.measurement_unit,a.month_start,a.market,a.currency,a.product_count,
 100*(a.price_value/NULLIF(b.price_value,0)-1) AS yoy_pct
 FROM rpt_monthly_memory_series a JOIN rpt_monthly_memory_series b
 ON a.dataset_id=b.dataset_id AND a.series_id=b.series_id AND a.market=b.market AND a.currency=b.currency
 AND a.methodology=b.methodology AND a.measurement_unit=b.measurement_unit
 AND b.month_start=DATE_SUB(a.month_start,INTERVAL 1 YEAR)
 WHERE a.dataset_id='memradar_price_index_monthly' AND a.month_start='2026-11-01'
)
SELECT series_id,month_start,market,currency,MAX(product_count) AS product_count,
 ROUND(MAX(CASE WHEN measurement_unit='median USD per product' THEN yoy_pct END),2) AS level_yoy_pct,
 ROUND(MAX(CASE WHEN measurement_unit='median USD per GB' THEN yoy_pct END),2) AS per_gb_yoy_pct
FROM changes GROUP BY series_id,month_start,market,currency ORDER BY series_id;
