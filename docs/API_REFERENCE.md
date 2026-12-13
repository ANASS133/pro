# API Reference

All 299 non-static HTTP routes are organized into 22 Flask Blueprints in `routes/`.

## Blueprint Summary

| Blueprint | Module | Routes | Responsibility |
| :--- | :--- | :---: | :--- |
| `pages` | `routes/pages.py` | 11 | SPA shell routes (`/`, `/ausbildungen`, `/dashboard`, `/money`, `/firebase`, `/supabase`, `/autofill`, `/autofill-hub`, `/google-maps`, `/job/<refnr>`) |
| `health` | `routes/health.py` | 4 | `/health`, `/api/health`, `/api/health/live`, `/api/system/resources` |
| `search` | `routes/search.py` | 16 | `/search`, `/api/search`, `/api/search/stream`, `/api/search/download`, `/api/search/sources*`, `/api/search/runs/*`, `/api/profession/classify`, portal search endpoints |
| `jobs` | `routes/jobs.py` | 11 | `/api/jobs*`, `/api/scraper/batch/*`, `/api/scraper/network/status`, `/api/scraper/proxy/status` |
| `auto_extraction` | `routes/auto_extraction.py` | 36 | `/api/inline/auto-jobs/*`, `/api/inline/start-auto-extraction`, `/api/inline/auto-jobs/challenges/*`, legacy `/extract_emails`, `/auto_extract_emails`, `/download_*` |
| `bundesapi` | `routes/bundesapi.py` | 10 | `/api/bundesapi/status`, `/settings`, `/authorization`, `/jobs*` |
| `linkedin` | `routes/linkedin_jobs.py` | 7 | `/api/linkedin/status`, `/jobs*` |
| `google_maps` | `routes/google_maps.py` | 10 | `/api/google-maps/start`, `/discover`, `/status/<id>`, `/extract/<id>`, `/stop/<id>`, `/resume/<id>`, `/download/<id>`, `/export/<id>/<fmt>`, `/checkpoints`, `/engine-status` |
| `parallel_scrape` | `routes/parallel_scrape.py` | 5 | `/api/parallel-scrape/start`, `/status/<id>`, `/collect-emails/*`, `/download/*`, `/use-for-anschreiben/*` |
| `ausbildungen` | `routes/ausbildungen.py` | 10 | `/api/ausbildungen/files`, `/availability`, `/merge`, `/update*`, `/file/<filename>/*` |
| `cover_letters` | `routes/cover_letters.py` | 29 | `/create-anschreibens`, `/pdf*`, `/api/ai-generate-anschreiben`, `/api/ai-refine-anschreiben`, `/api/generate-pdfs`, `/api/preview-pdf`, `/api/upload-excel`, `/api/create-anschreibens/*` |
| `pdf_routes` | `routes/pdf_routes.py` | 8 | `/api/pdf/fonts`, `/din5008-presets`, `/stream-preview`, `/ats-tailor`, `/ats-heatmap`, `/batch-ats-eval`, `/culture-vibe`, `/golden-hook` |
| `email_campaigns` | `routes/email_campaigns.py` | 18 | `/send-emails`, `/send`, `/send-email`, `/send-bulk`, `/api/campaign/save`, `/api/send-emails/*`, `/api/send-bulk/*` (incl. `/verify-emails`) |
| `campaigns` | `routes/campaigns.py` | 4 | `/api/campaigns`, `/api/campaigns/<id>`, `/api/campaigns/<id>/attachments/<att_id>` |
| `dashboard_profiles` | `routes/dashboard_profiles.py` | 7 | `/api/profile/<id>`, `/api/firebase/*`, `/api/dashboard/campaigns`, `/api/campaign/delete/<id>`, `/dashboard/delete/<id>` |
| `clients` | `routes/clients.py` | 15 | `/api/clients*`, `/api/clients/<id>/documents*`, `/api/clients/<id>/reparse`, `/api/clients/ingest-cv`, `/api/profiles/active` |
| `autofill` | `routes/autofill.py` | 36 | `/api/autofill/profiles*`, `/api/autofill/corrections*`, `/api/autofill/map-fields`, `/api/autofill/queue`, `/api/autofill/log-application`, `/api/autofill/ingest-cv`, plus legacy `/api/profiles*`, `/api/corrections*`, `/api/map-fields` |
| `ai_settings` | `routes/ai_settings.py` | 8 | `/ai-settings`, `/ki-einstellungen`, `/api/ai/settings`, `/api/ai/test-connection`, `/api/ai/usage`, `/api/ai/reset-cache`, `/api/ai/bridge-autofill` |
| `conductor` | `routes/conductor.py` | 20 | `/api/conductor/status`, `/settings`, `/run-cycle`, `/emergency-stop`, `/engine/toggle`, `/clients*`, `/tasks*`, `/matches*`, `/email-monitor/*`, `/whatsapp/*` |
| `whatsapp` | `routes/whatsapp.py` | 25 | `/whatsapp`, `/whatsapp-support`, `/api/whatsapp/webhook`, `/stream`, `/conversations*`, `/knowledge-base*`, `/settings`, `/metrics`, `/audit-logs` |
| `supabase_onboarding` | `routes/supabase_onboarding.py` | 4 | `/api/supabase/onboard-candidate`, `/onboarding-status*`, `/candidate-by-application/<id>` |
| `enhancements` | `routes/enhancements.py` | 6 | `/api/email/analyze-spam`, `/api/email/follow-up/draft`, `/api/email/follow-ups`, `/api/map-data`, `/api/scraper/detect-tech`, `/api/scraper/google-maps` |

## Key Endpoint Flows

- **Search & Export:** `GET /api/search/stream` (SSE) → `GET /api/search/runs/<search_run_id>` → `GET /api/search/download?search_run_id=...`
- **Auto-Extract Contacts:** `POST /api/inline/auto-jobs/start` → `GET /api/inline/auto-jobs/status/<job_id>` → `GET /api/inline/auto-jobs/download/<job_id>`
- **CAPTCHA Challenge:** `GET /api/inline/auto-jobs/challenges/<job_id>` → `POST /api/inline/auto-jobs/challenges/solve` or `/solve-truecaptcha` or `/skip`
- **Anschreiben & Email Transfer:** `POST /api/create-anschreibens/build-from-source` → `POST /api/generate-pdfs` → `POST /api/prepare-email-transfer` → `POST /api/send-bulk/start`
