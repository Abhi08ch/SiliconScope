# SiliconScope setup and reproducibility

Run commands from the directory containing `config/`, `etl/` and `requirements.txt`. The audited local stack is Windows, Python 3.11.9 and MySQL 8.0.46. Excel Desktop is optional for COM finalization. The Power BI report uses the MySQL views described in the [Power BI model guide](../powerbi/forecasting_model_guide.md).

## Python environment and public checks

Use a Python 3.11 interpreter on PATH. If needed, invoke the installed interpreter by its full local path.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

The 22 pins preserve the project packages and their active runtime dependencies from the working Windows Python 3.11 environment. A fresh disposable Windows Python 3.11.9 environment installed all 22 wheels from public PyPI, passed `pip check`, and passed all 116 tests with the local forecast release available.

The public subset uses synthetic fixtures and checked-in contracts. Run it without MySQL or raw source snapshots. The eight tests in `test_forecast_warehouse.py` require the decimal-exact, hash-pinned Phase 11.4 release bundle and are run separately with authorized local inputs.

```powershell
.\.venv\Scripts\python.exe -B -c "from pathlib import Path; import sys, unittest; tests=Path('tests'); suite=unittest.TestSuite(unittest.defaultTestLoader.discover(str(tests), pattern=p.name) for p in sorted(tests.glob('test_*.py')) if p.name != 'test_forecast_warehouse.py'); sys.exit(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())"
```

## Private full reproduction

Use a separate local reproduction checkout and a dedicated MySQL 8 instance with a database named `siliconscope`. The existing loader expects a loopback host. Provision the database and an application account with the privileges the local schema, data load, view creation and validation require. For analysis against existing data, use read access to the required tables and views.

```powershell
Copy-Item .env.example .env
```

Set `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD` and `DB_NAME` locally. Restore exact source snapshots at the relative paths in `config/dataset_registry.json`, following the [attribution and redistribution review](dataset_attribution.md). Current upstream downloads may differ from the pinned snapshot. Keep the historical cutoff at November 30, 2026 for comparison with the portfolio results.

```powershell
.\.venv\Scripts\python.exe -m etl.validate_registry
.\.venv\Scripts\python.exe -m etl.clean_hardwaredeals
.\.venv\Scripts\python.exe -m etl.clean_pricedrift
.\.venv\Scripts\python.exe -m etl.clean_pricify
.\.venv\Scripts\python.exe -m etl.clean_batch3
.\.venv\Scripts\python.exe -m etl.validate_processed
.\.venv\Scripts\python.exe -m etl.load_mysql --dry-run
.\.venv\Scripts\python.exe -m etl.load_mysql
.\.venv\Scripts\python.exe -m etl.validate_mysql
.\.venv\Scripts\python.exe -m etl.run_sql_analysis
```

For a private rebuild of the dated analysis, the forecasting commands run in order from readiness through forecast generation. They write outputs in the reproduction checkout. The integration validator loads the seven already-validated Phase 11.4 CSVs and report whose byte hashes match `config/forecast_warehouse_manifest.json`. Use the original pinned release for the Phase 11.5 verification. A newly generated release has different metadata and requires its own reviewed manifest before loading.

```powershell
.\.venv\Scripts\python.exe -m forecasting.forecast_readiness
.\.venv\Scripts\python.exe -m forecasting.model_development
.\.venv\Scripts\python.exe -m forecasting.run_backtests
.\.venv\Scripts\python.exe -m forecasting.generate_forecasts
# Run the next commands with the original pinned release bundle restored or in its checkout.
.\.venv\Scripts\python.exe -m forecasting.validate_forecast_warehouse
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

For a local Excel rebuild, run `python -m excel.build_business_dashboard --no-desktop` from the configured environment. Omit the flag only when using Windows Excel Desktop for the optional COM finalization. For Power BI, use the guide to import the views with a local MySQL connection. Use approved artifacts for any distribution.
