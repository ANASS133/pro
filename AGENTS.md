# AGENTS.md — AI Coding Agent Guide for JobScout

This file is the primary entry point for AI coding agents working in this repository.

## Quick Orientation

- **Entry point:** `app.py` (265 lines) — `create_app()`, Blueprint registration, startup recovery, compatibility re-exports.
- **Configuration:** `config.py` — environment variables (`.env`), directory paths (`DATA_DIR`, `PROGRESS_DIR`, etc.), API keys, and runtime flags (`TEST_BLOCK_NETWORK`, `FUZZY_EMPLOYER_DEDUP_ENABLED`, `EMAIL_VERIFICATION_ENABLED`, `PDF_RENDERER`, `HUEY_ENABLED`, `CRAWLER_BACKEND`, `CV_PARSER_BACKEND`).
- **HTTP Routes:** `routes/` — 22 Flask Blueprints registered in `routes/__init__.py` (300 non-static URL rules).
- **Business Logic & Workers:** `services/` — domain logic, background job runners, SQLite/JSON stores, Excel export, AI providers, and validation.
- **Scraping Engines:** `scraper/` — portal scrapers, `WorkingEmailExtractor`, `ApplicationFormDiscovery`, `GoogleMapsAusbildungVerifier`, `SearchFilterEngine`, CAPTCHA solvers, and rate limiters.
- **PDF Engine:** `pdf_generator/` — ReportLab / HTML-to-PDF rendering and DIN 5008 / background templates.
- **Frontend SPA:** `templates/` (`app_shell.html` + partials) and `static/spa/` (`app.js`, `sections/*.js`, `css/*.css`).
- **Autofill Node Bridge & Extension:** `ai-job-autofill/` (`server/server.js`, Chrome extension).
- **Tests:** `tests/` (`pytest` for Python, `node --test tests/*.test.cjs` for JS).

## Essential Commands

```powershell
# Run application (Windows PowerShell)
.\.venv\Scripts\python.exe app.py

# Compile-check Python packages
.\.venv\Scripts\python.exe -m compileall -q app.py routes services

# Run JavaScript unit tests
node --test tests/*.test.cjs

# Run core Python regression tests
.\.venv\Scripts\python.exe -m pytest -q --tb=short tests/test_excel_export_schema.py tests/test_worker_stall_recovery.py tests/test_delete_previous_tasks.py tests/test_ausbildungen_deletion.py tests/test_html_templates.py tests/test_search_export_pipeline.py tests/test_contact_quality_regression.py tests/test_google_maps_opportunity_discovery.py tests/test_auto_extraction_optimizations.py tests/test_autofill_routes.py tests/test_whatsapp_support.py tests/test_conductor_autonomous.py tests/test_candidate_onboarding.py tests/test_multi_source_routes.py tests/test_bundesapi_routes.py tests/test_backend_health.py tests/test_campaign_store.py tests/test_client_manager.py tests/test_search_session_isolation.py tests/test_manual_captcha_review.py tests/test_worker_platform_telemetry.py tests/test_worker_network_routing.py tests/test_ats_service.py
```

## Non-Negotiable Architecture Rules & Conventions

1. **No routes in `app.py`:** All HTTP endpoints belong in `routes/*.py` Blueprints. Register new Blueprints in `routes/__init__.py` (`BLUEPRINTS`).
2. **No `app` imports inside `routes/` or `services/`:** Never `import app` from `routes/`, `services/`, or `scraper/`. When a worker needs to honor test `patch()` overrides on `app.<SYMBOL>`, use `_app_override(name, default)` (which reads `sys.modules.get("app")`).
3. **Preserve `app.py` compatibility re-exports:** Existing tests import/patch symbols on `app` (e.g., `app.auto_extraction_jobs`, `app._create_auto_extraction_job`, `app.SEARCH_RUNS_STORE_PATH`, `app.WorkingEmailExtractor`). Keep those re-exports intact unless updating all tests together.
4. **Preserve distinct data fields:** Keep `published_date` vs `scraped_at`, `email` vs `form_link` vs `direct_application_url`, `job_listing_url` vs `employer_website`, and `company` vs `arbeitsgeber` semantically separate.
5. **18-Column Excel Export Contract:** Use `services/excel_export_service.py` (`EXCEL_EXPORT_COLUMNS`, `_build_excel_export_dataframe`, `_write_quality_workbook`) for all search and auto-extraction Excel exports. Do not invent ad-hoc column layouts.
6. **Session Isolation:** Search runs (`search_run_id`) and auto-extraction jobs (`job_id`) must never leak results or progress across concurrent runs.
7. **Windows PowerShell 5.1:** Do not chain commands with `&&` or `||` in shell commands; use `;`.

## Where to Look First

- Need to find which files own a feature? → `docs/FEATURE_MAP.md`
- Need an endpoint path or HTTP method? → `docs/API_REFERENCE.md`
- Need to understand pipelines (Search → Extract → Export → Anschreiben → Email)? → `docs/DATA_FLOW.md`
- Need SQLite tables or JSON file locations? → `docs/DATABASE_SCHEMA.md`
- Need test commands or known environment caveats? → `docs/TESTING.md` and `docs/TROUBLESHOOTING.md`
