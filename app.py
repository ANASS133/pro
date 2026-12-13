"""JobScout Flask application entrypoint, configuration, and Blueprint registration."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from flask import Flask

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

from routes import (  # noqa: E402
    ai_settings_bp,
    ausbildungen_bp,
    auto_extraction_bp,
    autofill_bp,
    bundesapi_bp,
    campaigns_bp,
    clients_bp,
    conductor_bp,
    cover_letters_bp,
    dashboard_profiles_bp,
    email_campaigns_bp,
    enhancements_bp,
    google_maps_bp,
    health_bp,
    jobs_bp,
    linkedin_bp,
    pages_bp,
    parallel_scrape_bp,
    pdf_bp,
    search_bp,
    supabase_onboarding_bp,
    whatsapp_bp,
)
from scraper.application_form_discovery import normalize_job_opportunity_row  # noqa: E402, F401
from scraper.working_email_extractor import WorkingEmailExtractor  # noqa: E402, F401
from services.ai_provider_manager import ai_manager  # noqa: E402
from services.app_helpers import (  # noqa: E402, F401
    _extract_company_from_row,
    _extract_email_from_row,
    _extract_valid_emails_from_records,
    _is_valid_email,
    _parse_excel_rows,
    _render_email_template_with_row,
)
from services.auto_extraction_worker import (  # noqa: E402, F401
    AUTO_JOBS_STORE_PATH,
    PROGRESS_DIR,
    _create_auto_extraction_job,
    _is_job_finished,
    _load_auto_extraction_jobs_from_disk,
    _persist_job_progress,
    _recover_auto_job_from_progress,
    _run_auto_extraction_job,
    _save_auto_extraction_jobs_to_disk,
    _sync_auto_job_quality_counters,
    _sync_progress_into_job,
    auto_extraction_cancel_events,
    auto_extraction_jobs,
    auto_extraction_jobs_lock,
    auto_extraction_run_tokens,
    auto_extraction_status,
    auto_extraction_threads,
    auto_extraction_threads_lock,
    extraction_status,
    normalize_job_platform,
    status_lock,
)
from services.ausbildungen_worker import (  # noqa: E402, F401
    _create_ausbildungen_update_job,
    _get_running_ausbildungen_update_for_file,
    _run_ausbildungen_update_job,
    ausbildungen_update_jobs,
    ausbildungen_update_jobs_lock,
)
from services.bulk_email_worker import (  # noqa: E402, F401
    EMAIL_CAMPAIGN_ASSET_DIR,
    email_send_jobs,
    email_send_jobs_lock,
)
from services.excel_export_service import (  # noqa: E402, F401
    AUTO_EXTRACTION_EXPORT_DIR,
    DOWNLOAD_EXPORT_DIR,
    EXCEL_EXPORT_COLUMNS,
    EXPORT_BACKUP_DIR,
    GOOGLE_MAPS_EXPORT_DIR,
    _build_download_filename,
    _build_excel_export_dataframe,
    _build_job_dedupe_key,
    _export_quality_metrics,
    _invalidate_export_files_cache,
    _is_valid_export_url,
    _list_auto_extraction_export_files,
    _merge_job_records,
    _neutralize_excel_formula,
    _prepare_download_jobs,
    _save_auto_extraction_export_records,
    _write_quality_workbook,
)
from services.google_maps_worker import (  # noqa: E402, F401
    _build_unified_export_rows,
    _create_google_maps_job,
    _save_google_maps_export,
    google_maps_jobs,
    google_maps_jobs_lock,
)
from services.job_store import job_store  # noqa: E402
from services.pdf_session_store import (  # noqa: E402, F401
    PDF_GENERATOR_FRONTEND_DIR,
    PDF_GENERATOR_OUTPUT_DIR,
    PDF_GENERATOR_RUNTIME_DIR,
    PDF_GENERATOR_TEMP_DIR,
    PDF_GENERATOR_UPLOAD_DIR,
    PDF_LAYOUT_DEFAULTS,
    _pdf_sessions,
    get_email_transfer_session,
    save_email_transfer_session,
)
from services.search_state import (  # noqa: E402, F401
    SEARCH_CACHE_FILE,
    _load_search_cache_from_disk,
    _load_search_runs_from_disk,
    _save_search_cache_to_disk,
    _save_search_runs_to_disk,
    search_cache,
    search_runs,
    search_runs_lock,
)
SEARCH_RUNS_STORE_PATH = Path("data") / "progress" / "search_runs.json"
from routes.search import _fetch_combined_jobs  # noqa: E402, F401

CAPTCHA_USERID = os.getenv("TRUECAPTCHA_USERID", "").strip()
CAPTCHA_APIKEY = os.getenv("TRUECAPTCHA_APIKEY", "").strip()
SUPABASE_URL = os.getenv("VITE_SUPABASE_URL", os.getenv("SUPABASE_URL", ""))
SUPABASE_ANON_KEY = os.getenv("VITE_SUPABASE_ANON_KEY", os.getenv("SUPABASE_ANON_KEY", ""))

FIREBASE_CONFIG = {
    "apiKey": os.getenv("FIREBASE_API_KEY", ""),
    "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", ""),
    "projectId": os.getenv("FIREBASE_PROJECT_ID", ""),
    "storageBucket": os.getenv("FIREBASE_STORAGE_BUCKET", ""),
    "messagingSenderId": os.getenv("FIREBASE_MESSAGING_SENDER_ID", ""),
    "appId": os.getenv("FIREBASE_APP_ID", ""),
}


def _prepare_bundesapi_results(rows):
    """Enrich matches from existing sources without rewriting any collected file."""
    from services.contamination_detector import (
        attach_contact_provenance,
        detect_and_clean_cross_employer_contamination,
    )
    from services.vacancy_identity import merge_vacancies

    merged = merge_vacancies(rows)
    prepared = [
        attach_contact_provenance(
            {**row, **normalize_job_opportunity_row(row)},
            source_url=row.get("job_listing_url", ""),
            extraction_method="bundesapi",
            email_verified=False,
        )
        for row in merged
    ]
    cleaned, _ = detect_and_clean_cross_employer_contamination(prepared)
    for row in cleaned:
        row["email_verified"] = False
    return cleaned


def create_app(config: Optional[Dict[str, Any]] = None) -> Flask:
    """Application Factory for JobScout Flask backend."""
    app_instance = Flask(__name__)
    app_instance.secret_key = os.getenv("SECRET_KEY", "change-me-local")
    if config:
        app_instance.config.update(config)

    for bp in (
        health_bp,
        jobs_bp,
        pdf_bp,
        enhancements_bp,
        autofill_bp,
        campaigns_bp,
        clients_bp,
        supabase_onboarding_bp,
        ai_settings_bp,
        whatsapp_bp,
        conductor_bp,
        cover_letters_bp,
        ausbildungen_bp,
        dashboard_profiles_bp,
        email_campaigns_bp,
        google_maps_bp,
        pages_bp,
        parallel_scrape_bp,
        auto_extraction_bp,
        search_bp,
        bundesapi_bp,
        linkedin_bp,
    ):
        app_instance.register_blueprint(bp)

    app_instance.extensions["bundesapi_prepare_results"] = _prepare_bundesapi_results
    app_instance.extensions["bundesapi_excel_dataframe"] = _build_excel_export_dataframe
    app_instance.extensions["save_search_export_records"] = _save_auto_extraction_export_records
    app_instance.extensions["search_excel_dataframe"] = _build_excel_export_dataframe

    @app_instance.context_processor
    def inject_global_template_context():
        return {
            "supabase_url": SUPABASE_URL,
            "supabase_anon_key": SUPABASE_ANON_KEY,
            "initial_section": "search",
        }

    return app_instance


for _dir in (
    PDF_GENERATOR_RUNTIME_DIR,
    PDF_GENERATOR_UPLOAD_DIR,
    PDF_GENERATOR_TEMP_DIR,
    PDF_GENERATOR_OUTPUT_DIR,
    PROGRESS_DIR,
    DOWNLOAD_EXPORT_DIR,
    AUTO_EXTRACTION_EXPORT_DIR,
    EMAIL_CAMPAIGN_ASSET_DIR,
    GOOGLE_MAPS_EXPORT_DIR,
):
    Path(_dir).mkdir(parents=True, exist_ok=True)

app = create_app()

try:
    _interrupted_count = job_store.reset_stale_jobs()
    if _interrupted_count > 0:
        logger.info("Reset %s stale running jobs on startup.", _interrupted_count)
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        from services.bundesapi_discovery import bundesapi_discovery as _ba_disc
        _ba_recovered = _ba_disc.recover_orphaned_jobs()
        if _ba_recovered > 0:
            logger.info("Recovered %s orphaned BundesAPI jobs on startup.", _ba_recovered)
except Exception as _exc:
    logger.warning("Could not reset stale jobs: %s", _exc)

if not CAPTCHA_USERID:
    logger.warning("TRUECAPTCHA_USERID is not set; auto-captcha solving will be disabled.")
if not CAPTCHA_APIKEY:
    logger.warning("TRUECAPTCHA_APIKEY is not set; auto-captcha solving will be disabled.")
if not ai_manager.is_configured:
    logger.info("Central AI Provider Manager: Using local offline mode or awaiting key in AI Settings.")


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    debug_mode = os.getenv("FLASK_DEBUG", "True").lower() in ("1", "true", "yes")
    use_reloader = os.getenv("FLASK_USE_RELOADER", "false").lower() in ("1", "true", "yes")
    try:
        app.run(host="127.0.0.1", port=port, debug=debug_mode, use_reloader=use_reloader)
    except OSError as e:
        if "10038" not in str(e) and "10048" in str(e):
            logger.warning("Port %s is occupied, falling back to port %s", port, port + 1)
            app.run(host="127.0.0.1", port=port + 1, debug=debug_mode, use_reloader=use_reloader)
