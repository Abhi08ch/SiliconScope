-- query: latest_verified_pricify
SELECT category,market,currency,COUNT(*) AS products,
 MIN(observation_date) AS oldest_last_available,MAX(observation_date) AS newest_last_available,
 SUM(observation_date='2026-11-29') AS products_available_on_final_archive_day
FROM rpt_pricify_latest_available GROUP BY category,market,currency ORDER BY category;

-- query: same_day_retailer_spreads
SELECT dataset_id,product_id,product_name,category,observation_date,market,currency,product_condition,
 retailers,ROUND(lowest_price,2) AS min_price,ROUND(highest_price,2) AS max_price,
 ROUND(retailer_spread,2) AS spread
FROM rpt_aud_retailer_daily_spread
ORDER BY retailer_spread DESC,dataset_id,product_id,observation_date LIMIT 15;

-- query: documented_product_changes
-- First and last observed eligible prices for identical products at the same retailer.
WITH store_day AS (
 SELECT dataset_id,product_id,MIN(product_name) AS product_name,retailer,market,currency,`condition`,
  observation_date,MIN(price) AS price
 FROM v_australian_hardware_prices WHERE availability='in_stock'
 GROUP BY dataset_id,product_id,retailer,market,currency,`condition`,observation_date
 HAVING MIN(price)=MAX(price)
), ordered AS (
 SELECT *,
  ROW_NUMBER() OVER (PARTITION BY dataset_id,product_id,retailer,market,currency,`condition`
      ORDER BY observation_date) AS first_rank,
  ROW_NUMBER() OVER (PARTITION BY dataset_id,product_id,retailer,market,currency,`condition`
      ORDER BY observation_date DESC) AS last_rank
 FROM store_day
), endpoints AS (
 SELECT dataset_id,product_id,MIN(product_name) AS product_name,retailer,market,currency,`condition`,
 COUNT(*) AS observations,MIN(observation_date) AS first_date,MAX(observation_date) AS last_date,
 MAX(CASE WHEN first_rank=1 THEN price END) AS first_price,MAX(CASE WHEN last_rank=1 THEN price END) AS last_price
 FROM ordered GROUP BY dataset_id,product_id,retailer,market,currency,`condition`
 HAVING observations>=5 AND DATEDIFF(last_date,first_date)>=90
)
SELECT dataset_id,product_id,product_name,retailer,market,currency,`condition`,observations,first_date,last_date,
 ROUND(first_price,2) AS first_price,ROUND(last_price,2) AS last_price,
 ROUND(100*(last_price/NULLIF(first_price,0)-1),2) AS price_change_pct
FROM endpoints ORDER BY ABS(last_price/NULLIF(first_price,0)-1) DESC,dataset_id,product_id,retailer LIMIT 12;

-- query: aud_availability_coverage
SELECT dataset_id,category,market,currency,`condition`,COUNT(*) AS observations,
 SUM(availability='in_stock') AS in_stock,SUM(availability='out_of_stock') AS out_of_stock,
 SUM(availability='unknown') AS unknown_availability,
 ROUND(100.0*SUM(availability='in_stock')/NULLIF(SUM(availability IN ('in_stock','out_of_stock')),0),2) AS known_in_stock_pct
FROM v_australian_hardware_prices
WHERE observation_date BETWEEN '2026-09-01' AND '2026-11-30'
GROUP BY dataset_id,category,market,currency,`condition` ORDER BY dataset_id;
