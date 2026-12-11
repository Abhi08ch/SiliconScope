-- query: recent_vs_historical_median
-- Exact median over each product's preceding 28 calendar days. Exclude the latest day.
WITH ranked AS (
 SELECT l.product_id,l.name,l.category,l.market,l.currency,l.observation_date AS latest_date,
        l.price AS latest_price,d.price,
  ROW_NUMBER() OVER (PARTITION BY l.dataset_id,l.category,l.product_id,l.currency ORDER BY d.price,d.record_id) AS seq,
  COUNT(*) OVER (PARTITION BY l.dataset_id,l.category,l.product_id,l.currency) AS n
 FROM rpt_pricify_latest_available l JOIN v_us_retail_daily_lows d
 ON d.dataset_id=l.dataset_id AND d.category=l.category AND d.product_id=l.product_id AND d.currency=l.currency AND d.market=l.market
 AND d.observation_date BETWEEN DATE_SUB(l.observation_date,INTERVAL 28 DAY) AND DATE_SUB(l.observation_date,INTERVAL 1 DAY)
 WHERE l.observation_date='2026-11-29'
), scores AS (
 SELECT product_id,name,category,market,currency,latest_date,latest_price,COUNT(*) AS observed_days,
 AVG(CASE WHEN seq IN (FLOOR((n+1)/2),FLOOR((n+2)/2)) THEN price END) AS median_prior_28d,
 STDDEV_POP(price) AS stddev_price
 FROM ranked GROUP BY product_id,name,category,market,currency,latest_date,latest_price HAVING observed_days>=14
)
SELECT product_id,name,category,market,currency,latest_date,ROUND(latest_price,2) AS latest_price,
 observed_days,ROUND(median_prior_28d,2) AS median_prior_28d,ROUND(stddev_price,2) AS stddev_price,
 ROUND(100*(latest_price/NULLIF(median_prior_28d,0)-1),2) AS relative_pct
FROM scores ORDER BY relative_pct,product_id LIMIT 15;

-- query: comparable_gpu_volatility
SELECT chipset,brand,product_condition,marketplace,market,currency,month_start,observed_days,observations,
 ROUND(mean_price,2) AS mean_price,ROUND(price_stddev,2) AS price_stddev,
 ROUND(100*price_stddev/NULLIF(mean_price,0),2) AS coefficient_of_variation_pct,
 DENSE_RANK() OVER (PARTITION BY marketplace,market,currency,product_condition,month_start
                    ORDER BY price_stddev/NULLIF(mean_price,0) DESC) AS volatility_rank
FROM rpt_gpu_condition_month
WHERE month_start='2026-10-01' AND observed_days>=14 AND observations>=50
ORDER BY observations DESC,chipset,brand,product_condition,marketplace LIMIT 15;

-- query: decision_coverage
SELECT table_id,loaded_records,headline_records,headline_share_pct
FROM rpt_table_coverage ORDER BY headline_records DESC,table_id;
