# Data Flow

## 1. Multi-Source Job Search Pipeline

1. **Request:** Frontend (`static/spa/sections/search.js`) starts `GET /api/search/stream` (or `POST /search`).
2. **Profession & Query Planning:** `services/profession_intelligence.py` normalizes the profession and generates Google Maps / portal queries.
3. **Parallel Portal Execution:** `services/search_engine.py` dispatches enabled adapters (Arbeitsagentur, Ausbildung.de, Azubiyo, AUBI-plus, IHK, LinkedIn, Google Maps) and streams per-portal progress via SSE.
4. **Filtering & Deduplication:** `scraper/search_filter_engine.py` filters by profession stems, sanitized location/PLZ, and `published_since`, preserving distinct `published_date` vs `scraped_at`.
5. **Run Isolation & Storage:** Results are keyed by `search_run_id` in `services/search_state.py` (`search_runs`), persisted to `data/search_runs.json` and `data/search_runs/`.

## 2. Auto-Extract Contacts Pipeline

1. **Job Creation:** `POST /api/inline/auto-jobs/start` creates a job in `services/auto_extraction_worker.py` (`auto_extraction_jobs`) bound to `search_run_id`.
2. **Employer Deduplication & Cache:**
   - Persistent SQLite cache (`services/extraction_cache.py`, `data/extraction_cache.db`) checks cached employer contacts by normalized company/domain.
   - Single-flight locking prevents duplicate concurrent lookups for the same employer.
3. **Two-Tier Extraction (`scraper/working_email_extractor.py`):**
   - **HTTP Fast-Path:** Bounded concurrent `requests` workers fetch job listing + company website/Impressum, reusing fetched HTML across website discovery, email extraction, and `scraper/application_form_discovery.py`.
   - **Selenium Fallback:** Bounded browser pool (`max_browsers`) handles JS-rendered portals or CAPTCHAs.
4. **CAPTCHA Handling:** Interactive or image CAPTCHAs create challenges in `services/manual_captcha_service.py` (resolved via UI modal or TrueCaptcha).
5. **Quality Normalization & Export:** `services/contact_quality.py` + `services/excel_export_service.py` normalize every row via `normalize_job_opportunity_row` and export the 18-column `.xlsx` workbook (`Ausbildungsplätze` + `Unbestätigte Betriebe (Maps)`).

## 3. Anschreiben → PDF → Bulk Email Pipeline

1. **Bootstrap:** `routes/cover_letters.py` loads jobs from an Auto-Extract job, search run, Excel upload, or Supabase/Firebase application into a PDF session (`services/pdf_session_store.py`).
2. **AI Generation:** `services/cover_letter_engine.py` + `services/ai_provider_manager.py` generate/refine tailored cover letters using candidate profile data (`services/client_manager.py`).
3. **PDF Rendering:** `pdf_generator/` renders DIN 5008 / background-template PDFs to `data/pdf_output/`.
4. **Bulk Outreach:** `/api/prepare-email-transfer` hands generated PDFs and recipient metadata to `services/bulk_email_worker.py`, which sends jittered emails via `email_sender/` and persists campaign history in `services/campaign_store.py` (`data/campaigns.db`).
