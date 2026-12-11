-- Run in siliconscope. Validate every table and foreign key with etl/validate_mysql.py.
SELECT VERSION() AS mysql_version, DATABASE() AS warehouse;

-- The source count excludes dimensions and the load manifest itself.
SELECT COUNT(*) AS loaded_tables, SUM(loaded_records) AS cleaned_rows,
       SUM(headline_records) AS source_headline_rows
FROM etl_load_manifest;

-- A completed load has one committed row per authoritative CSV.
SELECT table_id, file_sha256, loaded_records, headline_records, committed_at
FROM etl_load_manifest
ORDER BY table_id;

-- Expect zero incorrect product-date keys and zero eligible missing prices.
SELECT category, product_id, observation_date, currency, COUNT(*) AS occurrences
FROM pricify_daily
GROUP BY category, product_id, observation_date, currency
HAVING COUNT(*) > 1;

SELECT COUNT(*) AS missing_daily_lows,
       SUM(price IS NULL AND headline_eligible=1) AS eligible_missing_daily_lows
FROM pricify_daily
WHERE price IS NULL;

SELECT COUNT(*) AS invalid_pricedrift_headline
FROM pricedrift_cleaned
WHERE headline_eligible=1 AND (price IS NULL OR price<=0 OR source_counted<>'yes'
   OR in_analytical_window<>1 OR observation_date NOT BETWEEN '2021-01-01' AND '2026-11-30'
   OR currency<>'AUD' OR market<>'Australia');

SELECT COUNT(*) AS invalid_marketplace_headline
FROM hardwaredeals_cleaned
WHERE headline_eligible=1 AND (price IS NULL OR price<=0 OR market<>'unknown'
   OR in_analytical_window<>1 OR observation_date NOT BETWEEN '2021-01-01' AND '2026-11-30');

SELECT COUNT(*) AS orphan_source_products
FROM dim_product p LEFT JOIN dim_source s ON p.dataset_id=s.dataset_id
WHERE s.dataset_id IS NULL;

SELECT TABLE_NAME, DATA_LENGTH+INDEX_LENGTH AS estimated_allocated_bytes
FROM information_schema.TABLES
WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'
ORDER BY estimated_allocated_bytes DESC;
