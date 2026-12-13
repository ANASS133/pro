# JobScout — AI Job Discovery, Contact Extraction & Application Studio

JobScout is a modular Flask + Vanilla JS Single Page Application for discovering German job and Ausbildung opportunities across multiple portals, extracting verified employer contacts and application forms, exporting structured Excel datasets, generating tailored cover letters (Anschreiben) and PDFs, and managing outreach campaigns and AI autofill.

## Key Capabilities

- **Multi-Source Search (`/`):** Concurrent search across Arbeitsagentur (BundesAPI & Scraper), Ausbildung.de, Azubiyo, AUBI-plus, IHK Lehrstellenbörse, LinkedIn (JobSpy), and Google Maps.
- **Auto-Extract Contacts:** Two-tier HTTP + Selenium contact & application-form discovery with persistent SQLite caching (`services/extraction_cache.py`), single-flight employer deduplication, CAPTCHA challenge review (TrueCaptcha + manual modal), pause/resume/stop, and 18-column Excel export.
- **Anschreiben Studio (`/create-anschreibens`):** AI-assisted cover letter generation/refinement, ATS keyword optimization, DIN 5008 & background-template PDF generation (`pdf_generator/`).
- **Bulk Email Campaigns (`/send-emails`):** CSV/Excel/PDF-batch outreach with jittered sending, per-row template rendering, and SQLite campaign persistence.
- **AI Autofill Hub (`/autofill`, `/autofill-hub`):** Candidate profile & CV ingestion (`services/cv_parser.py`), field mapping, and Node/Chrome extension bridge (`ai-job-autofill/`).
- **Ausbildungen Hub (`/ausbildungen`), Google Maps Explorer (`/google-maps`), Conductor & WhatsApp Support (`/whatsapp`):** Automated catalog updates, map-based employer scouting, autonomous job-matching conductor, and WhatsApp liaison.

## Quickstart

1. **Create & activate Python virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt  # for running pytest offline
   ```
2. **Configure `.env`:** Copy `.env.example` to `.env` and set `OPENAI_API_KEY` / `GEMINI_API_KEY`, optional `TRUECAPTCHA_USERID` / `TRUECAPTCHA_APIKEY`, `SUPABASE_URL` / `SUPABASE_ANON_KEY`, and SMTP credentials.
3. **Start the Flask server:**
   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```
   The app listens on `http://127.0.0.1:5000` (check `/health` or `/api/health`).

### Optional: Email Verification (Reacher Docker Service)
`reacherhq/check-if-email-exists` is AGPL-3.0 licensed and runs only as a separate Docker container (never vendored in this repo). To enable pre-flight recipient checks:
```powershell
docker run --rm -p 127.0.0.1:8080:8080 reacherhq/check-if-email-exists:latest
```
Then set `EMAIL_VERIFICATION_ENABLED=true` and `REACHER_URL=http://127.0.0.1:8080` in `.env`.

### Optional: WeasyPrint HTML-to-PDF Renderer
JobScout supports WeasyPrint as an alternative to headless Chrome/Selenium for HTML cover letter PDFs (`PDF_RENDERER=auto|weasyprint|selenium` in `.env`).
- Install optional Python dependency: `.\.venv\Scripts\python.exe -m pip install -r requirements-optional.txt`
- **Windows requirement:** WeasyPrint requires Pango/GTK3 native libraries (e.g. via MSYS2 `mingw-w64-x86_64-pango` or the GTK3-for-Windows runtime on `PATH`). When GTK3/Pango is absent, `PDF_RENDERER=auto` (and even `weasyprint`) falls back cleanly to Selenium/Chrome. ReportLab overlay rendering is unchanged.

### Optional: Huey Background Worker (SQLite Queue)
To persist background jobs (Auto-Extract Contacts, Bulk Email, Ausbildungen Update, Google Maps) across app restarts without Redis, set `HUEY_ENABLED=true` in `.env` and run the Huey consumer in a second terminal (works on Windows):
```powershell
.\.venv\Scripts\python.exe -m huey.bin.huey_consumer services.task_queue.huey
```
When `HUEY_ENABLED=false` (default), jobs run in daemon `threading.Thread`s inside `app.py`. Set `HUEY_IMMEDIATE=true` in tests for synchronous execution.

### Optional: crawl4ai Website Crawler Backend
For JavaScript-heavy company career/Impressum pages, JobScout supports `crawl4ai==0.9.6` (Playwright-backed) behind `CRAWLER_BACKEND=current|crawl4ai` (default: `current`).
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-optional.txt
.\.venv\Scripts\crawl4ai-setup.exe
```
If `crawl4ai` is missing or fails at runtime, `scraper/crawl4ai_adapter.py` falls back cleanly to the `current` (`requests` + `BeautifulSoup`) crawler.

### Optional: docling CV Parser Backend
JobScout supports `docling-slim==2.158.0` as an optional PDF CV text extractor behind `CV_PARSER_BACKEND=current|docling` (default: `current`).
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-optional.txt
```
When `docling` is not installed or fails at runtime, `services/cv_parser.py` falls back cleanly to the `current` PyMuPDF / pdfplumber / pypdf pipeline and preserves the exact candidate profile schema.

## Documentation Index

- [AGENTS.md](AGENTS.md) — Rules, conventions, and entry points for AI coding agents
- [ARCHITECTURE.md](ARCHITECTURE.md) — System layers, Blueprint layout, and dependency rules
- [docs/FEATURE_MAP.md](docs/FEATURE_MAP.md) — Feature-to-file mapping (Frontend ↔ Routes ↔ Services ↔ Workers ↔ Storage ↔ Tests)
- [docs/API_REFERENCE.md](docs/API_REFERENCE.md) — All 22 Blueprints and 299 HTTP endpoints
- [docs/DATA_FLOW.md](docs/DATA_FLOW.md) — End-to-end pipelines and background job lifecycle
- [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md) — SQLite databases and JSON/file persistence
- [docs/TESTING.md](docs/TESTING.md) — Python (`pytest`) and JavaScript (`node --test`) test suites
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — Common issues and diagnostics
