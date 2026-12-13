# Arbeitsagentur Ausbildung engine

## Performance update (13 December 2026)

The current pipeline discovers and commits listing pages first, then resolves details from a bounded queue and a durable raw-detail cache. Website enrichment is deferred by default and can be started separately with **Extract employer contacts** / `POST /api/bundesapi/jobs/{id}/enrich`, without repeating JSON requests. Live previews and partial downloads are available while details are pending. The configured concurrency remains 1; authorization and request-rate settings were not increased. See [the measured performance report](BUNDESAPI_PERFORMANCE.md) for the 259-row cold/warm benchmark, phase times, memory, limitations and test evidence.

Implemented in `services/bundesapi_client.py` and `services/bundesapi_discovery.py` using Python requests directly. No Docker, clone, OpenStreetMap or Overpass dependency was added. Google Maps remains employer discovery. BundesAPI discovers advertised Arbeitsagentur vacancies. Existing sources remain available. No JobSpy scraping implementation was found in this checkout; this change does not create or replace a LinkedIn integration.

## Access verification (12 December 2026)

Technical documentation: https://github.com/bundesAPI/jobsuche-api (read directly, not cloned).

Four bounded diagnostic requests succeeded: two nationwide searches (two results each), plus one detail request for each search. No bulk collection was started or source fixtures containing contacts saved.

| Search | HTTP | Reported matching vacancies | First sample start |
| --- | --- | --- | --- |
| Fachinformatiker Anwendungsentwicklung | 200 | 1,055 | 2027-08-01 |
| Pflegefachmann | 200 | 4,104 | 2027-04-01 |

Verified search: `GET https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs`. Header: `X-API-Key: jobboerse-jobsuche`, with `Accept: application/json`. No OAuth token was required for those diagnostic requests. This public client identifier does not establish permission to collect data.

Verified parameters: `was`, `angebotsart=4`, `page=1`, `size=2`; no `wo` for nationwide search. Additional documented filters implemented: `wo`, `umkreis`, `veroeffentlichtseit` (0–100 days), `arbeitgeber`, `pav`, `zeitarbeit`. These additional filters were not all tested live. Pagination and retries are covered by simulated contract tests. The client uses a conservative ceiling of 100 pages and 100 items/page, informed by community reports, not an official quota or a live boundary test. Never assume this is a permitted request rate.

Actual search root: `ergebnisliste`, `maxErgebnisse`, `page`, `size`, `facetten`. Items expose `referenznummer`, `firma`, `stellenangebotsTitel`, `stellenlokationen[].adresse`, `eintrittszeitraum.von`, `veroeffentlichungszeitraum.von`, `datumErsteVeroeffentlichung` and sometimes `externeURL` (capital URL).

Verified details: `GET .../pc/v4/jobdetails/{standard-base64-reference}` (URL encoded). Both diagnostic detail calls returned HTTP 200, adding `stellenangebotsBeschreibung`. Neither sample exposed structured contact objects. Optional fields must remain optional. Description emails and telephone links are extracted when supplied, then passed through the existing contact validation and classification systems. External listing URLs are stored as listings; they are not declared verified application forms. No CAPTCHA/contact-protection endpoint or bypass is used.

## Authorization and settings

The BA terms, updated 10 November 2026, prohibit unauthorized automated API collection in section 2a(3): https://www.arbeitsagentur.de/nutzungsbedingungen . A published BA response also states that use of this API in another application is not allowed under the standard terms: https://fragdenstaat.de/anfrage/logische-jobsuche-auf-der-seite-bundesagentur-fuer-arbeit-und-ueber-die-schnittstelle-bund-dev/ . The repository is community documentation, not a grant from BA. Third-party distribution is addressed separately through HR-BA-XML agreements in section 6b of the terms.

Nothing is configured through `.env`. Open **Settings (`/ai-settings`) → BundesAPI**. It has two separate cards:

- **BundesAPI authorization**: the operator confirms they hold BA authorization for automated collection in JobScout. Collection is disabled until confirmed and can be turned off again at any time. No reference number, document or credential is requested, stored or invented; only the confirmation and its timestamp are kept. Saving technical settings never changes it.
- **BundesAPI technical settings**: minimum seconds between requests (0.5–60, default 1), retries on temporary failures (0–5, default 3), results per page (1–100, default 100), pages per category (1–100, default 100) and the default result limit (blank means all accessible results; default 100). Concurrency is fixed at 1: requests are serial and only one discovery job runs at a time. Use your authorization's lower limits where applicable.

Both are stored in `data/bundesapi_settings.json` and apply to the next request without restarting. Page size and page count settings are ceilings that API callers cannot exceed. There is no official request quota established by the diagnostic tests. Do not enable unrestricted collection based solely on successful HTTP responses; start with a single category and a small result limit.

