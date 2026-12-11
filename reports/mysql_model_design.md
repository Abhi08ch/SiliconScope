# SiliconScope MySQL model proposal

Load the authoritative staging CSVs listed in `config/processed_catalog.json` into source-shaped staging tables. Verify the catalogue fingerprints first. Preserve the deterministic `record_id` as the import key, with source dataset, fingerprint, record position and nested position available for traceability. Use the consolidated ETL report as the load manifest. Keep review and quarantine records accessible in a separate audit area.

## Shared dimensions

| Dimension | Grain and key |
|---|---|
| Date | One day per calendar date. Monthly facts carry a separate `YYYY-MM` period key or an explicit month anchor with month precision. Benchmark snapshot dates and archive release dates have distinct meanings. |
| Data source | One row per registry dataset ID, with attribution, methodology and redistribution status. |
| Hardware | One row per category and source-defined segment where available. Preserve source labels and leave unresolved segments blank. |
| Market and currency | Small code tables for established values and explicit unknown members. Indices can have a dimensionless unit. |
| Condition | New, used, refurbished, open-box and unknown. Preserve the source label on offers. |
| Source product | One row per `(dataset_id, source_product_id)` where an identifier is supplied. Pricify documents product IDs shared across tracker sites. HardwareDeals chipset cohorts and benchmark model names remain source labels. |

Leave seller, retailer and verification attributes on the facts initially. Create lookup tables only when repeat use justifies them.

## Facts and references

| Proposed table or group | Grain | Measures and eligibility |
|---|---|---|
| `f_listing_offer` | Source listing or source-scoped product, seller, condition and observation day | Asking price. Preserve capture evidence, verification and availability. PriceDrift capacity basis, HardwareDeals VRAM basis and HDD USD/TB remain distinguishable. GPU reference MSRP is a separately named field. |
| `f_capacity_price_series` | Source series, methodology, segment, date and capacity denominator | Stanford consumer USD/GB and ratioDB segment rates. Currency and denominator belong in the series key. |
| `f_monthly_price_levels` | MemRadar segment and month | Median USD per product, median USD/GB and product count. |
| `f_sold_price_gpu` | eBay GPU label and month | Source sold-price statistic and quantity, with independent eligibility. Currency and estimator remain unverified. |
| `f_pricify_weekly` | Tracker site, product and release week | Weekly range, open and close, and availability. |
| `f_pricify_daily_low` | Pricify product, day and currency | Observed low, retailer and stock counts. Enforce the catalogue candidate key. Store a missing daily low as NULL. |
| `f_pricify_indices` | Index, day and unit | Chained index value or source level, with the original unit. |
| `f_memradar_matched_change` | Segment, current month, base month and metric version | Published relative change, quartiles and matched count. |
| `f_pc_build_recommendation` | Snapshot date and tier | Recommended component prices and total. The subtotal of listed components can differ from the build total. |
| `r_gpu_launch_spec` | Source GPU launch record and launch month | GPU History specifications and launch MSRP. Retain OEM and repeated model labels. |
| `r_pricify_launch` | Product, tracker site and release week | Launch price reference from that release. |
| `r_cpu_benchmark`, `r_gpu_benchmark` | Model label and benchmark snapshot | Keep the two score scales and snapshot provenance. |
| `c_memory_hbm`, `c_gpu_stock` | Source metric and date | Contextual HBM measurements and GPU History stock values. |

The catalogue records the actual source-shaped files and observed nullable fields. Treat the proposed families as reporting contracts. Source-shaped offer tables can stay physically separate while a view projects their shared fields with source, unit, market and currency intact.

## Import and analytical checks

- Map blank fields to NULL, parse True and False explicitly, and validate precision before casting. Treat retained source fields as text unless a curated import explicitly parses them. Keep decimal prices in exact numeric columns.
- Use record IDs to make loads idempotent for a published source version. Preserve both observation period and source snapshot metadata. Apply secondary date and source-product indexes where the query needs them.
- Filter headline views using the recorded eligibility field and source-specific fact grain. Filter condition and currency before comparing listings. Weekly summaries, daily lows, launches and index values need separate views and aggregations.
- Retain source-scoped unknown-currency observations for source-level analysis. Leave them outside known-currency price views.
- Exclude legacy memory outputs, the HardwareDeals current snapshot, Pricify latest copies and equivalent Excel releases from authoritative loads. Use audit dispositions to retain the reason for every exclusion.
