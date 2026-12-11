-- Supplementary CPU views for Power BI. The Phase 8 reporting views keep their contracts.

-- One row per source, brand, segment, offer scope and reporting period.
-- First average each product's eligible captures. Then weight those product means equally.
CREATE OR REPLACE VIEW rpt_cpu_brand_price_panel AS
WITH panel AS (
    SELECT dataset_id,segment,brand,product_id,market,currency,`condition` AS product_condition,
           AVG(price) AS product_mean,COUNT(*) AS observation_count
    FROM v_australian_hardware_prices
    WHERE category='CPU' AND observation_date BETWEEN '2026-09-01' AND '2026-11-30'
    GROUP BY dataset_id,segment,brand,product_id,market,currency,`condition`
)
SELECT dataset_id,segment,brand,market,currency,product_condition,
       CAST('2026-09-01' AS DATE) AS period_start,CAST('2026-11-30' AS DATE) AS period_end,
       'retail asking price' AS price_type,'AUD per item' AS measurement_unit,
       COUNT(*) AS product_count,SUM(observation_count) AS observation_count,
       ROUND(AVG(product_mean),2) AS equal_product_mean_price
FROM panel
GROUP BY dataset_id,segment,brand,market,currency,product_condition;

-- Use full names after trimming outer spaces and folding case. Both input names must be unique.
-- Manufacturer is the Pricify maker field. The February 2024 snapshot is a fixed reference.
CREATE OR REPLACE VIEW rpt_cpu_performance_value AS
WITH priced AS (
    SELECT dataset_id,product_id,name,maker,observation_date,market,currency,price,
           LOWER(TRIM(name)) AS exact_name,
           COUNT(*) OVER (PARTITION BY LOWER(TRIM(name))) AS price_name_count
    FROM rpt_pricify_latest_available
    WHERE category='CPU' AND dataset_id='pc_hardware_prices_main'
      AND market='United States' AND currency='USD'
), benchmarks AS (
    SELECT LOWER(TRIM(normalized_model_name)) AS exact_name,
           MAX(dataset_id) AS benchmark_dataset_id,MAX(score) AS benchmark_score,
           MAX(snapshot_date) AS benchmark_snapshot_date
    FROM v_cpu_benchmarks
    WHERE dataset_id='cpumark_20240222' AND NULLIF(TRIM(normalized_model_name),'') IS NOT NULL
    GROUP BY LOWER(TRIM(normalized_model_name))
    HAVING COUNT(*)=1
)
SELECT p.dataset_id,p.product_id,p.name AS cpu_name,p.maker AS manufacturer,
       b.benchmark_dataset_id,b.benchmark_score,b.benchmark_snapshot_date,
       p.price AS latest_price,p.observation_date,p.market,p.currency,
       'latest captured in-stock daily retail low' AS price_type,
       'USD per item' AS price_unit,'CPU Mark' AS benchmark_unit,
       ROUND(b.benchmark_score/NULLIF(p.price,0),2) AS cpu_mark_points_per_usd
FROM priced p JOIN benchmarks b ON p.exact_name=b.exact_name
WHERE p.price_name_count=1 AND p.price>0 AND b.benchmark_score>0;

-- The denominator contains all eligible priced CPUs in scope, including ambiguous and
-- nonmatching names. The numerator comes from the exact-match performance view.
CREATE OR REPLACE VIEW rpt_cpu_benchmark_coverage AS
WITH coverage AS (
    SELECT p.dataset_id,p.market,p.currency,MIN(p.observation_date) AS first_price_date,
           MAX(p.observation_date) AS last_price_date,COUNT(*) AS priced_product_count,
           COUNT(v.product_id) AS matched_product_count
    FROM rpt_pricify_latest_available p
    LEFT JOIN rpt_cpu_performance_value v ON v.dataset_id=p.dataset_id AND v.product_id=p.product_id
        AND v.market=p.market AND v.currency=p.currency
    WHERE p.category='CPU' AND p.dataset_id='pc_hardware_prices_main'
      AND p.market='United States' AND p.currency='USD'
    GROUP BY p.dataset_id,p.market,p.currency
), benchmark_scope AS (
    SELECT dataset_id AS benchmark_dataset_id,MIN(snapshot_date) AS first_benchmark_snapshot_date,
           MAX(snapshot_date) AS last_benchmark_snapshot_date,COUNT(*) AS benchmark_record_count
    FROM v_cpu_benchmarks WHERE dataset_id='cpumark_20240222'
    GROUP BY dataset_id
)
SELECT c.dataset_id,c.market,c.currency,'CPU' AS category,
       'latest captured in-stock daily retail low' AS price_type,
       c.first_price_date,c.last_price_date,c.priced_product_count,c.matched_product_count,
       c.priced_product_count-c.matched_product_count AS unmatched_product_count,
       ROUND(100.0*c.matched_product_count/NULLIF(c.priced_product_count,0),2) AS coverage_pct,
       b.benchmark_dataset_id,b.first_benchmark_snapshot_date,b.last_benchmark_snapshot_date,
       b.benchmark_record_count
FROM coverage c CROSS JOIN benchmark_scope b;
