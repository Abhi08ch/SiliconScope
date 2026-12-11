# SiliconScope — Hardware Market Intelligence & Price Forecasting

SiliconScope turns archived PC hardware prices into a MySQL warehouse, an Excel dashboard, a Power BI report, and monthly price forecasts. It helps analysts compare offers, track component costs, and decide when to request fresh quotes. The pipeline preserves the distinctions between asking prices and completed sales, markets and currencies, and the product conditions and units that make comparisons meaningful.

**Historical cutoff:** November 30, 2026. This repository is prepared as a **code-only portfolio release**. Original datasets, dashboard binaries, and row-level outputs stay private.

[Setup and reproduction](docs/setup.md) · [Power BI model guide](powerbi/forecasting_model_guide.md) · [Forecast warehouse validation](reports/forecasting/mysql_integration.md) · [Release manifest](docs/public_repository_manifest.md)

## Business objectives

- Compare new, used and open-box GPU asking prices within comparable cohorts.
- Assess CPU assortments and benchmark-to-price coverage, track RAM and storage costs per GB, and identify same-day retailer spreads.
- Forecast supported monthly price series and test whether more complex models improve on a last-observation baseline.

## Project at a glance

| Area | Results |
|---|---|
| Data and ETL | 21 registered data sources and 1,473,311 raw logical records processed |
| MySQL and analytics | 931,621 committed source records, including 894,532 eligible under source-specific headline rules. All 25 SQL business queries passed. |
| Excel | 19 worksheets and 10 charts confirmed in the workbook package |
| Power BI | Seven report pages and 26 model-diagram table nodes confirmed in the PBIX package. The owner reports 26 model tables, 67 DAX measures and 46 relationships. The DAX and relationship counts remain independently unverified. |
| Forecast evaluation | Eight algorithms, 4,328 model–origin evaluations, 4,058 successful evaluations and 14 forecasting series |
| Forecast publication | 30 production schedules, 14 exploratory challenger schedules and 255 future forecast rows |
| Tests | 116 passing local regression tests. The data-free release passed 108 tests. |

The counts describe different processing stages. Forecast rows are stored separately from original warehouse source records. [Warehouse schema and reconciliation](reports/mysql_schema_summary.md) · [Repository audit](docs/repository_audit.md)

## Technology and architecture

Python 3.11, pandas and NumPy support data processing. MySQL 8, SQLAlchemy and PyMySQL support typed loading and SQL analytics. Forecast models use scikit-learn and statsmodels. Reporting uses Excel, openpyxl, optional Windows Excel COM finalization, and Power BI with DAX. Regression tests use Python's `unittest`.

```mermaid
flowchart LR
    A["Archived source snapshots"] --> B["Registry and fingerprint checks"]
    B --> C["Source-specific ETL"]
    C -->|Review and quarantine| Q["Excluded records and audit reasons"]
    C -->|Validated staging| D["MySQL source facts and shared dimensions"]
    D --> E["SQL queries and reporting views"]
    E --> F["Excel dashboard snapshot"]
    E --> G["Power BI semantic model and report"]
    E -->|Eligible monthly series| H["Readiness checks and rolling-origin backtests"]
    H --> I["Production and challenger forecast paths"]
    I --> J["MySQL forecast tables and reporting views"]
    J --> G
```

## Data, ETL and SQL

The project processes registered snapshots from sources including PriceDrift, HardwareDeals, Pricify, Stanford DAM and MemRadar. The snapshots cover retailer offers, marketplace listings and historical sales statistics, published indices, benchmark references, and PC-build context. The registry documents each source's grain, provenance, eligibility rules and data-use status. [Dataset registry](config/dataset_registry.json) · [Dataset attribution](docs/dataset_attribution.md)

Source-specific cleaners validate schemas, normalize dates and identifiers, preserve record lineage, and separate duplicate, excluded and quarantined records. Missing prices remain missing. Typed warehouse loads reconcile source and eligible row counts. Shared dimensions support source-shaped facts, while reporting views retain market, currency, condition, methodology and units when those attributes affect interpretation.

