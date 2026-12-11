-- query: gpu_new_vs_used
-- Use the normalized chipset cohorts and keep manufacturer, marketplace, market, currency and month fixed.
SELECT chipset,brand,marketplace,market,currency,month_start,measurement_unit,
 ROUND(MAX(CASE WHEN product_condition='new' THEN mean_price END),2) AS new_mean,
 ROUND(MAX(CASE WHEN product_condition='used' THEN mean_price END),2) AS used_mean,
 SUM(CASE WHEN product_condition='new' THEN observations END) AS new_n,
 SUM(CASE WHEN product_condition='used' THEN observations END) AS used_n,
 ROUND(100*(1-MAX(CASE WHEN product_condition='used' THEN mean_price END)/
   NULLIF(MAX(CASE WHEN product_condition='new' THEN mean_price END),0)),2) AS used_gap_pct
FROM rpt_gpu_condition_month
WHERE month_start='2026-10-01' AND product_condition IN ('new','used') AND observations>=20
GROUP BY chipset,brand,marketplace,market,currency,month_start,measurement_unit
HAVING COUNT(*)=2 ORDER BY new_n+used_n DESC,chipset,brand,marketplace LIMIT 15;

-- query: gpu_listing_percentiles
-- Nearest-rank p10/p90 and exact median. The archive ends October 21.
WITH normalized AS (
 SELECT COALESCE(NULLIF(UPPER(TRIM(chipset)),''),'UNKNOWN') AS chipset,
        brand,source,market,currency,`condition`,price,record_id
 FROM v_gpu_marketplace_by_condition WHERE observation_date BETWEEN '2026-10-01' AND '2026-10-21'
   AND UPPER(TRIM(chipset))='RTX 5070'
), ranked AS (
 SELECT chipset,brand,source,market,currency,`condition`,price,
 ROW_NUMBER() OVER (PARTITION BY chipset,brand,source,market,currency,`condition` ORDER BY price,record_id) AS seq,
 COUNT(*) OVER (PARTITION BY chipset,brand,source,market,currency,`condition`) AS n
 FROM normalized
)
SELECT chipset,brand,source,market,currency,`condition`,COUNT(*) AS observations,
 ROUND(MAX(CASE WHEN seq=CEIL(n*0.10) THEN price END),2) AS p10,
 ROUND(AVG(CASE WHEN seq IN (FLOOR((n+1)/2),FLOOR((n+2)/2)) THEN price END),2) AS median_price,
 ROUND(MAX(CASE WHEN seq=CEIL(n*0.90) THEN price END),2) AS p90
FROM ranked GROUP BY chipset,brand,source,market,currency,`condition`
HAVING observations>=20 ORDER BY observations DESC,brand,source,`condition` LIMIT 15;

-- query: observed_gpu_msrp_premiums
SELECT product_id,product_label,vram_gb,market,currency,measurement_unit,reference_msrp,
 MIN(observation_date) AS first_date,MAX(observation_date) AS last_date,COUNT(*) AS offers,
 ROUND(AVG(asking_price),2) AS mean_asking_price,ROUND(AVG(premium_pct),2) AS mean_premium_pct
FROM rpt_gpu_msrp_premium
GROUP BY product_id,product_label,vram_gb,market,currency,measurement_unit,reference_msrp
ORDER BY offers DESC,product_id LIMIT 20;

-- query: ebay_sold_separate
SELECT source_GPU AS gpu,observation_period,market,currency,measurement_unit,estimator,
 CASE WHEN series_eligible=1 THEN ROUND(analytical_price,2) END AS sold_price_statistic,
 CASE WHEN quantity_eligible=1 THEN quantity_sold END AS quantity_sold
FROM v_ebay_monthly_statistics
WHERE source_GPU='GeForce RTX 3090'
ORDER BY observation_period DESC LIMIT 24;
