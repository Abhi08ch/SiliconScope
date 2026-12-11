# Phase 12.2 repository and publication audit

Audit date is December 11, 2026. The proposed release is a standalone code portfolio with selected schema and aggregate validation reports. Existing project files, data, Git history and dashboards were preserved. [Proposed file manifest and publication tasks](public_repository_manifest.md)

## Repository structure

| Path | Role and publication treatment |
|---|---|
| `config/` | Dataset registry and ETL, reporting, forecasting and warehouse contracts. Include the reviewed metadata. |
| `etl/`, `forecasting/`, `sql/` | Source-specific processing, modeling, warehouse integration and SQL analysis. Include the implementation. |
| `tests/` | Regression tests and synthetic fixtures. Include all test code. The forecast warehouse test module requires authorized release artifacts. |
| `data/raw/` | 21 registered data sources, including archives and snapshots. Keep local. |
| `data/processed/` | Authoritative staging files, quarantine rows and a legacy memory export. All are reproducible from local inputs and stay private by default. |
| `reports/` | Profiling, QA, checksums, examples, backtesting and future forecasts. Include only the three aggregate or design documents on the manifest. |
| `excel/`, `powerbi/` | Dashboard binaries, workbook builder and finalizer, Power BI theme and forecasting model guide. Include code, theme and guide. Hold the binaries. |
| `docs/`, `screenshots/` | Audit and setup material, and a placeholder for future reviewed screenshots. |

The existing source and warehouse reports record 1,473,311 raw logical records processed, 931,621 committed source records, 894,532 headline-eligible rows and 25 named SQL queries. Forecasting reports record eight algorithms, 4,328 historical model–origin evaluations, 14 series and 255 published future forecast rows. The binary audit verified the Excel business dashboard's 19 sheets and 10 charts, seven Power BI page definitions and 26 model-diagram nodes. The reported 67 DAX measures and 46 relationships require Desktop or semantic-model inspection for independent confirmation.

## Inventory and Git status

The inner project held **177 files and 528,748,528 bytes (504.25 MiB)** before cleanup documentation. `data/` represented 501,397,374 bytes (478.17 MiB). The adjacent workspace virtual environment occupied 498,276,289 bytes (475.19 MiB) and is outside the proposed release. The project contained one compiled Python cache file and no regular log, backup or editor temp artifacts in the inventory. The byte comparison found no duplicate substantive project files. Large reports and earlier quality workbooks remain local.

| Largest file | MiB | Release treatment |
|---|---:|---|
| `data/processed/staging/hardwaredeals_cleaned.csv` | 384.31 | Exclude. Exceeds GitHub's regular Git limit. |
| `data/raw/gpu/gpu-deals-main.zip` | 31.60 | Exclude. Exceeds the browser upload limit and contains uncleared listing data. |
| `data/processed/staging/pricedrift_cleaned.csv` | 17.64 | Exclude. Source export rights unverified. |
| `data/processed/staging/pricify_daily.csv` | 16.77 | Exclude from the initial code release. |
| `reports/comprehensive_data_profile.json` | 16.51 | Exclude. Detailed, source-derived profile. |
| `data/raw/multi_component/pc-hardware-prices-main.zip` | 4.65 | Link to the licensed public release. |
| `data/processed/quarantine/pricify_quarantine.csv` | 4.64 | Exclude. Contains retained source diagnostics and quarantined rows. |
| `reports/forecasting/backtest_predictions.csv` | 3.33 | Exclude. Per-origin forecasts, actuals and residuals. |
| `excel/Comprehensive_Data_Quality_Report.xlsx` | 1.37 | Exclude. Detailed embedded workbook. |
| `powerbi/SiliconScope_Market_Intelligence.pbix` | 1.22 | Exclude pending model and source review. |
| `excel/SiliconScope_Business_Analytics_Dashboard.xlsx` | 0.87 | Exclude pending metadata and embedded-data review. |

GitHub warns above 50 MiB, blocks regular Git files above 100 MiB and limits browser uploads to 25 MiB. Storage alternatives leave redistribution obligations in place. [GitHub's file size limits](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github)

The detected Git root is an ancestor Desktop directory. The current branch has one commit, with nine reachable commits across the ancestor repository's refs. The current tracked tree belongs to the unrelated Paper2Proof project. The SiliconScope project path has zero tracked files, no staged changes and no reachable commits across refs. Treat the ancestor repository and its remote as unrelated. A standalone release repository is a prerequisite. The audit made no commits, pushes or history changes.

## Credentials and local information

- The real `.env` contains values for the five local MySQL settings and is ignored. The public example contains placeholders. The configured password was absent from the inspected text and 459 archive text members. No real values are recorded here.
- The text review covered project source, config, reports and source/processed text files. It checked common token formats, secret assignments, credential-bearing URLs, private-key markers and local absolute paths. It found no confirmed secret in the proposed public files. Reachable project-path history was empty. The unrelated ancestor project's history was outside the secret-review scope.
- Two private Pricify staging files produced 96 token-shaped matches, all in lowercase, hyphenated retailer URL path slugs. The matches were absent from query parameters. The files remain private. The narrowed path check did not identify machine paths in the proposed source or config.
- In the business workbook, `xl/workbook.xml` holds a machine-specific absolute path in the `absPath` metadata. Author/editor metadata fields are populated. Do not share the current file. Refreshable Excel connection parts, external link parts, macros and external relationship entries were absent from the workbook package inspection. Worksheet values and pivot cache parts remain embedded.
- Both Excel quality workbooks contain populated worksheet data and creator metadata. The package inspection found no external connection parts or external relationships. Neither workbook is cleared for public distribution.
- The PBIX contains an embedded `DataModel` and `SecurityBindings`. Static package inspection confirmed the report pages and diagram layout. Cached rows, full connector and Power Query settings, credentials or identities within model-specific content, and hidden semantic model objects remain unverified. A text or package scan gives limited assurance for dashboard binaries.

## Dashboard release decision

Keep original XLSX and PBIX files local. Use a separately reviewed screenshot or a sanitized release copy built from authorized data. For Excel, inspect document properties, hidden content, query links, worksheet data, cached pivot data and the absolute path on the release copy. For Power BI, inspect data source settings, Power Query, hidden tables and columns, embedded rows, custom visuals, gateway or server references and metadata before sharing a copy. Review any screenshots for private paths, product-level content and third-party rights.

The combined workbook, PBIX and row-level analytical artifacts incorporate sources with unverified or restricted redistribution. Pricify's public archive has a data-specific CC BY 4.0 notice. ratioDB and MemRadar permissions are narrower, and the HardwareDeals software/documentation notice leaves data rights unresolved. [Source-by-source attribution and reuse findings](dataset_attribution.md)

## Verification and remaining publication blockers

- The complete local suite passed **116/116** tests. An isolated copy of the proposed public file set passed **108/108** tests without raw data, both dashboard binaries or the pinned forecast release. The excluded test module has eight tests and was covered by the local run.
- The ignore rules were checked against the real environment file, raw and staged files, forecast outputs, dashboard binaries and the explicit allowlist. A fresh disposable Windows Python 3.11.9 environment installed the 22 pinned wheels from public PyPI, passed `pip check`, and passed the full 116-test suite again.
- Before publication, create the standalone Git boundary, review authorship and code licensing, finish the later README phase, clear any selected dataset or visual excerpts, and audit the exact staged files. The original dashboards remain outside the public release until separate review. [Manual publication tasks](public_repository_manifest.md#before-publication)
