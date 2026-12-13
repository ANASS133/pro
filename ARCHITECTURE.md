# Architecture Overview

JobScout uses a layered Flask Blueprint architecture with a Vanilla JS Single Page Application frontend (`templates/app_shell.html` + `static/spa/`).

## Directory Layout

```text
scraper/
├── app.py                  # Flask app factory (create_app), Blueprint registration, startup hooks (265 lines)
├── config.py               # Environment config, DATA_DIR/PROGRESS_DIR paths, API keys
├── routes/                 # 22 Flask Blueprints (HTTP request/response handling only)
│   └── __init__.py         # BLUEPRINTS registry tuple
├── services/               # Business logic, background workers, data stores, Excel export, AI providers
├── scraper/                # Portal scrapers, contact/form extractors, CAPTCHA solvers, rate limiters
├── pdf_generator/          # ReportLab & HTML-to-PDF (WeasyPrint/Selenium) rendering engine
├── templates/              # Jinja2 templates (app_shell.html, partials/, legacy progress/captcha pages)
├── static/                 # Frontend SPA (static/spa/sections/*.js, static/spa/css/*.css, shared_nav.*)
├── ai-job-autofill/        # Node.js autofill bridge & Chrome extension
├── docs/                   # Architecture, API, schema, feature map, testing, and troubleshooting docs
├── data/                   # Runtime SQLite DBs, JSON stores, progress checkpoints, exports (gitignored/mutable)
└── tests/                  # pytest (Python) & node:test (JavaScript) suites
```

## Layer Responsibilities & Dependency Direction

```text
Frontend (static/spa/)
   │  fetch / SSE / EventSource
   ▼
Routes (routes/*.py — 22 Blueprints)
   │  validates HTTP inputs, delegates work, returns JSON / HTML / send_file
   ▼
Services & Workers (services/*.py)
   │  orchestrates jobs, caches, DB stores, AI, Excel export, validation
   ▼
Scrapers & PDF Engine (scraper/*.py, pdf_generator/)
   │  HTTP/Selenium extraction, portal adapters, ReportLab rendering
   ▼
Storage (data/*.db, data/*.json, data/progress/, data/auto_extraction_exports/)
```

### Strict Dependency Rules
1. **`app.py`** initializes Flask, registers `routes.BLUEPRINTS`, configures extensions (`app.extensions["search_excel_dataframe"]`, `app.extensions["save_search_export_records"]`), resets stale running jobs on startup, and re-exports symbols needed by tests.
2. **`routes/*.py`** must not contain heavy business logic or background worker loops; delegate to `services/`.
3. **`services/*.py`** must never import `app` or `routes.*` directly. For test `patch()` compatibility on `app.<SYMBOL>`, workers use `_app_override(name, default)` via `sys.modules.get("app")`.
4. **Cross-cutting shared helpers** live in `services/app_helpers.py` (shell rendering, email/row helpers, upload parsing) and `services/excel_export_service.py` (18-column Excel contract, deduplication, export persistence).

## Background Worker Model

Long-running operations (Auto-Extract Contacts, Multi-Portal Search, Google Maps Discovery, Ausbildungen Updater, Bulk Email Sending, LinkedIn JobSpy, BundesAPI Discovery) run in daemon threads managed by worker modules in `services/`:
- State is tracked in thread-safe in-memory dicts protected by `threading.Lock` / `RLock` and persisted to disk (`data/progress/*.json` or SQLite).
- Frontend polls `/status/<job_id>` or subscribes to SSE streams (`/api/search/stream`, `/api/jobs/<id>/stream`, `/api/whatsapp/stream`).
- Cooperative cancellation and pause/resume use `threading.Event` and persisted job flags (`stop_requested`, `paused`, `continue_requested`).
