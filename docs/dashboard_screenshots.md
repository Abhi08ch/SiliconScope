# Dashboard gallery capture and review

The README gallery has one reviewed image and six text placeholders. Capture the original Power BI pages from a separate working copy. The dashboard binaries and source extracts stay private. Capture only views whose visible numbers, labels and visual assets are cleared under the [data attribution review](dataset_attribution.md).

| Capture from the existing Power BI report | Destination after review |
|---|---|
| Overview | `screenshots/01_executive_overview.png` |
| GPU Intelligence | `screenshots/02_gpu_intelligence.png` |
| CPU Intelligence | `screenshots/03_cpu_intelligence.png` |
| RAM & Storage Intelligence | `screenshots/04_ram_storage.png` |
| Procurement | `screenshots/05_procurement.png` |
| Data Quality (the current tab reads “Data Qulaity”) | `screenshots/06_data_quality.png` |
| Forecasting | `screenshots/07_forecasting.png` |

## Release review

The inspected PNGs contained no visible credentials or machine paths. PNG containers carried image and display chunks and lacked text or EXIF metadata. Only the Data Quality capture is included. It shows warehouse-level aggregates. The test card reflects an earlier report snapshot.

| Capture held for further review | Reason |
|---|---|
| Executive overview | Source-specific price series, listing summaries, and exact retailer quotes |
| GPU Intelligence | Unverified listing-derived figures and exact asking-price and MSRP comparisons |
| CPU Intelligence | PriceDrift figures and product-level benchmark scores with unverified rights |
| RAM & Storage Intelligence | Stanford/Keepa historical values and exact MemRadar price excerpts |
| Procurement | Product-level PriceDrift quote history and exact offers |
| Forecasting | Source-level historical values and forecast paths tied to Stanford/Keepa prices |

1. Use a report-only view or crop to the canvas. Keep the title, date context, legends, and units readable. For forecasting, choose a single series, requested horizon and scenario. Preserve the label showing unavailable uncertainty.
2. Inspect the rendered image at full size. Check for account names, file paths, hostnames, links, product-level restricted data, tooltips, and clipboard or notification overlays. Remove private material from the release copy or withhold the image.
3. Check visible source credits, data permissions, and third-party visuals. Where the source permits a chart or excerpt with attribution, keep the credit and source date in the capture or caption.
4. Add only reviewed files to the standalone release allowlist. The current ignore rules keep local captures out by default. Replace a gallery placeholder with a relative Markdown image link and descriptive alt text after the exact file exists in that release copy. Check the README preview and all image links before staging.

See the [release checklist](public_repository_manifest.md#before-publication) for the Git and disclosure checks.
