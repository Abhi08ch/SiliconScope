-- Phase 8 reporting marts. Keys and source contracts are in config/reporting_catalog.json.
CREATE OR REPLACE VIEW rpt_table_coverage AS
SELECT table_id,loaded_records,headline_records,
       ROUND(100.0*headline_records/NULLIF(loaded_records,0),2) AS headline_share_pct
FROM etl_load_manifest;

-- The GPU comparison unit is one asking-price listing observation.
-- Recurring listings can contribute on different days. Normalize only equivalent
-- chipset spelling by case and outer spaces before aggregating eligible listings.
CREATE OR REPLACE VIEW rpt_gpu_condition_month AS
SELECT dataset_id,CAST(DATE_FORMAT(observation_date,'%Y-%m-01') AS DATE) AS month_start,
       COALESCE(NULLIF(UPPER(TRIM(chipset)),''),'UNKNOWN') AS chipset,COALESCE(brand,'unknown') AS brand,
       `condition` AS product_condition,COALESCE(source,'unknown') AS marketplace,market,currency,
       'marketplace asking price' AS price_type,'per listing' AS measurement_unit,
       COUNT(*) AS observations,COUNT(DISTINCT observation_date) AS observed_days,
       MIN(observation_date) AS first_observation,MAX(observation_date) AS last_observation,
       AVG(price) AS mean_price,MIN(price) AS min_price,MAX(price) AS max_price,
       STDDEV_POP(price) AS price_stddev
-- This broad mart reads nearly every listing. A sequential scan avoids random lookups
-- from the noncovering headline index. Narrow percentile queries retain that index.
FROM hardwaredeals_cleaned IGNORE INDEX (ix_headline_period)
WHERE headline_eligible=1
GROUP BY dataset_id,month_start,COALESCE(NULLIF(UPPER(TRIM(chipset)),''),'UNKNOWN'),COALESCE(brand,'unknown'),
         `condition`,COALESCE(source,'unknown'),market,currency;

-- Same product and date, with source market, currency and condition held fixed.
CREATE OR REPLACE VIEW rpt_aud_retailer_daily_spread AS
WITH store_day AS (
    SELECT dataset_id,product_id,observation_date,market,currency,`condition` AS product_condition,
           retailer,MIN(product_name) AS product_name,MIN(category) AS category,
           AVG(price) AS store_price
    FROM v_australian_hardware_prices
    WHERE availability='in_stock' AND retailer IS NOT NULL AND product_id IS NOT NULL
    GROUP BY dataset_id,product_id,observation_date,market,currency,`condition`,retailer
    -- Do not choose an arbitrary price when one store has multiple different offers.
    HAVING MIN(price)=MAX(price)
)
SELECT dataset_id,product_id,observation_date,market,currency,product_condition,
       MIN(product_name) AS product_name,MIN(category) AS category,COUNT(*) AS retailers,
       MIN(store_price) AS lowest_price,MAX(store_price) AS highest_price,
       MAX(store_price)-MIN(store_price) AS retailer_spread
FROM store_day
GROUP BY dataset_id,product_id,observation_date,market,currency,product_condition
HAVING COUNT(*)>=2;

-- Last available verified Pricify low, scoped to product ID and source.
CREATE OR REPLACE VIEW rpt_pricify_latest_available AS
WITH ranked AS (
    SELECT record_id,dataset_id,product_id,name,maker,model,category,site,observation_date,
           market,currency,retailer,price,retailers_in_stock,shops_in_stock,
           ROW_NUMBER() OVER (PARTITION BY dataset_id,category,product_id,market,currency
                              ORDER BY observation_date DESC,record_id) AS row_num
    FROM v_us_retail_daily_lows
    WHERE retailers_in_stock>0 AND retailer IS NOT NULL
)
SELECT record_id,dataset_id,product_id,name,maker,model,category,site,observation_date,
       market,currency,retailer,price,retailers_in_stock,shops_in_stock
FROM ranked WHERE row_num=1;

-- Asking price and MSRP from the same feed row and its documented model/VRAM mapping.
CREATE OR REPLACE VIEW rpt_gpu_msrp_premium AS
SELECT record_id,dataset_id,date_key AS observation_date,source_product_id AS product_id,
       source_product_label AS product_label,source_vram_gb AS vram_gb,source_seller AS seller,
       market,currency,measurement_unit,analytical_price AS asking_price,
       validated_reference_msrp_usd AS reference_msrp,calculated_msrp_premium_pct AS premium_pct,
       source_msrp_source AS msrp_citation
FROM gpu_asking_prices
WHERE headline_eligible=1 AND source_verification_status='retailer_feed'
  AND source_product_id IS NOT NULL AND source_product_label IS NOT NULL
  AND source_vram_gb IS NOT NULL AND source_msrp_source IS NOT NULL
  AND validated_reference_msrp_usd>0 AND calculated_msrp_premium_pct IS NOT NULL;

-- USD price level and price per GB are separate series. Stanford retains underlying methodology.
CREATE OR REPLACE VIEW rpt_monthly_memory_series AS
SELECT dataset_id,source_segment AS series_id,'MemRadar tracked catalog' AS methodology,
       market,currency,'median USD per product' AS measurement_unit,
       CAST(CONCAT(observation_period,'-01') AS DATE) AS month_start,
       analytical_price AS price_value,1 AS source_observations,validated_product_count AS product_count
FROM v_memradar_monthly_levels
UNION ALL
SELECT dataset_id,source_segment,'MemRadar tracked catalog',market,currency,'median USD per GB',
       CAST(CONCAT(observation_period,'-01') AS DATE),median_usd_per_gb_validated,1,validated_product_count
FROM v_memradar_monthly_levels WHERE median_usd_per_gb_validated IS NOT NULL
UNION ALL
SELECT dataset_id,source_series,source_source,market,currency,'USD per GB',
       CAST(DATE_FORMAT(date_key,'%Y-%m-01') AS DATE),AVG(analytical_price),COUNT(*),NULL
FROM stanford_memory_consumer
WHERE headline_eligible=1
GROUP BY dataset_id,source_series,source_source,market,currency,CAST(DATE_FORMAT(date_key,'%Y-%m-01') AS DATE);

-- Keep only the two current monthly methodologies that passed the Phase 7 coverage screen.
CREATE OR REPLACE VIEW rpt_current_monthly_candidates AS
SELECT * FROM rpt_monthly_memory_series
WHERE dataset_id='memradar_price_index_monthly' OR
      (dataset_id='memory_prices' AND methodology='keepa');

-- Published series retain their source units, including unitless chain values.
CREATE OR REPLACE VIEW rpt_pricify_published_indices AS
SELECT dataset_id,`index` AS index_id,observation_date,name,market,currency,unit,chained_value,level,measured
FROM v_pricify_indices WHERE in_analytical_window=1;

CREATE OR REPLACE VIEW rpt_memradar_matched_changes AS
SELECT dataset_id,source_segment AS segment,observation_period AS comparison_month,
       source_base_month AS base_month,source_metric_id AS metric_id,source_metric_version AS metric_version,
       market,measurement_unit,source_median AS median_change_pct,source_p25 AS p25_change_pct,
       source_p75 AS p75_change_pct,source_pair_count AS pair_count
FROM v_memradar_matched_yoy;