API:

- `GET /api/bundesapi/settings`, `POST /api/bundesapi/settings`: technical settings only (unknown keys are rejected).
- `POST /api/bundesapi/authorization` with `{"confirmed": true|false}`: the authorization confirmation only.

## Controls

Open **Ausbildungen → Arbeitsagentur Ausbildung discovery (BundesAPI)**. Choose all 48 catalog categories or one category, location (blank means Germany), earliest start date (default 2027-01-01), result limit (default 100; blank means all results accessible within configured page limits), and whether to retain unknown start dates. Progress shows accepted/scanned/duplicate counts, category and page; cancel and resume survive browser refresh. The browser remembers the latest job ID. Server restart recovery is explicit through Resume.

API:

- `GET /api/bundesapi/status`: authorization state, technical settings, catalog and defaults.
- `POST /api/bundesapi/jobs`: JSON filters. Supported keys: `category_ids`, `location`, `radius`, `published_since`, `start_from`, `include_unknown_start`, `page_size`, `max_pages`, `max_results`, `employer`, `temporary_agencies`, `private_agencies`, `fetch_details`, `crawl_websites`.
- `GET /api/bundesapi/jobs/{id}`: progress, coverage, error and effective filters.
- `POST /api/bundesapi/jobs/{id}/cancel`: cooperative cancellation. In-flight HTTP/crawler requests finish within their existing timeouts; cancellation does not falsely mark a running worker finished.
- `POST /api/bundesapi/jobs/{id}/resume`: resumes cancelled, interrupted or failed work using its original filters. Finished/limited work requires a new job to change limits.
- `POST /api/bundesapi/jobs/{id}/enrich`: runs the separate HTTP-only employer-contact stage on saved rows; no listing/detail refetch. Rows without an evidenced employer website are explicitly left for the existing Find Emails workflow.
- `GET /api/bundesapi/jobs/{id}/results?offset=0&limit=100`: JSON, up to 500 rows per response.
- `GET /api/bundesapi/jobs/{id}/results?format=xlsx`: existing Excel schema with existing contact provenance checks.

The existing combined search accepts `source=bundesapi` for catalog professions. Authorized catalog Ausbildung searches through the existing Arbeitsagentur runner use this adapter; other legacy searches keep their existing behavior. The dedicated engine requires permission regardless of source.

## Persistence, enrichment and coverage

`data/bundesapi.sqlite3` stores accepted full records, seen references and cursor checkpoints transactionally in separate tables. Saving a cursor does not rewrite the full accumulated dataset. Pending page contents are persisted so resume continues at the exact unfinished item without relying on a changed search page. A detail failure preserves that item for retry; withdrawn (404/410) jobs are omitted. Explicitly expired or foreign-only jobs and starts earlier than the filter are excluded. Unknown start dates are excluded unless selected. A returned live listing is not a guarantee it remains open after collection; refresh before applying.

Website crawling no longer blocks JSON discovery. When explicitly requested, verified employer websites use the existing HTTP `FastWebCrawler`; identities and website/company/city combinations are checked before reuse. Missing websites are marked for employer discovery through the existing Find Emails workflow. No Selenium/Chromium path is used for BundesAPI JSON. Existing contact classification and provenance checks are retained; finding an email does not verify deliverability. No outbound emails are sent.

The dedicated results endpoint reads only its own job's rows and applies the existing normalization/export contract. It does not merge historical exports or unrelated searches. JSON pagination reads only the requested SQLite range. Different vacancy identities/start dates remain distinct through the existing downstream vacancy merge; emails and common application forms do not identify vacancies. Excel downloads retain the existing column contract; richer descriptions, publication dates, reference numbers, locations, detail status and provenance remain in SQLite/JSON. Canonical exports are not overwritten by the dedicated engine. The combined-search adapter streams and checkpoints partial rows before continuing through the existing final relevance/deduplication/export checks.

`completed` means every selected query exhausted its accessible page window. `limited` explicitly reports configured result caps or per-category page-window truncation. It never claims all German vacancies were retrieved beyond that window. Queries are run serially with spacing, bounded retries, Retry-After handling, denial fail-fast, schema checks and error logs. No alternate endpoint, proxy or geographic partition is used to evade access restrictions. Result order upstream may change during collection; resume preserves already fetched pages, but the API offers no verified snapshot token for later pages.

Run offline tests with `.venv/Scripts/python.exe -m pytest tests/test_bundesapi.py tests/test_bundesapi_routes.py -q`. Run the bounded live probe, after confirming authorization in Settings, with `.venv/Scripts/python.exe tools/bundesapi_probe.py`. The probe does not enable bulk collection or save contacts.
