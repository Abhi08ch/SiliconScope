# Proposed public repository manifest

Prepare a standalone SiliconScope release directory outside the unrelated ancestor Git worktree. Copy only explicitly approved paths into it before setting up version control for publication. This is an allowlist for an initial code portfolio. The current repository and every generated output remain in place.

| Include | Scope |
|---|---|
| Root | `README.md`, `.gitignore`, `.env.example`, `requirements.txt`, [LICENSE](../LICENSE) |
| `config/` | `dataset_registry.json`, `processed_catalog.json`, `reporting_catalog.json`, `forecasting_catalog.json`, `forecast_warehouse_manifest.json`. These contain contracts, source provenance and hashes. They depend on separately obtained local inputs for live workflows. |
| `etl/`, `forecasting/`, `tests/` | Existing Python source and tests, including the test against the private forecast release bundle. Exclude caches and generated data. |
| `sql/` | The seven numbered scripts and all `sql/analysis/*.sql` business query files. |
| `excel/` | `build_business_dashboard.py` and `finalize_dashboard.ps1`. |
| `powerbi/` | `SiliconScope_Theme.json` and `forecasting_model_guide.md`. |
| `docs/`, `screenshots/` | `repository_audit.md`, `setup.md`, `dataset_attribution.md`, `public_repository_manifest.md`, `dashboard_screenshots.md`, `screenshots/.gitkeep`, and the [seven approved gallery PNGs](dashboard_screenshots.md#approved-gallery-files) listed by exact filename. The original versions of the five masked captures remain excluded. |
| `reports/` | `mysql_model_design.md`, `mysql_schema_summary.md` and `forecasting/mysql_integration.md`. These are design and aggregate validation documents. |

**Keep private by default.** All `data/` files, staging and quarantine exports, raw snapshots and archive packages, MySQL dumps, the real `.env`, virtual environments, caches, logs, all other generated reports, all three XLSX files, the PBIX, and any screenshots pending inspection. Treat raw samples, SQL query sample outputs, per-series actuals and forecasts, residuals, product links, provenance-rich validation files and package metadata as sensitive to data rights or local context.

The README displays seven approved gallery images. Five use targeted pixel masks, and two are unchanged. The [screenshot publication review](dashboard_screenshots.md) identifies the masked panels and records source attribution. The [MIT License](../LICENSE) names Abhimanyu Chauhan as the copyright holder for original SiliconScope code that he has the right to license. Third-party datasets, third-party assets, and restricted analytical artifacts are outside that license grant. The parent workspace files and Git history are outside the release boundary.

## Before publication

- [ ] Assemble a standalone release directory outside the ancestor worktree. Compare its file list with this allowlist before any Git initialization or staging.
- [x] Record the MIT license and confirmed copyright holder for original project code.
- [ ] Review the license scope for any additional third-party visuals and data excerpts, and retain required credits.
- [ ] Review any optional gallery assets using the [screenshot instructions](dashboard_screenshots.md). Verify each image exists in the release copy before rendering a live image link. Retain text placeholders for pending images.
- [ ] Repeat the verified Windows Python 3.11 setup and the [data-free test command](setup.md#python-environment-and-public-checks) in the actual release copy.
- [ ] Check the final README and all relative links. Scan the proposed files and any future staged diff for secrets, local paths, data, unexpected binaries and large files.
- [ ] Before a future commit or publication, verify the dedicated repository root, intended remote, author identity and staged file list. Keep ancestor history and private project assets outside the release.