The SQL analysis covers historical changes, segment comparisons, retailer spreads, GPU asking prices and MSRP references, indices, benchmark-to-price coverage, and procurement comparisons. The reporting contract documents the accepted grain for each view. [SQL business queries](sql/analysis/) · [Reporting catalog](config/reporting_catalog.json)

## Dashboards

The **Excel dashboard** is an exported warehouse snapshot. Its executive page, charts, filterable source tables, product lookup and retailer-spread analysis support drill-downs. Coverage and methodology sheets explain the measures and their limits. [Workbook builder](excel/build_business_dashboard.py)

The **Power BI report** uses MySQL reporting views. Its semantic model keeps observed prices, forecast paths and model evaluation metrics at separate grains. Series, requested horizon and scenario distinguish overlapping forecast paths. Historical actuals are a separate fact so horizon and scenario filters leave history visible. [Power BI model guide](powerbi/forecasting_model_guide.md)

| Power BI page | Decision supported |
|---|---|
| Overview | Review headline market indicators and source coverage. |
| GPU Intelligence | Compare asking prices by condition and inspect MSRP context. |
| CPU Intelligence | Compare sampled CPU assortments and benchmark-to-price coverage. |
| RAM & Storage Intelligence | Compare historical memory and storage prices in compatible units. |
| Procurement | Review offer differences and candidates for a fresh quote. |
| Data Quality | Inspect source eligibility and analytical coverage. |
| Forecasting | Compare actuals with forecast scenarios and inspect uncertainty availability. |

## Forecasting and evaluation

Monthly series preserve dataset, source series, market, currency, methodology and measurement unit. Backtests expanded the training window one month at a time, scored the exact 3-, 6- or 12-month target and used identical origins for competing models within each schedule. Tuning used training data only. Incomplete evaluations were excluded from the relevant model ranking.

- **Models.** Naive, seasonal naive, linear regression, Holt, damped Holt, Holt-Winters, ARIMA and SARIMA. Annual models required enough history and comparable evaluation origins.
- **Metrics.** MAE is the primary ranking metric. RMSE gives more weight to larger errors. sMAPE expresses scaled differences as a percentage. MASE scales each error using that fold's training-only naive lag-1 differences. Undefined metrics and failed fits were recorded.
- **Selection and assessment.** Naive won 16 of the 30 provisional comparisons. Ten schedules supported a separate chronological assessment. Four selected naive, and all six competing provisional winners underperformed naive on the held-out targets. The other 20 schedules had selection-stage estimates only.
- **Production policy.** Naive became the primary model on all 30 schedules. It carries forward each series' last observed price, so the primary paths are flat. The 14 differing provisional winners remain exploratory challengers. The held-out results informed this revised policy, whose independent validation remains pending.
- **Uncertainty.** Each primary schedule had 7–33 exact-horizon residuals and only 1–11 horizon-spaced origins. Overlapping errors and sparse terminal evidence limit calibration. All interval bounds are SQL `NULL`. The forecast views expose historical residual diagnostics.

[Forecasting contract](config/forecasting_catalog.json) · [Forecast integration and validation](reports/forecasting/mysql_integration.md)

## Selected findings from the historical snapshot

