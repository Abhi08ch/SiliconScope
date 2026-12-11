-- query: cpu_benchmark_exact_coverage
-- Require one benchmark row and one priced product for the full normalized name.
-- The 2024 scores predate the 2026 prices, so screen coverage before using price/score.
WITH products AS (
 SELECT *,LOWER(TRIM(name)) AS exact_model,COUNT(*) OVER (PARTITION BY LOWER(TRIM(name))) AS names_in_prices
 FROM rpt_pricify_latest_available WHERE category='CPU'
), benchmarks AS (
 SELECT LOWER(TRIM(normalized_model_name)) AS exact_model,MAX(score) AS score,MAX(snapshot_date) AS snapshot_date
 FROM v_cpu_benchmarks GROUP BY LOWER(TRIM(normalized_model_name)) HAVING COUNT(*)=1
), paired AS (
 SELECT p.product_id,p.name,p.observation_date,p.market,p.currency,p.price,b.score,b.snapshot_date
 FROM products p LEFT JOIN benchmarks b ON b.exact_model=p.exact_model AND p.names_in_prices=1
), coverage AS (
 SELECT MIN(observation_date) AS earliest_latest_price,MAX(observation_date) AS latest_price,
        MAX(snapshot_date) AS benchmark_snapshot,COUNT(*) AS priced_products,COUNT(score) AS strict_matches
 FROM paired
), ranked AS (
 SELECT *,score/NULLIF(price,0) AS score_per_usd,
  ROW_NUMBER() OVER (ORDER BY score/NULLIF(price,0) DESC,product_id) AS value_rank
 FROM paired WHERE score IS NOT NULL
)
SELECT 'coverage' AS row_type,0 AS value_rank,NULL AS product_id,NULL AS model_name,
 latest_price AS observation_date,'United States' AS market,'USD' AS currency,
 NULL AS daily_low_usd,NULL AS cpu_mark,NULL AS score_per_usd,benchmark_snapshot,
 earliest_latest_price,priced_products,strict_matches,
 ROUND(100.0*strict_matches/NULLIF(priced_products,0),2) AS coverage_pct
FROM coverage
UNION ALL
SELECT 'matched_value',value_rank,product_id,name,observation_date,market,currency,
 ROUND(price,2),score,ROUND(score_per_usd,2),snapshot_date,NULL,NULL,NULL,NULL
FROM ranked WHERE value_rank<=10
ORDER BY value_rank;

-- query: gpu_benchmark_exact_coverage
-- Exact full product-label matching, with VRAM preserved in the label.
WITH products AS (
 SELECT product_id,product_label,MIN(observation_date) AS first_price_date,MAX(observation_date) AS last_price_date
 FROM rpt_gpu_msrp_premium GROUP BY product_id,product_label
), distinct_products AS (
 SELECT *,LOWER(TRIM(product_label)) AS exact_model,
        COUNT(*) OVER (PARTITION BY LOWER(TRIM(product_label))) AS names_in_prices
 FROM products
), benchmarks AS (
 SELECT LOWER(TRIM(normalized_model_name)) AS exact_model,MAX(score) AS score,MAX(snapshot_date) AS snapshot_date
 FROM v_gpu_benchmarks GROUP BY LOWER(TRIM(normalized_model_name)) HAVING COUNT(*)=1
)
SELECT MIN(p.first_price_date) AS first_price_date,MAX(p.last_price_date) AS last_price_date,
 MAX(b.snapshot_date) AS matched_snapshot,COUNT(*) AS priced_products,COUNT(b.score) AS strict_matches,
 ROUND(100.0*COUNT(b.score)/NULLIF(COUNT(*),0),2) AS coverage_pct
FROM distinct_products p LEFT JOIN benchmarks b ON b.exact_model=p.exact_model AND p.names_in_prices=1;
