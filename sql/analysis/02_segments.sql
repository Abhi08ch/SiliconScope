-- query: australian_cpu_panel
-- Equal weight per product within brand and segment. Counts describe the sampled assortment.
WITH panel AS (
 SELECT dataset_id,segment,brand,product_id,market,currency,`condition`,
        AVG(price) AS product_mean,COUNT(*) AS observations
 FROM v_australian_hardware_prices
 WHERE category='CPU' AND observation_date BETWEEN '2026-09-01' AND '2026-11-30'
 GROUP BY dataset_id,segment,brand,product_id,market,currency,`condition`
)
SELECT dataset_id,segment,brand,market,currency,`condition`,'AUD per item' AS unit,
 COUNT(*) AS sampled_products,SUM(observations) AS observations,ROUND(AVG(product_mean),2) AS equal_product_mean
FROM panel GROUP BY dataset_id,segment,brand,market,currency,`condition` ORDER BY brand;

-- query: ddr4_ddr5_per_gb
SELECT d4.month_start,d4.market,d4.currency,d4.measurement_unit,
 ROUND(d4.price_value,4) AS ddr4_per_gb,ROUND(d5.price_value,4) AS ddr5_per_gb,
 d4.product_count AS ddr4_products,d5.product_count AS ddr5_products,
 ROUND(100*(d5.price_value/NULLIF(d4.price_value,0)-1),2) AS ddr5_gap_pct
FROM rpt_monthly_memory_series d4 JOIN rpt_monthly_memory_series d5
 ON d5.dataset_id=d4.dataset_id AND d5.month_start=d4.month_start AND d5.currency=d4.currency
 AND d5.market=d4.market AND d5.measurement_unit=d4.measurement_unit AND d5.methodology=d4.methodology
WHERE d4.dataset_id='memradar_price_index_monthly' AND d4.measurement_unit='median USD per GB'
 AND d4.series_id='ddr4' AND d5.series_id='ddr5'
ORDER BY d4.month_start DESC LIMIT 12;

-- query: nvme_sata_per_gb
SELECT a.month_start,a.market,a.currency,a.measurement_unit,ROUND(a.price_value,4) AS nvme_per_gb,
 ROUND(b.price_value,4) AS sata_per_gb,a.product_count AS nvme_products,b.product_count AS sata_products,
 ROUND(100*(a.price_value/NULLIF(b.price_value,0)-1),2) AS nvme_gap_pct
FROM rpt_monthly_memory_series a JOIN rpt_monthly_memory_series b
 ON b.dataset_id=a.dataset_id AND b.month_start=a.month_start AND b.currency=a.currency AND b.market=a.market
 AND b.measurement_unit=a.measurement_unit AND b.methodology=a.methodology
WHERE a.dataset_id='memradar_price_index_monthly' AND a.measurement_unit='median USD per GB'
 AND a.series_id='nvme_ssd' AND b.series_id='sata_ssd'
ORDER BY a.month_start DESC LIMIT 12;

-- query: hdd_usd_per_tb
SELECT market,currency,validated_capacity_tb AS capacity_tb,'USD per TB' AS unit,
 MIN(observation_period) AS first_date,MAX(observation_period) AS last_date,
 COUNT(*) AS verified_offers,COUNT(DISTINCT source_product_id) AS products,
 ROUND(AVG(calculated_usd_per_tb),2) AS mean_usd_per_tb
FROM hdd_asking_prices WHERE headline_eligible=1 AND calculated_usd_per_tb IS NOT NULL
GROUP BY market,currency,validated_capacity_tb ORDER BY capacity_tb;