- **Used RX 580 offers had lower asking prices in the captured cohort.** HardwareDeals eBay listings for the AMD RX 580 had a lower mean used asking price than the new cohort from October 1–21, 2026. The normalized listing comparison is in USD per offer. Seller geography is unknown and repeated listings can contribute. [GPU condition query](sql/analysis/04_gpu.sql)
- **CPU assortment affected brand comparisons.** In PriceDrift's September–November 2026 Australian panel, sampled new AMD CPUs had a higher equal-product mean asking price in AUD per CPU than sampled new Intel CPUs. Each product was averaged first. The brands span different models and performance tiers. [CPU reporting view](sql/05_cpu_reporting_views.sql)
- **Capacity prices differed within the tracked catalog.** In MemRadar's November 2026 US catalog, the median USD/GB was lower for NVMe than SATA. This compares tracked levels across different product and capacity mixes. [RAM and storage query](sql/analysis/02_segments.sql) · [MemRadar methodology](https://memradar.com/data/)
- **The Pricify US CPU index declined over the archived window.** The published, unitless daily chained index moved from **100.000 to 91.453** between October 1 and November 29, 2026. The excerpt selects endpoints and rounds to three decimals. The window is too short to establish seasonality. [Index query](sql/analysis/05_indices.sql) · [Pricify (pricify.ai) public dataset](https://github.com/pricify-ai/pc-hardware-prices) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

## Dashboard screenshot gallery

Seven original SiliconScope Power BI views from the November 30, 2026 historical snapshot. Targeted masks cover certain source prices and benchmark values. The original designs, verified aggregates, and calculated results remain visible. [Redaction and attribution notes](docs/dashboard_screenshots.md)

### Executive Overview

![Executive overview with warehouse KPIs, matched-product changes, a rolling DDR4 average, and the US CPU index](screenshots/01_executive_overview_redacted.png)

The warehouse metrics and GPU cohort summary are SiliconScope calculations. The RX 580 cohort uses HardwareDealsCo eBay asking prices for October 1–21, 2026, in USD with market geography unverified. The Australian retailer card retains calculated absolute savings for November 7, 2026. The individual PriceDrift quotes and percentage are masked. The DDR4 chart retains the three-month rolling average of Stanford DAM's Keepa-derived monthly series from August 2024 through November 2026. Monthly source values are masked. MemRadar's US matched-product figures compare November 2025 to November 2026, frozen December 1, 2026. The US CPU chained index is from **Pricify (pricify.ai)**, October 1–November 29, 2026, filtered and charted by SiliconScope under CC BY 4.0. [HardwareDealsCo dataset](https://github.com/HardwareDealsCo/gpu-deals) · [PriceDrift](https://pricedrift.com.au/methodology/) · [Stanford DAM](https://dam.stanford.edu/memory-prices.html) · [MemRadar November record](https://memradar.com/price-index/2026-11/) · [Pricify public release](https://github.com/pricify-ai/pc-hardware-prices) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

### GPU Intelligence

![GPU Intelligence dashboard with historical condition cohorts and an MSRP comparison](screenshots/02_gpu_intelligence.png)

SiliconScope calculated the counts, mean USD asking prices, dispersion and condition discount from HardwareDealsCo eBay listing observations. The selected RX 580 comparison covers October 1–21, 2026, with market geography unverified. The separate November 17–30, 2026 RTX 5060 Ti 16 GB comparison uses an aggregate of retailer-feed asking prices and the launch price NVIDIA announced April 15, 2025. HardwareDealsCo describes research and price tracking as uses of its dataset. Its MIT notice covers software and documentation. [HardwareDealsCo usage](https://github.com/HardwareDealsCo/gpu-deals#usage) · [Upstream MIT notice](https://github.com/HardwareDealsCo/gpu-deals/blob/main/LICENSE) · [NVIDIA launch announcement](https://investor.nvidia.com/news/press-release-details/2025/NVIDIA-Blackwell-GeForce-RTX-Arrives-for-Every-Gamer-Starting-at-299/)

### CPU Intelligence

![CPU Intelligence dashboard showing Australian CPU assortment prices and aggregate benchmark match coverage, with benchmark scores masked](screenshots/03_cpu_intelligence_redacted.png)

The Australian panel shows SiliconScope's equal-product mean asking prices in AUD for September–November 2026 using PriceDrift observations. SiliconScope calculated exact-match coverage using historical priced US CPUs from the **Pricify (pricify.ai)** public archive, with eligible daily lows dated October 18–November 29, 2026, and a February 22, 2024 benchmark snapshot. Pricify prices are filtered excerpts under CC BY 4.0. Exact PassMark scores and ratios that reveal them when paired with prices are masked. [PriceDrift methodology](https://pricedrift.com.au/methodology/) · [Pricify public release](https://github.com/pricify-ai/pc-hardware-prices) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · [PassMark score-republication policy](https://www.passmark.com/services/market-analysis.php)

### RAM & Storage Intelligence

![RAM and storage dashboard with rolling DDR4 averages, capacity medians, and matched-product changes](screenshots/04_ram_storage_redacted.png)

The rolling averages and change KPIs are SiliconScope calculations on Stanford DAM's Keepa-derived DDR4 monthly USD/GB series, August 2024–November 2026, with market unverified. The monthly source trace and latest source price are masked. Credit **MemRadar** for the November 2026 US capacity medians and November 2025–November 2026 matched-product changes, frozen December 1, 2026. [Stanford DAM](https://dam.stanford.edu/memory-prices.html) · [MemRadar aggregate-data reuse](https://memradar.com/data/) · [MemRadar November record](https://memradar.com/price-index/2026-11/)

### Procurement

![Retailer procurement dashboard with Australian savings and a historical US product price lookup](screenshots/05_procurement_redacted.png)

The Australian panel uses PriceDrift's November 2026 captured quotes, with November 7 selected. SiliconScope's absolute savings and table spreads remain visible. The source quote endpoints and corresponding rates are masked because those fields together can reveal individual offers. The US lookup shows the November 8, 2026 USD daily low from **Pricify (pricify.ai)**, filtered from its public release by SiliconScope under CC BY 4.0. [PriceDrift data and methods](https://pricedrift.com.au/methodology/) · [Pricify public release](https://github.com/pricify-ai/pc-hardware-prices) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

### Data Quality

![Power BI Data Quality page with warehouse record counts, eligibility coverage, and validation notes](screenshots/06_data_quality.png)

This capture shows warehouse-level aggregates. The test card is from an earlier report snapshot. The full suite now passes 116 tests.

### Forecasting

![Forecasting dashboard with scenario controls, model scores and forecast reliability metrics](screenshots/07_forecasting_redacted.png)

SiliconScope evaluated the naive primary model on Stanford DAM's Keepa-derived monthly DDR4 series, August 2024–November 2026, in USD/GB with market unverified. The price cards and actual and forecast traces are masked because the flat naive forecast repeats the last observed monthly value. The three-month horizon through February 2027, projected change, model performance, holdout coverage and uncertainty status remain visible. [Stanford DAM methodology](https://dam.stanford.edu/memory-prices.html) · [Forecast integration and validation](reports/forecasting/mysql_integration.md)

## Repository structure

| Directory | Contents |
|---|---|
| `config/` | Source registry, warehouse contracts and forecast policies |
| `etl/` | Source-specific cleaning, profiling, loading and validation |
| `sql/` | Warehouse DDL, validation, reporting views and business queries |
| `forecasting/` | Coverage checks, models, backtesting, forecast generation and integration |
| `excel/`, `powerbi/` | Workbook builder, Power BI theme and semantic-model guide |
| `tests/`, `docs/`, `reports/` | Regression tests, release guidance and selected aggregate documentation |
| `screenshots/` | Reserved for reviewed gallery images |

## Install and test

The verified Windows setup uses Python 3.11.9. Create an isolated environment from the project root.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

Use the [data-free test command](docs/setup.md#python-environment-and-public-checks) to run the 108 tests that use checked-in contracts and synthetic fixtures. With the authorized, hash-pinned forecast release bundle in place, run all 116 tests from the project root.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

Full warehouse reconstruction also requires separately acquired, permitted source snapshots and a dedicated local MySQL database. Copy `.env.example` to `.env` locally and supply the credentials for your environment. [Reproduction steps](docs/setup.md#private-full-reproduction)

## Data use, limitations and code license

- This code-only release omits original data, row-level reporting outputs, and the XLSX and PBIX files. The data review identifies which excerpts can be cited and which inputs require separate permission. [Dataset attribution and redistribution](docs/dataset_attribution.md)
- Archived offers describe captured prices and availability at specific times. Asking prices, sold-price statistics and indices answer different questions. Coverage, product mix, market attribution and exact benchmark matching constrain broader conclusions.
- The forecasts are scenario estimates. Short series, changing assortments and overlapping residuals limit the evidence for future accuracy and prediction intervals.
- **Code license.** Abhimanyu Chauhan licenses original SiliconScope project code that he has the right to license under MIT. Third-party datasets, third-party assets, and restricted analytical artifacts remain subject to their own terms and are outside this grant. [MIT License](LICENSE) [Final publication checklist](docs/public_repository_manifest.md#before-publication)
