# Testing Guide

## Test Suites

- **Python (`pytest`):** `tests/test_*.py` (configured via `pytest.ini`).
- **Offline Network Guard:** `tests/conftest.py` enables an autouse `responses` HTTP guard (`TEST_BLOCK_NETWORK=true` by default in `config.py`) so unmocked outbound `requests` calls fail immediately offline. Install dev dependencies via `.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`.
- **JavaScript (`node:test`):** `tests/*.test.cjs` (`auto_continue.test.cjs`, `backend_health.test.cjs`, `source_selector.test.cjs`, `source_selector_isolation.test.cjs`).

## Recommended Commands

```powershell
# Compile-check all core Python packages
.\.venv\Scripts\python.exe -m compileall -q app.py routes services

# JavaScript unit tests (14 tests)
node --test tests/*.test.cjs

# Core Python regression suite (251 tests, offline/mocked)
.\.venv\Scripts\python.exe -m pytest -q --tb=short tests/test_excel_export_schema.py tests/test_worker_stall_recovery.py tests/test_delete_previous_tasks.py tests/test_ausbildungen_deletion.py tests/test_html_templates.py tests/test_search_export_pipeline.py tests/test_contact_quality_regression.py tests/test_google_maps_opportunity_discovery.py tests/test_auto_extraction_optimizations.py tests/test_autofill_routes.py tests/test_whatsapp_support.py tests/test_conductor_autonomous.py tests/test_candidate_onboarding.py tests/test_multi_source_routes.py tests/test_bundesapi_routes.py tests/test_backend_health.py tests/test_campaign_store.py tests/test_client_manager.py tests/test_search_session_isolation.py tests/test_manual_captcha_review.py tests/test_worker_platform_telemetry.py tests/test_worker_network_routing.py tests/test_ats_service.py
```

## Known Environment-Dependent Tests

- `tests/test_ai_generate_anschreiben.py` and `tests/test_cover_letter_quality.py`: Require a valid live Gemini/OpenAI API key in `.env`.
- `tests/test_app_routes.py::AppRoutesTestCase::test_api_search_stream_endpoint`: Hits live Arbeitsagentur API when unmocked.
- `tests/test_arch_8_9_10.py::TestArch10AusbildungDatasetsSearchIntegration::test_search_ausbildung_mode_auto_saves_dataset`: Triggers a live search.
- `tests/test_background_templates.py`: Fails with `pypdf` 7 `DeprecationError` on `PageObject.replace_contents()`.
- `tests/test_auto_extraction_recovery.py`: Sensitive to existing mutable files under `data/progress/`.
