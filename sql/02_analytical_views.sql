-- Offer-grain rows retain market, currency, basis, source, and the original methodology.
CREATE OR REPLACE VIEW v_eligible_retail_asking_prices AS
SELECT record_id,dataset_id,observation_date,category,product_id,retailer AS seller,
       market,currency,price, 'per item' AS measurement_unit, 'retail asking price' AS price_type, `condition`
FROM pricedrift_cleaned WHERE headline_eligible=1
UNION ALL
SELECT record_id,dataset_id,CAST(observation_period AS DATE),'GPU',source_product_id,source_seller,
       market,currency,analytical_price,measurement_unit,price_type,NULL
FROM gpu_asking_prices WHERE headline_eligible=1
UNION ALL
SELECT record_id,dataset_id,CAST(observation_period AS DATE),'HDD',source_product_id,source_seller,
       market,currency,analytical_price,measurement_unit,price_type,NULL
FROM hdd_asking_prices WHERE headline_eligible=1;

CREATE OR REPLACE VIEW v_australian_hardware_prices AS
SELECT * FROM pricedrift_cleaned WHERE headline_eligible=1 AND market='Australia' AND currency='AUD';

CREATE OR REPLACE VIEW v_us_retail_daily_lows AS
SELECT * FROM pricify_daily WHERE headline_eligible=1 AND market='United States' AND currency='USD';

-- Condition is part of the grouping key for any subsequent marketplace aggregation.
CREATE OR REPLACE VIEW v_gpu_marketplace_by_condition AS
SELECT record_id,dataset_id,observation_date,chipset,brand,source,market,currency,`condition`,
       price,vram_gb,reported_price_per_gb,calculated_price_per_gb
FROM hardwaredeals_cleaned WHERE headline_eligible=1;

CREATE OR REPLACE VIEW v_stanford_ram_ssd_series AS
SELECT * FROM stanford_memory_consumer
WHERE headline_eligible=1 AND category IN ('RAM','SSD') AND currency='USD';

CREATE OR REPLACE VIEW v_memradar_monthly_levels AS
SELECT * FROM memradar_monthly_levels WHERE headline_eligible=1 AND currency='USD' AND market='United States';

CREATE OR REPLACE VIEW v_ratiodb_ram_series AS
SELECT * FROM ratiodb_ram_capacity_prices WHERE series_eligible=1 AND currency='unknown';

CREATE OR REPLACE VIEW v_ratiodb_ssd_series AS
SELECT * FROM ratiodb_ssd_capacity_prices WHERE series_eligible=1 AND currency='unknown';

CREATE OR REPLACE VIEW v_ebay_monthly_statistics AS
SELECT * FROM ebay_gpu_sold_statistics WHERE series_eligible=1 OR quantity_eligible=1;

CREATE OR REPLACE VIEW v_pricify_weekly_retail AS
SELECT * FROM pricify_weekly WHERE headline_eligible=1 AND market='United States' AND currency='USD';

CREATE OR REPLACE VIEW v_pricify_indices AS
SELECT * FROM pricify_indices;

CREATE OR REPLACE VIEW v_memradar_matched_yoy AS
SELECT * FROM memradar_matched_yoy WHERE series_eligible=1;

CREATE OR REPLACE VIEW v_cpu_benchmarks AS
SELECT * FROM cpu_benchmark_reference WHERE reference_eligible=1;

CREATE OR REPLACE VIEW v_gpu_benchmarks AS
SELECT * FROM gpu_benchmark_reference WHERE reference_eligible=1;

CREATE OR REPLACE VIEW v_gpu_launch_reference AS
SELECT * FROM gpu_launch_reference WHERE reference_eligible=1;

CREATE OR REPLACE VIEW v_pricify_launch_reference AS
SELECT * FROM pricify_launch_reference;
