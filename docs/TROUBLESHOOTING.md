# Troubleshooting

## Startup & Blueprint Issues
- **`BuildError` in Jinja templates (`Could not build url for endpoint ...`):** Ensure `url_for()` uses Blueprint-qualified endpoint names (e.g. `pages.index`, `cover_letters.create_anschreibens`, `email_campaigns.send_emails`, `search.search`).
- **Circular import on startup:** Never import `app` or `routes.*` from `services/`. Use `_app_override(name, default)` for runtime test-patch hooks and `routes/__init__.py` for Blueprint registration.

## Auto-Extract Contacts & CAPTCHA
- **Job stuck in `Running` after crash/restart:** `app.py` resets stale running jobs on startup (`_load_auto_extraction_jobs_from_disk()`). You can also stop/resume via `/api/inline/auto-jobs/stop/<job_id>` or `/continue/<job_id>`.
- **TrueCaptcha returns `503`:** Set `TRUECAPTCHA_USERID` and `TRUECAPTCHA_APIKEY` in `.env` and restart the server.
- **Wrong Excel rows downloaded:** Pass `search_run_id` or `job_id` explicitly; verify `filter` query param (`all`, `email`, `form`, `both`).

## AI Generation & PDF
- **503 / `API_KEY_INVALID` during Anschreiben generation:** Verify `GEMINI_API_KEY` or `OPENAI_API_KEY` in `.env` or `/ai-settings`, and test via `POST /api/ai/test-connection`.
- **Missing autofill bridge:** Ensure `ai-job-autofill/server/server.js` is running if using Chrome extension live form filling.

## Windows PowerShell Notes
- Use `;` instead of `&&` when chaining commands in Windows PowerShell 5.1.
- Always invoke Python through `.\.venv\Scripts\python.exe`.

## Offline Test Guard (`responses`)
- `tests/conftest.py` blocks unmocked outbound HTTP requests via `responses` (`TEST_BLOCK_NETWORK=true`). If a test fails with `Connection refused by Responses`, register a `responses.add(...)` mock or patch `requests` in that test. To temporarily disable the guard for manual live debugging, set `TEST_BLOCK_NETWORK=false`.

## Fuzzy Employer De-duplication (`rapidfuzz`)
- Controlled by `FUZZY_EMPLOYER_DEDUP_ENABLED=true` and `FUZZY_EMPLOYER_NAME_THRESHOLD=88` in `config.py`. Uses `rapidfuzz` when installed and falls back to `difflib.SequenceMatcher` if missing. Fuzzy matching always requires a matching city/PLZ or verified employer domain and never merges on company name alone.

## Email Verification (`reacherhq/check-if-email-exists`)
- Disabled by default (`EMAIL_VERIFICATION_ENABLED=false`). Run the standalone Docker service (`docker run --rm -p 127.0.0.1:8080:8080 reacherhq/check-if-email-exists:latest`) and set `EMAIL_VERIFICATION_ENABLED=true` + `REACHER_URL=http://127.0.0.1:8080`.
- If the Docker container is stopped or times out (`REACHER_TIMEOUT_SECONDS=5.0`), recipients are marked `unknown` and bulk email sending is never blocked.

## WeasyPrint PDF Renderer on Windows
- Controlled by `PDF_RENDERER=auto|weasyprint|selenium` in `config.py`.
- If `import weasyprint` fails with `OSError: cannot load library 'libgobject-2.0-0'`, install the GTK3/Pango Windows runtime (or MSYS2 `mingw-w64-x86_64-pango` added to `PATH`), or set `PDF_RENDERER=selenium`. In `auto` mode, JobScout automatically falls back to Selenium/Chrome.

## Huey Background Task Queue
- If `HUEY_ENABLED=true` and jobs stay queued without progressing, start the Huey consumer on Windows with:
  `.\.venv\Scripts\python.exe -m huey.bin.huey_consumer services.task_queue.huey`
- For tests or single-process debugging, set `HUEY_IMMEDIATE=true` or `HUEY_ENABLED=false`.

## crawl4ai Website Crawler (`CRAWLER_BACKEND`)
- Controlled by `CRAWLER_BACKEND=current|crawl4ai` (default `current`).
- Requires `crawl4ai==0.9.6` from `requirements-optional.txt` and `crawl4ai-setup` (Playwright browser install). If `crawl4ai` is not installed or fails on a URL, JobScout automatically falls back to `current` (`requests.Session`).

## docling CV Parser (`CV_PARSER_BACKEND`)
- Controlled by `CV_PARSER_BACKEND=current|docling` (default `current`).
- Requires `docling-slim==2.158.0` from `requirements-optional.txt`. If missing or failing at runtime, `CVParser.extract_text_from_pdf` automatically falls back to PyMuPDF / pdfplumber / pypdf.
