-- query: monthly_offer_statistics
-- Exact median with two central ranks. The product, retailer and condition stay fixed.
WITH ranked AS (
 SELECT dataset_id,product_id,retailer,market,currency,`condition`,price,observation_date,
  CAST(DATE_FORMAT(observation_date,'%Y-%m-01') AS DATE) AS month_start,
  ROW_NUMBER() OVER w AS price_rank,COUNT(*) OVER (
   PARTITION BY dataset_id,product_id,retailer,market,currency,`condition`,DATE_FORMAT(observation_date,'%Y-%m')) AS n
 FROM v_australian_hardware_prices WHERE category='CPU' AND observation_date>='2026-01-01'
 WINDOW w AS (PARTITION BY dataset_id,product_id,retailer,market,currency,`condition`,DATE_FORMAT(observation_date,'%Y-%m') ORDER BY price,record_id)
)
SELECT dataset_id,product_id,retailer,market,currency,`condition`,month_start,'AUD per item' AS unit,
 COUNT(*) AS observations,COUNT(DISTINCT observation_date) AS days,
 ROUND(AVG(CASE WHEN price_rank IN (FLOOR((n+1)/2),FLOOR((n+2)/2)) THEN price END),2) AS median_price,
 ROUND(AVG(price),2) AS mean_price,MIN(price) AS lowest_price,MAX(price) AS highest_price
FROM ranked GROUP BY dataset_id,product_id,retailer,market,currency,`condition`,month_start
HAVING observations>=3 ORDER BY month_start DESC,observations DESC,product_id,retailer LIMIT 25;

-- query: yearly_memory_trends
-- Average of monthly prices within a source series, with coverage displayed.
SELECT dataset_id,series_id,methodology,market,currency,measurement_unit,YEAR(month_start) AS price_year,
 COUNT(*) AS observed_months,SUM(source_observations) AS observations,
 ROUND(AVG(price_value),3) AS mean_of_monthly_prices,ROUND(MIN(price_value),3) AS min_monthly_price,
 ROUND(MAX(price_value),3) AS max_monthly_price
FROM rpt_monthly_memory_series
GROUP BY dataset_id,series_id,methodology,market,currency,measurement_unit,price_year
ORDER BY price_year DESC,dataset_id,series_id,measurement_unit LIMIT 35;

-- query: month_and_year_changes
-- Compare explicit calendar periods. LEAD identifies the next actual sample.
WITH ordered AS (
 SELECT a.*,LAG(month_start) OVER w AS prior_month,
        LAG(price_value) OVER w AS prior_value, LEAD(month_start) OVER w AS next_observed_month
 FROM rpt_current_monthly_candidates a
 WINDOW w AS (PARTITION BY dataset_id,series_id,methodology,market,currency,measurement_unit ORDER BY month_start)
)
SELECT a.dataset_id,a.series_id,a.methodology,a.market,a.currency,a.measurement_unit,a.month_start,a.next_observed_month,
 ROUND(a.price_value,3) AS price_value,
 CASE WHEN TIMESTAMPDIFF(MONTH,a.prior_month,a.month_start)=1
      THEN ROUND(100*(a.price_value/NULLIF(a.prior_value,0)-1),2) END AS mom_pct,
 ROUND(100*(a.price_value/NULLIF(b.price_value,0)-1),2) AS yoy_pct
FROM ordered a LEFT JOIN rpt_current_monthly_candidates b
 ON b.dataset_id=a.dataset_id AND b.series_id=a.series_id AND b.methodology=a.methodology
 AND b.market=a.market AND b.currency=a.currency AND b.measurement_unit=a.measurement_unit
 AND b.month_start=DATE_SUB(a.month_start,INTERVAL 1 YEAR)
WHERE a.month_start='2026-11-01'
ORDER BY a.dataset_id,a.series_id,a.measurement_unit;

-- query: consecutive_rolling_memory
WITH windows AS (
 SELECT a.*,
 LAG(month_start,2) OVER w AS first_3,
 LAG(month_start,11) OVER w AS first_12,
 AVG(price_value) OVER (w ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS avg_3,
 AVG(price_value) OVER (w ROWS BETWEEN 11 PRECEDING AND CURRENT ROW) AS avg_12
 FROM rpt_monthly_memory_series a
 WINDOW w AS (PARTITION BY dataset_id,series_id,methodology,market,currency,measurement_unit ORDER BY month_start)
)
SELECT dataset_id,series_id,methodology,market,currency,measurement_unit,month_start,
 CASE WHEN TIMESTAMPDIFF(MONTH,first_3,month_start)=2 THEN ROUND(avg_3,3) END AS rolling_3_month,
 CASE WHEN TIMESTAMPDIFF(MONTH,first_12,month_start)=11 THEN ROUND(avg_12,3) END AS rolling_12_month
FROM windows WHERE month_start='2026-11-01'
ORDER BY dataset_id,series_id,measurement_unit;
