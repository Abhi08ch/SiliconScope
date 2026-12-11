# MySQL warehouse schema summary

The Phase 7 schema targets the local MySQL 8 `siliconscope` database. This document describes the schema and expected counts from the committed ETL catalogue. Runtime status, actual counts, duration and storage estimates are recorded in `mysql_load_report.json` and `mysql_validation_report.json`.

## Source-to-target reconciliation

| Target table | Source CSV | Role | Expected rows | Expected headline rows |
|---|---|---|---:|---:|
| `pricedrift_cleaned` | `data/processed/staging/pricedrift_cleaned.csv` | price_fact | 39,498 | 18,858 |
| `hardwaredeals_cleaned` | `data/processed/staging/hardwaredeals_cleaned.csv` | price_fact | 840,661 | 837,505 |
| `pricify_weekly` | `data/processed/staging/pricify_weekly.csv` | price_fact | 5,098 | 4,929 |
| `pricify_launch_reference` | `data/processed/staging/pricify_launch_reference.csv` | reference | 2,266 | 0 |
| `pricify_daily` | `data/processed/staging/pricify_daily.csv` | price_fact | 33,404 | 32,546 |
| `pricify_indices` | `data/processed/staging/pricify_indices.csv` | index | 420 | 0 |
| `stanford_memory_consumer` | `data/processed/staging/batch3_stanford_memory_consumer.csv` | price_fact | 277 | 277 |
| `stanford_memory_context` | `data/processed/staging/batch3_stanford_memory_context.csv` | context | 74 | 0 |
| `logicalincrements_builds` | `data/processed/staging/batch3_logicalincrements_builds.csv` | recommendation | 420 | 0 |
| `gpu_asking_prices` | `data/processed/staging/batch3_gpu_asking_prices.csv` | price_fact | 228 | 92 |
| `cpu_benchmark_reference` | `data/processed/staging/batch3_cpu_benchmark_reference.csv` | reference | 4,607 | 0 |
| `gpu_benchmark_reference` | `data/processed/staging/batch3_gpu_benchmark_reference.csv` | reference | 2,514 | 0 |
| `ratiodb_ram_capacity_prices` | `data/processed/staging/batch3_ratiodb_ram_capacity_prices.csv` | price_fact | 182 | 0 |
| `ratiodb_ssd_capacity_prices` | `data/processed/staging/batch3_ratiodb_ssd_capacity_prices.csv` | price_fact | 273 | 0 |
| `gpu_launch_reference` | `data/processed/staging/batch3_gpu_launch_reference.csv` | reference | 118 | 0 |
| `gpu_stock_context` | `data/processed/staging/batch3_gpu_stock_context.csv` | context | 118 | 0 |
| `ebay_gpu_sold_statistics` | `data/processed/staging/batch3_ebay_gpu_sold_statistics.csv` | price_fact | 1,066 | 0 |
| `memradar_monthly_levels` | `data/processed/staging/batch3_memradar_monthly_levels.csv` | price_fact | 256 | 242 |
| `memradar_matched_yoy` | `data/processed/staging/batch3_memradar_matched_yoy.csv` | index | 4 | 0 |
| `hdd_asking_prices` | `data/processed/staging/batch3_hdd_asking_prices.csv` | price_fact | 137 | 83 |

Expected total is **931,621 rows** and **894,532 source-level headline rows** across 20 authoritative tables at their original grains. Dimension and manifest rows are outside this reconciliation.

## Keys, types and relationships

- Seven dimensions cover observed dates, dataset IDs, hardware category and segment, market, currency, condition, and source-scoped products. Each warehouse table links to the applicable dimensions through foreign keys. The product foreign key includes the originating dataset. Blank currency for a dimensionless Pricify index maps to NULL. Explicit `unknown` values retain their own dimension members.
- The 20 source-shaped tables comprise 11 price facts, four references, two index tables, two contextual tables and one recommendation table. Deterministic record IDs are primary keys. Pricify daily prices also enforce uniqueness by category, product, date and currency. Dates representing months remain month strings, and benchmark snapshot dates remain metadata.
- Monetary measures and validated rates use exact DECIMAL columns. Raw source attributes stay available for inspection. Secondary indexes support headline and time filters, source-scoped product history, and market and currency filters.
- The 16 views preserve source attribution, market, currency, measurement units and condition when projecting listing observations. Daily prices, weekly summaries, benchmark scores, launch references and indices each retain their own reporting grain.

## Integration warnings and their design implications

1. HardwareDeals samples changing listing populations. Use condition-specific cohorts and interpret blanks as unavailable measurements.
2. Pricify has a short observation history. Separate tables keep its weekly, daily, launch and index measures distinct.
3. Pricify has out-of-scope nested observations and model summaries. The authoritative import uses only the catalogue rows and leaves audit records local.
4. PriceDrift has uneven historical sampling and unknown availability. Keep the stock status, source counted value and eligibility fields for filters.
5. Market and currency metadata is incomplete. Dimension values preserve the source attribution, and source-specific eBay or ratioDB series stay outside known-currency price views.
6. Stanford series have distinct historical methods. MemRadar matched changes and monthly price levels have separate facts, with their original measures and provenance.
7. Redistribution status is source-specific. Keep permissions in the source dimension and consult the registry before sharing extracted data.

## Reproduction and recovery

From the inner project root in PowerShell:

```powershell
& ../venv/Scripts/python.exe -B -m unittest discover -s tests
& ../venv/Scripts/python.exe -B etl/load_mysql.py --dry-run
& ../venv/Scripts/python.exe -B etl/load_mysql.py
& ../venv/Scripts/python.exe -B etl/validate_mysql.py
```

Configure the dedicated account through the ignored `.env` using `.env.example`. The loader verifies the staging fingerprints and authenticates to the designated database before creating schema objects. The schema script uses MySQL DDL, which commits separately. A loader lock serializes concurrent loads. Fact inserts, dimension inserts and the manifest commit once in an InnoDB transaction, with foreign keys enabled and parameters bound by PyMySQL. A data-load error rolls back those inserts. The empty schema can be reused on retry.

The loader verifies the existing manifest and table counts before skipping data writes on a rerun. It rejects changed or partial manifests and unmanaged preexisting rows. View DDL runs after the data commit. If view creation is interrupted, rerun the loader to verify the committed load and recreate the views. `sql/03_validation_queries.sql` provides manual inspection queries. The Python validator additionally checks every table, compares null counts and attribution sets to the catalogue, and reports estimated allocated data and index bytes using MySQL metadata.
