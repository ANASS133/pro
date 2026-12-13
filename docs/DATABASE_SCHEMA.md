# Database & Persistence Schema

JobScout uses SQLite databases for structured/high-churn state and JSON/XLSX files under `data/` for checkpoints, sessions, and exports.

## SQLite Databases

| Module | Tables | Purpose |
| :--- | :--- | :--- |
| `services/extraction_cache.py` | `cache_entries` | Persistent, expiry-aware cache of employer contact/form extraction results (`data/extraction_cache.db`). |
| `services/job_store.py` | `background_jobs` | Generic background job state persistence (`data/jobs.db`). |
| `services/campaign_store.py` | `campaigns`, `campaign_attachments` | Saved bulk email campaigns, status counts, and attached files (`data/campaigns.db`). |
| `services/bundesapi_discovery.py` | `discovery_jobs`, `discovery_results`, `discovery_seen`, `discovery_candidates`, `discovery_pages` | Resumable BundesAPI discovery jobs and deduplicated vacancy pages. |
| `services/bundesapi_transport.py` | `details` | Cached BundesAPI job detail payloads. |
| `services/linkedin_jobspy_scraper.py` | `li_jobs`, `li_results`, `li_seen` | Resumable LinkedIn JobSpy scrape jobs and deduplicated references. |
| `services/conductor_store.py` | `conductor_settings`, `client_automation_configs`, `conductor_tasks`, `client_matches`, `email_inbox_logs`, `sent_notifications`, `conductor_logs` | Autonomous Conductor state, per-client configs, matches, and email reply logs. |

## JSON & File Stores (`data/`)

- `data/search_cache.json` — Last search cache snapshot (`services/search_state.py`).
- `data/search_runs.json` & `data/search_runs/` — Authoritative per-`search_run_id` datasets and metadata (`services/search_state.py`, `services/search_exports.py`).
- `data/progress/auto_extraction_jobs.json` & `auto_extraction_progress_<job_id>.json` — Auto-Extract job state and per-job progress checkpoints (`services/auto_extraction_worker.py`).
- `data/progress/ausbildungen_update_jobs.json`, `google_maps_jobs.json`, `parallel_scrape_jobs.json`, `email_send_jobs.json` — Worker job checkpoints.
- `data/auto_extraction_exports/` — Saved `.xlsx` datasets (used by Search, Ausbildungen Hub, and WhatsApp availability checks).
- `data/clients/` — Candidate profiles and uploaded CVs/documents (`services/client_manager.py`).
- `data/pdf_sessions/`, `data/pdf_output/`, `data/templates/` — Anschreiben Studio sessions, generated PDFs, and background templates.
- `data/ai_settings.json`, `data/bundesapi_settings.json` — Provider and API configuration.

## Excel Export Schema (18 Columns)

Defined in `services/excel_export_service.py` (`EXCEL_EXPORT_COLUMNS`):
`title`, `company`, `arbeitsgeber`, `city`, `location`, `start_date`, `email`, `email_type`, `phone`, `contact_person`, `anrede`, `job_listing_url`, `employer_website`, `direct_application_url`, `form_link`, `application_method`, `source`, `extraction_status`.
