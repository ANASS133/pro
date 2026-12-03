import copy
import csv
import io
import base64
import html
import logging
import os
import threading
import time
import json
import queue
import re
import shutil
import uuid
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import pandas as pd
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    stream_with_context,
    url_for,
)
from werkzeug.utils import secure_filename

from email_sender import EmailSender
from scraper.enhanced_api_scraper import EnhancedJobScraper
from scraper.ausbildung_de_scraper import AusbildungDeScraper
from scraper.azubiyo_scraper import AzubiyoScraper
from scraper.aubi_plus_scraper import AubiPlusScraper
from scraper.ihk_scraper import IhkScraper
from scraper.google_maps_scraper import GoogleMapsBusinessScraper
from scraper.working_email_extractor import WorkingEmailExtractor
from scraper.application_form_discovery import (
    normalize_job_opportunity_row,
)
from services.manual_captcha_service import (
    get_manual_captcha_manager,
    ManualCaptchaManager,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Public Excel contract only. Backend/extraction records intentionally retain
# their richer schema and are projected to these columns only when writing XLSX.
EXCEL_EXPORT_COLUMNS: List[str] = [
    "title",
    "company",
    "arbeitsgeber",
    "city",
    "location",
    "start_date",
    "email",
    "email_type",
    "phone",
    "contact_person",
    "anrede",
    "job_listing_url",
    "employer_website",
    "direct_application_url",
    "form_link",
    "application_method",
    "source",
    "extraction_status",
]

load_dotenv()

from routes import (
    autofill_bp,
    enhancements_bp,
    health_bp,
    jobs_bp,
    pdf_bp,
    campaigns_bp,
    clients_bp,
    supabase_onboarding_bp,
    ai_settings_bp,
    whatsapp_bp,
    conductor_bp,
    cover_letters_bp,
    search_bp,
)
from services.job_store import job_store
from services.ai_provider_manager import ai_manager
from services.profession_intelligence import profession_intelligence
from services.geographic_batching import geographic_batching
from services.pdf_session_store import (
    _pdf_sessions,
    _email_transfer_sessions,
    PDF_LAYOUT_DEFAULTS,
    save_email_transfer_session,
    get_email_transfer_session,
)
from services.search_state import search_cache, search_runs, search_runs_lock

def create_app(config: Optional[Dict[str, Any]] = None) -> Flask:
    """Application Factory for JobScout Flask backend."""
    app_instance = Flask(__name__)
    app_instance.secret_key = os.getenv("SECRET_KEY", "change-me-local")
    if config:
        app_instance.config.update(config)

    app_instance.register_blueprint(health_bp)
    app_instance.register_blueprint(jobs_bp)
    app_instance.register_blueprint(pdf_bp)
    app_instance.register_blueprint(enhancements_bp)
    app_instance.register_blueprint(autofill_bp)
    app_instance.register_blueprint(campaigns_bp)
    app_instance.register_blueprint(clients_bp)
    app_instance.register_blueprint(supabase_onboarding_bp)
    app_instance.register_blueprint(ai_settings_bp)
    app_instance.register_blueprint(whatsapp_bp)
    app_instance.register_blueprint(conductor_bp)
    app_instance.register_blueprint(cover_letters_bp)
    app_instance.register_blueprint(search_bp)

    return app_instance

app = create_app()

import sys
from services.conductor_engine import conductor_engine
if "unittest" not in sys.modules and "pytest" not in sys.modules and os.getenv("DISABLE_CONDUCTOR_DAEMON", "false").lower() not in ("true", "1", "yes"):
    try:
        conductor_engine.start()
    except Exception as _cond_err:
        logger.warning(f"Could not start JobScout Conductor daemon: {_cond_err}")

# Reset any uncompleted jobs from previous server run
try:
    interrupted_count = job_store.reset_stale_jobs()
    if interrupted_count > 0:
        logger.info(f"Reset {interrupted_count} stale running jobs on startup.")
except Exception as _exc:
    logger.warning(f"Could not reset stale jobs: {_exc}")

CAPTCHA_USERID = os.getenv("TRUECAPTCHA_USERID", "").strip()
CAPTCHA_APIKEY = os.getenv("TRUECAPTCHA_APIKEY", "").strip()
SUPABASE_URL = os.getenv("VITE_SUPABASE_URL", os.getenv("SUPABASE_URL", ""))
SUPABASE_ANON_KEY = os.getenv("VITE_SUPABASE_ANON_KEY", os.getenv("SUPABASE_ANON_KEY", ""))

@app.context_processor
def inject_global_template_context():
    return {
        "supabase_url": SUPABASE_URL,
        "supabase_anon_key": SUPABASE_ANON_KEY,
        "initial_section": "search",
    }

if not CAPTCHA_USERID:
    logger.warning("TRUECAPTCHA_USERID is not set; auto-captcha solving will be disabled.")

if not CAPTCHA_APIKEY:
    logger.warning("TRUECAPTCHA_APIKEY is not set; auto-captcha solving will be disabled.")

if not ai_manager.is_configured:
    logger.info("Central AI Provider Manager: Using local offline mode or awaiting key in AI Settings.")

status_lock = threading.Lock()
# search_cache imported from services.search_state

extraction_status = {
    "is_running": False,
    "stop_requested": False,
    "paused": False,
    "continue_requested": False,
    "current_index": 0,
    "total_jobs": 0,
    "captcha_needed": False,
    "captcha_solved": False,
    "jobs": [],
    "last_error": "",
}

auto_extraction_status = {
    "is_running": False,
    "stop_requested": False,
    "paused": False,
    "continue_requested": False,
    "current_index": 0,
    "total_jobs": 0,
    "emails_found": 0,
    "captchas_solved": 0,
    "failed": 0,
    "jobs": [],
    "last_error": "",
}

PDF_GENERATOR_DIR = Path("pdf_generator").resolve()
PDF_GENERATOR_FRONTEND_DIR = PDF_GENERATOR_DIR / "frontend"
PDF_GENERATOR_SERVICES_DIR = PDF_GENERATOR_DIR / "services"
PDF_GENERATOR_RUNTIME_DIR = (Path("data") / "pdf_generator").resolve()
PDF_GENERATOR_UPLOAD_DIR = PDF_GENERATOR_RUNTIME_DIR / "uploads"
PDF_GENERATOR_TEMP_DIR = PDF_GENERATOR_RUNTIME_DIR / "temp"
PDF_GENERATOR_OUTPUT_DIR = PDF_GENERATOR_RUNTIME_DIR / "generated_pdfs"
DATA_DIR = Path("data")
PROGRESS_DIR = DATA_DIR / "progress"
DOWNLOAD_EXPORT_DIR = DATA_DIR / "exports"

_pdf_backend_services = None
# _pdf_sessions and _email_transfer_sessions imported from services.pdf_session_store
_email_sender_default = None
email_send_jobs_lock = threading.Lock()
email_send_jobs: Dict[str, Dict] = {}
parallel_scrape_jobs_lock = threading.Lock()
parallel_scrape_jobs: Dict[str, Dict] = {}
PARALLEL_EXPORT_DIR = Path("data") / "parallel_exports"
auto_extraction_jobs_lock = threading.RLock()
auto_extraction_threads_lock = threading.RLock()
auto_extraction_threads: Dict[str, threading.Thread] = {}
AUTO_JOBS_STORE_PATH = Path("data") / "progress" / "auto_extraction_jobs.json"
auto_extraction_jobs: Dict[str, Dict] = {}
search_runs_lock = threading.RLock()
SEARCH_RUNS_STORE_PATH = Path("data") / "progress" / "search_runs.json"
search_runs: Dict[str, Dict] = {}
ausbildungen_update_jobs_lock = threading.Lock()
ausbildungen_update_jobs: Dict[str, Dict] = {}
captcha_context_lock = threading.Lock()
captcha_context = {"scope": "", "job_id": ""}
AUTO_EXTRACTION_EXPORT_DIR = Path("data") / "auto_extraction_exports"
EMAIL_CAMPAIGN_ASSET_DIR = Path("data") / "email_campaign_assets"
google_maps_jobs_lock = threading.Lock()
google_maps_jobs: Dict[str, Dict] = {}
GOOGLE_MAPS_EXPORT_DIR = Path("data") / "google_maps_exports"

# Firebase configuration
FIREBASE_CONFIG = {
    "apiKey": os.getenv("FIREBASE_API_KEY", "AIzaSyD3xQalpdCJZK2GNCYRP8noiY5ei6oOtFw"),
    "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", "clients-9d7fe.firebaseapp.com"),
    "projectId": os.getenv("FIREBASE_PROJECT_ID", "clients-9d7fe"),
    "storageBucket": os.getenv("FIREBASE_STORAGE_BUCKET", "clients-9d7fe.firebasestorage.app"),
    "messagingSenderId": os.getenv("FIREBASE_MESSAGING_SENDER_ID", "489647859812"),
    "appId": os.getenv("FIREBASE_APP_ID", "1:489647859812:web:6f0f06a20beef2ea6a9771"),
}

_firebase_db = None

def _get_firebase_db():
    """Initialize and return Firebase Firestore database."""
    global _firebase_db
    if _firebase_db is not None:
        return _firebase_db
    
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore
        
        # Try to get default credentials or use service account
        try:
            cred = credentials.Certificate("firebase-service-account.json") if Path("firebase-service-account.json").exists() else credentials.ApplicationDefault()
        except Exception:
            # Fallback: initialize with config directly
            from firebase_admin import credentials
            cred = credentials.Certificate("firebase-service-account.json") if Path("firebase-service-account.json").exists() else credentials.ApplicationDefault()
        
        if not firebase_admin._apps:
            firebase_admin.initialize_app(cred)
        _firebase_db = firestore.client()
        return _firebase_db
    except Exception as e:
        logger.warning(f"Firebase initialization failed: {e}")
        return None

def _coerce_firebase_datetime(value):
    """Best-effort conversion for Firestore timestamps and legacy values."""
    if value is None:
        return None

    if isinstance(value, datetime):
        return value

    to_datetime = getattr(value, "to_datetime", None)
    if callable(to_datetime):
        try:
            return to_datetime()
        except Exception:
            pass

    seconds = getattr(value, "seconds", None)
    nanoseconds = getattr(value, "nanoseconds", None)
    if isinstance(seconds, (int, float)):
        try:
            if isinstance(nanoseconds, (int, float)):
                return datetime.fromtimestamp(float(seconds) + (float(nanoseconds) / 1_000_000_000))
            return datetime.fromtimestamp(float(seconds))
        except Exception:
            pass

    if isinstance(value, dict):
        raw_seconds = value.get("_seconds", value.get("seconds"))
        raw_nanos = value.get("_nanoseconds", value.get("nanoseconds", 0))
        if isinstance(raw_seconds, (int, float)):
            try:
                return datetime.fromtimestamp(float(raw_seconds) + (float(raw_nanos) / 1_000_000_000))
            except Exception:
                pass

        raw_timestamp = value.get("timestamp")
        if isinstance(raw_timestamp, str):
            try:
                return datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            except ValueError:
                pass

    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    return None

def _format_firebase_datetime(value) -> str:
    timestamp = _coerce_firebase_datetime(value)
    if timestamp is None:
        return "k. A."
    return timestamp.strftime("%d.%m.%Y %H:%M")

def _firebase_sort_timestamp(value) -> float:
    timestamp = _coerce_firebase_datetime(value)
    if timestamp is None:
        return 0.0
    try:
        return float(timestamp.timestamp())
    except Exception:
        return 0.0

def _normalize_firebase_application(document_id: str, data: Optional[Dict]) -> Dict:
    payload = dict(data or {})
    documents = payload.get("documents")
    if not isinstance(documents, list):
        documents = []
    created_at = _coerce_firebase_datetime(payload.get("createdAt"))

    payload["id"] = document_id
    payload["_source"] = "firebase"
    payload["source_label"] = "Firebase"
    payload["documents"] = documents
    payload["document_count"] = len(documents)
    payload["created_at_iso"] = created_at.isoformat() if created_at else ""
    payload["created_at_display"] = _format_firebase_datetime(created_at)
    payload["_sort_timestamp"] = _firebase_sort_timestamp(created_at)
    payload.pop("createdAt", None)
    return payload

def _get_firebase_applications():
    """Fetch all applications from Firebase Firestore."""
    try:
        db = _get_firebase_db()
        if db is None:
            return []

        docs = db.collection("applications").stream()

        applications = []
        for doc in docs:
            applications.append(_normalize_firebase_application(doc.id, doc.to_dict()))

        applications.sort(
            key=lambda item: float(item.get("_sort_timestamp") or 0.0),
            reverse=True,
        )
        return applications
    except Exception as e:
        logger.warning(f"Failed to fetch Firebase applications: {e}")
        return []


def _format_auto_export_domain_name(file_path: Path) -> str:
    stem = str(file_path.stem or "").strip()
    if not stem:
        return "unbekannt"

    parts = stem.split("_")
    if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
        parts = parts[2:]
    if parts and re.fullmatch(r"[0-9a-fA-F]{8}", parts[-1]):
        parts = parts[:-1]

    normalized = " ".join(part for part in parts if part).strip().lower()
    if normalized.startswith("ausbildung als ausbildung "):
        normalized = "ausbildung als " + normalized[len("ausbildung als ausbildung "):]
    if normalized.startswith("ausbildungsplatz als ausbildungsplatz "):
        normalized = "ausbildungsplatz als " + normalized[len("ausbildungsplatz als ausbildungsplatz "):]
    return normalized or stem.replace("_", " ").strip().lower() or "unbekannt"


_EXPORT_ROW_COUNT_CACHE: Dict[Tuple[str, int, int], int] = {}
_EXPORT_CACHE_LOCK = threading.Lock()
_EXPORT_FILES_LIST_CACHE: Dict[str, Any] = {"timestamp": 0.0, "result": []}


def _count_auto_export_rows(file_path: Path) -> Optional[int]:
    try:
        stat = file_path.stat()
        cache_key = (str(file_path.resolve()), stat.st_mtime_ns, stat.st_size)
        with _EXPORT_CACHE_LOCK:
            if cache_key in _EXPORT_ROW_COUNT_CACHE:
                return _EXPORT_ROW_COUNT_CACHE[cache_key]

        suffix = str(file_path.suffix or "").lower()
        count = None

        if suffix == ".csv":
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    lines = sum(1 for line in f if line.strip())
                    count = max(0, lines - 1)
            except Exception:
                count = int(pd.read_csv(file_path).shape[0])

        elif suffix in {".xlsx", ".xls"}:
            try:
                import openpyxl
                wb = openpyxl.load_workbook(file_path, read_only=True, keep_links=False)
                sheet = wb.active
                if sheet and sheet.max_row is not None:
                    count = max(0, sheet.max_row - 1)
                wb.close()
            except Exception:
                pass

            if count is None:
                try:
                    df = pd.read_excel(file_path)
                    count = int(df.shape[0])
                except Exception:
                    pass

        if count is not None:
            with _EXPORT_CACHE_LOCK:
                _EXPORT_ROW_COUNT_CACHE[cache_key] = count
            return count

    except Exception as exc:
        logger.warning("Could not count rows for auto extraction export %s: %s", file_path, exc)
    return None


def _list_auto_extraction_export_files() -> List[Dict]:
    now = time.time()
    with _EXPORT_CACHE_LOCK:
        if now - _EXPORT_FILES_LIST_CACHE["timestamp"] < 3.0:
            return [dict(item) for item in _EXPORT_FILES_LIST_CACHE["result"]]

    exports: List[Dict] = []
    supported_suffixes = {".xlsx", ".xls", ".csv"}

    if not AUTO_EXTRACTION_EXPORT_DIR.exists():
        return exports

    try:
        paths = sorted(
            AUTO_EXTRACTION_EXPORT_DIR.iterdir(),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except Exception:
        paths = []

    for file_path in paths:
        if not file_path.is_file():
            continue
        if str(file_path.suffix or "").lower() not in supported_suffixes:
            continue

        row_count = _count_auto_export_rows(file_path)
        exports.append(
            {
                "filename": file_path.name,
                "domain_name": _format_auto_export_domain_name(file_path),
                "row_count": row_count,
                "row_count_display": row_count if row_count is not None else "k. A.",
                "modified_at": datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%d.%m.%Y %H:%M"),
                "size_kb": round(file_path.stat().st_size / 1024, 1),
            }
        )

    with _EXPORT_CACHE_LOCK:
        _EXPORT_FILES_LIST_CACHE["timestamp"] = now
        _EXPORT_FILES_LIST_CACHE["result"] = exports

    return exports


def _invalidate_export_files_cache() -> None:
    with _EXPORT_CACHE_LOCK:
        _EXPORT_FILES_LIST_CACHE["timestamp"] = 0.0
        _EXPORT_FILES_LIST_CACHE["result"] = []




def _resolve_auto_extraction_export_path(filename: str) -> Optional[Path]:
    candidate_name = str(filename or "").strip()
    if not candidate_name:
        return None

    base_dir = AUTO_EXTRACTION_EXPORT_DIR.resolve()
    try:
        resolved = (base_dir / candidate_name).resolve()
    except Exception:
        return None

    try:
        resolved.relative_to(base_dir)
    except ValueError:
        return None

    return resolved if resolved.exists() and resolved.is_file() else None


def _load_spreadsheet_records(file_path: Path) -> List[Dict]:
    suffix = str(file_path.suffix or "").lower()
    if suffix == ".csv":
        df = pd.read_csv(file_path, dtype=str)
    elif suffix in {".xlsx", ".xls"}:
        df = pd.read_excel(file_path, dtype=str)
    else:
        raise ValueError(f"Unsupported spreadsheet type: {file_path.suffix}")

    df = df.fillna("")
    rows: List[Dict] = []
    columns = [str(column).strip() for column in df.columns]
    for _, row in df.iterrows():
        record = {column: str(row.get(column, "")).strip() for column in columns if column}
        if any(record.values()):
            rows.append(record)
    return rows


def _is_valid_export_url(value: Any) -> bool:
    candidate = str(value or "").strip()
    if not candidate or candidate.lower() in {"nan", "none", "null", "#"}:
        return False
    if any(candidate.lower().startswith(prefix) for prefix in ("javascript:", "mailto:", "data:", "blob:")):
        return False
    try:
        parsed = urlparse(candidate)
    except (TypeError, ValueError):
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc) and " " not in candidate


def _first_valid_export_url(*values: Any) -> str:
    for value in values:
        candidate = str(value or "").strip()
        if _is_valid_export_url(candidate):
            return candidate
    return ""


def _neutralize_excel_formula(value: Any) -> Any:
    """Keep untrusted export text from being interpreted as a spreadsheet formula."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip()
    if stripped.startswith(("=", "+", "-", "@")):
        leading_space_count = len(value) - len(stripped)
        return value[:leading_space_count] + "'" + stripped
    return value


def _build_excel_export_dataframe(
    records: Iterable[Dict],
    include_diagnostic_columns: bool = False,
) -> pd.DataFrame:
    """Project rich job records into the exact Excel-only 18-column contract after cross-employer contamination check."""
    from services.contamination_detector import (
        detect_and_clean_cross_employer_contamination,
        is_url_compatible_with_job,
    )
    from services.data_validator import validate_application_url
    from services.application_url_validator import is_structural_generic_homepage

    input_records = [dict(r) for r in (records or []) if isinstance(r, dict)]
    cleaned_records, _ = detect_and_clean_cross_employer_contamination(input_records)

    rows: List[Dict] = []
    for raw_record in cleaned_records:
        if not isinstance(raw_record, dict):
            continue
        normalized = normalize_job_opportunity_row(raw_record)

        normalized["job_listing_url"] = _first_valid_export_url(
            normalized.get("job_listing_url"),
            raw_record.get("job_listing_url"),
            raw_record.get("url"),
            raw_record.get("original_url"),
        )
        normalized["employer_website"] = _first_valid_export_url(
            normalized.get("employer_website"),
            normalized.get("employer_website_url"),
            raw_record.get("employer_website"),
            raw_record.get("employer_website_url"),
            raw_record.get("website"),
            raw_record.get("company_website"),
        )
        # Only use validated form_link and direct_application_url from normalize_job_opportunity_row
        normalized["form_link"] = _first_valid_export_url(
            normalized.get("form_link"),
        )
        normalized["direct_application_url"] = _first_valid_export_url(
            normalized.get("direct_application_url"),
            normalized.get("form_link"),
        )
        # Double-check that direct_application_url is never a generic employer homepage or internal portal /bewerben/ wrapper
        if normalized["direct_application_url"]:
            d_url = normalized["direct_application_url"]
            is_app_valid, _, _ = validate_application_url(d_url)
            is_azubiyo_wrapper = "azubiyo.de/stellenanzeigen/" in d_url.lower() and d_url.lower().rstrip("/").endswith("/bewerben")
            if not is_app_valid or is_structural_generic_homepage(d_url) or is_azubiyo_wrapper:
                if is_structural_generic_homepage(d_url) and not normalized["employer_website"]:
                    normalized["employer_website"] = d_url
                normalized["direct_application_url"] = ""
                if normalized["form_link"] == d_url:
                    normalized["form_link"] = ""

        if not normalized["direct_application_url"] and raw_record.get("validation_status") != "rejected_contamination":
            excluded_destinations = {
                normalized.get("job_listing_url"),
                normalized.get("employer_website"),
            }
            for legacy_link in (raw_record.get("bewerbung_link"), raw_record.get("apply_url")):
                candidate = _first_valid_export_url(legacy_link)
                if candidate and candidate not in excluded_destinations:
                    is_azubiyo_wrapper = "azubiyo.de/stellenanzeigen/" in candidate.lower() and candidate.lower().rstrip("/").endswith("/bewerben")
                    if is_azubiyo_wrapper:
                        continue
                    if is_structural_generic_homepage(candidate):
                        if not normalized["employer_website"]:
                            normalized["employer_website"] = candidate
                        continue
                    ok_app, clean_cand, _ = validate_application_url(candidate)
                    if not ok_app:
                        continue
                    ok_leg, _ = is_url_compatible_with_job(
                        clean_cand,
                        company=str(normalized.get("company") or ""),
                        job_listing_url=str(normalized.get("job_listing_url") or ""),
                    )
                    if ok_leg:
                        normalized["direct_application_url"] = clean_cand
                        break
        if normalized.get("direct_application_url"):
            if normalized.get("email"):
                normalized["application_method"] = "both"
            elif str(normalized.get("application_method") or "").lower() in {"", "none", "unknown"}:
                normalized["application_method"] = "external_link"

        # Step 5 Excel Output Rule for Ausbildung.de: If email is found, application form/link columns must be empty
        src_name = str(normalized.get("source") or "").lower()
        if src_name == "ausbildung.de" and normalized.get("email"):
            normalized["direct_application_url"] = ""
            normalized["form_link"] = ""

        # Enforce Section 4 mandatory consistency invariants for Excel export
        ex_status = str(normalized.get("extraction_status") or "").strip().lower()
        ap_method = str(normalized.get("application_method") or "").strip().lower()
        has_em = bool(normalized.get("email") and "@" in str(normalized.get("email")))
        has_app_url = bool(normalized.get("direct_application_url"))
        has_fm = bool(normalized.get("form_link")) or has_app_url

        if ex_status == "verified_email" and not has_em:
            normalized["extraction_status"] = "manual_review_required"
        elif ex_status == "verified_application_link" and not has_app_url:
            normalized["extraction_status"] = "manual_review_required"
        elif ex_status == "verified_application_form" and not has_fm:
            normalized["extraction_status"] = "manual_review_required"

        if ap_method == "portal_login_required" and not (has_app_url or has_fm):
            normalized["application_method"] = "unknown"
            normalized["bewerbung_art"] = "Unbekannt"
            if normalized.get("extraction_status") in ("completed", "verified_application_link", "verified_application_form"):
                normalized["extraction_status"] = "manual_review_required"

        target_cols = list(EXCEL_EXPORT_COLUMNS)
        if include_diagnostic_columns:
            for extra_c in (
                "application_url_original",
                "application_url_final",
                "application_url_type",
                "application_url_verified",
                "application_url_validation_reason",
                "application_url_redirect_chain",
                "application_url_job_match",
                "application_url_employer_match",
                "employer_website_url",
                "search_query",
                "normalized_requested_occupation",
                "detected_job_occupation",
                "occupation_match_type",
                "relevance_score",
                "relevance_decision_reason",
            ):
                if extra_c not in target_cols:
                    target_cols.append(extra_c)

        rows.append({
            column: _neutralize_excel_formula(normalized.get(column, ""))
            for column in target_cols
        })

    final_cols = list(EXCEL_EXPORT_COLUMNS)
    if include_diagnostic_columns and rows:
        final_cols = list(rows[0].keys())
    return pd.DataFrame(rows, columns=final_cols)


def _write_spreadsheet_records(file_path: Path, records: List[Dict]) -> None:
    suffix = str(file_path.suffix or "").lower()
    if suffix == ".csv":
        df = pd.DataFrame(records or [])
        df.to_csv(file_path, index=False, encoding="utf-8")
        return
    if suffix in {".xlsx", ".xls"}:
        df = _build_excel_export_dataframe(records)
        df.to_excel(file_path, index=False)
        return
    raise ValueError(f"Unsupported spreadsheet type: {file_path.suffix}")


def _build_job_dedupe_key(job: Dict) -> str:
    """Builds a unique deduplication key for job opportunities without dropping unique vacancies."""
    if not isinstance(job, dict):
        return f"invalid:{id(job)}"

    # 1. Prefer source-specific job reference ID
    for id_field in ("refnr", "job_id", "reference", "id", "external_id"):
        val = job.get(id_field)
        if val:
            source = str(job.get("source") or "").strip().lower()
            return f"ref:{source}:{str(val).strip().lower()}"

    # 2. Distinct vacancy tuple: company + title + location + start_date
    company = str(job.get("company") or "").strip().lower()
    title = str(job.get("title") or "").strip().lower()
    loc = str(job.get("city") or job.get("location") or "").strip().lower()
    start = str(job.get("start_date") or "").strip().lower()

    if company and title:
        return f"tuple:{company}|{title}|{loc}|{start}"

    # 3. Fallback to apply_url or url
    url = str(job.get("apply_url") or job.get("form_link") or job.get("url") or "").strip().lower()
    if url:
        return f"url:{url}"

    return f"obj:{id(job)}"


def _is_placeholder_field_value(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    if not s:
        return True
    lower = s.lower()
    if lower in {"n/a", "k. a.", "k.a.", "none", "null", "nan", "unbekannt", "unknown", "keine", "kein email gefunden"}:
        return True
    if lower.startswith("error:"):
        return True
    return False


def _enrich_existing_record(target: Dict, incoming: Dict) -> bool:
    """Fill missing/placeholder fields in `target` from `incoming`. Returns True if any field was enriched."""
    changed = False
    enrichable_fields = (
        "email",
        "phone",
        "contact_person",
        "arbeitsgeber",
        "employer_website",
        "direct_application_url",
        "form_link",
        "job_listing_url",
        "postal_code",
        "city",
        "location",
        "start_date",
        "published_date",
    )
    for field in enrichable_fields:
        incoming_val = incoming.get(field)
        if _is_placeholder_field_value(incoming_val):
            continue
        if field == "email" and "@" not in str(incoming_val):
            continue
        if _is_placeholder_field_value(target.get(field)):
            target[field] = incoming_val
            changed = True

    if changed:
        rewritten = normalize_job_opportunity_row(target)
        target.update(rewritten)
    return changed


def _extract_arbeitsagentur_ref_from_url(url_value: Any) -> str:
    s = str(url_value or "").strip()
    if not s:
        return ""
    m = re.search(r"/jobdetail/([^/?#]+)", s, flags=re.IGNORECASE)
    return m.group(1).strip().lower() if m else ""


def _build_known_job_index(existing_rows: List[Dict]) -> Dict[str, Set[str]]:
    """Build fast O(1) lookup sets of URLs, reference IDs, and (company, title, city) tuples from existing dataset rows."""
    urls: Set[str] = set()
    refs: Set[str] = set()
    tuples: Set[str] = set()
    complete_keys: Set[str] = set()

    for row in existing_rows or []:
        if not isinstance(row, dict):
            continue
        has_valid_contact = (
            (not _is_placeholder_field_value(row.get("email")) and "@" in str(row.get("email") or ""))
            or not _is_placeholder_field_value(row.get("direct_application_url"))
            or not _is_placeholder_field_value(row.get("form_link"))
        )
        dedupe_key = _build_job_dedupe_key(row)
        if has_valid_contact:
            complete_keys.add(dedupe_key)

        for uf in ("job_listing_url", "url", "original_url", "apply_url"):
            u = str(row.get(uf) or "").strip().lower().rstrip("/")
            if u and u not in {"n/a", "none"}:
                if has_valid_contact:
                    urls.add(u)
                ref_from_url = _extract_arbeitsagentur_ref_from_url(u)
                if ref_from_url and has_valid_contact:
                    refs.add(ref_from_url)

        for rf in ("refnr", "reference", "job_id", "external_id"):
            rv = str(row.get(rf) or "").strip().lower()
            if rv and rv not in {"n/a", "none", "k. a."} and has_valid_contact:
                refs.add(rv)

        company = str(row.get("company") or "").strip().lower()
        title = str(row.get("title") or "").strip().lower()
        city = str(row.get("city") or row.get("location") or "").strip().lower()
        if company and title and company not in {"n/a", "unbekannt"} and has_valid_contact:
            tuples.add(f"{company}|{title}|{city}")

    return {
        "urls": urls,
        "refs": refs,
        "tuples": tuples,
        "complete_keys": complete_keys,
    }


def _is_job_already_in_index(job_row: Dict, index: Dict[str, Set[str]]) -> bool:
    """Return True if a scraped job listing already exists with valid contact info in the dataset."""
    if not isinstance(job_row, dict) or not index:
        return False

    dk = _build_job_dedupe_key(job_row)
    if dk in index.get("complete_keys", set()):
        return True

    for rf in ("reference", "refnr", "job_id", "external_id"):
        rv = str(job_row.get(rf) or "").strip().lower()
        if rv and rv not in {"n/a", "none", "k. a."} and rv in index.get("refs", set()):
            return True

    for uf in ("url", "job_listing_url", "original_url", "apply_url"):
        u = str(job_row.get(uf) or "").strip().lower().rstrip("/")
        if u and u in index.get("urls", set()):
            return True
        ref_from_url = _extract_arbeitsagentur_ref_from_url(u)
        if ref_from_url and ref_from_url in index.get("refs", set()):
            return True

    company = str(job_row.get("company") or "").strip().lower()
    title = str(job_row.get("title") or "").strip().lower()
    city = str(job_row.get("city") or job_row.get("location") or "").strip().lower()
    if company and title and f"{company}|{title}|{city}" in index.get("tuples", set()):
        return True

    return False


def _row_needs_enrichment(row: Dict) -> bool:
    """Return True if an existing spreadsheet row is missing an email and direct application URL, or had an extraction error."""
    if not isinstance(row, dict):
        return False
    email_val = str(row.get("email") or "").strip()
    has_valid_email = bool(email_val and "@" in email_val and not email_val.lower().startswith("error:"))
    has_app_url = not _is_placeholder_field_value(row.get("direct_application_url")) or not _is_placeholder_field_value(row.get("form_link"))
    if has_valid_email or has_app_url:
        return False
    has_crawlable_url = (
        not _is_placeholder_field_value(row.get("job_listing_url"))
        or not _is_placeholder_field_value(row.get("url"))
        or not _is_placeholder_field_value(row.get("employer_website"))
    )
    return has_crawlable_url


def _merge_job_records(existing_rows: List[Dict], new_rows: List[Dict]) -> List[Dict]:
    """
    Merges job opportunities while preserving ALL records regardless of email.
    When a duplicate vacancy key is encountered, enriches missing fields in the existing record.
    """
    merged: List[Dict] = []
    key_to_record: Dict[str, Dict] = {}

    for source_rows in (existing_rows or [], new_rows or []):
        for row in source_rows:
            if not isinstance(row, dict):
                continue
            normalized_row = normalize_job_opportunity_row(row)
            key = _build_job_dedupe_key(normalized_row)
            if key in key_to_record:
                _enrich_existing_record(key_to_record[key], normalized_row)
                continue
            key_to_record[key] = normalized_row
            merged.append(normalized_row)

    return merged


_merge_records_by_email = _merge_job_records


def _get_running_ausbildungen_update_for_file(filename: str) -> Optional[Dict]:
    target_name = str(filename or "").strip()
    if not target_name:
        return None
    with ausbildungen_update_jobs_lock:
        for job in ausbildungen_update_jobs.values():
            if (
                str(job.get("filename") or "").strip() == target_name
                and bool(job.get("is_running"))
            ):
                return dict(job)
    return None


def _create_ausbildungen_update_job(file_path: Path, mode: str = "incremental") -> Dict:
    existing_rows = _load_spreadsheet_records(file_path)
    domain_name = _format_auto_export_domain_name(file_path)
    existing_row_count = len(existing_rows)
    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat()
    clean_mode = str(mode or "incremental").strip().lower()
    if clean_mode not in {"incremental", "enrich", "clean"}:
        clean_mode = "incremental"

    payload = {
        "job_id": job_id,
        "filename": file_path.name,
        "file_path": str(file_path),
        "keyword": domain_name,
        "domain_name": domain_name,
        "mode": clean_mode,
        "phase": "queued",
        "is_running": False,
        "stop_requested": False,
        "paused": False,
        "continue_requested": False,
        "captcha_needed": False,
        "current_index": 0,
        "total_jobs": 0,
        "search_page": 0,
        "search_fetched": 0,
        "skipped_known": 0,
        "rows_enriched": 0,
        "duplicates_removed": 0,
        "emails_found": 0,
        "captchas_solved": 0,
        "failed": 0,
        "duplicate_emails": 0,
        "new_rows_added": 0,
        "existing_rows": existing_row_count,
        "result_rows": existing_row_count,
        "percent": 0,
        "last_error": "",
        "created_at": now,
        "updated_at": now,
        "finished_at": "",
    }

    with ausbildungen_update_jobs_lock:
        ausbildungen_update_jobs[job_id] = payload

    return dict(payload)


def _wait_for_continue_ausbildungen_update(job_id: str, error_message: str) -> bool:
    if not _set_ausbildungen_update_job(
        job_id,
        phase="captcha",
        paused=True,
        captcha_needed=True,
        continue_requested=False,
        last_error=error_message,
    ):
        return False

    _set_captcha_context("ausbildungen_update", job_id)

    while True:
        time.sleep(1)
        with ausbildungen_update_jobs_lock:
            job = ausbildungen_update_jobs.get(job_id)
            if not job:
                _clear_captcha_context("ausbildungen_update", job_id)
                return False

            if job.get("stop_requested") or not job.get("is_running"):
                job["paused"] = False
                job["captcha_needed"] = False
                job["updated_at"] = datetime.now().isoformat()
                _clear_captcha_context("ausbildungen_update", job_id)
                return False

            if job.get("continue_requested"):
                job["paused"] = False
                job["captcha_needed"] = False
                job["continue_requested"] = False
                job["last_error"] = ""
                job["updated_at"] = datetime.now().isoformat()
                _clear_captcha_context("ausbildungen_update", job_id)
                return True


def _set_ausbildungen_update_job(job_id: str, **kwargs) -> bool:
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return False
        job.update(kwargs)
        job["updated_at"] = datetime.now().isoformat()
        return True


def _set_captcha_context(scope: str, job_id: str = "") -> None:
    with captcha_context_lock:
        captcha_context["scope"] = str(scope or "").strip()
        captcha_context["job_id"] = str(job_id or "").strip()


def _get_captcha_context() -> Dict[str, str]:
    with captcha_context_lock:
        return {
            "scope": str(captcha_context.get("scope") or "").strip(),
            "job_id": str(captcha_context.get("job_id") or "").strip(),
        }


def _clear_captcha_context(scope: str = "", job_id: str = "") -> None:
    with captcha_context_lock:
        current_scope = str(captcha_context.get("scope") or "").strip()
        current_job_id = str(captcha_context.get("job_id") or "").strip()
        expected_scope = str(scope or "").strip()
        expected_job_id = str(job_id or "").strip()
        if expected_scope and current_scope != expected_scope:
            return
        if expected_job_id and current_job_id != expected_job_id:
            return
        captcha_context["scope"] = ""
        captcha_context["job_id"] = ""

for directory in (
    PDF_GENERATOR_RUNTIME_DIR,
    PDF_GENERATOR_UPLOAD_DIR,
    PDF_GENERATOR_TEMP_DIR,
    PDF_GENERATOR_OUTPUT_DIR,
    PROGRESS_DIR,
    DOWNLOAD_EXPORT_DIR,
):
    directory.mkdir(parents=True, exist_ok=True)

PARALLEL_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
AUTO_EXTRACTION_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
EMAIL_CAMPAIGN_ASSET_DIR.mkdir(parents=True, exist_ok=True)
GOOGLE_MAPS_EXPORT_DIR.mkdir(parents=True, exist_ok=True)

def _resolve_data_file(filename: str) -> Path:
    data_path = DATA_DIR / filename
    root_path = Path(filename)
    if data_path.exists():
        return data_path
    if root_path.exists():
        return root_path
    return data_path

DEFAULT_MAX_JOBS = 8000
SEARCH_CACHE_FILE = _resolve_data_file("search_cache.json")
PUBLISHED_SINCE_MAP = {
    "all": None,
    "today": 1,
    "yesterday": 0,
    "1week": 7,
    "2weeks": 14,
    "4weeks": 28,
    "7days": 7,
    "14days": 14,
    "30days": 30,
}
PLACEHOLDER_PATTERN = re.compile(r"{{\s*([^{}]+?)\s*}}")
NAME_PATTERN = r"[A-ZÄÖÜ][A-Za-zÄÖÜäöüß'.-]+"
ARBEITGEBER_PATTERN = re.compile(
    rf"\b(?:Frau|Herr|Herrn)\s+{NAME_PATTERN}\b"
)
ARBEITGEBER_NAME_TOKEN_PATTERN = r"[^\W\d_][\w'.-]*"
ARBEITGEBER_PATTERN = re.compile(
    rf"\b(?:Frau|Herr|Herrn)\s+{ARBEITGEBER_NAME_TOKEN_PATTERN}\b",
    re.IGNORECASE,
)
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
PDF_INVALID_FILENAME_CHARS_PATTERN = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
PDF_FILENAME_SPACE_PATTERN = re.compile(r"\s+")
PDF_FILENAME_DASH_PATTERN = re.compile(r"-{2,}")
WINDOWS_RESERVED_FILENAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
}
EXCLUDED_DOWNLOAD_FIELDS = {
    "postalcode",
    "jobtype",
    "url",
    "emailextracted",
    "reference",
}
EMAIL_TEMPLATE_VAR_PATTERN = PLACEHOLDER_PATTERN
EMAIL_CAMPAIGN_STORE_FILE = _resolve_data_file("email_campaigns.json")
EMAIL_CAMPAIGN_STORE_VERSION = 1
_email_campaign_store_lock = threading.Lock()
ONE_DOCUMENT_ACTIONS = {"replace", "add"}
PDF_LAYOUT_DEFAULTS = {
    "font_size": 11.0,
    "line_height": 5.0,
    "margin_top": 20.0,
    "margin_left": 20.0,
    "margin_right": 20.0,
    "margin_bottom": 20.0,
    "text_width": 170.0,
    "text_height": 257.0,
}


def _empty_email_campaign_store() -> Dict:
    return {"version": EMAIL_CAMPAIGN_STORE_VERSION, "campaigns": []}


def _coerce_positive_int(value) -> Optional[int]:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _coerce_nonnegative_float(value, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0 else default


def _normalize_pdf_layout_options(layout_options) -> Dict[str, Any]:
    if not isinstance(layout_options, dict):
        layout_options = {}

    normalized: Dict[str, Any] = {}
    for key, default_value in PDF_LAYOUT_DEFAULTS.items():
        normalized[key] = _coerce_nonnegative_float(
            layout_options.get(key), default=float(default_value)
        )
    # Preserve advanced controls (font, auto_fit, din_5008, show_fold_marks, colors, watermark, header, footer, scale, etc.)
    for key, val in layout_options.items():
        if key not in normalized:
            normalized[key] = val
    return normalized


def _normalize_campaign_anschreiben_metadata(anschreiben) -> Dict:
    if not isinstance(anschreiben, dict):
        anschreiben = {}

    raw_templates = anschreiben.get("templates")
    if isinstance(raw_templates, list):
        templates = [str(item or "") for item in raw_templates]
    else:
        templates = [str(anschreiben.get("template") or "")]
    if not templates:
        templates = [""]

    try:
        active_template_index = int(anschreiben.get("active_template_index") or 0)
    except (TypeError, ValueError):
        active_template_index = 0
    active_template_index = max(0, min(active_template_index, len(templates) - 1))

    return {
        "templates": templates,
        "active_template_index": active_template_index,
        "layout_options": _normalize_pdf_layout_options(
            anschreiben.get("layout_options") or {}
        ),
        "filename_format": str(anschreiben.get("filename_format") or "{{Unternehmen}}").strip()
        or "{{Unternehmen}}",
        "design_pdf_path": str(anschreiben.get("design_pdf_path") or "").strip(),
    }


def _normalize_published_since(value: str) -> str:
    key = str(value or "all").strip().lower()
    return key if key in PUBLISHED_SINCE_MAP else "all"


def _published_since_to_days(value: str) -> Optional[int]:
    return PUBLISHED_SINCE_MAP.get(_normalize_published_since(value))


def _serialize_campaign_attachments(
    attachments: Iterable[Tuple[str, bytes, str]],
) -> List[Dict[str, str]]:
    serialized = []
    for item in attachments or []:
        try:
            filename, data, mimetype = item
        except (TypeError, ValueError):
            continue
        if not filename or data is None:
            continue
        payload = data if isinstance(data, bytes) else bytes(data)
        serialized.append(
            {
                "filename": str(filename),
                "content_b64": base64.b64encode(payload).decode("ascii"),
                "mimetype": str(mimetype or "application/octet-stream"),
            }
        )
    return serialized


def _deserialize_campaign_attachments(stored_attachments: Iterable[Dict]) -> List[Tuple[str, bytes, str]]:
    attachments: List[Tuple[str, bytes, str]] = []
    for item in stored_attachments or []:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or "").strip()
        encoded = str(item.get("content_b64") or "").strip()
        mimetype = str(item.get("mimetype") or "application/octet-stream")
        if not filename or not encoded:
            continue
        try:
            data = base64.b64decode(encoded)
        except Exception:
            continue
        attachments.append((filename, data, mimetype))
    return attachments


def _normalize_campaign_attachments(attachments) -> List[Dict[str, str]]:
    if not attachments:
        return []
    if isinstance(attachments, list) and attachments and isinstance(attachments[0], dict):
        return _serialize_campaign_attachments(_deserialize_campaign_attachments(attachments))
    return _serialize_campaign_attachments(attachments)


def _serialize_single_campaign_attachment(
    attachment: Optional[Tuple[str, bytes, str]],
) -> Dict[str, str]:
    if not attachment:
        return {}
    items = _serialize_campaign_attachments([attachment])
    return items[0] if items else {}


def _deserialize_single_campaign_attachment(
    stored_attachment: Optional[Dict],
) -> Optional[Tuple[str, bytes, str]]:
    if not isinstance(stored_attachment, dict):
        return None
    items = _deserialize_campaign_attachments([stored_attachment])
    return items[0] if items else None


def _normalize_one_document_config(config) -> Dict:
    if not isinstance(config, dict):
        config = {}

    action = str(config.get("action") or "replace").strip().lower()
    if action not in ONE_DOCUMENT_ACTIONS:
        action = "replace"

    page = _coerce_positive_int(config.get("page")) or 1
    base_document = config.get("base_document")
    if isinstance(base_document, dict):
        base_document = _serialize_single_campaign_attachment(
            _deserialize_single_campaign_attachment(base_document)
        )
    else:
        base_document = {}

    return {
        "enabled": bool(config.get("enabled")),
        "page": page,
        "action": action,
        "base_document": base_document,
    }


def _campaign_has_saved_anschreiben(campaign: Dict) -> bool:
    anschreiben = _normalize_campaign_anschreiben_metadata(campaign.get("anschreiben") or {})
    return any(str(template or "").strip() for template in anschreiben.get("templates") or [])


def _normalize_email_campaign(campaign: Dict) -> Optional[Dict]:
    if not isinstance(campaign, dict):
        return None

    rows = campaign.get("rows")
    if not isinstance(rows, list):
        rows = []
    attachments = _normalize_campaign_attachments(campaign.get("attachments") or [])

    mode = str(campaign.get("mode") or "upload").strip().lower()
    if mode not in {"transfer", "upload"}:
        mode = "upload"

    recipient_column = str(campaign.get("recipient_column") or "email").strip() or "email"
    sent_indices_set: Set[int] = set()
    for raw_index in campaign.get("sent_indices") or []:
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(rows):
            sent_indices_set.add(index)

    delay_seconds = _coerce_nonnegative_float(campaign.get("delay_seconds"), default=0.0)
    jitter_min_seconds = _coerce_nonnegative_float(
        campaign.get("jitter_min_seconds"), default=0.0
    )
    jitter_max_seconds = _coerce_nonnegative_float(
        campaign.get("jitter_max_seconds"), default=0.0
    )
    if jitter_max_seconds < jitter_min_seconds:
        jitter_max_seconds = jitter_min_seconds

    last_limit = _coerce_positive_int(campaign.get("last_limit"))
    batch_size = _coerce_positive_int(campaign.get("batch_size"))
    batch_pause_seconds = _coerce_nonnegative_float(
        campaign.get("batch_pause_seconds"), default=0.0
    )
    campaign_id = str(campaign.get("id") or uuid.uuid4())
    created_at = str(campaign.get("created_at") or datetime.now().isoformat())
    updated_at = str(campaign.get("updated_at") or created_at)
    anschreiben = _normalize_campaign_anschreiben_metadata(campaign.get("anschreiben") or {})
    one_document = _normalize_one_document_config(campaign.get("one_document") or {})
    default_name = (
        f"Anschreiben {campaign_id[:8]}"
        if mode == "transfer"
        else f"Email Template {campaign_id[:8]}"
    )
    full_name = str(campaign.get("full_name") or "").strip()
    display_name = full_name or str(campaign.get("name") or "").strip() or default_name

    return {
        "id": campaign_id,
        "name": display_name,
        "full_name": full_name,
        "mode": mode,
        "rows": rows,
        "attachments": attachments,
        "sent_indices": sorted(sent_indices_set),
        "sender_email": str(campaign.get("sender_email") or "").strip(),
        "app_password": str(campaign.get("app_password") or "").strip(),
        "recipient_column": recipient_column,
        "subject_template": str(campaign.get("subject_template") or ""),
        "body_template": str(campaign.get("body_template") or ""),
        "delay_seconds": delay_seconds,
        "jitter_min_seconds": jitter_min_seconds,
        "jitter_max_seconds": jitter_max_seconds,
        "last_limit": last_limit,
        "batch_size": batch_size,
        "batch_pause_seconds": batch_pause_seconds,
        "anschreiben": anschreiben,
        "one_document": one_document,
        "pdf_batch_folder": str(campaign.get("pdf_batch_folder") or "").strip(),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _load_email_campaign_store_unlocked() -> Dict:
    if not EMAIL_CAMPAIGN_STORE_FILE.exists():
        return _empty_email_campaign_store()

    try:
        with EMAIL_CAMPAIGN_STORE_FILE.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception as exc:
        logger.warning("Could not load email campaign store: %s", exc)
        return _empty_email_campaign_store()

    if not isinstance(payload, dict):
        return _empty_email_campaign_store()

    campaigns = payload.get("campaigns")
    if not isinstance(campaigns, list):
        campaigns = []

    normalized_campaigns = []
    for campaign in campaigns:
        normalized = _normalize_email_campaign(campaign)
        if normalized:
            normalized_campaigns.append(normalized)

    return {
        "version": EMAIL_CAMPAIGN_STORE_VERSION,
        "campaigns": normalized_campaigns,
    }


def _save_email_campaign_store_unlocked(store: Dict) -> None:
    safe_store = {
        "version": EMAIL_CAMPAIGN_STORE_VERSION,
        "campaigns": store.get("campaigns", []),
    }
    temp_path = EMAIL_CAMPAIGN_STORE_FILE.with_suffix(".tmp")
    with temp_path.open("w", encoding="utf-8") as fh:
        json.dump(safe_store, fh, ensure_ascii=False, indent=2)
    temp_path.replace(EMAIL_CAMPAIGN_STORE_FILE)


def _find_email_campaign_unlocked(store: Dict, campaign_id: str) -> Optional[Dict]:
    for campaign in store.get("campaigns", []):
        if str(campaign.get("id")) == campaign_id:
            return campaign
    return None


def _campaign_progress(campaign: Dict) -> Dict:
    rows = campaign.get("rows") or []
    sent_indices = campaign.get("sent_indices") or []
    sent_count = len(sent_indices)
    total = len(rows)
    remaining = max(total - sent_count, 0)
    return {"total": total, "sent": sent_count, "remaining": remaining}


def _count_campaign_existing_pdfs(rows: Iterable[Dict]) -> int:
    count = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_p = str(row.get("pdf_path") or "").strip()
        if raw_p and os.path.isfile(raw_p):
            count += 1
    return count


def _archive_campaign_personalized_pdfs(campaign_id: str, rows: List[Dict]) -> int:
    safe_campaign_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(campaign_id or "").strip())
    if not safe_campaign_id or not isinstance(rows, list):
        return 0

    archive_dir = (EMAIL_CAMPAIGN_ASSET_DIR / safe_campaign_id / "pdfs").resolve()
    copied_by_src: Dict[str, Path] = {}
    claimed_names: Dict[str, str] = {}
    archived_count = 0

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        raw_pdf_path = str(row.get("pdf_path") or "").strip()
        if not raw_pdf_path:
            continue
        src = Path(raw_pdf_path).expanduser()
        if not src.exists() and not src.is_absolute():
            src = Path.cwd() / src
        if not src.is_file():
            continue

        try:
            src_resolved = src.resolve()
        except OSError:
            src_resolved = src

        try:
            src_resolved.relative_to(archive_dir)
            if not str(row.get("filename") or "").strip():
                row["filename"] = src_resolved.name
            archived_count += 1
            continue
        except ValueError:
            pass

        src_key = str(src_resolved)
        dest = copied_by_src.get(src_key)
        if dest is None:
            raw_filename = Path(str(row.get("filename") or src_resolved.name)).name
            if not raw_filename:
                raw_filename = f"anschreiben_{idx + 1}.pdf"
            if not raw_filename.lower().endswith(".pdf"):
                raw_filename = f"{raw_filename}.pdf"

            existing_src_for_name = claimed_names.get(raw_filename.lower())
            if existing_src_for_name and existing_src_for_name != src_key:
                stem = Path(raw_filename).stem
                raw_filename = f"{stem}_{idx + 1}.pdf"

            claimed_names[raw_filename.lower()] = src_key
            archive_dir.mkdir(parents=True, exist_ok=True)
            dest = archive_dir / raw_filename
            try:
                shutil.copy2(src_resolved, dest)
            except OSError as exc:
                logger.warning("Could not archive campaign PDF %s -> %s: %s", src_resolved, dest, exc)
                continue
            copied_by_src[src_key] = dest

        row["pdf_path"] = str(dest)
        row["filename"] = str(row.get("filename") or "").strip() or dest.name
        archived_count += 1

    return archived_count


def _list_saved_email_campaigns() -> List[Dict]:
    with _email_campaign_store_lock:
        store = _load_email_campaign_store_unlocked()

    summaries = []
    for campaign in store.get("campaigns", []):
        progress = _campaign_progress(campaign)
        rows = campaign.get("rows") or []
        summaries.append(
            {
                "id": campaign["id"],
                "name": campaign["name"],
                "full_name": campaign.get("full_name", ""),
                "mode": campaign["mode"],
                "sender_email": campaign.get("sender_email", ""),
                "attachment_count": len(campaign.get("attachments") or []),
                "personalized_pdf_count": _count_campaign_existing_pdfs(rows),
                "has_app_password": bool(str(campaign.get("app_password") or "").strip()),
                "one_document_enabled": bool((campaign.get("one_document") or {}).get("enabled")),
                "has_anschreiben_data": _campaign_has_saved_anschreiben(campaign),
                "created_at": campaign.get("created_at", ""),
                "updated_at": campaign.get("updated_at", ""),
                "total_rows": progress["total"],
                "sent_rows": progress["sent"],
                "remaining_rows": progress["remaining"],
            }
        )

    summaries.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    return summaries


def _get_saved_email_campaign(campaign_id: str) -> Optional[Dict]:
    with _email_campaign_store_lock:
        store = _load_email_campaign_store_unlocked()
        campaign = _find_email_campaign_unlocked(store, campaign_id)
        if not campaign:
            return None
        return copy.deepcopy(campaign)


def _delete_saved_email_campaign(campaign_id: str) -> bool:
    with _email_campaign_store_lock:
        store = _load_email_campaign_store_unlocked()
        campaigns = store.get("campaigns", [])
        original_count = len(campaigns)
        store["campaigns"] = [
            campaign for campaign in campaigns if str(campaign.get("id")) != campaign_id
        ]
        if len(store["campaigns"]) == original_count:
            return False
        _save_email_campaign_store_unlocked(store)

    safe_campaign_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(campaign_id or "").strip())
    if safe_campaign_id:
        try:
            assets_root = EMAIL_CAMPAIGN_ASSET_DIR.resolve()
            candidate_dir = (EMAIL_CAMPAIGN_ASSET_DIR / safe_campaign_id).resolve()
            candidate_dir.relative_to(assets_root)
            if candidate_dir.is_dir():
                shutil.rmtree(candidate_dir, ignore_errors=True)
        except Exception:
            pass
    return True


def _delete_saved_email_campaign_with_guard(campaign_id: str) -> Tuple[bool, str, int]:
    normalized_campaign_id = str(campaign_id or "").strip()
    if not normalized_campaign_id:
        return False, "Ungültige Vorlagen-ID.", 400

    if _get_active_email_send_job_for_campaign(normalized_campaign_id):
        return (
            False,
            "Die Vorlage kann während eines laufenden oder pausierten Versands nicht gelöscht werden.",
            409,
        )

    if not _delete_saved_email_campaign(normalized_campaign_id):
        return False, "Gespeicherte Vorlage nicht gefunden.", 404

    return True, "Gespeicherte Vorlage wurde gelöscht.", 200


def _save_new_email_campaign(
    *,
    mode: str,
    rows: List[Dict],
    sender_email: str,
    app_password: str,
    full_name: str,
    recipient_column: str,
    subject_template: str,
    body_template: str,
    delay_seconds: float,
    jitter_min_seconds: float,
    jitter_max_seconds: float,
    last_limit: Optional[int],
    batch_size: Optional[int],
    batch_pause_seconds: float,
    attachments: Optional[List[Tuple[str, bytes, str]]] = None,
    anschreiben: Optional[Dict] = None,
    one_document: Optional[Dict] = None,
    pdf_batch_folder: str = "",
    name: str = "",
) -> Dict:
    now = datetime.now().isoformat()
    campaign_id = str(uuid.uuid4())
    default_name = (
        f"Anschreiben {datetime.now().strftime('%Y-%m-%d %H:%M')}"
        if mode == "transfer"
        else f"Email Template {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    )
    campaign = _normalize_email_campaign(
        {
            "id": campaign_id,
            "name": (name or "").strip() or default_name,
            "full_name": full_name,
            "mode": mode,
            "rows": copy.deepcopy(list(rows)),
            "attachments": list(attachments or []),
            "sent_indices": [],
            "sender_email": sender_email,
            "app_password": app_password,
            "recipient_column": recipient_column,
            "subject_template": subject_template,
            "body_template": body_template,
            "delay_seconds": delay_seconds,
            "jitter_min_seconds": jitter_min_seconds,
            "jitter_max_seconds": jitter_max_seconds,
            "last_limit": last_limit,
            "batch_size": batch_size,
            "batch_pause_seconds": batch_pause_seconds,
            "anschreiben": anschreiben or {},
            "one_document": one_document or {},
            "pdf_batch_folder": pdf_batch_folder,
            "created_at": now,
            "updated_at": now,
        }
    )
    if not campaign:
        raise ValueError("Failed to create campaign payload")

    _archive_campaign_personalized_pdfs(campaign_id, campaign["rows"])

    with _email_campaign_store_lock:
        store = _load_email_campaign_store_unlocked()
        store.setdefault("campaigns", []).append(campaign)
        _save_email_campaign_store_unlocked(store)

    return copy.deepcopy(campaign)


def _update_saved_email_campaign(campaign: Dict) -> Dict:
    normalized = _normalize_email_campaign(campaign)
    if not normalized:
        raise ValueError("Invalid campaign payload")

    with _email_campaign_store_lock:
        store = _load_email_campaign_store_unlocked()
        existing = _find_email_campaign_unlocked(store, normalized["id"])
        if not existing:
            raise ValueError("Campaign not found")

        existing.clear()
        existing.update(normalized)
        _save_email_campaign_store_unlocked(store)

    return copy.deepcopy(normalized)


def _build_send_page_campaign_info(campaign: Dict) -> Dict:
    progress = _campaign_progress(campaign)
    sent_set = set(campaign.get("sent_indices") or [])
    rows = campaign.get("rows") or []
    preview = []
    recipient_column = campaign.get("recipient_column") or "email"
    one_document = _normalize_one_document_config(campaign.get("one_document") or {})
    base_document = one_document.get("base_document") if isinstance(one_document, dict) else {}
    pdf_count = _count_campaign_existing_pdfs(rows)

    columns: List[str] = []
    seen_cols: Set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        ctx_source = (
            row.get("context")
            if campaign.get("mode") == "transfer" and isinstance(row.get("context"), dict)
            else {k: v for k, v in row.items() if k not in {"pdf_path", "context"}}
        )
        if ctx_source:
            for key in ctx_source.keys():
                key_str = str(key).strip()
                if key_str and key_str not in seen_cols:
                    seen_cols.add(key_str)
                    columns.append(key_str)
            break
    for base_col in ("email", "company"):
        if base_col not in seen_cols:
            seen_cols.add(base_col)
            columns.append(base_col)
    if pdf_count > 0 and "filename" not in seen_cols:
        seen_cols.add("filename")
        columns.append("filename")

    for idx, row in enumerate(rows):
        if idx in sent_set:
            continue
        if not isinstance(row, dict):
            continue

        raw_pdf_path = str(row.get("pdf_path") or "").strip()
        has_pdf = bool(raw_pdf_path and os.path.isfile(raw_pdf_path))
        if campaign.get("mode") == "transfer":
            context = row.get("context") if isinstance(row.get("context"), dict) else {}
            recipient = _normalize_email(row.get("recipient"))
            company = str(row.get("company") or _extract_company_from_row(context) or "").strip()
            filename = str(row.get("filename") or (Path(raw_pdf_path).name if has_pdf else "")).strip() if has_pdf else ""
        else:
            context = row
            recipient = _normalize_email(context.get(recipient_column))
            company = _extract_company_from_row(context)
            filename = str(row.get("filename") or (Path(raw_pdf_path).name if has_pdf else "")).strip() if has_pdf else ""

        clean_context = {}
        for key, val in (context or {}).items():
            if key in {"pdf_path", "context"}:
                continue
            clean_context[str(key)] = "" if val is None else val

        preview.append(
            {
                "row_index": idx + 1,
                "raw_row_index": idx,
                "recipient": recipient or "N/A",
                "company": company or "N/A",
                "filename": filename,
                "has_pdf": has_pdf,
                "context": clean_context,
            }
        )
        if len(preview) >= 25:
            break

    attachments_meta = []
    for item in (campaign.get("attachments") or []):
        if not isinstance(item, dict):
            continue
        att_size = 0
        encoded = str(item.get("content_b64") or "").strip()
        if encoded:
            try:
                att_size = len(base64.b64decode(encoded))
            except Exception:
                att_size = 0
        attachments_meta.append(
            {
                "filename": item.get("filename", ""),
                "mimetype": item.get("mimetype", ""),
                "size": att_size,
            }
        )

    return {
        "id": campaign["id"],
        "name": campaign["name"],
        "full_name": campaign.get("full_name", ""),
        "mode": campaign.get("mode", "upload"),
        "sender_email": campaign.get("sender_email", ""),
        "app_password": campaign.get("app_password", ""),
        "has_app_password": bool(str(campaign.get("app_password") or "").strip()),
        "attachments": attachments_meta,
        "recipient_column": campaign.get("recipient_column", "email"),
        "subject_template": campaign.get("subject_template", ""),
        "body_template": campaign.get("body_template", ""),
        "delay_seconds": campaign.get("delay_seconds", 0),
        "jitter_min_seconds": campaign.get("jitter_min_seconds", 0),
        "jitter_max_seconds": campaign.get("jitter_max_seconds", 0),
        "last_limit": campaign.get("last_limit"),
        "batch_size": campaign.get("batch_size"),
        "batch_pause_seconds": campaign.get("batch_pause_seconds", 0),
        "pdf_count": pdf_count,
        "pdf_batch_folder": str(campaign.get("pdf_batch_folder") or ""),
        "columns": columns,
        "one_document": {
            "enabled": bool(one_document.get("enabled")),
            "page": one_document.get("page") or 1,
            "action": one_document.get("action") or "replace",
            "has_base_document": bool(base_document),
            "base_filename": str((base_document or {}).get("filename") or ""),
        },
        "total_rows": progress["total"],
        "sent_rows": progress["sent"],
        "remaining_rows": progress["remaining"],
        "preview": preview,
        "created_at": campaign.get("created_at", ""),
        "updated_at": campaign.get("updated_at", ""),
    }


def _normalize_email(value) -> str:
    if not value:
        return ""
    return str(value).strip().lower()


def _normalize_field_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _normalize_rendered_text(value) -> str:
    text = html.unescape(str(value or ""))
    text = PLACEHOLDER_PATTERN.sub(" ", text)
    text = HTML_TAG_PATTERN.sub(" ", text)
    text = PDF_FILENAME_SPACE_PATTERN.sub(" ", text).strip()
    return text


def _has_meaningful_text(value) -> bool:
    normalized = _normalize_rendered_text(value)
    return any(ch.isalnum() for ch in normalized)


def _normalize_pdf_base_name(value, fallback: str) -> str:
    fallback_name = str(fallback or "").strip() or "dokument"
    candidate = str(value or "").strip()
    candidate = PDF_INVALID_FILENAME_CHARS_PATTERN.sub("-", candidate)
    candidate = PDF_FILENAME_DASH_PATTERN.sub("-", candidate)
    candidate = PDF_FILENAME_SPACE_PATTERN.sub(" ", candidate).strip()
    candidate = candidate.rstrip(". ")

    if not candidate:
        candidate = fallback_name

    if Path(candidate).stem.upper() in WINDOWS_RESERVED_FILENAMES:
        candidate = f"{candidate}_"

    if len(candidate) > 180:
        candidate = candidate[:180].rstrip(". ")

    candidate = candidate.strip()
    if not candidate:
        candidate = fallback_name

    return candidate


def _extract_email_from_row(row: Dict) -> str:
    candidates = {"email", "emails", "emailaddress", "e-mail", "mail", "recipient", "to"}
    for key, value in (row or {}).items():
        if _normalize_field_name(key) in candidates:
            email = _normalize_email(value)
            if _is_valid_email(email):
                return email
    return ""


def _extract_company_from_row(row: Dict) -> str:
    preferred_keys = {
        "company",
        "companyname",
        "unternehmen",
        "unternehmenname",
        "firma",
        "firmenname",
    }
    fallback_keys = {
        "arbeitgeber",
        "arbeitgebername",
        "betrieb",
        "betriebname",
    }

    for key, value in (row or {}).items():
        if _normalize_field_name(key) in preferred_keys:
            text = str(value or "").strip()
            if text:
                return text

    for key, value in (row or {}).items():
        if _normalize_field_name(key) in fallback_keys:
            text = str(value or "").strip()
            if text:
                return text

    for key, value in (row or {}).items():
        normalized_key = _normalize_field_name(key)
        if any(token in normalized_key for token in ("company", "unternehmen", "firma", "arbeitgeber")):
            text = str(value or "").strip()
            if text:
                return text
    return ""


def _candidate_personalized_pdf_paths(row: Dict) -> List[Tuple[str, str]]:
    path_keys = {
        "pdfpath",
        "pdf",
        "pdfdatei",
        "attachment",
        "attachmentpath",
        "anschreiben",
        "anschreibenpdf",
        "anschreibenpath",
        "anschreibenpdfpath",
        "coverletter",
        "coverletterpdf",
        "coverletterpath",
        "coverpdf",
        "documentpdf",
    }
    candidates: List[Tuple[str, str]] = []
    for key, value in (row or {}).items():
        normalized_key = _normalize_field_name(key)
        if normalized_key not in path_keys and "pdfpath" not in normalized_key:
            continue
        candidate = str(value or "").strip().strip('"')
        if candidate:
            candidates.append((str(key), candidate))
    return candidates


def _load_personalized_pdf_from_row(
    row: Dict,
    row_index: int,
    *,
    default_filename: str = "",
) -> Tuple[Optional[Tuple[str, bytes, str]], str]:
    row_payload = row if isinstance(row, dict) else {}
    context = row_payload.get("context") if isinstance(row_payload.get("context"), dict) else {}
    candidates = _candidate_personalized_pdf_paths(row_payload)
    candidates.extend(_candidate_personalized_pdf_paths(context))

    for _source_key, raw_path in candidates:
        pdf_path = Path(raw_path).expanduser()
        if not pdf_path.exists() and not pdf_path.is_absolute():
            pdf_path = Path.cwd() / pdf_path
        if not pdf_path.exists() or not pdf_path.is_file():
            continue
        if pdf_path.suffix.lower() != ".pdf":
            continue
        try:
            pdf_bytes = pdf_path.read_bytes()
        except OSError as exc:
            return None, f"Zeile {row_index + 1}: Anschreiben-PDF konnte nicht gelesen werden ({exc})"
        if not pdf_bytes:
            return None, f"Zeile {row_index + 1}: Anschreiben-PDF ist leer"
        filename = default_filename or str(row_payload.get("filename") or pdf_path.name).strip()
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"
        return (filename, pdf_bytes, "application/pdf"), ""

    return (
        None,
        (
            f"Zeile {row_index + 1}: One Document Mode braucht pro Empfänger ein "
            "personalisiertes Anschreiben-PDF (Transfer-Zeile oder PDF-Pfad-Spalte)."
        ),
    )


def _one_document_row_filename(base_filename: str, row: Dict, row_index: int) -> str:
    row_payload = row if isinstance(row, dict) else {}
    context = row_payload.get("context") if isinstance(row_payload.get("context"), dict) else row_payload
    company = str(row_payload.get("company") or _extract_company_from_row(context) or "").strip()
    recipient = _normalize_email(row_payload.get("recipient") or _extract_email_from_row(context))
    base_stem = _normalize_pdf_base_name(Path(str(base_filename or "document.pdf")).stem, "document")
    row_stem = _sanitize_pdf_name(company or recipient or "", f"empfaenger_{row_index + 1}")
    return f"{base_stem}_{row_stem}.pdf"


def _compose_one_document_pdf(
    *,
    base_pdf_bytes: bytes,
    personalized_pdf_bytes: bytes,
    page_number: int,
    action: str,
) -> bytes:
    from pypdf import PdfReader, PdfWriter

    normalized_action = str(action or "replace").strip().lower()
    if normalized_action not in ONE_DOCUMENT_ACTIONS:
        raise ValueError("One Document Mode Aktion muss Replace oder Add sein")

    target_page = _coerce_positive_int(page_number)
    if not target_page:
        raise ValueError("One Document Mode Seite muss groesser als 0 sein")

    try:
        base_reader = PdfReader(io.BytesIO(base_pdf_bytes))
        personalized_reader = PdfReader(io.BytesIO(personalized_pdf_bytes))
    except Exception as exc:
        raise ValueError(f"PDF konnte nicht gelesen werden: {exc}") from exc

    base_page_count = len(base_reader.pages)
    personalized_page_count = len(personalized_reader.pages)
    if base_page_count <= 0:
        raise ValueError("Basis-Dokument hat keine Seiten")
    if personalized_page_count <= 0:
        raise ValueError("Anschreiben-PDF hat keine Seiten")

    target_index = target_page - 1
    if normalized_action == "replace" and target_index >= base_page_count:
        raise ValueError(
            f"Replace-Seite {target_page} existiert nicht im Basis-Dokument ({base_page_count} Seiten)"
        )
    if normalized_action == "add" and target_index > base_page_count:
        raise ValueError(
            f"Add-Seite {target_page} liegt ausserhalb des Basis-Dokuments ({base_page_count} Seiten)"
        )

    writer = PdfWriter()
    inserted = False
    for page_index, base_page in enumerate(base_reader.pages):
        if page_index == target_index:
            for personalized_page in personalized_reader.pages:
                writer.add_page(personalized_page)
            inserted = True
            if normalized_action == "replace":
                continue
        writer.add_page(base_page)

    if normalized_action == "add" and not inserted:
        for personalized_page in personalized_reader.pages:
            writer.add_page(personalized_page)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _load_email_sender_class():
    return EmailSender


def _get_email_sender_instance(sender_email: str, app_password: str):
    email_sender_cls = _load_email_sender_class()
    sender_email = (sender_email or "").strip()
    app_password = (app_password or "").strip()

    if sender_email and app_password:
        return email_sender_cls(sender_email=sender_email, password=app_password)

    global _email_sender_default
    if _email_sender_default is None:
        _email_sender_default = email_sender_cls()
    return _email_sender_default


def _render_email_template_with_row(template_text: str, row: Dict) -> str:
    row_data = row if isinstance(row, dict) else {}
    exact_lookup: Dict[str, object] = {}
    lower_lookup: Dict[str, object] = {}
    normalized_lookup: Dict[str, object] = {}

    for raw_key, raw_value in row_data.items():
        key = str(raw_key or "").strip()
        if not key:
            continue
        exact_lookup[key] = raw_value
        lower_lookup[key.lower()] = raw_value
        normalized_lookup[_normalize_field_name(key)] = raw_value

    def _replace(match):
        key = str(match.group(1) or "").strip()
        value = exact_lookup.get(key)
        if value is None and key.lower() in lower_lookup:
            value = lower_lookup[key.lower()]
        if value is None:
            value = normalized_lookup.get(_normalize_field_name(key), "")
        return "" if value is None else str(value)

    return EMAIL_TEMPLATE_VAR_PATTERN.sub(_replace, template_text or "")


def _parse_csv_rows(file_bytes: bytes) -> List[Dict]:
    text = ""
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = file_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = file_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    rows: List[Dict] = []
    for raw_row in reader:
        row: Dict[str, str] = {}
        for key, value in (raw_row or {}).items():
            if key is None:
                continue
            row[str(key).strip()] = "" if value is None else str(value).strip()
        if any(row.values()):
            rows.append(row)
    return rows


def _parse_excel_rows(file_bytes: bytes) -> List[Dict]:
    try:
        df = pd.read_excel(io.BytesIO(file_bytes), dtype=str)
    except Exception as exc:
        raise ValueError(f"Could not read Excel file: {exc}")

    df = df.fillna("")
    rows: List[Dict] = []
    columns = [str(c).strip() for c in df.columns]
    for _, row in df.iterrows():
        record = {col: str(row.get(col, "")).strip() for col in columns if col}
        if any(record.values()):
            rows.append(record)
    return rows


def _load_bulk_rows_from_upload(file_storage) -> List[Dict]:
    if not file_storage or not file_storage.filename:
        raise ValueError("Please upload a CSV or Excel file")

    ext = Path(file_storage.filename).suffix.lower()
    file_bytes = file_storage.read()
    if not file_bytes:
        raise ValueError("Uploaded data file is empty")

    if ext == ".csv":
        return _parse_csv_rows(file_bytes)
    if ext in {".xlsx", ".xlsm", ".xltx", ".xltm", ".xls"}:
        return _parse_excel_rows(file_bytes)

    raise ValueError("Unsupported file type. Use .csv or .xlsx")


def _parse_uploaded_attachments(files) -> List[Tuple[str, bytes, str]]:
    attachments = []
    for file_item in files:
        if not file_item or not file_item.filename:
            continue
        data = file_item.read()
        if not data:
            continue
        attachments.append(
            (file_item.filename, data, file_item.mimetype or "application/octet-stream")
        )
    return attachments


def _parse_uploaded_pdf_attachment(file_storage, label: str) -> Optional[Tuple[str, bytes, str]]:
    if not file_storage or not file_storage.filename:
        return None

    filename = str(file_storage.filename or "").strip()
    if Path(filename).suffix.lower() != ".pdf":
        raise ValueError(f"{label} muss eine PDF-Datei sein")

    data = file_storage.read()
    if not data:
        raise ValueError(f"{label} ist leer")

    return (filename, data, file_storage.mimetype or "application/pdf")


def _extract_valid_emails_from_records(records: Iterable[Dict]) -> Set[str]:
    emails: Set[str] = set()
    for job in records:
        email = _normalize_email(job.get("email"))
        if email and "@" in email and not email.startswith("error:") and email != "captcha_failed":
            emails.add(email)
    return emails


def _is_valid_email(value) -> bool:
    email = _normalize_email(value)
    return bool(email and "@" in email and not email.startswith("error:") and email != "captcha_failed")


def _normalize_arbeitsgeber_value(value: str) -> str:
    raw = re.sub(r"\s+", " ", str(value or "")).strip()
    if not raw:
        return ""

    match = ARBEITGEBER_PATTERN.search(raw)
    if not match:
        return raw

    return re.sub(r"\s+", " ", match.group(0)).strip().lower()






def _prepare_download_jobs(
    jobs: Iterable[Dict],
    emails_only: bool = False,
    filter_mode: Optional[str] = None,
) -> List[Dict]:
    """
    Prepares job opportunities for download or export.
    Preserves ALL discovered opportunities regardless of email existence.
    Deduplicates only genuine duplicates and enforces the exact 21-column schema.
    """
    filtered: List[Dict] = []
    seen_identifiers: Set[str] = set()

    for job in jobs:
        if not isinstance(job, dict):
            continue

        row = normalize_job_opportunity_row(job)
        dedupe_key = _build_job_dedupe_key(row)
        if dedupe_key in seen_identifiers:
            continue
        seen_identifiers.add(dedupe_key)

        # Never classify a Google Maps company as an active Ausbildung provider without verifying a matching advertisement
        src = str(job.get("source") or "").lower()
        if ("maps" in src or "google" in src) and job.get("is_verified_vacancy") is False:
            continue

        has_valid_email = bool(row.get("email") and "@" in str(row.get("email")))
        has_verified_form = bool(row.get("has_form"))
        app_method = str(row.get("application_method") or "unknown").lower()

        # Respect explicit emails_only request
        if emails_only and not has_valid_email:
            continue

        # Respect UI filter modes: 'all' (default), 'email', 'form', 'both', 'missing'
        if filter_mode:
            f = str(filter_mode).lower().strip()
            if f in {"email", "emails"} and not (app_method == "email" or (has_valid_email and not has_verified_form)):
                continue
            elif f in {"form", "online", "online-formular"} and not (app_method in {"form", "external_link"} or (has_verified_form and not has_valid_email)):
                continue
            elif f in {"both", "beide"} and not (app_method == "both" or (has_valid_email and (has_verified_form or row.get("direct_application_url")))):
                continue
            elif f in {"missing", "unknown", "none", "ohne"} and not (app_method == "unknown" or (not has_valid_email and not has_verified_form and not row.get("direct_application_url"))):
                continue

        filtered.append(row)

    return filtered




def _save_search_cache_to_disk(
    jobs: Iterable[Dict], keyword: str, location: str, published_since: str = "all"
) -> None:
    payload = {
        "keyword": keyword,
        "location": location,
        "published_since": _normalize_published_since(published_since),
        "jobs": list(jobs),
    }
    try:
        with SEARCH_CACHE_FILE.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception as exc:
        logger.warning("Could not persist search cache: %s", exc)


def _load_search_cache_from_disk() -> Dict:
    if not SEARCH_CACHE_FILE.exists():
        return {"jobs": [], "keyword": "", "location": "", "published_since": "all"}
    try:
        with SEARCH_CACHE_FILE.open("r", encoding="utf-8") as f:
            payload = json.load(f)
        jobs = payload.get("jobs", [])
        return {
            "jobs": jobs if isinstance(jobs, list) else [],
            "keyword": str(payload.get("keyword", "")),
            "location": str(payload.get("location", "")),
            "published_since": _normalize_published_since(payload.get("published_since", "all")),
        }
    except Exception as exc:
        logger.warning("Could not read persisted search cache: %s", exc)
        return {"jobs": [], "keyword": "", "location": "", "published_since": "all"}


def _get_jobs_for_extraction() -> list:
    jobs = search_cache.get("jobs", [])
    if jobs:
        return jobs

    persisted = _load_search_cache_from_disk()
    jobs = persisted.get("jobs", [])
    if jobs:
        search_cache["jobs"] = jobs
        search_cache["keyword"] = persisted.get("keyword", "")
        search_cache["location"] = persisted.get("location", "")
        search_cache["published_since"] = persisted.get("published_since", "all")
    return jobs














def _set_status(**kwargs):
    with status_lock:
        extraction_status.update(kwargs)


def _set_auto_status(**kwargs):
    with status_lock:
        auto_extraction_status.update(kwargs)


def _wait_for_continue_manual(error_message: str) -> bool:
    _set_status(paused=True, continue_requested=False, last_error=error_message)
    while True:
        time.sleep(1)
        with status_lock:
            if extraction_status["stop_requested"] or not extraction_status["is_running"]:
                extraction_status["paused"] = False
                return False
            if extraction_status["continue_requested"]:
                extraction_status["paused"] = False
                extraction_status["continue_requested"] = False
                extraction_status["last_error"] = ""
                return True


def _wait_for_continue_auto(error_message: str) -> bool:
    _set_auto_status(paused=True, continue_requested=False, last_error=error_message)
    while True:
        time.sleep(1)
        with status_lock:
            if auto_extraction_status["stop_requested"] or not auto_extraction_status["is_running"]:
                auto_extraction_status["paused"] = False
                return False
            if auto_extraction_status["continue_requested"]:
                auto_extraction_status["paused"] = False
                auto_extraction_status["continue_requested"] = False
                auto_extraction_status["last_error"] = ""
                return True


def _load_pdf_backend_services():
    global _pdf_backend_services

    if _pdf_backend_services is not None:
        return _pdf_backend_services

    if not PDF_GENERATOR_SERVICES_DIR.exists():
        raise RuntimeError(
            f"Missing PDF generator services folder: {PDF_GENERATOR_SERVICES_DIR}"
        )

    try:
        from pdf_generator.services.excel_service import ExcelService
        from pdf_generator.services.pdf_service import PDFService
        from pdf_generator.services.template_service import TemplateService
    except Exception as exc:
        raise RuntimeError(
            f"Could not load PDF generator services from {PDF_GENERATOR_DIR}. ({exc})"
        )

    _pdf_backend_services = (
        ExcelService,
        PDFService,
        TemplateService,
    )
    return _pdf_backend_services


def _sanitize_pdf_name(value, fallback):
    return _normalize_pdf_base_name(value, str(fallback or "").strip() or "dokument")




def _read_binary_file_as_base64(path_value: str) -> Dict[str, str]:
    file_path = Path(str(path_value or "")).expanduser()
    if not file_path.exists() or not file_path.is_file():
        return {}

    try:
        payload = file_path.read_bytes()
    except OSError:
        return {}

    if not payload:
        return {}

    return {
        "filename": file_path.name,
        "content_b64": base64.b64encode(payload).decode("ascii"),
    }


def _restore_design_pdf_for_session(session_id: str, design_payload: Dict) -> str:
    if not isinstance(design_payload, dict):
        return ""

    encoded = str(design_payload.get("content_b64") or "").strip()
    if not encoded:
        return ""

    filename = str(design_payload.get("filename") or "design.pdf").strip() or "design.pdf"
    safe_suffix = Path(filename).suffix or ".pdf"
    target_path = PDF_GENERATOR_UPLOAD_DIR / secure_filename(f"{session_id}_design{safe_suffix}")
    try:
        target_path.write_bytes(base64.b64decode(encoded))
    except Exception:
        return ""
    return str(target_path)


def _copy_design_pdf_to_campaign_asset(campaign_id: str, design_pdf_path: str) -> str:
    source_path = Path(str(design_pdf_path or "")).expanduser()
    if not campaign_id or not source_path.exists() or not source_path.is_file():
        return ""

    target_dir = EMAIL_CAMPAIGN_ASSET_DIR / secure_filename(campaign_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / "design.pdf"
    try:
        if source_path.resolve() != target_path.resolve():
            shutil.copyfile(str(source_path), str(target_path))
    except OSError:
        return ""
    return str(target_path)


def _build_campaign_anschreiben_from_session(session_data: Dict, campaign_id: str = "") -> Dict:
    anschreiben = _normalize_campaign_anschreiben_metadata(
        {
            "templates": session_data.get("templates") or [session_data.get("template") or ""],
            "active_template_index": session_data.get("active_template_index", 0),
            "layout_options": session_data.get("layout_options") or {},
            "filename_format": session_data.get("filename_format") or "{{Unternehmen}}",
            "design_pdf_path": session_data.get("design_pdf_path") or "",
        }
    )

    if campaign_id:
        saved_design_path = _copy_design_pdf_to_campaign_asset(
            campaign_id, anschreiben.get("design_pdf_path") or ""
        )
        anschreiben["design_pdf_path"] = saved_design_path

    return anschreiben


def _persist_linked_campaign_anschreiben(session_id: str) -> None:
    session_data = _pdf_sessions.get(session_id) or {}
    campaign_id = str(session_data.get("editor_campaign_id") or "").strip()
    if not campaign_id:
        return

    campaign = _get_saved_email_campaign(campaign_id)
    if not campaign:
        return

    campaign["anschreiben"] = _build_campaign_anschreiben_from_session(
        session_data, campaign_id=campaign_id
    )
    campaign["updated_at"] = datetime.now().isoformat()
    _update_saved_email_campaign(campaign)


def _build_pdf_editor_rows_from_campaign(campaign: Dict) -> Tuple[List[Dict[str, str]], List[int]]:
    rows = list(campaign.get("rows") or [])
    sent_indices = {
        int(raw_index)
        for raw_index in (campaign.get("sent_indices") or [])
        if str(raw_index).isdigit() or isinstance(raw_index, int)
    }

    editor_rows: List[Dict[str, str]] = []
    campaign_row_indices: List[int] = []
    for row_index, row in enumerate(rows):
        if row_index in sent_indices:
            continue
        if not isinstance(row, dict):
            continue

        context = dict(row.get("context") or {})
        recipient = _normalize_email(row.get("recipient") or _extract_email_from_row(context))
        company_name = str(row.get("company") or _extract_company_from_row(context) or "").strip()

        if recipient:
            context.setdefault("email", recipient)
            context.setdefault("recipient", recipient)
        if company_name:
            context.setdefault("company", company_name)
            context.setdefault("Unternehmen", company_name)
            context.setdefault("Firma", company_name)

        if not context:
            continue

        editor_rows.append({str(key): str(value or "") for key, value in context.items()})
        campaign_row_indices.append(row_index)

    return editor_rows, campaign_row_indices


def _normalize_rows_for_pdf_session(rows: List[Dict]) -> Dict:
    if not rows:
        raise ValueError("No rows available")

    df = pd.DataFrame(rows).fillna("")
    if df.empty:
        raise ValueError("No rows available")

    df.columns = [str(c).strip() for c in df.columns]
    columns = [c for c in df.columns if c]
    if not columns:
        raise ValueError("No columns found")

    normalized_rows: List[Dict[str, str]] = []
    for _, row in df.iterrows():
        normalized_rows.append({col: str(row.get(col, "")).strip() for col in columns})

    return {
        "columns": columns,
        "rows": normalized_rows,
        "row_count": len(normalized_rows),
        "column_count": len(columns),
    }


def _create_pdf_session_from_rows(rows: List[Dict]) -> Dict:
    parsed = _normalize_rows_for_pdf_session(rows)
    session_id = str(uuid.uuid4())

    _pdf_sessions[session_id] = {
        "excel_data": parsed,
        "filepath": "",
        "columns": parsed["columns"],
        "rows": parsed["rows"],
        "template": "",
        "templates": [""],
        "active_template_index": 0,
        "filename_format": "{{Unternehmen}}",
        "design_pdf_path": None,
        "layout_options": dict(PDF_LAYOUT_DEFAULTS),
    }

    return {
        "success": True,
        "session_id": session_id,
        "columns": parsed["columns"],
        "row_count": len(parsed["rows"]),
        "preview": parsed["rows"][:3],
        "templates": [""],
        "active_template_index": 0,
        "filename_format": "{{Unternehmen}}",
        "layout_options": dict(PDF_LAYOUT_DEFAULTS),
    }


def run_email_extraction():
    extractor = None
    try:
        with status_lock:
            jobs = extraction_status["jobs"]
        # Only dedupe inside the current extraction run.
        seen_emails = _extract_valid_emails_from_records(jobs)
        extractor = WorkingEmailExtractor(
            captcha_userid=CAPTCHA_USERID,
            captcha_apikey=CAPTCHA_APIKEY,
            headless=False,
            known_emails=seen_emails,
        )

        for i in range(len(jobs)):
            with status_lock:
                if not extraction_status["is_running"] or extraction_status["stop_requested"]:
                    break

            with status_lock:
                extraction_status["current_index"] = i

            job = jobs[i]
            job_url = job.get("url")
            if not job_url:
                job["email_extracted"] = False
                job["email"] = "ERROR: Missing URL"
                continue

            try:
                extractor.open_job(job, delay_seconds=1.5)

                if extractor.check_for_captcha():
                    extractor.save_captcha_snapshot("static")
                    _set_captcha_context("manual_extraction")
                    _set_status(captcha_needed=True, captcha_solved=False)

                    while True:
                        time.sleep(1)
                        with status_lock:
                            solved = extraction_status["captcha_solved"]
                            running = extraction_status["is_running"]
                            stop_requested = extraction_status["stop_requested"]
                        if not running:
                            return
                        if stop_requested:
                            return
                        if solved:
                            _clear_captcha_context("manual_extraction")
                            _set_status(captcha_needed=False)
                            break

                email, phone, arbeitsgeber = extractor.extract_contact_info()
                arbeitsgeber = _normalize_arbeitsgeber_value(arbeitsgeber)
                apply_url = extractor.extract_application_link(fallback_url=job.get("url", ""))
                normalized_email = _normalize_email(email)
                has_valid_email = bool(normalized_email and "@" in normalized_email)

                job["email"] = email if has_valid_email else ""
                job["phone"] = phone
                job["arbeitsgeber"] = arbeitsgeber
                job["apply_url"] = apply_url or job.get("url", "")
                job["email_extracted"] = has_valid_email

                discovery = extractor.form_discovery.discover_application_form(
                    job, driver=getattr(extractor, "driver", None)
                )
                jobs[i] = normalize_job_opportunity_row(job, discovery_result=discovery)

                if has_valid_email:
                    if normalized_email not in seen_emails:
                        seen_emails.add(normalized_email)
                        extractor.stats["emails_found"] += 1

                if i % 10 == 0:
                    extractor.save_progress(jobs, i, base_name="extraction_progress")

            except Exception as exc:
                job["email"] = f"ERROR: {exc}"
                job["arbeitsgeber"] = None
                job["email_extracted"] = False
                logger.error("Error processing job %s: %s", job.get("reference"), exc)
                if not _wait_for_continue_manual(str(exc)):
                    break

            time.sleep(0.8)

        if jobs:
            extractor.save_progress(jobs, len(jobs) - 1, base_name="extraction_progress")

        with status_lock:
            stop_requested = extraction_status["stop_requested"]
            current_index = extraction_status["current_index"]
        _set_status(
            is_running=False,
            current_index=current_index if stop_requested else len(jobs),
            captcha_needed=False,
            paused=False,
            continue_requested=False,
        )

    except Exception as exc:
        logger.error("Extraction error: %s", exc)
        _set_status(is_running=False, last_error=str(exc), captcha_needed=False)
    finally:
        if extractor:
            extractor.close()


def run_auto_extraction():
    extractor = None
    try:
        with status_lock:
            jobs = auto_extraction_status["jobs"]
            start_index = auto_extraction_status["current_index"]

        # Only dedupe inside the current extraction run.
        existing_emails = _extract_valid_emails_from_records(jobs[:start_index])
        extractor = WorkingEmailExtractor(
            captcha_userid=CAPTCHA_USERID,
            captcha_apikey=CAPTCHA_APIKEY,
            headless=True,
            known_emails=existing_emails,
        )

        from concurrent.futures import ThreadPoolExecutor, as_completed
        max_workers = int(os.getenv("AUTO_EXTRACTION_WORKERS", "4"))
        completed_count = 0
        progress_lock = threading.Lock()

        def _worker_task_auto(i, job_record):
            with status_lock:
                if not auto_extraction_status.get("is_running") or auto_extraction_status.get("stop_requested"):
                    return i, job_record
            kw = str(auto_extraction_status.get("keyword") or "")
            processed = extractor.process_job(job_record, profession_keyword=kw)
            if processed.get("has_form") or processed.get("direct_application_url"):
                try:
                    from routes.autofill import queue_autofill_job
                    queue_autofill_job(processed)
                except Exception as q_err:
                    logger.debug("Autofill queue routing: %s", q_err)
            for log_msg in processed.get("extraction_logs") or []:
                logger.info("[AutoExtraction] %s", log_msg)
            nonlocal completed_count
            with progress_lock:
                completed_count += 1
                curr_idx = min(len(jobs), start_index + completed_count)
                _set_auto_status(
                    current_index=curr_idx,
                    emails_found=extractor.stats["emails_found"],
                    captchas_solved=extractor.stats["captchas_solved"],
                    failed=extractor.stats["failed"],
                )
                if completed_count % 5 == 0:
                    extractor.save_progress(jobs, curr_idx - 1, base_name="auto_extraction_progress")
            return i, processed

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_worker_task_auto, idx, jobs[idx]): idx for idx in range(start_index, len(jobs))}
            for fut in as_completed(futures):
                idx, res = fut.result()
                jobs[idx] = res
                with status_lock:
                    if not auto_extraction_status.get("is_running") or auto_extraction_status.get("stop_requested"):
                        for f in futures:
                            f.cancel()
                        break

        if jobs:
            extractor.save_progress(jobs, len(jobs) - 1, base_name="auto_extraction_progress")

        with status_lock:
            stop_requested = auto_extraction_status["stop_requested"]
            current_index = auto_extraction_status["current_index"]
        _set_auto_status(
            is_running=False,
            current_index=current_index if stop_requested else len(jobs),
            paused=False,
            continue_requested=False,
        )

    except Exception as exc:
        logger.error("Auto extraction error: %s", exc)
        _set_auto_status(is_running=False, last_error=str(exc))
    finally:
        if extractor:
            extractor.close()


def _save_auto_extraction_jobs_to_disk(immediate: bool = False) -> None:
    try:
        from services.debounced_writer import get_debounced_writer
        AUTO_JOBS_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with auto_extraction_jobs_lock:
            serializable_jobs = {}
            for jid, jdata in auto_extraction_jobs.items():
                if isinstance(jdata, dict):
                    serializable_jobs[jid] = {
                        k: v for k, v in jdata.items()
                        if not k.startswith("_") and k != "thread"
                    }
        writer = get_debounced_writer(AUTO_JOBS_STORE_PATH, min_interval_seconds=1.5)
        writer.schedule_write(serializable_jobs, immediate=immediate)
    except Exception as exc:
        logger.warning("Could not persist auto extraction jobs: %s", exc)


def _load_auto_extraction_jobs_from_disk() -> Dict[str, Dict]:
    if not AUTO_JOBS_STORE_PATH.exists():
        return {}
    try:
        with AUTO_JOBS_STORE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for jdata in data.values():
                if isinstance(jdata, dict):
                    if jdata.get("is_running"):
                        jdata["is_running"] = False
                        jdata["paused"] = True
            return data
    except Exception as exc:
        logger.warning("Could not load auto extraction jobs: %s", exc)
    return {}


def _save_search_runs_to_disk() -> None:
    try:
        SEARCH_RUNS_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with search_runs_lock:
            serializable_runs = {}
            for rid, rdata in search_runs.items():
                if isinstance(rdata, dict):
                    serializable_runs[rid] = {
                        k: v for k, v in rdata.items()
                        if not k.startswith("_")
                    }
        tmp_path = SEARCH_RUNS_STORE_PATH.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(serializable_runs, f, ensure_ascii=False)
        tmp_path.replace(SEARCH_RUNS_STORE_PATH)
    except Exception as exc:
        logger.warning("Could not persist search runs: %s", exc)


def _load_search_runs_from_disk() -> Dict[str, Dict]:
    if not SEARCH_RUNS_STORE_PATH.exists():
        return {}
    try:
        with SEARCH_RUNS_STORE_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception as exc:
        logger.warning("Could not load search runs: %s", exc)
    return {}


def _is_job_finished(job_record: Dict) -> bool:
    """Returns True if a job has reached a terminal extraction state."""
    if not isinstance(job_record, dict):
        return False
    if job_record.get("_extracted") is True or job_record.get("extracted") is True:
        return True
    if job_record.get("email_extracted") is True:
        return True
    attempt_state = str(job_record.get("attempt_state") or "").lower()
    if attempt_state in ("completed", "manual_required", "failed", "timed_out"):
        return True
    status = str(job_record.get("extraction_status") or "").lower()
    if status in ("completed", "verified", "failed", "captcha_restricted", "manual_required", "timed_out", "done"):
        return True
    if status.startswith("error:"):
        return True
    email = str(job_record.get("email") or "").strip()
    if email and "@" in email and "error" not in email.lower():
        return True
    if bool(job_record.get("has_form")) is True or bool(job_record.get("form_link")):
        return True
    return False


def normalize_job_platform(job_record: Optional[Dict]) -> str:
    """Normalizes the source platform name from the job's 'source' or 'portal' field.

    Supported standard platforms:
      - Arbeitsagentur
      - Ausbildung.de
      - Azubiyo
      - AUBI-plus
      - IHK
      - Google Maps
    """
    if not isinstance(job_record, dict) or not job_record:
        return "No active platform"

    raw = str(
        job_record.get("source")
        or job_record.get("portal")
        or job_record.get("portal_name")
        or job_record.get("platform")
        or ""
    ).strip().lower()

    if any(k in raw for k in ["arbeitsagentur", "jobboerse", "aa_"]):
        return "Arbeitsagentur"
    if any(k in raw for k in ["ausbildung.de", "ausbildung_de", "ausbildungde"]):
        return "Ausbildung.de"
    if "azubiyo" in raw:
        return "Azubiyo"
    if any(k in raw for k in ["aubi_plus", "aubi-plus", "aubi"]):
        return "AUBI-plus"
    if any(k in raw for k in ["ihk", "lehrstellen"]):
        return "IHK"
    if any(k in raw for k in ["google_maps", "google-maps", "google maps", "maps", "overpass", "gmaps"]):
        return "Google Maps"

    # Only inspect URL if source / portal wasn't specified
    if not raw:
        url = str(job_record.get("apply_url") or job_record.get("url") or "").lower()
        if "arbeitsagentur.de" in url:
            return "Arbeitsagentur"
        if "ausbildung.de" in url:
            return "Ausbildung.de"
        if "azubiyo.de" in url:
            return "Azubiyo"
        if "aubi-plus.de" in url:
            return "AUBI-plus"
        if "lehrstellen-boerse.de" in url or "ihk" in url:
            return "IHK"
        if "google.com/maps" in url or "maps.google" in url or bool(job_record.get("maps_url")):
            return "Google Maps"

    if raw:
        return raw.title()
    return "Arbeitsagentur"


def _persist_job_progress(job_id: str, jobs: List[Dict], current_index: int, job_meta: Optional[Dict] = None, immediate: bool = False) -> None:
    """Persists progress to disk, ensuring all jobs and stats are preserved with debounced atomic writes."""
    try:
        from services.debounced_writer import get_debounced_writer
        PROGRESS_DIR.mkdir(parents=True, exist_ok=True)
        stats = {
            "emails_found": job_meta.get("emails_found", 0) if job_meta else 0,
            "recruitment_emails": job_meta.get("recruitment_emails", 0) if job_meta else 0,
            "forms_found": job_meta.get("forms_found", 0) if job_meta else 0,
            "external_links": job_meta.get("external_links", 0) if job_meta else 0,
            "fast_path_hits": job_meta.get("fast_path_hits", 0) if job_meta else 0,
            "selenium_fallbacks": job_meta.get("selenium_fallbacks", 0) if job_meta else 0,
            "failed": job_meta.get("failed", 0) if job_meta else 0,
            "captchas_solved": job_meta.get("captchas_solved", 0) if job_meta else 0,
        }
        payload = {
            "job_id": job_id,
            "last_index": max(0, current_index - 1),
            "total": len(jobs),
            "stats": stats,
            "jobs": jobs,
            "processed_jobs": jobs[:current_index] if current_index >= 0 else [],
        }
        is_terminal = immediate or bool(job_meta and job_meta.get("status") in ("completed", "stopped", "paused"))
        spec_path = PROGRESS_DIR / f"auto_extraction_progress_{job_id}.json"
        gen_path = PROGRESS_DIR / "auto_extraction_progress.json"
        get_debounced_writer(spec_path, min_interval_seconds=1.5).schedule_write(payload, immediate=is_terminal)
        get_debounced_writer(gen_path, min_interval_seconds=1.5).schedule_write(payload, immediate=is_terminal)
    except Exception as exc:
        logger.warning("[AutoJob %s] Could not persist progress file: %s", job_id[:8], exc)


def _recover_auto_job_from_progress(job_id: str) -> Optional[Dict]:
    job_specific_file = Path("data") / "progress" / f"auto_extraction_progress_{job_id}.json"
    fallback_file = Path("data") / "progress" / "auto_extraction_progress.json"
    progress_file = job_specific_file if job_specific_file.exists() else fallback_file
    if not progress_file.exists():
        return None
    try:
        with progress_file.open("r", encoding="utf-8") as f:
            pdata = json.load(f)
        file_job_id = pdata.get("job_id")
        if file_job_id and file_job_id != job_id and progress_file == fallback_file:
            return None
        last_index = int(pdata.get("last_index", -1))
        total = int(pdata.get("total", 0))
        stats = pdata.get("stats", {}) or {}
        extracted_jobs = pdata.get("jobs", []) or []

        all_jobs = []
        with search_runs_lock:
            for s_run in search_runs.values():
                if isinstance(s_run, dict) and s_run.get("auto_job_id") == job_id:
                    all_jobs = list(s_run.get("jobs") or [])
                    break
        cached = _load_search_cache_from_disk()
        if not all_jobs:
            if cached.get("jobs"):
                all_jobs = list(cached.get("jobs") or [])

        if not all_jobs:
            all_jobs = extracted_jobs
        elif len(all_jobs) >= len(extracted_jobs):
            for idx, ej in enumerate(extracted_jobs):
                if idx < len(all_jobs) and isinstance(ej, dict):
                    all_jobs[idx].update(ej)
        else:
            all_jobs = extracted_jobs

        final_total = max(total, len(all_jobs), len(extracted_jobs))
        finished_count = sum(1 for j in all_jobs if _is_job_finished(j))
        current_idx = last_index + 1 if last_index >= 0 else finished_count
        now = datetime.now().isoformat()

        # Recount discovered emails and forms directly from all_jobs to guarantee accuracy
        emails_found = max(
            int(stats.get("emails_found") or 0),
            sum(1 for j in all_jobs if isinstance(j, dict) and j.get("email") and "@" in str(j.get("email")) and "error" not in str(j.get("email")).lower())
        )
        forms_found = max(
            int(stats.get("forms_found") or 0),
            sum(1 for j in all_jobs if isinstance(j, dict) and (j.get("has_form") or j.get("form_link") or j.get("application_method") in ("form", "both")))
        )

        recovered_job = {
            "job_id": job_id,
            "search_run_id": pdata.get("search_run_id") or "",
            "keyword": pdata.get("keyword") or cached.get("keyword") or "",
            "location": pdata.get("location") or cached.get("location") or "",
            "published_since": _normalize_published_since(pdata.get("published_since") or cached.get("published_since") or "all"),
            "is_running": False,
            "stop_requested": False,
            "paused": True,
            "continue_requested": False,
            "current_index": current_idx,
            "total_jobs": final_total,
            "emails_found": emails_found,
            "recruitment_emails": int(stats.get("recruitment_emails") or 0),
            "forms_found": forms_found,
            "external_links": int(stats.get("external_links") or 0),
            "fast_path_hits": int(stats.get("fast_path_hits") or 0),
            "selenium_fallbacks": int(stats.get("selenium_fallbacks") or 0),
            "rate_limited_count": int(stats.get("rate_limited_count") or 0),
            "captchas_solved": int(stats.get("captchas_solved") or 0),
            "failed": int(stats.get("failed") or 0),
            "avg_time_per_job": float(stats.get("avg_time_per_job") or 0.0),
            "estimated_remaining_seconds": 0.0,
            "active_workers": 0,
            "status_label": "Paused",
            "workers": {
                f"worker_{w}": {
                    "id": f"Worker {w}",
                    "worker_id": w,
                    "status": "idle",
                    "connection_status": "pending",
                    "network_profile": f"Worker-{w}",
                    "public_ip": "Checking...",
                    "current_platform": "No active platform",
                    "current_job_title": "",
                    "current_employer": "",
                    "current_stage": "Paused" if pdata and pdata.get("paused") else "Idle",
                    "current_job": "Paused" if pdata and pdata.get("paused") else "Waiting for task...",
                    "completed_count": 0,
                    "method": "—",
                    "last_activity": "—",
                }
                for w in range(1, 5)
            },
            "activity_feed": [],
            "jobs": all_jobs,
            "last_error": "",
            "created_at": now,
            "updated_at": now,
            "finished_at": "",
        }

        with auto_extraction_jobs_lock:
            auto_extraction_jobs[job_id] = recovered_job
        _save_auto_extraction_jobs_to_disk()
        logger.info(
            "Recovered auto job %s from progress: %d/%d processed, %d emails",
            job_id,
            current_idx,
            final_total,
            recovered_job["emails_found"],
        )
        return recovered_job
    except Exception as exc:
        logger.error("Failed to recover auto job %s from progress: %s", job_id, exc)
        return None


def _sync_progress_into_job(job_id: str) -> None:
    """Syncs the latest extracted contact details from disk into in-memory job records."""
    job_specific_file = Path("data") / "progress" / f"auto_extraction_progress_{job_id}.json"
    fallback_file = Path("data") / "progress" / "auto_extraction_progress.json"
    progress_file = job_specific_file if job_specific_file.exists() else fallback_file
    if not progress_file.exists():
        return
    try:
        with progress_file.open("r", encoding="utf-8") as f:
            pdata = json.load(f)
        file_job_id = pdata.get("job_id")
        if file_job_id and file_job_id != job_id:
            return
        extracted_jobs = pdata.get("jobs", []) or []
        if not extracted_jobs:
            return
        job = auto_extraction_jobs.get(job_id)
        if not job:
            return
        existing_jobs = job.get("jobs") or []
        if isinstance(existing_jobs, list):
            fields_to_sync = (
                "email",
                "email_extracted",
                "email_type",
                "contact_person",
                "has_form",
                "form_link",
                "direct_application_url",
                "application_method",
                "application_url_type",
                "extraction_status",
                "extraction_method",
                "required_documents",
            )
            for idx, ej in enumerate(extracted_jobs):
                if idx < len(existing_jobs) and isinstance(ej, dict):
                    target = existing_jobs[idx]
                    if isinstance(target, dict):
                        for k in fields_to_sync:
                            if k in ej and ej[k] is not None and ej[k] != "":
                                target[k] = ej[k]
    except Exception as exc:
        logger.debug("Syncing progress into job %s: %s", job_id, exc)


# Populate in-memory store from persisted jobs on startup
try:
    _loaded_jobs = _load_auto_extraction_jobs_from_disk()
    if _loaded_jobs:
        auto_extraction_jobs.update(_loaded_jobs)
except Exception as _e:
    logger.warning("Startup load of auto extraction jobs skipped: %s", _e)

try:
    _loaded_search_runs = _load_search_runs_from_disk()
    if _loaded_search_runs:
        search_runs.update(_loaded_search_runs)
except Exception as _e:
    logger.warning("Startup load of search runs skipped: %s", _e)


def _create_auto_extraction_job(
    jobs: List[Dict], keyword: str, location: str, published_since: str, search_run_id: Optional[str] = None
) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat()
    effective_run_id = str(search_run_id or "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"

    with auto_extraction_jobs_lock:
        auto_extraction_jobs[job_id] = {
            "job_id": job_id,
            "search_run_id": effective_run_id,
            "keyword": keyword,
            "location": location,
            "published_since": _normalize_published_since(published_since),
            "is_running": False,
            "stop_requested": False,
            "paused": False,
            "continue_requested": False,
            "current_index": 0,
            "total_jobs": len(jobs),
            "emails_found": 0,
            "recruitment_emails": 0,
            "forms_found": 0,
            "external_links": 0,
            "fast_path_hits": 0,
            "selenium_fallbacks": 0,
            "rate_limited_count": 0,
            "captchas_solved": 0,
            "captcha_metrics": {
                "challenges_detected": 0,
                "unique_challenges": 0,
                "jobs_requiring_captcha": 0,
                "service_requests": 0,
                "responses_received": 0,
                "website_verifications_confirmed": 0,
                "manual_verification_required": 0,
                "recent_events": [],
            },
            "failed": 0,
            "manual_review_queue": [],
            "last_progress_at": "",
            "throughput_jobs_per_minute": 0.0,
            "avg_time_per_job": 0.0,
            "estimated_remaining_seconds": 0.0,
            "active_workers": 0,
            "status_label": "Idle",
            "workers": {
                f"worker_{w}": {
                    "id": f"Worker {w}",
                    "worker_id": w,
                    "status": "idle",
                    "connection_status": "pending",
                    "network_profile": f"Worker-{w}",
                    "public_ip": "Checking...",
                    "current_platform": "No active platform",
                    "current_job_title": "",
                    "current_employer": "",
                    "current_stage": "Idle",
                    "current_job": "Waiting for task...",
                    "completed_count": 0,
                    "method": "—",
                    "last_activity": "—",
                }
                for w in range(1, 5)
            },
            "activity_feed": [],
            "jobs": [dict(job) for job in jobs],
            "last_error": "",
            "created_at": now,
            "updated_at": now,
            "finished_at": "",
        }
    _save_auto_extraction_jobs_to_disk()

    with search_runs_lock:
        if effective_run_id in search_runs:
            search_runs[effective_run_id]["auto_job_id"] = job_id
        else:
            search_runs[effective_run_id] = {
                "search_run_id": effective_run_id,
                "keyword": keyword,
                "location": location,
                "published_since": _normalize_published_since(published_since),
                "jobs": [dict(job) for job in jobs],
                "total": len(jobs),
                "audit": {},
                "created_at": now,
                "auto_job_id": job_id,
            }
        _save_search_runs_to_disk()

    return job_id


def _set_auto_job_status(job_id: str, **kwargs) -> bool:
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            return False
        job.update(kwargs)
        job["updated_at"] = datetime.now().isoformat()
    return True


def _wait_for_continue_auto_job(job_id: str, error_message: str) -> bool:
    if not _set_auto_job_status(
        job_id,
        paused=True,
        continue_requested=False,
        last_error=error_message,
    ):
        return False
    _save_auto_extraction_jobs_to_disk()

    while True:
        time.sleep(1)
        with auto_extraction_jobs_lock:
            job = auto_extraction_jobs.get(job_id)
            if not job:
                return False
            if job.get("stop_requested") or not job.get("is_running"):
                job["paused"] = False
                job["updated_at"] = datetime.now().isoformat()
                _save_auto_extraction_jobs_to_disk()
                return False
            if job.get("continue_requested"):
                job["paused"] = False
                job["continue_requested"] = False
                job["last_error"] = ""
                job["updated_at"] = datetime.now().isoformat()
                _save_auto_extraction_jobs_to_disk()
                return True


def _run_auto_extraction_job(job_id: str):
    worker_extractors = {}
    with auto_extraction_threads_lock:
        auto_extraction_threads[job_id] = threading.current_thread()
    try:
        with auto_extraction_jobs_lock:
            job = auto_extraction_jobs.get(job_id)
            if not job:
                job = _recover_auto_job_from_progress(job_id)
            if not job:
                logger.error("[AutoJob %s] Job not found to run.", job_id[:8])
                return
            jobs = job.get("jobs") or []
            total_jobs_count = len(jobs)
            unfinished_indices = [idx for idx, j in enumerate(jobs) if not _is_job_finished(j)]
            start_index = total_jobs_count - len(unfinished_indices)

            job["total_jobs"] = total_jobs_count
            job["current_index"] = start_index
            job["is_running"] = True
            job["stop_requested"] = False
            job["paused"] = False
            job["continue_requested"] = False
            job["last_error"] = ""
            job["status_label"] = "Running"
            job["updated_at"] = datetime.now().isoformat()
            emails_count = int(job.get("emails_found") or 0)
            captchas_solved = int(job.get("captchas_solved") or 0)
            failed_count = int(job.get("failed") or 0)

        logger.info(
            "[AutoJob %s] Starting/resuming: %d total jobs, %d already processed, %d pending.",
            job_id[:8],
            total_jobs_count,
            start_index,
            len(unfinished_indices),
        )

        if not unfinished_indices:
            logger.info("[AutoJob %s] All %d jobs are already finished. Marking completed.", job_id[:8], total_jobs_count)
            with auto_extraction_jobs_lock:
                cj = auto_extraction_jobs.get(job_id)
                if cj:
                    cj["is_running"] = False
                    cj["paused"] = False
                    cj["continue_requested"] = False
                    cj["current_index"] = total_jobs_count
                    cj["status_label"] = "Completed"
                    cj["finished_at"] = datetime.now().isoformat()
            _save_auto_extraction_jobs_to_disk()
            return

        existing_emails = _extract_valid_emails_from_records(jobs)
        initial_stats = {
            "processed": start_index,
            "emails_found": emails_count if emails_count else len(existing_emails),
            "captchas_encountered": captchas_solved,
            "captchas_solved": captchas_solved,
            "failed": failed_count,
        }

        from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
        from scraper.rate_limiter import extract_domain, GLOBAL_CIRCUIT_BREAKER
        from services.worker_network_router import (
            load_worker_network_profiles,
            verify_all_worker_connections,
        )
        from services.captcha_monitor import get_captcha_tracker
        captcha_tracker = get_captcha_tracker(job_id)

        max_workers = int(os.getenv("AUTO_EXTRACTION_WORKERS", "4"))
        worker_profiles = load_worker_network_profiles(max_workers=max_workers)
        verify_all_worker_connections(worker_profiles)

        with auto_extraction_jobs_lock:
            cj = auto_extraction_jobs.get(job_id)
            if cj:
                cj_workers = cj.setdefault("workers", {})
                for w_id in range(1, max_workers + 1):
                    prof = worker_profiles[w_id]
                    is_failed = (prof.connection_status == "failed" and not prof.allow_direct_fallback)
                    prev_w = cj_workers.get(f"worker_{w_id}") or {}
                    cj_workers[f"worker_{w_id}"] = {
                        "id": f"Worker {w_id}",
                        "worker_id": w_id,
                        "status": "blocked" if is_failed else "idle",
                        "connection_status": prof.connection_status,
                        "network_profile": prof.profile_name,
                        "public_ip": prof.public_ip,
                        "current_platform": prev_w.get("current_platform") or "No active platform",
                        "current_job_title": prev_w.get("current_job_title") or "",
                        "current_employer": prev_w.get("current_employer") or "",
                        "current_stage": "Blocked" if is_failed else "Idle",
                        "current_job": "Offline (Fail-Closed)" if is_failed else "Waiting for task...",
                        "completed_count": int(prev_w.get("completed_count") or 0),
                        "method": "—",
                        "last_activity": datetime.now().strftime("%H:%M:%S"),
                    }
                cj["active_workers"] = 0

        def _init_single_worker(w_id: int):
            prof = worker_profiles[w_id]
            if prof.connection_status == "failed" and not prof.allow_direct_fallback:
                logger.warning("Worker %s network route offline, skipping per fail-closed setting.", w_id)
                return w_id, None, None
            try:
                try:
                    w_ext = WorkingEmailExtractor(
                        captcha_userid=CAPTCHA_USERID,
                        captcha_apikey=CAPTCHA_APIKEY,
                        headless=True,
                        known_emails=existing_emails,
                        initial_stats=initial_stats if w_id == 1 else None,
                        worker_id=w_id,
                        network_profile=prof,
                        job_id=job_id,
                        lazy_driver=True,
                    )
                except TypeError:
                    w_ext = WorkingEmailExtractor(
                        captcha_userid=CAPTCHA_USERID,
                        captcha_apikey=CAPTCHA_APIKEY,
                        headless=True,
                        known_emails=existing_emails,
                        initial_stats=initial_stats if w_id == 1 else None,
                        worker_id=w_id,
                        network_profile=prof,
                        job_id=job_id,
                    )
                return w_id, w_ext, None
            except Exception as ext_err:
                return w_id, None, ext_err

        available_worker_ids = []
        with ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="worker-init") as init_pool:
            init_results = list(init_pool.map(_init_single_worker, range(1, max_workers + 1)))

        for w_id, w_extractor, ext_err in init_results:
            if w_extractor is not None:
                worker_extractors[w_id] = w_extractor
                available_worker_ids.append(w_id)
            elif ext_err is not None:
                logger.error("Failed to init extractor for worker %s: %s", w_id, ext_err)
                with auto_extraction_jobs_lock:
                    cj = auto_extraction_jobs.get(job_id)
                    if cj and "workers" in cj:
                        cj["workers"][f"worker_{w_id}"]["status"] = "blocked"
                        cj["workers"][f"worker_{w_id}"]["connection_status"] = "failed"
                        cj["workers"][f"worker_{w_id}"]["current_job"] = f"Init error: {ext_err}"

        if not available_worker_ids:
            logger.error("All extraction workers failed network verification under fail-closed mode.")
            with auto_extraction_jobs_lock:
                cj = auto_extraction_jobs.get(job_id)
                if cj:
                    cj["is_running"] = False
                    cj["last_error"] = "All worker network routes failed verification (fail-closed enforced)"
                    cj["status_label"] = "Failed (Network Unavailable)"
                    cj["finished_at"] = datetime.now().isoformat()
            _save_auto_extraction_jobs_to_disk()
            return

        completed_count = 0
        finished_jobs_count = start_index
        unclaimed_tasks = len(unfinished_indices)
        total_time_spent = 0.0
        progress_lock = threading.Lock()
        worker_assignment_lock = threading.Lock()
        unique_emails_seen = set(existing_emails)
        worker_slots = queue.Queue()
        for worker_id in available_worker_ids:
            worker_slots.put(worker_id)

        worker_active_task: Dict[int, Dict[str, Any]] = {}
        evicted_job_indices: set = set()

        def _worker_task_job(i, job_record):
            nonlocal completed_count, finished_jobs_count, unclaimed_tasks, total_time_spent
            job_record = dict(job_record or {})
            with auto_extraction_jobs_lock:
                current_job = auto_extraction_jobs.get(job_id)
                if not current_job or not current_job.get("is_running") or current_job.get("paused") or current_job.get("stop_requested"):
                    return i, job_record

            w_id = worker_slots.get()
            slot_released = False
            with auto_extraction_jobs_lock:
                current_job = auto_extraction_jobs.get(job_id)
                if not current_job or not current_job.get("is_running") or current_job.get("paused") or current_job.get("stop_requested"):
                    worker_slots.put(w_id)
                    return i, job_record

            t0 = time.time()
            has_error = False
            processed = job_record
            platform = "Arbeitsagentur"
            job_title = "Apprenticeship Position"
            company_name = f"Job #{i+1}"

            try:
                worker_ext = worker_extractors.get(w_id)
                if not worker_ext:
                    return i, job_record

                platform = normalize_job_platform(job_record)
                job_title = str(job_record.get("title") or job_record.get("job_title") or job_record.get("name") or "Apprenticeship Position").strip()
                company_name = str(job_record.get("company") or job_record.get("firma") or job_record.get("name") or f"Job #{i+1}").strip()
                initial_stage = "Verifying Business" if platform == "Google Maps" else "HTTP Fast-Path"
                now_str = datetime.now().strftime("%H:%M:%S")

                with progress_lock:
                    unclaimed_tasks = max(0, unclaimed_tasks - 1)
                    worker_active_task[w_id] = {
                        "start_ts": t0,
                        "job_index": i,
                        "company": company_name,
                        "title": job_title,
                        "driver_terminated": False,
                    }
                    with auto_extraction_jobs_lock:
                        cj = auto_extraction_jobs.get(job_id)
                        if cj and "workers" in cj:
                            w_state = cj["workers"].setdefault(f"worker_{w_id}", {})
                            w_state["id"] = f"Worker {w_id}"
                            w_state["worker_id"] = w_id
                            w_state["status"] = "working"
                            w_state["current_platform"] = platform
                            w_state["current_job_title"] = job_title
                            w_state["current_employer"] = company_name
                            w_state["current_stage"] = initial_stage
                            w_state["current_job"] = f"{company_name} — {job_title}"[:40]
                            w_state["method"] = initial_stage
                            w_state["last_activity"] = now_str
                            cj["active_workers"] = sum(1 for w in cj["workers"].values() if w.get("status") == "working")

                def report_worker_stage(stage_name: str):
                    with progress_lock:
                        if w_id in worker_active_task:
                            worker_active_task[w_id]["last_stage_ts"] = time.time()
                        with auto_extraction_jobs_lock:
                            cj_inner = auto_extraction_jobs.get(job_id)
                            if cj_inner and "workers" in cj_inner:
                                ws = cj_inner["workers"].get(f"worker_{w_id}")
                                if ws and ws.get("status") == "working":
                                    ws["current_stage"] = stage_name
                                    ws["method"] = stage_name
                                    ws["last_activity"] = datetime.now().strftime("%H:%M:%S")

                try:
                    kw = str(current_job.get("keyword") or "")
                    worker_ext.search_run_id = str(current_job.get("search_run_id") or "")
                    worker_ext.current_job_index = i
                    try:
                        processed = worker_ext.process_job(
                            job_record,
                            profession_keyword=kw,
                            on_stage_change=report_worker_stage,
                        )
                    except TypeError as t_err:
                        if "on_stage_change" in str(t_err):
                            processed = worker_ext.process_job(job_record, profession_keyword=kw)
                        else:
                            raise
                    is_manual = bool(processed.get("manual_review_required")) or processed.get("extraction_status") in ("manual_required", "manual_review_required")
                    processed["attempt_state"] = "manual_required" if is_manual else "completed"
                    processed["attempt_finished_at"] = datetime.now().isoformat()
                    processed["_extracted"] = not is_manual
                    processed["extracted"] = not is_manual
                    if processed.get("has_form") or processed.get("direct_application_url"):
                        try:
                            from routes.autofill import queue_autofill_job
                            queue_autofill_job(processed)
                        except Exception as q_err:
                            logger.debug("Autofill queue routing: %s", q_err)
                    for log_msg in processed.get("extraction_logs") or []:
                        logger.info("[AutoJob %s] %s", job_id[:8], log_msg)
                except Exception as exc:
                    has_error = True
                    logger.error("Auto extraction row %s failed: %s", i, exc)
                    processed = dict(job_record)
                    processed["email"] = f"ERROR: {exc}"
                    processed["email_extracted"] = False
                    is_timeout = "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower()
                    processed["extraction_status"] = "timed_out" if is_timeout else "failed"
                    processed["attempt_state"] = processed["extraction_status"]
                    processed["attempt_finished_at"] = datetime.now().isoformat()
                    processed["_extracted"] = True
                    processed["extracted"] = True
            finally:
                elapsed_job = time.time() - t0
                with progress_lock:
                    # Only remove our own tracking entry; after eviction the slot may already serve another job.
                    active_info = worker_active_task.get(w_id)
                    if active_info and active_info.get("job_index") == i:
                        worker_active_task.pop(w_id, None)
                    was_evicted = i in evicted_job_indices
                if not was_evicted and not slot_released:
                    worker_slots.put(w_id)
                    slot_released = True

            if i in evicted_job_indices:
                return i, jobs[i]

            raw_method = str(processed.get("extraction_method") or "fast_http").lower()
            if "selenium" in raw_method or processed.get("extraction_status") == "captcha_restricted":
                method_used = "Selenium"
            elif "cache" in raw_method:
                method_used = "Cache"
            else:
                method_used = "Fast-HTTP"

            email_val = processed.get("email") or ""
            email_type = str(processed.get("email_type") or "").lower()
            has_form = bool(processed.get("has_form")) or processed.get("application_method") in ("form", "both")
            direct_url = str(processed.get("direct_application_url") or "").strip()
            is_external_link = bool(direct_url and not has_form) or processed.get("application_method") == "external_link"

            job_url = processed.get("apply_url") or processed.get("url") or ""
            domain_name = extract_domain(job_url) if job_url else "unknown"
            is_rate_limited, _ = GLOBAL_CIRCUIT_BREAKER.is_cooling_down(domain_name)

            should_checkpoint = False
            cj_snapshot = None
            with progress_lock:
                if i in evicted_job_indices:
                    return i, jobs[i]
                was_already_finished = _is_job_finished(jobs[i])
                completed_count += 1
                total_time_spent += elapsed_job
                jobs[i] = processed
                if not was_already_finished and _is_job_finished(processed):
                    finished_jobs_count += 1
                curr_idx = min(len(jobs), finished_jobs_count)
                avg_time = round(total_time_spent / completed_count, 2) if completed_count else 0.0
                remaining_jobs = max(0, len(jobs) - curr_idx)
                throughput_per_second = completed_count / max(0.001, total_time_spent / actual_workers)
                est_rem_seconds = round(remaining_jobs / throughput_per_second, 0) if throughput_per_second > 0 else 0
                should_checkpoint = (completed_count % 5 == 0)

                with auto_extraction_jobs_lock:
                    cj = auto_extraction_jobs.get(job_id)
                    if not cj:
                        return i, processed

                    is_manual = (
                        bool(processed.get("manual_review_required"))
                        or processed.get("extraction_status") == "manual_required"
                        or processed.get("attempt_state") == "manual_required"
                    )
                    if "workers" in cj and f"worker_{w_id}" in cj["workers"]:
                        w_state = cj["workers"][f"worker_{w_id}"]
                        w_state["completed_count"] = int(w_state.get("completed_count") or 0) + 1
                        w_state["method"] = method_used
                        w_state["last_activity"] = datetime.now().strftime("%H:%M:%S")

                        if is_manual and unclaimed_tasks == 0:
                            w_state["status"] = "manual_required"
                            w_state["current_stage"] = "Manual Review"
                            w_state["current_job"] = f"Manual review: {company_name[:20]}"
                        elif unclaimed_tasks > 0:
                            w_state["status"] = "waiting"
                            w_state["current_stage"] = "Waiting for task..."
                            w_state["current_job"] = f"Finished {company_name[:25]}"
                        else:
                            w_state["status"] = "idle"
                            w_state["current_platform"] = "No active platform"
                            w_state["current_stage"] = "Idle"
                            w_state["current_job_title"] = ""
                            w_state["current_employer"] = ""
                            w_state["current_job"] = f"Finished {company_name[:25]}"

                    cj["active_workers"] = sum(1 for w in cj["workers"].values() if w.get("status") == "working")
                    cj["current_index"] = curr_idx
                    cj["total_jobs"] = len(jobs)
                    cj["avg_time_per_job"] = avg_time
                    cj["estimated_remaining_seconds"] = est_rem_seconds
                    cj["throughput_jobs_per_minute"] = round(throughput_per_second * 60, 2)
                    cj["last_progress_at"] = datetime.now().isoformat()

                    if is_manual:
                        review_queue = cj.setdefault("manual_review_queue", [])
                        if not any(item.get("job_index") == i for item in review_queue if isinstance(item, dict)):
                            review_queue.append({
                                "job_index": i,
                                "job": processed,
                                "reason": processed.get("manual_review_reason") or processed.get("application_url_validation_reason") or "Human verification required",
                                "checkpointed_at": datetime.now().isoformat(),
                                "state": "manual_required",
                            })

                    norm_email = email_val.lower().strip().strip(".,;:") if email_val else ""
                    is_new_email = False
                    if norm_email and "@" in norm_email and not norm_email.startswith("error:"):
                        if norm_email not in unique_emails_seen:
                            unique_emails_seen.add(norm_email)
                            cj["emails_found"] = len(unique_emails_seen)
                            is_new_email = True
                            if email_type in ("direct", "official_listing", "recruitment") or (email_type != "impressum"):
                                cj["recruitment_emails"] = int(cj.get("recruitment_emails") or 0) + 1

                    if has_form:
                        cj["forms_found"] = int(cj.get("forms_found") or 0) + 1
                    elif is_external_link:
                        cj["external_links"] = int(cj.get("external_links") or 0) + 1

                    if method_used == "Fast-HTTP":
                        cj["fast_path_hits"] = int(cj.get("fast_path_hits") or 0) + 1
                    elif method_used == "Selenium":
                        cj["selenium_fallbacks"] = int(cj.get("selenium_fallbacks") or 0) + 1

                    if is_rate_limited:
                        cj["rate_limited_count"] = int(cj.get("rate_limited_count") or 0) + 1

                    if has_error:
                        cj["failed"] = int(cj.get("failed") or 0) + 1

                    cj["captcha_metrics"] = captcha_tracker.get_summary()
                    cj["captchas_solved"] = captcha_tracker.website_verifications_confirmed_count

                    # Live activity feed item
                    feed = cj.setdefault("activity_feed", [])
                    ts = datetime.now().strftime("%H:%M:%S")
                    if is_new_email:
                        badge = "Recruitment" if email_type != "impressum" else "Impressum"
                        feed.append({
                            "timestamp": ts,
                            "type": "email",
                            "badge": badge,
                            "company": company_name,
                            "message": f"Found email for {company_name}",
                            "detail": norm_email,
                        })
                    if has_form:
                        feed.append({
                            "timestamp": ts,
                            "type": "form",
                            "badge": "Form",
                            "company": company_name,
                            "message": f"Application form discovered for {company_name}",
                            "detail": processed.get("form_link") or direct_url or "",
                        })
                    elif is_external_link:
                        feed.append({
                            "timestamp": ts,
                            "type": "link",
                            "badge": "Apply URL",
                            "company": company_name,
                            "message": f"External apply link found for {company_name}",
                            "detail": direct_url or "",
                        })
                    if method_used == "Fast-HTTP" and not is_new_email and not has_form:
                        feed.append({
                            "timestamp": ts,
                            "type": "fast_path",
                            "badge": "Fast-HTTP",
                            "company": company_name,
                            "message": f"Processed {company_name} ({elapsed_job:.2f}s)",
                            "detail": "",
                        })
                    elif method_used == "Selenium":
                        feed.append({
                            "timestamp": ts,
                            "type": "selenium",
                            "badge": "Selenium",
                            "company": company_name,
                            "message": f"Browser fallback used for {company_name}",
                            "detail": "",
                        })
                    if is_rate_limited:
                        feed.append({
                            "timestamp": ts,
                            "type": "rate_limit",
                            "badge": "429 Cooldown",
                            "company": company_name,
                            "message": f"HTTP 429 on {domain_name} - paused for 60s",
                            "detail": domain_name,
                        })
                    if has_error:
                        feed.append({
                            "timestamp": ts,
                            "type": "error",
                            "badge": "Failed",
                            "company": company_name,
                            "message": f"Extraction error for {company_name}",
                            "detail": str(processed.get("email") or ""),
                        })

                    if len(feed) > 40:
                        cj["activity_feed"] = feed[-40:]

                    # Live status label
                    if cj.get("stop_requested"):
                        cj["status_label"] = "Stopping..."
                    elif cj.get("paused"):
                        cj["status_label"] = "Paused"
                    elif is_rate_limited:
                        cj["status_label"] = "Rate Limited (Cooling Down)"
                    elif cj.get("is_running"):
                        cj["status_label"] = "Running"

                    search_run_id = cj.get("search_run_id") if cj else ""
                    if should_checkpoint:
                        cj_snapshot = dict(cj)

            # Perform disk checkpointing and search_run syncing outside progress_lock
            if should_checkpoint and cj_snapshot is not None:
                any_ext = next(iter(worker_extractors.values()), None)
                if any_ext:
                    any_ext.save_progress(jobs, curr_idx - 1, custom_stats=cj_snapshot)
                _save_auto_extraction_jobs_to_disk()

            if search_run_id:
                with search_runs_lock:
                    s_run = search_runs.get(search_run_id)
                    if s_run and isinstance(s_run.get("jobs"), list):
                        if i < len(s_run["jobs"]):
                            s_run["jobs"][i].update(processed)
            if search_run_id and search_cache.get("search_run_id") == search_run_id:
                with status_lock:
                    cache_jobs = search_cache.get("jobs") or []
                    if i < len(cache_jobs):
                        cache_jobs[i].update(processed)

            return i, processed

        actual_workers = max(1, len(available_worker_ids))
        task_timeout = float(os.getenv("AUTO_EXTRACTION_TASK_TIMEOUT", "75.0"))
        pool = ThreadPoolExecutor(max_workers=max(actual_workers * 2, actual_workers + 2))
        try:
            futures = {pool.submit(_worker_task_job, idx, jobs[idx]): idx for idx in unfinished_indices}
            pending_futures = set(futures.keys())
            idx_to_future = {idx: fut for fut, idx in futures.items()}

            while pending_futures:
                done_futs, pending_futures = wait(pending_futures, timeout=0.5, return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    try:
                        idx, res = fut.result()
                        if idx not in evicted_job_indices:
                            jobs[idx] = res
                    except Exception as fut_err:
                        idx = futures.get(fut)
                        logger.error("[AutoJob %s] Future failed for index %s: %s", job_id[:8], idx, fut_err)

                with auto_extraction_jobs_lock:
                    current_job = auto_extraction_jobs.get(job_id)
                    should_interrupt = bool(
                        current_job
                        and (not current_job.get("is_running") or current_job.get("paused") or current_job.get("stop_requested"))
                    )
                if should_interrupt:
                    logger.info(
                        "[AutoJob %s] Cooperative interruption triggered (paused=%s, stop=%s); cancelling unstarted futures.",
                        job_id[:8],
                        current_job.get("paused") if current_job else None,
                        current_job.get("stop_requested") if current_job else None,
                    )
                    for f in list(pending_futures):
                        f.cancel()
                    break

                # Watchdog check for stalled tasks
                now_ts = time.time()
                stalled_workers_to_recover = []
                workers_with_live_challenge: set = set()
                with progress_lock:
                    has_active_tasks = bool(worker_active_task)
                if has_active_tasks:
                    try:
                        from services.manual_captcha_service import get_manual_captcha_manager
                        for ch in get_manual_captcha_manager().get_challenges_for_job(job_id, active_only=True):
                            if ch.get("status") in ("pending", "failed"):
                                workers_with_live_challenge.add(ch.get("worker_id"))
                    except Exception:
                        pass
                with progress_lock:
                    for w_id, active_meta in list(worker_active_task.items()):
                        elapsed_w = now_ts - float(active_meta.get("start_ts") or now_ts)
                        # A human-visible CAPTCHA challenge legitimately blocks up to its own 300s expiry.
                        effective_timeout = max(task_timeout, 330.0) if w_id in workers_with_live_challenge else task_timeout
                        if elapsed_w >= effective_timeout:
                            stalled_workers_to_recover.append((w_id, dict(active_meta), elapsed_w))

                for w_id, active_meta, elapsed_w in stalled_workers_to_recover:
                    stalled_idx = active_meta["job_index"]
                    logger.warning(
                        "[AutoJob %s] Watchdog recovering stalled Worker %s on job #%s (%s) after %.1fs (timeout=%.1fs)",
                        job_id[:8],
                        w_id,
                        stalled_idx,
                        active_meta.get("company"),
                        elapsed_w,
                        task_timeout,
                    )
                    # 1. Cancel any pending manual CAPTCHA wait for this worker
                    try:
                        from services.manual_captcha_service import get_manual_captcha_manager
                        mgr = get_manual_captcha_manager()
                        for ch in mgr.get_challenges_for_job(job_id, active_only=True):
                            if ch.get("worker_id") == w_id:
                                mgr.skip_or_mark_manual(ch["challenge_id"], reason="Worker task timed out (watchdog)")
                    except Exception:
                        pass

                    # 2. First attempt: close hung WebDriver to unblock socket/renderer wait
                    if not active_meta.get("driver_terminated"):
                        with progress_lock:
                            if w_id in worker_active_task:
                                worker_active_task[w_id]["driver_terminated"] = True
                                worker_active_task[w_id]["terminated_at"] = now_ts
                        w_ext = worker_extractors.get(w_id)
                        if w_ext and getattr(w_ext, "driver", None):
                            try:
                                w_ext.driver.quit()
                            except Exception:
                                pass
                            finally:
                                w_ext.driver = None
                        continue

                    # 3. Second attempt (after grace period): force-evict wedged task and replenish worker slot
                    term_at = float(active_meta.get("terminated_at") or now_ts)
                    if now_ts - term_at >= min(2.0, task_timeout * 0.25):
                        with progress_lock:
                            evicted_job_indices.add(stalled_idx)
                            worker_active_task.pop(w_id, None)
                            timed_out_row = dict(jobs[stalled_idx] or {})
                            timed_out_row["extraction_status"] = "timed_out"
                            timed_out_row["attempt_state"] = "timed_out"
                            timed_out_row["attempt_finished_at"] = datetime.now().isoformat()
                            timed_out_row["_extracted"] = True
                            timed_out_row["extracted"] = True
                            timed_out_row["email_extracted"] = False
                            if not _is_job_finished(jobs[stalled_idx]):
                                finished_jobs_count += 1
                            jobs[stalled_idx] = timed_out_row
                            completed_count += 1
                            curr_idx = min(len(jobs), finished_jobs_count)
                            with auto_extraction_jobs_lock:
                                cj = auto_extraction_jobs.get(job_id)
                                if cj:
                                    cj["current_index"] = curr_idx
                                    cj["failed"] = int(cj.get("failed") or 0) + 1
                                    cj["last_progress_at"] = datetime.now().isoformat()
                                    if "workers" in cj and f"worker_{w_id}" in cj["workers"]:
                                        ws = cj["workers"][f"worker_{w_id}"]
                                        ws["status"] = "waiting" if unclaimed_tasks > 0 else "idle"
                                        ws["current_stage"] = "Waiting for task..." if unclaimed_tasks > 0 else "Idle"
                                        ws["current_job"] = f"Timed out {str(active_meta.get('company') or '')[:20]}"
                                    cj["active_workers"] = sum(1 for w in cj.get("workers", {}).values() if w.get("status") == "working")
                        worker_slots.put(w_id)
                        wedged_fut = idx_to_future.get(stalled_idx)
                        if wedged_fut in pending_futures:
                            pending_futures.discard(wedged_fut)
        finally:
            # Let in-flight (non-evicted) tasks finish so their results are persisted, but never block forever.
            in_flight = [f for f, f_idx in futures.items() if not f.done() and f_idx not in evicted_job_indices]
            if in_flight:
                wait(in_flight, timeout=task_timeout)
                for f in in_flight:
                    if f.done() and not f.cancelled():
                        try:
                            r_idx, r_res = f.result()
                            if r_idx not in evicted_job_indices:
                                jobs[r_idx] = r_res
                        except Exception:
                            pass
            pool.shutdown(wait=False, cancel_futures=True)

        # Run cross-employer contamination detector across all processed jobs
        try:
            from services.contamination_detector import detect_and_clean_cross_employer_contamination
            jobs, contam_report = detect_and_clean_cross_employer_contamination(jobs)
        except Exception as contam_err:
            logger.debug("Contamination detector check error: %s", contam_err)
            contam_report = {}

        with auto_extraction_jobs_lock:
            job = auto_extraction_jobs.get(job_id)
            if not job:
                return
            stop_requested = bool(job.get("stop_requested"))
            is_paused = bool(job.get("paused"))
            remaining_unfinished = [idx for idx, j in enumerate(jobs) if not _is_job_finished(j)]
            processed_count = len(jobs) - len(remaining_unfinished)

            job["jobs"] = jobs
            job["contamination_report"] = contam_report
            job["total_jobs"] = len(jobs)
            job["current_index"] = processed_count
            job["updated_at"] = datetime.now().isoformat()

            logger.info(
                "[AutoJob %s] Execution block finished: stop=%s, paused=%s, remaining=%d/%d.",
                job_id[:8],
                stop_requested,
                is_paused,
                len(remaining_unfinished),
                len(jobs),
            )

            if is_paused:
                job["is_running"] = False
                job["paused"] = True
                job["continue_requested"] = False
                job["status_label"] = "Paused"
                # DO NOT set finished_at on pause!
                if "workers" in job and isinstance(job["workers"], dict):
                    for w in job["workers"].values():
                        if isinstance(w, dict):
                            w["status"] = "paused"
                            w["current_stage"] = "Paused"
                            w["current_job"] = "Paused"
            elif stop_requested:
                job["is_running"] = False
                job["paused"] = False
                job["continue_requested"] = False
                job["status_label"] = "Stopped"
                job["finished_at"] = datetime.now().isoformat()
                if "workers" in job and isinstance(job["workers"], dict):
                    for w in job["workers"].values():
                        if isinstance(w, dict):
                            w["status"] = "idle"
                            w["current_platform"] = "No active platform"
                            w["current_job_title"] = ""
                            w["current_employer"] = ""
                            w["current_stage"] = "Stopped"
                            w["current_job"] = "Stopped"
            elif not remaining_unfinished:
                job["is_running"] = False
                job["paused"] = False
                job["continue_requested"] = False
                job["current_index"] = len(jobs)
                manual_count = len(job.get("manual_review_queue") or [])
                job["status_label"] = "Completed with Manual Review" if manual_count else "Completed"
                job["finished_at"] = datetime.now().isoformat()
                if "workers" in job and isinstance(job["workers"], dict):
                    for w in job["workers"].values():
                        if isinstance(w, dict):
                            w["status"] = "idle"
                            w["current_platform"] = "No active platform"
                            w["current_job_title"] = ""
                            w["current_employer"] = ""
                            w["current_stage"] = "Completed"
                            w["current_job"] = "Completed"
            else:
                job["is_running"] = False
                job["paused"] = True
                job["continue_requested"] = False
                job["status_label"] = "Paused"
                if "workers" in job and isinstance(job["workers"], dict):
                    for w in job["workers"].values():
                        if isinstance(w, dict):
                            w["status"] = "paused"
                            w["current_stage"] = "Paused"
                            w["current_job"] = "Paused"

        # Persist checkpoint & disk store
        from services.debounced_writer import flush_all_debounced_writers
        _persist_job_progress(job_id, jobs, processed_count, job, immediate=True)
        _save_auto_extraction_jobs_to_disk(immediate=True)
        flush_all_debounced_writers()
    except Exception as exc:
        logger.error("Auto extraction job %s error: %s", job_id, exc)
        _set_auto_job_status(
            job_id,
            is_running=False,
            paused=False,
            last_error=str(exc),
            finished_at=datetime.now().isoformat(),
        )
        _save_auto_extraction_jobs_to_disk(immediate=True)
        from services.debounced_writer import flush_all_debounced_writers
        flush_all_debounced_writers()
    finally:
        with auto_extraction_threads_lock:
            auto_extraction_threads.pop(job_id, None)
        for ext in worker_extractors.values():
            try:
                ext.close()
            except Exception:
                pass


def _is_ausbildungen_job_stopped(job_id: str) -> bool:
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return True
        return (not bool(job.get("is_running"))) or bool(job.get("stop_requested"))


def _run_ausbildungen_update_job(job_id: str):
    extractor = None
    try:
        with ausbildungen_update_jobs_lock:
            job = ausbildungen_update_jobs.get(job_id)
            if not job:
                return
            file_path = Path(str(job.get("file_path") or ""))
            keyword = str(job.get("keyword") or "").strip()
            mode = str(job.get("mode") or "incremental").strip().lower()
            job["phase"] = "loading"
            job["is_running"] = True
            job["stop_requested"] = False
            job["paused"] = False
            job["continue_requested"] = False
            job["captcha_needed"] = False
            job["last_error"] = ""
            job["percent"] = 2
            job["updated_at"] = datetime.now().isoformat()

        if not file_path.exists():
            raise FileNotFoundError(f"Export file not found: {file_path.name}")

        existing_rows = _load_spreadsheet_records(file_path)
        existing_emails = _extract_valid_emails_from_records(existing_rows)

        # ------------------------------------------------------------------
        # MODE 1: CLEAN & DEDUPLICATE (Instant In-Place Cleanup & Enrichment)
        # ------------------------------------------------------------------
        if mode == "clean":
            _set_ausbildungen_update_job(
                job_id,
                phase="cleaning",
                existing_rows=len(existing_rows),
                total_jobs=len(existing_rows),
                current_index=0,
                percent=25,
            )
            cleaned_input: List[Dict] = []
            repaired_count = 0
            for idx, r in enumerate(existing_rows):
                row_copy = dict(r)
                raw_em = str(row_copy.get("email") or "").strip()
                if raw_em.lower().startswith("error:") or (raw_em and "@" not in raw_em):
                    row_copy["email"] = ""
                    repaired_count += 1
                cleaned_input.append(row_copy)

            deduped_rows = _merge_job_records(cleaned_input, [])
            duplicates_removed = max(len(existing_rows) - len(deduped_rows), 0)
            valid_emails_after = len(_extract_valid_emails_from_records(deduped_rows))

            _set_ausbildungen_update_job(job_id, phase="saving", percent=85)
            _write_spreadsheet_records(file_path, deduped_rows)
            _invalidate_export_files_cache()

            _set_ausbildungen_update_job(
                job_id,
                phase="completed",
                is_running=False,
                paused=False,
                continue_requested=False,
                captcha_needed=False,
                current_index=len(existing_rows),
                total_jobs=len(existing_rows),
                emails_found=valid_emails_after,
                rows_enriched=repaired_count,
                duplicates_removed=duplicates_removed,
                new_rows_added=0,
                result_rows=len(deduped_rows),
                percent=100,
                finished_at=datetime.now().isoformat(),
            )
            return

        # ------------------------------------------------------------------
        # MODE 2: ENRICH INCOMPLETE ROWS (Re-crawl rows missing emails/links)
        # ------------------------------------------------------------------
        if mode == "enrich":
            candidate_indices = [
                i for i, r in enumerate(existing_rows) if _row_needs_enrichment(r)
            ]
            skipped_complete = max(len(existing_rows) - len(candidate_indices), 0)
            _set_ausbildungen_update_job(
                job_id,
                phase="extracting",
                existing_rows=len(existing_rows),
                result_rows=len(existing_rows),
                total_jobs=len(candidate_indices),
                current_index=0,
                skipped_known=skipped_complete,
                percent=10 if candidate_indices else 100,
            )

            if not candidate_indices:
                _set_ausbildungen_update_job(
                    job_id,
                    phase="completed",
                    is_running=False,
                    percent=100,
                    finished_at=datetime.now().isoformat(),
                )
                return

            extractor = WorkingEmailExtractor(
                captcha_userid=CAPTCHA_USERID,
                captcha_apikey=CAPTCHA_APIKEY,
                headless=True,
                known_emails=existing_emails,
            )

            rows_enriched = 0
            duplicate_emails = 0
            checkpoint_interval = 25

            for pos, row_idx in enumerate(candidate_indices):
                if _is_ausbildungen_job_stopped(job_id):
                    break

                target_row = dict(existing_rows[row_idx])
                if not target_row.get("url") and target_row.get("job_listing_url"):
                    target_row["url"] = target_row["job_listing_url"]

                try:
                    processed = extractor.process_job(target_row, profession_keyword=keyword)
                    normalized_email = _normalize_email(processed.get("email"))
                    has_valid_email = bool(normalized_email and "@" in normalized_email)

                    if has_valid_email:
                        if normalized_email in existing_emails:
                            duplicate_emails += 1
                        else:
                            existing_emails.add(normalized_email)
                            extractor.stats["emails_found"] = int(extractor.stats.get("emails_found") or 0) + 1

                    prepared_single = _prepare_download_jobs([processed])
                    enriched_candidate = prepared_single[0] if prepared_single else processed
                    if _enrich_existing_record(existing_rows[row_idx], enriched_candidate):
                        rows_enriched += 1

                    extractor.stats["processed"] = int(extractor.stats.get("processed") or 0) + 1
                except Exception as exc:
                    logger.error("Ausbildungen enrich row %s failed: %s", row_idx, exc)
                    extractor.stats["failed"] = int(extractor.stats.get("failed") or 0) + 1

                pct = min(95, 10 + int(((pos + 1) / max(len(candidate_indices), 1)) * 85))
                _set_ausbildungen_update_job(
                    job_id,
                    current_index=pos + 1,
                    emails_found=int(extractor.stats.get("emails_found") or 0),
                    rows_enriched=rows_enriched,
                    captchas_solved=int(extractor.stats.get("captchas_solved") or 0),
                    failed=int(extractor.stats.get("failed") or 0),
                    duplicate_emails=duplicate_emails,
                    percent=pct,
                    phase="extracting",
                )

                if rows_enriched > 0 and (pos + 1) % checkpoint_interval == 0:
                    try:
                        _write_spreadsheet_records(file_path, existing_rows)
                        _invalidate_export_files_cache()
                    except Exception as ck_err:
                        logger.warning("Checkpoint save failed: %s", ck_err)

            _set_ausbildungen_update_job(job_id, phase="saving", percent=96)
            if rows_enriched > 0:
                _write_spreadsheet_records(file_path, existing_rows)
                _invalidate_export_files_cache()

            stop_requested = _is_ausbildungen_job_stopped(job_id)
            _set_ausbildungen_update_job(
                job_id,
                phase="stopped" if stop_requested else "completed",
                is_running=False,
                paused=False,
                continue_requested=False,
                captcha_needed=False,
                rows_enriched=rows_enriched,
                result_rows=len(existing_rows),
                percent=100,
                finished_at=datetime.now().isoformat(),
            )
            return

        # ------------------------------------------------------------------
        # MODE 3: INCREMENTAL (Find New Listings + Skip Known Before Crawl)
        # ------------------------------------------------------------------
        _set_ausbildungen_update_job(
            job_id,
            phase="searching",
            existing_rows=len(existing_rows),
            result_rows=len(existing_rows),
            percent=5,
        )

        def _on_search_progress(info: Dict[str, Any]):
            fetched_cnt = int(info.get("total_fetched") or 0)
            page_num = int(info.get("page") or 1)
            _set_ausbildungen_update_job(
                job_id,
                phase="searching",
                search_page=page_num,
                search_fetched=fetched_cnt,
                percent=min(25, 5 + page_num * 2),
            )

        scraper = EnhancedJobScraper()
        try:
            fetched_jobs = scraper.fetch_all_jobs(
                keyword,
                "",
                max_jobs=DEFAULT_MAX_JOBS,
                progress_callback=_on_search_progress,
                should_stop=lambda: _is_ausbildungen_job_stopped(job_id),
            )
        except TypeError:
            fetched_jobs = scraper.fetch_all_jobs(keyword, "", max_jobs=DEFAULT_MAX_JOBS)

        # Pre-filter already-known complete jobs BEFORE visiting websites
        known_index = _build_known_job_index(existing_rows)
        jobs_to_process: List[Dict] = []
        skipped_known = 0
        for candidate in fetched_jobs or []:
            if _is_job_already_in_index(candidate, known_index):
                skipped_known += 1
            else:
                jobs_to_process.append(candidate)

        _set_ausbildungen_update_job(
            job_id,
            phase="extracting",
            search_fetched=len(fetched_jobs or []),
            skipped_known=skipped_known,
            total_jobs=len(jobs_to_process),
            current_index=0,
            percent=25 if jobs_to_process else 95,
        )

        extractor = WorkingEmailExtractor(
            captcha_userid=CAPTCHA_USERID,
            captcha_apikey=CAPTCHA_APIKEY,
            headless=True,
            known_emails=existing_emails,
        )

        duplicate_emails = 0
        processed_jobs: List[Dict] = []
        checkpoint_interval = 25

        for index, job_row in enumerate(jobs_to_process):
            with ausbildungen_update_jobs_lock:
                job = ausbildungen_update_jobs.get(job_id)
                if not job:
                    return
                if not job.get("is_running") or job.get("stop_requested"):
                    break
                job["current_index"] = index
                job["updated_at"] = datetime.now().isoformat()

            try:
                processed = extractor.process_job(job_row, profession_keyword=keyword)
                normalized_email = _normalize_email(processed.get("email"))
                has_valid_email = bool(normalized_email and "@" in normalized_email)

                if has_valid_email:
                    if normalized_email in existing_emails:
                        duplicate_emails += 1
                    else:
                        existing_emails.add(normalized_email)
                        extractor.stats["emails_found"] = int(extractor.stats.get("emails_found") or 0) + 1

                if processed.get("has_form") or processed.get("direct_application_url"):
                    try:
                        from routes.autofill import queue_autofill_job
                        queue_autofill_job(processed)
                    except Exception as q_err:
                        logger.debug("Autofill queue routing: %s", q_err)

                extractor.stats["processed"] = int(extractor.stats.get("processed") or 0) + 1
                processed_jobs.append(processed)
            except Exception as exc:
                logger.error("Ausbildungen update job row %s failed: %s", index, exc)
                job_row["email"] = f"ERROR: {exc}"
                job_row["phone"] = None
                job_row["arbeitsgeber"] = None
                job_row["email_extracted"] = False
                processed_jobs.append(job_row)
                extractor.stats["failed"] = int(extractor.stats.get("failed") or 0) + 1

            pct = min(95, 25 + int(((index + 1) / max(len(jobs_to_process), 1)) * 70))
            _set_ausbildungen_update_job(
                job_id,
                current_index=index + 1,
                emails_found=int(extractor.stats.get("emails_found") or 0),
                captchas_solved=int(extractor.stats.get("captchas_solved") or 0),
                failed=int(extractor.stats.get("failed") or 0),
                duplicate_emails=duplicate_emails,
                paused=False,
                captcha_needed=False,
                percent=pct,
                phase="extracting",
            )

            if len(processed_jobs) > 0 and (index + 1) % checkpoint_interval == 0:
                try:
                    interim_new = _prepare_download_jobs(processed_jobs)
                    interim_merged = _merge_records_by_email(existing_rows, interim_new)
                    if len(interim_merged) >= len(existing_rows):
                        _write_spreadsheet_records(file_path, interim_merged)
                        _invalidate_export_files_cache()
                except Exception as ck_err:
                    logger.warning("Incremental checkpoint save failed: %s", ck_err)

        new_rows = _prepare_download_jobs(processed_jobs)
        merged_rows = _merge_records_by_email(existing_rows, new_rows)
        new_rows_added = max(len(merged_rows) - len(existing_rows), 0)

        _set_ausbildungen_update_job(job_id, phase="saving", percent=96)
        if new_rows_added > 0 or len(processed_jobs) > 0:
            _write_spreadsheet_records(file_path, merged_rows)
            _invalidate_export_files_cache()

        with ausbildungen_update_jobs_lock:
            job = ausbildungen_update_jobs.get(job_id)
            if not job:
                return
            stop_requested = bool(job.get("stop_requested"))

        _set_ausbildungen_update_job(
            job_id,
            phase="stopped" if stop_requested else "completed",
            is_running=False,
            paused=False,
            continue_requested=False,
            captcha_needed=False,
            new_rows_added=new_rows_added,
            result_rows=len(merged_rows),
            percent=100,
            finished_at=datetime.now().isoformat(),
        )
    except Exception as exc:
        logger.error("Ausbildungen update %s failed: %s", job_id, exc)
        _set_ausbildungen_update_job(
            job_id,
            phase="failed",
            is_running=False,
            paused=False,
            continue_requested=False,
            captcha_needed=False,
            last_error=str(exc),
            finished_at=datetime.now().isoformat(),
        )
    finally:
        _clear_captcha_context("ausbildungen_update", job_id)
        if extractor:
            extractor.close()

@app.route("/")
def index():
    return _render_app_shell("search")


@app.route("/add")
def add():
    return redirect(url_for("index"))


@app.route("/ausbildungen")
def ausbildungen():
    return _render_app_shell("ausbildungen")


@app.route("/money")
def money():
    return _render_app_shell("money")


@app.route("/api/ausbildungen/files", methods=["GET"])
def ausbildungen_files_api():
    export_files = _list_auto_extraction_export_files()
    payload_files: List[Dict] = []

    for item in export_files:
        filename = str(item.get("filename") or "").strip()
        file_payload = dict(item)
        file_payload["active_job"] = _get_running_ausbildungen_update_for_file(filename)
        payload_files.append(file_payload)

    return jsonify(
        {
            "success": True,
            "files": payload_files,
            "updated_at": datetime.now().isoformat(),
        }
    )


@app.route("/api/ausbildungen/availability", methods=["GET", "POST"])
def ausbildungen_availability_api():
    from services.profession_matcher import evaluate_profession_match

    export_files = _list_auto_extraction_export_files()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        professions = data.get("professions")
        if isinstance(professions, list):
            results = {
                prof: evaluate_profession_match(prof, export_files)
                for prof in professions
            }
            return jsonify({"success": True, "results": results})
        profession = data.get("profession")
    else:
        profession = request.args.get("profession")

    result = evaluate_profession_match(str(profession or "").strip(), export_files)
    return jsonify({"success": True, "result": result, "profession": profession})


@app.route("/api/ausbildungen/update", methods=["POST"])
def start_ausbildungen_update():
    data = request.get_json(silent=True) or {}
    filename = str(data.get("filename") or "").strip()
    mode = str(data.get("mode") or "incremental").strip().lower()
    if not filename:
        return jsonify({"success": False, "message": "Dateiname fehlt"}), 400

    existing_job = _get_running_ausbildungen_update_for_file(filename)
    if existing_job:
        return jsonify(
            {
                "success": True,
                "job_id": existing_job.get("job_id"),
                "mode": existing_job.get("mode") or "incremental",
                "message": "Update laeuft bereits",
            }
        )

    file_path = _resolve_auto_extraction_export_path(filename)
    if not file_path:
        return jsonify({"success": False, "message": "Exportdatei nicht gefunden"}), 404

    try:
        payload = _create_ausbildungen_update_job(file_path, mode=mode)
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 500

    thread = threading.Thread(
        target=_run_ausbildungen_update_job,
        args=(str(payload.get("job_id") or ""),),
        daemon=True,
    )
    thread.start()

    return jsonify(
        {
            "success": True,
            "job_id": payload.get("job_id"),
            "mode": payload.get("mode"),
            "message": "Update gestartet",
        }
    )


@app.route("/api/ausbildungen/update/<job_id>", methods=["GET"])
def ausbildungen_update_status(job_id: str):
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Update-Job nicht gefunden"}), 404
        payload = dict(job)
    return jsonify({"success": True, "job": payload})


@app.route("/api/ausbildungen/update/<job_id>/stop", methods=["POST"])
def stop_ausbildungen_update(job_id: str):
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Update-Job nicht gefunden"}), 404
        if not job.get("is_running") and str(job.get("phase") or "") not in {"captcha", "stopping"}:
            return jsonify({"success": False, "message": "Update laeuft nicht"}), 400
        job["stop_requested"] = True
        job["paused"] = False
        job["continue_requested"] = False
        job["captcha_needed"] = False
        job["phase"] = "stopping"
        job["updated_at"] = datetime.now().isoformat()

    _clear_captcha_context("ausbildungen_update", job_id)
    return jsonify({"success": True, "message": "Stop des Updates angefordert"})


@app.route("/api/ausbildungen/file/<filename>/preview", methods=["GET"])
def ausbildungen_file_preview(filename: str):
    file_path = _resolve_auto_extraction_export_path(filename)
    if not file_path:
        return jsonify({"success": False, "message": "Exportdatei nicht gefunden"}), 404
    try:
        records = _load_spreadsheet_records(file_path)
        columns = list(records[0].keys()) if records else []
        email_count = sum(1 for r in records if bool(str(r.get("email") or "").strip()))
        return jsonify({
            "success": True,
            "filename": file_path.name,
            "total_rows": len(records),
            "email_count": email_count,
            "columns": columns,
            "rows": records[:100],
            "is_truncated": len(records) > 100,
        })
    except Exception as exc:
        logger.error("Error previewing %s: %s", filename, exc)
        return jsonify({"success": False, "message": str(exc)}), 500


@app.route("/api/ausbildungen/file/<filename>/download", methods=["GET"])
def ausbildungen_file_download(filename: str):
    file_path = _resolve_auto_extraction_export_path(filename)
    if not file_path:
        return jsonify({"success": False, "message": "Exportdatei nicht gefunden"}), 404
    mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if file_path.suffix == ".xlsx" else "text/csv"
    return send_file(
        file_path,
        as_attachment=True,
        download_name=file_path.name,
        mimetype=mimetype,
    )


@app.route("/api/ausbildungen/file/<filename>/delete", methods=["POST", "DELETE"])
@app.route("/api/ausbildungen/file/<filename>", methods=["DELETE"])
def ausbildungen_file_delete(filename: str):
    file_path = _resolve_auto_extraction_export_path(filename)
    if not file_path:
        _invalidate_export_files_cache()
        return jsonify({
            "success": True,
            "message": f"Dataset '{filename}' is already deleted or not found.",
            "already_deleted": True,
        }), 200

    running_job = _get_running_ausbildungen_update_for_file(file_path.name)
    if running_job and running_job.get("is_running"):
        return jsonify({"success": False, "message": "Cannot delete file while an update process is running."}), 400

    try:
        file_path.unlink(missing_ok=True)
        _invalidate_export_files_cache()
        return jsonify({"success": True, "message": f"Dataset '{file_path.name}' deleted successfully."})
    except Exception as exc:
        logger.error("Error deleting file %s: %s", filename, exc)
        return jsonify({"success": False, "message": str(exc)}), 500


@app.route("/api/ausbildungen/merge", methods=["POST"])
def ausbildungen_merge_files():
    data = request.get_json(silent=True) or {}
    filenames = data.get("filenames") or []
    delete_sources = bool(data.get("delete_sources", False))
    output_name = str(data.get("output_name") or "").strip()

    if not isinstance(filenames, list) or len(filenames) < 2:
        return jsonify({"success": False, "message": "At least 2 files must be selected for merging."}), 400

    resolved_paths: List[Path] = []
    for fn in filenames:
        path = _resolve_auto_extraction_export_path(str(fn).strip())
        if not path:
            return jsonify({"success": False, "message": f"File not found: {fn}"}), 404
        job = _get_running_ausbildungen_update_for_file(path.name)
        if job and job.get("is_running"):
            return jsonify({"success": False, "message": f"File {path.name} is currently updating and cannot be merged."}), 400
        resolved_paths.append(path)

    try:
        all_records: List[Dict] = []
        total_input_rows = 0
        detected_topics: List[str] = []

        for p in resolved_paths:
            recs = _load_spreadsheet_records(p)
            total_input_rows += len(recs)
            all_records.extend(recs)
            dname = _format_auto_export_domain_name(p)
            if dname and dname != "unbekannt":
                detected_topics.append(dname)

        if not all_records:
            return jsonify({"success": False, "message": "The selected files do not contain any records."}), 400

        deduped_map: Dict[str, Dict] = {}
        no_key_records: List[Dict] = []

        for record in all_records:
            email = str(record.get("email") or "").strip().lower()
            title = str(record.get("title") or "").strip().lower()
            company = str(record.get("company") or "").strip().lower()
            apply_url = str(record.get("apply_url") or record.get("bewerbung_link") or record.get("form_link") or "").strip().lower()

            dedup_key = ""
            if email and "@" in email:
                dedup_key = f"email:{email}"
            elif title and company:
                dedup_key = f"job:{title}:::{company}"
            elif apply_url:
                dedup_key = f"url:{apply_url}"

            if not dedup_key:
                no_key_records.append(record)
                continue

            if dedup_key not in deduped_map:
                deduped_map[dedup_key] = copy.deepcopy(record)
            else:
                existing = deduped_map[dedup_key]
                for k, v in record.items():
                    if bool(v) and not bool(existing.get(k)):
                        existing[k] = v

        final_records = list(deduped_map.values()) + no_key_records
        duplicates_removed = total_input_rows - len(final_records)

        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        if output_name:
            clean_stem = re.sub(r"[^\w\-_]", "_", output_name)
            if clean_stem.endswith(".xlsx") or clean_stem.endswith(".csv"):
                clean_stem = Path(clean_stem).stem
            merged_filename = f"{clean_stem}.xlsx"
        else:
            topic_slug = "dataset"
            if detected_topics:
                from collections import Counter
                most_common = Counter(detected_topics).most_common(1)[0][0]
                topic_slug = re.sub(r"[^\w]+", "_", most_common).strip("_")
            merged_filename = f"merged_{topic_slug}_{timestamp_str}.xlsx"

        merged_path = AUTO_EXTRACTION_EXPORT_DIR / merged_filename
        _write_spreadsheet_records(merged_path, final_records)

        deleted_count = 0
        if delete_sources:
            for p in resolved_paths:
                if p.resolve() != merged_path.resolve():
                    try:
                        p.unlink()
                        deleted_count += 1
                    except Exception as err:
                        logger.warning("Could not delete source file %s: %s", p.name, err)

        _invalidate_export_files_cache()

        return jsonify({
            "success": True,
            "message": f"Successfully merged {len(final_records)} records ({duplicates_removed} duplicates removed).",
            "merged_filename": merged_filename,
            "total_source_files": len(resolved_paths),
            "total_input_rows": total_input_rows,
            "unique_rows": len(final_records),
            "duplicates_removed": duplicates_removed,
            "deleted_sources": deleted_count,
        })
    except Exception as exc:
        logger.error("Error merging files: %s", exc)
        return jsonify({"success": False, "message": str(exc)}), 500


@app.route("/create-anschreibens")
def create_anschreibens():
    # Render the PDF generator directly inside the shared SPA shell.
    return _render_app_shell("create-anschreibens")


@app.route("/pdf")
def pdf_frontend_root():
    # Standalone fallback PDF generator UI.
    if not (PDF_GENERATOR_FRONTEND_DIR / "index.html").exists():
        return render_template(
            "error.html",
            error=f"PDF generator frontend not found in {PDF_GENERATOR_FRONTEND_DIR}",
        )
    return send_from_directory(str(PDF_GENERATOR_FRONTEND_DIR), "index.html")


@app.route("/pdf/<path:filename>")
def pdf_frontend_assets(filename):
    return send_from_directory(str(PDF_GENERATOR_FRONTEND_DIR), filename)


def _build_pdf_autoload_session_payload(source: str) -> Tuple[Dict, int]:
    normalized_source = str(source or "latest").strip().lower()

    with status_lock:
        manual_jobs = list(extraction_status.get("jobs", []))
        auto_jobs = list(auto_extraction_status.get("jobs", []))

    selected_jobs = []
    selected_source = "latest"

    if normalized_source == "manual":
        selected_jobs = manual_jobs
        selected_source = "manual"
    elif normalized_source == "auto":
        selected_jobs = auto_jobs
        selected_source = "auto"
    else:
        selected_jobs = auto_jobs if auto_jobs else manual_jobs
        selected_source = "auto" if auto_jobs else "manual"

    prepared_jobs = _prepare_download_jobs(selected_jobs)
    if not prepared_jobs:
        return {"error": "No collected jobs with valid emails found."}, 400

    payload = _create_pdf_session_from_rows(prepared_jobs)
    payload["source"] = selected_source
    return payload, 200


def _build_pdf_export_file_session_payload(
    filename: str,
    application_id: str = None,
    application: Optional[Dict] = None,
) -> Tuple[Dict, int]:
    file_path = _resolve_auto_extraction_export_path(filename)
    if not file_path:
        return {"error": "Exportdatei nicht gefunden."}, 404

    rows = _load_spreadsheet_records(file_path)
    prepared_rows = _prepare_download_jobs(rows)
    if not prepared_rows:
        return {"error": "Keine gültigen Datensätze in der Exportdatei gefunden."}, 400

    application_payload = dict(application or {})
    if not application_payload and application_id:
        application_payload = _get_firebase_application_by_id(application_id) or {}

    if application_payload:
        bewerbungen_str = str(
            application_payload.get("bewerbungen")
            or application_payload.get("pack")
            or ""
        ).strip()
        try:
            limit_match = re.search(r"\d+", bewerbungen_str)
            limit = int(limit_match.group(0)) if limit_match else int(bewerbungen_str)
            if limit > 0:
                prepared_rows = prepared_rows[:limit]
        except ValueError:
            pass

    payload = _create_pdf_session_from_rows(prepared_rows)
    payload["source"] = "export_file"
    payload["filename"] = file_path.name
    payload["display_name"] = _format_auto_export_domain_name(file_path)

    if application_payload:
        payload["application_data"] = application_payload
        payload["application_summary"] = _build_pdf_application_summary(application_payload)
        
    return payload, 200


def _get_firebase_application_by_id(application_id: str) -> Optional[Dict]:
    normalized_application_id = str(application_id or "").strip()
    if not normalized_application_id:
        return None

    try:
        db = _get_firebase_db()
        if db is None:
            return None

        document = db.collection("applications").document(normalized_application_id).get()
        if not getattr(document, "exists", False):
            return None
        return _normalize_firebase_application(document.id, document.to_dict())
    except Exception as exc:
        logger.warning("Failed to fetch Firebase application %s: %s", normalized_application_id, exc)
        return None


def _pick_best_first_value(payload: Dict, keys: Iterable[str]) -> str:
    if not isinstance(payload, dict):
        payload = {}
    for key in keys:
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def _build_email_templates_from_anschreiben(
    anschreiben_text: str,
    job_title: str = "",
    company: str = "",
) -> Dict[str, str]:
    job_title = str(job_title or "").strip() or "einen Ausbildungsplatz"
    company_placeholder = str(company or "").strip() or "{{company}}"

    safe_subject = f"Bewerbung um einen Ausbildungsplatz als {job_title} bei {company_placeholder}"
    safe_body = (
        "{{anrede}} {{arbeitsgeber}},\n\n"
        f"hiermit bewerbe ich mich um einen Ausbildungsplatz als {job_title} bei {company_placeholder} in {{city}}.\n\n"
        "Im Anhang finden Sie meine Bewerbungsunterlagen.\n\n"
        "Ich freue mich auf Ihre Rückmeldung.\n\n"
        "Mit freundlichen Grüßen\n"
        "{{full_name}}"
    )

    source_text = _normalize_rendered_text(anschreiben_text)
    if not source_text:
        return {"subject": safe_subject, "body": safe_body}

    try:
        subject = None
        body = None

        if _has_meaningful_text(source_text):
            subject = f"Bewerbung um einen Ausbildungsplatz als {job_title} bei {company_placeholder}"

            cleaned = source_text
            greeting = "{{anrede}} {{arbeitsgeber}},"
            if "{{anrede}}" in cleaned or "{{arbeitsgeber}}" in cleaned:
                cleaned = cleaned
            elif ARBEITGEBER_PATTERN.search(cleaned):
                cleaned = ARBEITGEBER_PATTERN.sub(greeting, cleaned, count=1)

            lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
            body_lines = []
            for line in lines:
                if len(body_lines) >= 6:
                    break
                body_lines.append(line)

            body = "\n".join(body_lines).strip()
            if len(body) > 900:
                body = body[:900].rsplit("\n", 1)[0].strip()

        return {
            "subject": subject or safe_subject,
            "body": body or safe_body,
        }
    except Exception:
        return {
            "subject": safe_subject,
            "body": safe_body,
        }


def _application_document_name(item: object) -> str:
    if isinstance(item, dict):
        for key in ("name", "filename", "fileName", "path", "url", "downloadURL", "href"):
            value = str(item.get(key) or "").strip()
            if value:
                return value.split("?", 1)[0].rstrip("/").split("/")[-1] or value
        return "Dokument"

    value = str(item or "").strip()
    if not value:
        return "Dokument"
    return value.split("?", 1)[0].rstrip("/").split("/")[-1] or value


def _normalize_application_documents(documents: object) -> List[Dict[str, str]]:
    if not isinstance(documents, list):
        return []

    normalized: List[Dict[str, str]] = []
    for item in documents:
        if isinstance(item, dict):
            document = {
                str(key): str(value).strip()
                for key, value in item.items()
                if str(key or "").strip() and str(value or "").strip()
            }
            if not document:
                continue
            document.setdefault("name", _application_document_name(document))
            normalized.append(document)
            continue

        value = str(item or "").strip()
        if value:
            normalized.append({"path": value, "name": _application_document_name(value)})

    return normalized


def _format_application_datetime(value: object) -> str:
    timestamp = _coerce_firebase_datetime(value)
    if timestamp is None:
        return "k. A."
    return timestamp.strftime("%d.%m.%Y %H:%M")


def _build_pdf_application_summary(application: Optional[Dict]) -> Dict[str, object]:
    payload = dict(application or {})
    documents = _normalize_application_documents(payload.get("documents"))

    created_at_display = str(payload.get("created_at_display") or "").strip()
    if not created_at_display:
        created_at_display = _format_application_datetime(
            payload.get("createdAt") or payload.get("created_at")
        )

    document_count = payload.get("document_count")
    try:
        normalized_document_count = int(document_count)
    except Exception:
        normalized_document_count = len(documents)

    source_label = str(
        payload.get("source_label")
        or payload.get("_source")
        or payload.get("source")
        or "Application"
    ).strip()

    return {
        "id": str(payload.get("id") or "").strip(),
        "full_name": str(payload.get("fullName") or payload.get("full_name") or payload.get("name") or "").strip(),
        "email": _normalize_email(_pick_best_first_value(payload, ["email", "sender_email", "gmail"])),
        "sender_email": _normalize_email(_pick_best_first_value(payload, ["sender_email", "email", "gmail"])),
        "whatsapp": str(payload.get("whatsapp") or "").strip(),
        "bereich": str(payload.get("bereich") or payload.get("field") or "").strip(),
        "bewerbungen": str(payload.get("bewerbungen") or payload.get("pack") or "").strip(),
        "bank": str(payload.get("bank") or "").strip(),
        "language_level": str(payload.get("languageLevel") or payload.get("language_level") or "").strip(),
        "source_label": source_label,
        "document_count": max(0, normalized_document_count),
        "created_at_display": created_at_display,
        "documents": documents,
    }


def _build_pdf_firebase_application_summary(application: Optional[Dict]) -> Dict[str, object]:
    payload = dict(application or {})
    payload.setdefault("source_label", "Firebase")
    return _build_pdf_application_summary(payload)


def _build_pdf_row_from_firebase_application(application: Optional[Dict]) -> Dict[str, str]:
    summary = _build_pdf_application_summary(application)
    document_names = ", ".join(
        _application_document_name(item)
        for item in (summary.get("documents") or [])
        if _application_document_name(item)
    )
    created_at_display = str(summary.get("created_at_display") or "").strip()
    full_name = str(summary.get("full_name") or "").strip()
    email = _normalize_email(summary.get("email"))
    bereich = str(summary.get("bereich") or "").strip()
    fallback_id = str(summary.get("id") or "").strip()[:8]
    fallback_name = f"bewerber_{fallback_id}" if fallback_id else "bewerber"
    display_name = full_name or email or bereich or fallback_name

    row = {
        "id": str(summary.get("id") or "").strip(),
        "application_id": str(summary.get("id") or "").strip(),
        "fullName": full_name,
        "full_name": full_name,
        "name": full_name,
        "BewerberName": full_name,
        "email": email,
        "recipient": email,
        "whatsapp": str(summary.get("whatsapp") or "").strip(),
        "telefon": str(summary.get("whatsapp") or "").strip(),
        "phone": str(summary.get("whatsapp") or "").strip(),
        "bereich": bereich,
        "bewerbungen": str(summary.get("bewerbungen") or "").strip(),
        "bank": str(summary.get("bank") or "").strip(),
        "languageLevel": str(summary.get("language_level") or "").strip(),
        "language_level": str(summary.get("language_level") or "").strip(),
        "documents": document_names,
        "document_count": str(summary.get("document_count") or 0),
        "created_at": created_at_display,
        "created_at_display": created_at_display,
        "company": display_name,
        "Unternehmen": display_name,
        "Firma": display_name,
        "source_label": str(summary.get("source_label") or "Application").strip(),
    }

    return {
        key: str(value).strip()
        for key, value in row.items()
        if str(key or "").strip() and str(value or "").strip()
    }


def _build_pdf_firebase_application_session_payload(
    application: Optional[Dict],
    application_id: str,
) -> Tuple[Dict, int]:
    normalized_application_id = str(application_id or "").strip()
    application_payload = dict(application or {})

    if not application_payload and normalized_application_id:
        application_payload = _get_firebase_application_by_id(normalized_application_id) or {}

    if application_payload:
        application_payload.setdefault("source_label", "Firebase")

    return _build_pdf_application_session_payload(
        application_payload,
        normalized_application_id,
        source_label="Firebase",
    )


def _build_pdf_application_session_payload(
    application: Optional[Dict],
    application_id: str,
    source_label: str = "Application",
) -> Tuple[Dict, int]:
    normalized_application_id = str(application_id or "").strip()
    application_payload = dict(application or {})

    if not application_payload:
        return {"error": "Bewerbung nicht gefunden."}, 404

    if normalized_application_id and not str(application_payload.get("id") or "").strip():
        application_payload["id"] = normalized_application_id
    application_payload.setdefault("source_label", source_label)

    row = _build_pdf_row_from_firebase_application(application_payload)
    if not row:
        return {"error": "Bewerbung enthält keine gültigen Daten."}, 400

    payload = _create_pdf_session_from_rows([row])
    summary = _build_pdf_application_summary(application_payload)
    payload["source"] = "application"
    payload["application_id"] = str(summary.get("id") or normalized_application_id).strip()
    payload["display_name"] = (
        str(summary.get("full_name") or "").strip()
        or str(summary.get("email") or "").strip()
        or str(row.get("company") or "").strip()
    )
    payload["application_summary"] = summary
    payload["application_data"] = application_payload
    return payload, 200


def _build_pdf_campaign_editor_session_payload(campaign_id: str) -> Tuple[Dict, int]:
    normalized_campaign_id = str(campaign_id or "").strip()
    if not normalized_campaign_id:
        return {"error": "Ungültige Kampagnen-ID"}, 400

    if _get_active_email_send_job_for_campaign(normalized_campaign_id):
        return {
            "error": "Anschreiben kann nur bearbeitet werden, wenn der Versand gestoppt ist."
        }, 409

    campaign = _get_saved_email_campaign(normalized_campaign_id)
    if not campaign:
        return {"error": "Gespeicherte Vorlage nicht gefunden."}, 404
    if str(campaign.get("mode") or "") != "transfer":
        return {"error": "Anschreiben-Bearbeitung ist nur für PDF-Kampagnen verfügbar."}, 400
    if not _campaign_has_saved_anschreiben(campaign):
        return {"error": "Für diese Kampagne wurden keine gespeicherten Anschreiben-Daten gefunden."}, 409

    editor_rows, campaign_row_indices = _build_pdf_editor_rows_from_campaign(campaign)
    if not editor_rows:
        return {"error": "Keine offenen Empfänger mehr für diese Kampagne."}, 400

    session_payload = _create_pdf_session_from_rows(editor_rows)
    session_id = str(session_payload.get("session_id") or "").strip()
    session_data = _pdf_sessions.get(session_id)
    if not session_data:
        return {"error": "Editor-Sitzung konnte nicht erstellt werden."}, 500

    anschreiben = _normalize_campaign_anschreiben_metadata(campaign.get("anschreiben") or {})
    session_data["template"] = anschreiben["templates"][anschreiben["active_template_index"]]
    session_data["templates"] = list(anschreiben.get("templates") or [""])
    session_data["active_template_index"] = int(anschreiben.get("active_template_index") or 0)
    session_data["filename_format"] = anschreiben.get("filename_format") or "{{Unternehmen}}"
    session_data["layout_options"] = _normalize_pdf_layout_options(
        anschreiben.get("layout_options") or {}
    )
    session_data["editor_campaign_id"] = normalized_campaign_id
    session_data["campaign_row_indices"] = list(campaign_row_indices)

    design_payload = _read_binary_file_as_base64(anschreiben.get("design_pdf_path") or "")
    restored_design_path = _restore_design_pdf_for_session(session_id, design_payload)
    if restored_design_path:
        session_data["design_pdf_path"] = restored_design_path

    session_payload["templates"] = list(session_data.get("templates") or [""])
    session_payload["active_template_index"] = int(session_data.get("active_template_index") or 0)
    session_payload["layout_options"] = dict(session_data.get("layout_options") or PDF_LAYOUT_DEFAULTS)
    session_payload["filename_format"] = (
        str(session_data.get("filename_format") or "{{Unternehmen}}")
    )
    session_payload["design_pdf_name"] = (
        design_payload.get("filename")
        if isinstance(design_payload, dict)
        else ""
    )

    campaign_display_name = str(campaign.get("full_name") or campaign.get("name") or "").strip()
    campaign_sender_email = str(campaign.get("sender_email") or "").strip()
    campaign_application_summary = {
        "id": normalized_campaign_id,
        "full_name": campaign_display_name,
        "email": campaign_sender_email,
        "sender_email": campaign_sender_email,
        "whatsapp": "",
        "bereich": "",
        "bewerbungen": "",
        "bank": "",
        "language_level": "",
        "source_label": "Campaign",
        "document_count": 0,
        "created_at_display": str(campaign.get("created_at") or "").strip(),
        "documents": [],
    }
    campaign_application_data = {
        "id": normalized_campaign_id,
        "full_name": campaign_display_name,
        "email": campaign_sender_email,
        "sender_email": campaign_sender_email,
        "documents": [],
        "source_label": "Campaign",
    }
    session_data["application_summary"] = dict(campaign_application_summary)
    session_data["application_data"] = dict(campaign_application_data)
    session_payload["application_summary"] = dict(campaign_application_summary)
    session_payload["application_data"] = dict(campaign_application_data)

    session_payload["edit_campaign_id"] = normalized_campaign_id
    session_payload["display_name"] = campaign_display_name
    return session_payload, 200


@app.route("/api/campaign-anschreiben/<campaign_id>", methods=["GET"])
def load_campaign_anschreiben_editor(campaign_id: str):
    payload, status_code = _build_pdf_campaign_editor_session_payload(campaign_id)
    return jsonify(payload), status_code


@app.route("/api/create-anschreibens/bootstrap", methods=["GET"])
def create_anschreibens_bootstrap_api():
    session_id_arg = (request.args.get("session_id") or "").strip()
    edit_campaign_id = (request.args.get("edit_campaign") or "").strip()
    autoload_source = (request.args.get("autoload") or "").strip()
    filename = (request.args.get("filename") or "").strip()
    application_id = (request.args.get("application_id") or "").strip()

    if session_id_arg and session_id_arg in _pdf_sessions:
        session_data = _pdf_sessions[session_id_arg]
        payload = {
            "session_id": session_id_arg,
            "columns": session_data.get("columns", []),
            "preview": session_data.get("rows", [])[:20],
            "row_count": len(session_data.get("rows", [])),
            "templates": session_data.get("templates", [""]),
            "active_template_index": session_data.get("active_template_index", 0),
            "filename_format": session_data.get("filename_format", "{{Unternehmen}}"),
            "layout_options": session_data.get("layout_options", {}),
            "client_id": session_data.get("client_id", ""),
            "client_name": session_data.get("client_name", ""),
        }
        return jsonify({"success": True, "mode": "direct_session", "session": payload})

    if edit_campaign_id:
        payload, status_code = _build_pdf_campaign_editor_session_payload(edit_campaign_id)
        if status_code != 200:
            return jsonify(payload), status_code
        return jsonify({"success": True, "mode": "edit_campaign", "session": payload})

    if autoload_source:
        payload, status_code = _build_pdf_autoload_session_payload(autoload_source)
        if status_code != 200:
            return jsonify(payload), status_code
        return jsonify({"success": True, "mode": "autoload", "session": payload})

    if filename:
        payload, status_code = _build_pdf_export_file_session_payload(filename, application_id=application_id)
        if status_code != 200:
            return jsonify(payload), status_code
        return jsonify({"success": True, "mode": "export_file", "session": payload})

    if application_id:
        # Fallback to returning just the application data if no export file is chosen yet
        application = _get_firebase_application_by_id(application_id)
        if application:
            payload = {
                "session_id": "",
                "columns": [],
                "preview": [],
                "templates": [],
                "application_data": application,
                "application_summary": _build_pdf_firebase_application_summary(application)
            }
            return jsonify({"success": True, "mode": "firebase_only", "session": payload})

    return jsonify({"success": True, "mode": "empty", "session": None})


@app.route("/api/create-anschreibens/direct-jobs-bootstrap", methods=["POST"])
def create_anschreibens_direct_jobs_bootstrap_api():
    """
    Directly transfers selected job listings from Search to Cover Letter Studio
    without requiring manual export to Excel and re-upload.
    Also links client candidate profile data if client_id is provided.
    """
    data = request.get_json(silent=True) or {}
    raw_jobs = data.get("jobs") or []
    client_id = str(data.get("client_id") or "").strip()

    if not raw_jobs:
        return jsonify({"success": False, "error": "Keine Stellen zur Übertragung ausgewählt."}), 400

    prepared_jobs = _prepare_download_jobs(raw_jobs)
    if not prepared_jobs:
        prepared_jobs = []
        for j in raw_jobs:
            if isinstance(j, dict):
                prepared_jobs.append({
                    "Unternehmen": j.get("company") or j.get("Unternehmen") or "Unternehmen",
                    "Position": j.get("title") or j.get("Position") or j.get("Titel") or "Fachkraft",
                    "Titel": j.get("title") or j.get("Position") or j.get("Titel") or "Fachkraft",
                    "Ort": j.get("location") or j.get("city") or j.get("Ort") or "",
                    "E-Mail": j.get("email") or j.get("E-Mail") or "",
                    "EMail": j.get("email") or j.get("E-Mail") or "",
                    "Bewerbungslink": j.get("apply_url") or j.get("bewerbung_link") or j.get("url") or "",
                    "Quelle": j.get("source") or j.get("Quelle") or "Suche",
                })

    client_name = ""
    client_profile = None
    if client_id:
        from services.client_manager import client_manager
        client_profile = client_manager.get_client(client_id)
        if client_profile:
            applicant = client_profile.get("applicant", {})
            personal = applicant.get("personal", {})
            contact = applicant.get("contact", {})
            address = contact.get("address", {})
            prof = applicant.get("professional_profile", {})

            client_name = personal.get("full_name") or f"{personal.get('first_name', '')} {personal.get('last_name', '')}".strip()
            applicant_street = f"{address.get('street', '')} {address.get('house_number', '')}".strip()
            applicant_city = f"{address.get('postal_code', '')} {address.get('city', '')}".strip()
            applicant_email = contact.get("email", "")
            applicant_phone = contact.get("phone_display") or contact.get("phone", "")
            applicant_title = prof.get("current_title") or prof.get("headline", "")

            for r in prepared_jobs:
                r["Bewerber_Name"] = client_name
                r["Bewerber_Strasse"] = applicant_street
                r["Bewerber_PLZ_Ort"] = applicant_city
                r["Bewerber_Email"] = applicant_email
                r["Bewerber_Telefon"] = applicant_phone
                r["Bewerber_Titel"] = applicant_title

    payload = _create_pdf_session_from_rows(prepared_jobs)
    session_id = payload["session_id"]

    if client_profile and client_name:
        default_tpl = (
            f"{{{{Bewerber_Name}}}}\n"
            f"{{{{Bewerber_Strasse}}}}\n"
            f"{{{{Bewerber_PLZ_Ort}}}}\n"
            f"{{{{Bewerber_Email}}}} | {{{{Bewerber_Telefon}}}}\n\n"
            f"{{{{Unternehmen}}}}\n"
            f"{{{{Ort}}}}\n\n"
            f"Bewerbung als {{{{Position}}}}\n\n"
            f"Sehr geehrte Damen und Herren,\n\n"
            f"mit großem Interesse bewerbe ich mich bei {{{{Unternehmen}}}} auf die offene Stelle als {{{{Position}}}} in {{{{Ort}}}}.\n\n"
            f"Als engagierter Kandidat bringe ich fundierte Fachkenntnisse und Begeisterung für diesen Aufgabenbereich mit. "
            f"Gerne möchte ich meine Fähigkeiten aktiv in Ihr Team einbringen und zum Erfolg Ihres Unternehmens beitragen.\n\n"
            f"Über die Gelegenheit zu einem persönlichen Kennenlernen freue ich mich sehr.\n\n"
            f"Mit freundlichen Grüßen\n\n"
            f"{{{{Bewerber_Name}}}}"
        )
        if session_id in _pdf_sessions:
            _pdf_sessions[session_id]["templates"] = [default_tpl]
            _pdf_sessions[session_id]["template"] = default_tpl
            _pdf_sessions[session_id]["client_id"] = client_id
            _pdf_sessions[session_id]["client_name"] = client_name
        payload["templates"] = [default_tpl]
        payload["template"] = default_tpl

    if session_id in _pdf_sessions:
        _pdf_sessions[session_id]["client_id"] = client_id
        _pdf_sessions[session_id]["client_name"] = client_name

    payload["client_id"] = client_id
    payload["client_name"] = client_name
    payload["row_count"] = len(prepared_jobs)

    return jsonify({
        "success": True,
        "session_id": session_id,
        "client_id": client_id,
        "client_name": client_name,
        "session": payload,
        "redirect_url": f"/create-anschreibens?session_id={session_id}",
    })


@app.route("/api/create-anschreibens/exports", methods=["GET"])
def create_anschreibens_exports_api():
    return jsonify(
        {
            "success": True,
            "files": _list_auto_extraction_export_files(),
            "updated_at": datetime.now().isoformat(),
        }
    )


@app.route("/api/create-anschreibens/firebase-bootstrap", methods=["POST"])
def create_anschreibens_firebase_bootstrap_api():
    data = request.get_json(silent=True) or {}
    application_payload = data.get("application") if isinstance(data.get("application"), dict) else {}
    application_id = str(data.get("application_id") or "").strip()

    payload, status_code = _build_pdf_firebase_application_session_payload(
        application_payload,
        application_id,
    )
    if status_code != 200:
        return jsonify(payload), status_code

    return jsonify({"success": True, "mode": "firebase_application", "session": payload})


@app.route("/api/create-anschreibens/application-bootstrap", methods=["POST"])
def create_anschreibens_application_bootstrap_api():
    data = request.get_json(silent=True) or {}
    application_payload = data.get("application") if isinstance(data.get("application"), dict) else {}
    application_id = str(data.get("application_id") or "").strip()
    filename = str(data.get("filename") or "").strip()
    source_label = str(data.get("source_label") or application_payload.get("source_label") or "Supabase").strip()

    if filename:
        payload, status_code = _build_pdf_export_file_session_payload(
            filename,
            application_id=application_id,
            application=application_payload,
        )
    else:
        payload, status_code = _build_pdf_application_session_payload(
            application_payload,
            application_id,
            source_label=source_label,
        )

    if status_code != 200:
        return jsonify(payload), status_code

    return jsonify({"success": True, "mode": "application", "session": payload})


@app.route("/send-emails", methods=["GET", "POST"])
def send_emails():
    return _render_app_shell("send-emails")


def _resolve_generated_pdf_batch_dir(folder_name: str) -> Optional[Path]:
    raw = str(folder_name or "").strip()
    if not raw or raw in (".", "..") or "/" in raw or "\\" in raw:
        return None
    base_dir = PDF_GENERATOR_OUTPUT_DIR.resolve()
    try:
        resolved = (base_dir / raw).resolve()
        resolved.relative_to(base_dir)
    except Exception:
        return None
    return resolved if resolved.is_dir() else None


def _normalize_pdf_match_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", "", str(value or "").strip().lower())


def _build_batch_pdf_index(batch_dir: Path) -> Dict[str, Path]:
    index: Dict[str, Path] = {}
    if not batch_dir or not batch_dir.is_dir():
        return index
    for pdf_path in sorted(batch_dir.glob("*.pdf")):
        if not pdf_path.is_file() or pdf_path.stat().st_size <= 0:
            continue
        stem = pdf_path.stem
        index.setdefault(f"exact:{stem}", pdf_path)
        index.setdefault(f"lower:{stem.lower()}", pdf_path)
        norm = _normalize_pdf_match_key(stem)
        if norm:
            index.setdefault(f"norm:{norm}", pdf_path)
    return index


def _match_company_pdf_in_batch(
    batch_dir: Path,
    company_name: str,
    pdf_index: Dict[str, Path],
) -> Optional[Path]:
    comp = str(company_name or "").strip()
    if not comp or not pdf_index:
        return None
    sanitized = _sanitize_pdf_name(comp, "")
    for candidate_key in (
        f"exact:{sanitized}",
        f"exact:{comp}",
        f"lower:{sanitized.lower()}",
        f"lower:{comp.lower()}",
        f"norm:{_normalize_pdf_match_key(sanitized)}",
        f"norm:{_normalize_pdf_match_key(comp)}",
    ):
        if candidate_key in pdf_index:
            return pdf_index[candidate_key]
    return None


@app.route("/api/send-emails/generated-pdf-batches", methods=["GET"])
def send_emails_generated_pdf_batches_api():
    batches = []
    if PDF_GENERATOR_OUTPUT_DIR.exists():
        dirs = [d for d in PDF_GENERATOR_OUTPUT_DIR.iterdir() if d.is_dir()]
        dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        for d in dirs:
            pdfs = sorted([p.name for p in d.glob("*.pdf") if p.is_file() and p.stat().st_size > 0])
            if not pdfs:
                continue
            batches.append({
                "folder": d.name,
                "pdf_count": len(pdfs),
                "modified_at": datetime.fromtimestamp(d.stat().st_mtime).strftime("%d.%m.%Y %H:%M"),
                "sample_files": pdfs[:8],
            })
    return jsonify({"success": True, "batches": batches})


@app.route("/api/send-emails/generated-pdf-batches/<folder>/files", methods=["GET"])
def send_emails_generated_pdf_batch_files_api(folder: str):
    batch_dir = _resolve_generated_pdf_batch_dir(folder)
    if not batch_dir:
        return jsonify({"success": False, "error": "PDF batch folder not found."}), 404
    pdfs = sorted([p.name for p in batch_dir.glob("*.pdf") if p.is_file() and p.stat().st_size > 0])
    return jsonify({
        "success": True,
        "folder": batch_dir.name,
        "count": len(pdfs),
        "files": pdfs,
    })


@app.route("/api/send-emails/preview-generated-pdf", methods=["GET"])
def send_emails_preview_generated_pdf_api():
    transfer_id = (request.args.get("transfer") or "").strip()
    campaign_id = (request.args.get("campaign") or "").strip()
    folder = (request.args.get("folder") or "").strip()
    filename = (request.args.get("filename") or "").strip()
    row_index_raw = request.args.get("row_index", "0")

    target_path: Optional[Path] = None
    try:
        row_index = max(0, int(row_index_raw))
    except ValueError:
        row_index = 0

    if transfer_id:
        transfer_payload = get_email_transfer_session(transfer_id)
        if transfer_payload:
            rows = transfer_payload.get("rows") or []
            if 0 <= row_index < len(rows):
                raw_p = str(rows[row_index].get("pdf_path") or "").strip()
                if raw_p:
                    target_path = Path(raw_p)
    elif campaign_id:
        campaign = _get_saved_email_campaign(campaign_id)
        if campaign:
            rows = campaign.get("rows") or []
            if 0 <= row_index < len(rows):
                raw_p = str(rows[row_index].get("pdf_path") or "").strip()
                if raw_p:
                    target_path = Path(raw_p)
    elif folder and filename:
        batch_dir = _resolve_generated_pdf_batch_dir(folder)
        safe_name = Path(filename).name
        if batch_dir and safe_name and safe_name.lower().endswith(".pdf"):
            try:
                candidate = (batch_dir / safe_name).resolve()
                candidate.relative_to(batch_dir.resolve())
                if candidate.is_file():
                    target_path = candidate
            except Exception:
                target_path = None

    if not target_path or not target_path.is_file():
        return jsonify({"error": "PDF file not found."}), 404

    return send_file(
        str(target_path),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=target_path.name,
    )


@app.route("/api/send-emails/campaigns", methods=["GET"])
def send_emails_campaigns_api():
    transfer_id = (request.args.get("transfer") or "").strip()
    campaign_id = (request.args.get("campaign") or "").strip()
    transfer_info = None
    transfer_error = ""
    campaign_info = None
    campaign_error = ""
    active_send_job = None

    if campaign_id:
        campaign = _get_saved_email_campaign(campaign_id)
        if not campaign:
            campaign_error = "Gespeicherte Vorlage nicht gefunden."
        else:
            campaign_info = _build_send_page_campaign_info(campaign)
            active_send_job = _serialize_email_send_job_for_response(
                _get_active_email_send_job_for_campaign(campaign_info["id"])
            )
    elif transfer_id:
        payload = get_email_transfer_session(transfer_id)
        if not payload:
            transfer_error = "Transfer session not found or expired."
        else:
            rows = payload.get("rows", [])
            first_ctx = (rows[0].get("context") or {}) if rows and isinstance(rows[0], dict) else {}
            columns = [str(k) for k in first_ctx.keys()]
            for base_col in ("company", "email", "filename"):
                if base_col not in columns:
                    columns.append(base_col)
            transfer_info = {
                "id": transfer_id,
                "total_rows": len(rows),
                "pdf_count": sum(1 for r in rows if r.get("pdf_path")),
                "columns": columns,
                "preview": rows[:25],
                "full_name": str(payload.get("full_name") or "").strip(),
                "sender_email": str(payload.get("sender_email") or "").strip(),
                "email_subject_template": str(payload.get("email_subject_template") or "").strip(),
                "email_body_template": str(payload.get("email_body_template") or "").strip(),
                "job_title": str(payload.get("job_title") or "").strip(),
                "company": str(payload.get("company") or "").strip(),
                "source_pdf_session_id": str(payload.get("source_pdf_session_id") or "").strip(),
            }

    return jsonify(
        {
            "success": True,
            "transfer_info": transfer_info,
            "transfer_error": transfer_error,
            "campaign_info": campaign_info,
            "campaign_error": campaign_error,
            "active_send_job": active_send_job,
            "updated_at": datetime.now().isoformat(),
        }
    )


@app.route("/dashboard", methods=["GET"])
def dashboard():
    return _render_app_shell("dashboard")


@app.route("/firebase", methods=["GET"])
def firebase_page():
    return redirect(url_for("supabase_page"))


@app.route("/supabase", methods=["GET"])
def supabase_page():
    return _render_app_shell("supabase")


@app.route("/autofill", methods=["GET"])
@app.route("/autofill-hub", methods=["GET"])
def autofill_hub_page():
    return _render_app_shell("autofill")


@app.route("/api/profile/<profile_id>", methods=["GET"])
def get_candidate_profile(profile_id: str):
    base_dir = Path(__file__).resolve().parent
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", profile_id or "anass_sibbi")
    profile_path = base_dir / "ai-job-autofill" / "server" / "profiles" / f"{safe_id}.json"
    if not profile_path.exists():
        profile_path = base_dir / "ai-job-autofill" / "server" / "profiles" / "anass_sibbi.json"
    if not profile_path.exists():
        return jsonify({"success": False, "message": "Profile not found"}), 404
    try:
        with open(profile_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return jsonify({"success": True, "profile": data})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@app.route("/api/profile/<profile_id>", methods=["POST"])
def update_candidate_profile(profile_id: str):
    base_dir = Path(__file__).resolve().parent
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", profile_id or "anass_sibbi")
    profile_path = base_dir / "ai-job-autofill" / "server" / "profiles" / f"{safe_id}.json"
    if not profile_path.exists():
        return jsonify({"success": False, "message": "Profile not found"}), 404
    try:
        body = request.get_json(silent=True) or {}
        with open(profile_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        applicant = data.setdefault("applicant", {})
        prof = applicant.setdefault("professional_profile", {})

        if "summary_de" in body:
            prof["summary_de"] = str(body["summary_de"]).strip()
        if "headline" in body:
            prof["headline"] = str(body["headline"]).strip()
        if "skills" in body and isinstance(body["skills"], list):
            prof["skills"] = [str(s).strip() for s in body["skills"] if str(s).strip()]

        with open(profile_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        return jsonify({"success": True, "message": "Profil erfolgreich aktualisiert", "profile": data})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@app.route("/api/firebase/applications", methods=["GET"])
def firebase_applications_api():
    firebase_applications = _get_firebase_applications()
    return jsonify(
        {
            "success": True,
            "applications": firebase_applications,
            "updated_at": datetime.now().isoformat(),
        }
    )


@app.route("/api/dashboard/campaigns", methods=["GET"])
def dashboard_campaigns_api():
    campaigns = _list_dashboard_campaigns_with_jobs()
    return jsonify(
        {
            "success": True,
            "campaigns": campaigns,
            "updated_at": datetime.now().isoformat(),
        }
    )


@app.route("/api/campaign/delete/<campaign_id>", methods=["POST"])
def delete_campaign_template_api(campaign_id: str):
    success, message, status_code = _delete_saved_email_campaign_with_guard(campaign_id)
    return jsonify({"success": success, "message": message, "campaign_id": campaign_id}), status_code


@app.route("/dashboard/delete/<campaign_id>", methods=["POST"])
def delete_dashboard_campaign(campaign_id: str):
    success, message, _ = _delete_saved_email_campaign_with_guard(campaign_id)
    flash(message, "success" if success else "error")
    return redirect(url_for("dashboard"))


@app.route("/api/firebase/delete/<application_id>", methods=["POST"])
def delete_firebase_application(application_id: str):
    """Delete an application from Firebase Firestore."""
    try:
        db = _get_firebase_db()
        if db is None:
            return jsonify({"success": False, "message": "Firebase not available"}), 500
        
        db.collection("applications").document(application_id).delete()
        return jsonify({"success": True, "message": f"Application {application_id} deleted from Firebase"})
    except Exception as e:
        logger.error(f"Failed to delete Firebase application: {e}")
        return jsonify({"success": False, "message": str(e)}), 500


@app.route("/send", methods=["POST"])
@app.route("/send-email", methods=["POST"])
def send_email():
    data = request.get_json(silent=True) or {}
    to_email = data.get("to")
    subject = data.get("subject")
    body = data.get("body")
    sender_email_input = data.get("sender_email")
    app_password_input = data.get("app_password")

    if not to_email or not subject or not body:
        return jsonify({"success": False, "message": "Bitte alle Felder ausfuellen"}), 400

    try:
        sender = _get_email_sender_instance(sender_email_input, app_password_input)
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 400

    success, message = sender.send(to_email, subject, body)
    status_code = 200 if success else 500
    return jsonify({"success": success, "message": message}), status_code


def _set_email_send_job_state(job_id: str, **kwargs) -> Dict:
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            job = {
                "job_id": job_id,
                "status": "running",
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "total": 0,
                "processed": 0,
                "sent_success": 0,
                "failed_count": 0,
                "percent": 0.0,
                "campaign_id": "",
                "message": "",
                "started_at": "",
                "estimated_remaining_seconds": None,
                "eta_at": "",
                "stop_requested": False,
                "pause_requested": False,
                "paused": False,
            }
            email_send_jobs[job_id] = job
        job.update(kwargs)
        job["updated_at"] = datetime.now().isoformat()
        return dict(job)


def _serialize_email_send_job_for_response(job: Optional[Dict]) -> Optional[Dict]:
    if not job:
        return None
    return {
        "job_id": str(job.get("job_id") or ""),
        "status": str(job.get("status") or ""),
        "created_at": str(job.get("created_at") or ""),
        "updated_at": str(job.get("updated_at") or ""),
        "started_at": str(job.get("started_at") or ""),
        "finished_at": str(job.get("finished_at") or ""),
        "campaign_id": str(job.get("campaign_id") or ""),
        "total": int(job.get("total") or 0),
        "processed": int(job.get("processed") or 0),
        "sent_success": int(job.get("sent_success") or 0),
        "failed_count": int(job.get("failed_count") or 0),
        "percent": float(job.get("percent") or 0.0),
        "message": str(job.get("message") or ""),
        "estimated_remaining_seconds": job.get("estimated_remaining_seconds"),
        "eta_at": str(job.get("eta_at") or ""),
        "stop_requested": bool(job.get("stop_requested")),
        "pause_requested": bool(job.get("pause_requested")),
        "paused": bool(job.get("paused")) or str(job.get("status") or "") == "paused",
        "success": bool(job.get("success")),
        "status_code": int(job.get("status_code") or 0),
    }


def _is_email_send_job_active(job: Optional[Dict]) -> bool:
    status = str((job or {}).get("status") or "")
    return status in {"running", "paused"}


def _get_active_email_send_job_for_campaign(campaign_id: str) -> Optional[Dict]:
    target_campaign_id = str(campaign_id or "").strip()
    if not target_campaign_id:
        return None

    latest_job = None
    with email_send_jobs_lock:
        for job in email_send_jobs.values():
            if not _is_email_send_job_active(job):
                continue
            if str(job.get("campaign_id") or "") != target_campaign_id:
                continue
            if not latest_job or str(job.get("updated_at") or "") > str(
                latest_job.get("updated_at") or ""
            ):
                latest_job = dict(job)
    return latest_job




def _list_dashboard_campaigns_with_jobs() -> List[Dict]:
    campaigns = _list_saved_email_campaigns()
    active_jobs_by_campaign: Dict[str, Dict] = {}

    with email_send_jobs_lock:
        for job in email_send_jobs.values():
            if not _is_email_send_job_active(job):
                continue
            campaign_id = str(job.get("campaign_id") or "").strip()
            if not campaign_id:
                continue
            current = active_jobs_by_campaign.get(campaign_id)
            if not current or str(job.get("updated_at") or "") > str(
                current.get("updated_at") or ""
            ):
                active_jobs_by_campaign[campaign_id] = dict(job)

    enriched_campaigns = []
    for campaign in campaigns:
        total_rows = int(campaign.get("total_rows") or 0)
        sent_rows = int(campaign.get("sent_rows") or 0)
        progress_percent = round((sent_rows / total_rows) * 100.0, 2) if total_rows else 0.0
        active_job = active_jobs_by_campaign.get(str(campaign.get("id") or ""))
        active_status = str((active_job or {}).get("status") or "")

        campaign_payload = dict(campaign)
        campaign_payload["progress_percent"] = progress_percent
        campaign_payload["is_sending"] = active_status == "running"
        campaign_payload["is_paused"] = active_status == "paused"
        campaign_payload["has_active_job"] = bool(active_job)
        campaign_payload["active_job"] = _serialize_email_send_job_for_response(active_job)
        enriched_campaigns.append(campaign_payload)

    return enriched_campaigns


def _render_app_shell(initial_section: str = "search"):
    section = str(initial_section or "search").strip().lower()
    if section not in {
        "search",
        "dashboard",
        "supabase",
        "money",
        "ausbildungen",
        "create-anschreibens",
        "send-emails",
        "autofill",
        "ai-settings",
        "ki-einstellungen",
    }:
        section = "search"
    return render_template(
        "app_shell.html",
        initial_section=section,
        supabase_url=SUPABASE_URL,
        supabase_anon_key=SUPABASE_ANON_KEY,
    )


def _execute_bulk_send(
    payload: Dict,
    progress_callback=None,
    stop_requested_callback=None,
    wait_if_paused_callback=None,
) -> Tuple[Dict, int]:
    save_only = bool(payload.get("save_only"))
    sender_email_input = (payload.get("sender_email_input") or "").strip()
    app_password_input = (payload.get("app_password_input") or "").strip()
    full_name_input = (payload.get("full_name_input") or "").strip()
    campaign_id = (payload.get("campaign_id") or "").strip()
    transfer_session_id = (payload.get("transfer_session_id") or "").strip()
    recipient_column = (payload.get("recipient_column") or "email").strip()
    subject_template = payload.get("subject_template") or ""
    body_template = payload.get("body_template") or ""
    limit_raw = (payload.get("limit_raw") or "").strip()
    delay_raw = str(payload.get("delay_raw") or "0").strip()
    jitter_min_raw = str(payload.get("jitter_min_raw") or "").strip()
    jitter_max_raw = str(payload.get("jitter_max_raw") or "").strip()
    batch_size_raw = str(payload.get("batch_size_raw") or "").strip()
    batch_pause_minutes_raw = str(payload.get("batch_pause_minutes_raw") or "").strip()
    payload_one_document = (
        payload.get("one_document") if isinstance(payload.get("one_document"), dict) else {}
    )

    if not subject_template or not body_template:
        return {"success": False, "message": "Betreff- und Nachrichtenvorlage sind erforderlich"}, 400

    def _estimate_remaining_send_seconds(remaining_items: int, processed_items: int = 0) -> int:
        if remaining_items <= 0:
            return 0

        if has_jitter_min and has_jitter_max:
            average_delay = (jitter_min_seconds + jitter_max_seconds) / 2.0
        else:
            average_delay = delay_seconds

        delay_events_remaining = max(remaining_items - 1, 0)
        batch_pauses_remaining = 0
        if batch_size and batch_pause_seconds > 0:
            for send_pos in range(processed_items + 1, processed_items + remaining_items):
                if send_pos % batch_size == 0:
                    batch_pauses_remaining += 1

        total_seconds = (delay_events_remaining * average_delay) + (
            batch_pauses_remaining * batch_pause_seconds
        )
        return max(0, int(round(total_seconds)))

    batch_limit: Optional[int] = None
    if limit_raw:
        try:
            limit_value = int(limit_raw)
            if limit_value <= 0:
                return {"success": False, "message": "Das Limit muss groesser als 0 sein"}, 400
            batch_limit = limit_value
        except ValueError:
            return {"success": False, "message": "Das Limit muss eine gueltige Zahl sein"}, 400

    try:
        delay_seconds = float(delay_raw)
        if delay_seconds < 0:
            return {"success": False, "message": "Die Wartezeit muss 0 oder groesser sein"}, 400
    except ValueError:
        return {"success": False, "message": "Die Wartezeit muss eine gueltige Zahl sein"}, 400

    jitter_min_seconds = 0.0
    jitter_max_seconds = 0.0
    has_jitter_min = bool(jitter_min_raw)
    has_jitter_max = bool(jitter_max_raw)
    if has_jitter_min != has_jitter_max:
        return {
            "success": False,
            "message": "Bitte Jitter-Minimum und Jitter-Maximum beide setzen oder beide leer lassen.",
        }, 400
    if has_jitter_min and has_jitter_max:
        try:
            jitter_min_seconds = float(jitter_min_raw)
            jitter_max_seconds = float(jitter_max_raw)
        except ValueError:
            return {"success": False, "message": "Jitter-Werte muessen gueltige Zahlen sein"}, 400
        if jitter_min_seconds < 0 or jitter_max_seconds < 0:
            return {"success": False, "message": "Jitter-Werte muessen 0 oder groesser sein"}, 400
        if jitter_max_seconds < jitter_min_seconds:
            return {
                "success": False,
                "message": "Jitter-Maximum muss groesser oder gleich Jitter-Minimum sein",
            }, 400

    batch_size = None
    if batch_size_raw:
        try:
            batch_size_value = int(batch_size_raw)
            if batch_size_value <= 0:
                return {"success": False, "message": "Die Batch-Groesse muss groesser als 0 sein"}, 400
            batch_size = batch_size_value
        except ValueError:
            return {"success": False, "message": "Die Batch-Groesse muss eine gueltige Zahl sein"}, 400

    batch_pause_minutes = 0.0
    if batch_pause_minutes_raw:
        try:
            batch_pause_minutes = float(batch_pause_minutes_raw)
        except ValueError:
            return {"success": False, "message": "Die Batch-Pause muss eine gueltige Zahl sein"}, 400
        if batch_pause_minutes < 0:
            return {"success": False, "message": "Die Batch-Pause muss 0 oder groesser sein"}, 400
    batch_pause_seconds = batch_pause_minutes * 60.0

    campaign = None
    transfer_anschreiben_snapshot = {}
    source_rows: List[Dict] = []
    campaign_mode = "upload"
    if campaign_id:
        campaign = _get_saved_email_campaign(campaign_id)
        if not campaign:
            return {"success": False, "message": "Gespeicherte Vorlage nicht gefunden."}, 404
        source_rows = list(campaign.get("rows") or [])
        campaign_mode = str(campaign.get("mode") or "upload")
    elif transfer_session_id:
        payload_transfer = get_email_transfer_session(transfer_session_id)
        if not payload_transfer:
            return {"success": False, "message": "Transfer-Sitzung nicht gefunden."}, 400
        source_rows = list(payload_transfer.get("rows", []))
        transfer_anschreiben_snapshot = dict(
            payload_transfer.get("anschreiben_snapshot") or {}
        )
        if not source_rows:
            return {"success": False, "message": "Die Transfer-Sitzung enthält keine zu sendenden Zeilen."}, 400
        campaign_mode = "transfer"
    else:
        source_rows = list(payload.get("uploaded_rows") or [])
        if not source_rows:
            return {"success": False, "message": "Keine Datenzeilen in der hochgeladenen Datei gefunden"}, 400
        campaign_mode = "upload"

    effective_sender_email = sender_email_input
    effective_app_password = app_password_input
    if campaign:
        effective_sender_email = (
            effective_sender_email or str(campaign.get("sender_email") or "").strip()
        )
        effective_app_password = (
            effective_app_password or str(campaign.get("app_password") or "").strip()
        )
        full_name_input = full_name_input or str(campaign.get("full_name") or "").strip()

    sender = None
    if not save_only:
        sender = _get_email_sender_instance(effective_sender_email, effective_app_password)
        if not effective_sender_email:
            effective_sender_email = str(getattr(sender, "sender_email", "") or "").strip()
        if not effective_app_password:
            effective_app_password = str(getattr(sender, "password", "") or "").strip()

    attachments = list(payload.get("attachments") or [])
    existing_one_document = _normalize_one_document_config(
        campaign.get("one_document") if campaign else {}
    )
    uploaded_base_document = payload_one_document.get("base_document")
    stored_base_document = (
        _serialize_single_campaign_attachment(uploaded_base_document)
        if uploaded_base_document
        else existing_one_document.get("base_document") or {}
    )
    one_document_enabled = bool(payload_one_document.get("enabled"))
    one_document_action = str(
        payload_one_document.get("action") or existing_one_document.get("action") or "replace"
    ).strip().lower()
    if one_document_action not in ONE_DOCUMENT_ACTIONS:
        return {"success": False, "message": "One Document Mode Aktion muss Replace oder Add sein"}, 400
    one_document_page = (
        _coerce_positive_int(payload_one_document.get("page"))
        or _coerce_positive_int(existing_one_document.get("page"))
        or 1
    )
    one_document_config = _normalize_one_document_config(
        {
            "enabled": one_document_enabled,
            "page": one_document_page,
            "action": one_document_action,
            "base_document": stored_base_document,
        }
    )
    if one_document_enabled and not stored_base_document:
        return {
            "success": False,
            "message": "One Document Mode braucht ein Basis-PDF.",
        }, 400

    pdf_batch_folder = str(payload.get("pdf_batch_folder") or "").strip()

    if not campaign:
        anschreiben = {}
        transient_design_pdf_path = ""
        if transfer_anschreiben_snapshot:
            anschreiben = _normalize_campaign_anschreiben_metadata(
                {
                    "templates": transfer_anschreiben_snapshot.get("templates") or [""],
                    "active_template_index": transfer_anschreiben_snapshot.get(
                        "active_template_index", 0
                    ),
                    "layout_options": transfer_anschreiben_snapshot.get("layout_options") or {},
                    "filename_format": transfer_anschreiben_snapshot.get(
                        "filename_format"
                    )
                    or "{{Unternehmen}}",
                }
            )

            design_payload = transfer_anschreiben_snapshot.get("design_pdf") or {}
            design_pdf_path = _restore_design_pdf_for_session(
                f"campaign_{uuid.uuid4().hex}",
                design_payload if isinstance(design_payload, dict) else {},
            )
            if design_pdf_path:
                transient_design_pdf_path = design_pdf_path
                anschreiben["design_pdf_path"] = design_pdf_path

        campaign = _save_new_email_campaign(
            mode=campaign_mode,
            rows=source_rows,
            sender_email=effective_sender_email,
            app_password=effective_app_password,
            full_name=full_name_input,
            recipient_column=recipient_column,
            subject_template=subject_template,
            body_template=body_template,
            delay_seconds=delay_seconds,
            jitter_min_seconds=jitter_min_seconds,
            jitter_max_seconds=jitter_max_seconds,
            last_limit=batch_limit,
            batch_size=batch_size,
            batch_pause_seconds=batch_pause_seconds,
            attachments=attachments,
            anschreiben=anschreiben,
            one_document=one_document_config,
            pdf_batch_folder=pdf_batch_folder,
        )
        campaign_id = campaign["id"]
        if campaign.get("anschreiben", {}).get("design_pdf_path"):
            campaign["anschreiben"] = _build_campaign_anschreiben_from_session(
                {
                    "templates": campaign["anschreiben"].get("templates") or [""],
                    "active_template_index": campaign["anschreiben"].get(
                        "active_template_index", 0
                    ),
                    "layout_options": campaign["anschreiben"].get("layout_options") or {},
                    "filename_format": campaign["anschreiben"].get("filename_format")
                    or "{{Unternehmen}}",
                    "design_pdf_path": campaign["anschreiben"].get("design_pdf_path") or "",
                },
                campaign_id=campaign_id,
            )
            campaign = _update_saved_email_campaign(campaign)
            if transient_design_pdf_path and os.path.exists(transient_design_pdf_path):
                try:
                    os.remove(transient_design_pdf_path)
                except OSError:
                    pass
    else:
        campaign_id = campaign["id"]
        campaign_rows = campaign.get("rows") or []
        if pdf_batch_folder and (
            pdf_batch_folder != str(campaign.get("pdf_batch_folder") or "").strip()
            or _count_campaign_existing_pdfs(campaign_rows) == 0
        ):
            batch_dir = _resolve_generated_pdf_batch_dir(pdf_batch_folder)
            if batch_dir:
                pdf_index = _build_batch_pdf_index(batch_dir)
                for row in campaign_rows:
                    if not isinstance(row, dict):
                        continue
                    row_ctx = row.get("context") if isinstance(row.get("context"), dict) else row
                    company_name = str(row.get("company") or _extract_company_from_row(row_ctx) or "").strip()
                    matched_pdf = _match_company_pdf_in_batch(batch_dir, company_name, pdf_index)
                    if matched_pdf:
                        row["pdf_path"] = str(matched_pdf)
                        row["filename"] = matched_pdf.name
                campaign["pdf_batch_folder"] = pdf_batch_folder
        _archive_campaign_personalized_pdfs(campaign_id, campaign_rows)

    if campaign.get("mode") != "transfer":
        recipient_column = recipient_column or str(campaign.get("recipient_column") or "email")
    else:
        recipient_column = str(campaign.get("recipient_column") or recipient_column or "email")

    campaign["sender_email"] = effective_sender_email
    campaign["app_password"] = effective_app_password
    campaign["full_name"] = full_name_input
    campaign["name"] = full_name_input or str(campaign.get("name") or "").strip()
    campaign["subject_template"] = subject_template
    campaign["body_template"] = body_template
    campaign["delay_seconds"] = delay_seconds
    campaign["jitter_min_seconds"] = jitter_min_seconds
    campaign["jitter_max_seconds"] = jitter_max_seconds
    campaign["last_limit"] = batch_limit
    campaign["batch_size"] = batch_size
    campaign["batch_pause_seconds"] = batch_pause_seconds
    campaign["recipient_column"] = recipient_column
    campaign["one_document"] = one_document_config
    if pdf_batch_folder and not campaign.get("pdf_batch_folder"):
        campaign["pdf_batch_folder"] = pdf_batch_folder
    if attachments:
        campaign["attachments"] = _serialize_campaign_attachments(attachments)
    campaign["updated_at"] = datetime.now().isoformat()

    rows = list(campaign.get("rows") or [])
    total = len(rows)
    if total == 0:
        return {"success": False, "message": "Die gespeicherte Vorlage enthält keine zu sendenden Zeilen."}, 400

    if save_only:
        campaign = _update_saved_email_campaign(campaign)
        progress = _campaign_progress(campaign)
        saved_pdf_count = _count_campaign_existing_pdfs(campaign.get("rows") or [])
        saved_att_count = len(campaign.get("attachments") or [])
        has_pw = bool(str(campaign.get("app_password") or "").strip())
        saved_parts = []
        if saved_pdf_count > 0:
            saved_parts.append(f"{saved_pdf_count} personalisierte PDFs")
        if saved_att_count > 0:
            saved_parts.append(f"{saved_att_count} Anhaenge")
        if has_pw:
            saved_parts.append("App-Passwort")
        if one_document_config.get("enabled"):
            saved_parts.append("One Document Mode")
        extras = f"\nGesichert: {', '.join(saved_parts)}." if saved_parts else ""
        return {
            "success": True,
            "campaign_id": campaign_id,
            "pdf_count": saved_pdf_count,
            "attachment_count": saved_att_count,
            "has_app_password": has_pw,
            "message": (
                "Vorlage im Dashboard gespeichert.\n"
                f"Fortschritt: {progress['sent']}/{progress['total']} gesendet, {progress['remaining']} offen.{extras}"
            ),
            "total": progress["total"],
            "processed": 0,
            "sent_success": 0,
            "failed_count": 0,
        }, 200

    sent_set: Set[int] = set()
    for raw_idx in campaign.get("sent_indices") or []:
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        if 0 <= idx < total:
            sent_set.add(idx)

    pending_indices = [idx for idx in range(total) if idx not in sent_set]
    if not pending_indices:
        _update_saved_email_campaign(campaign)
        return {
            "success": True,
            "campaign_id": campaign_id,
            "message": f"All emails are already sent.\nProgress: {total}/{total} sent, 0 remaining.",
            "total": 0,
            "processed": 0,
            "sent_success": 0,
            "failed_count": 0,
        }, 200

    indices_to_send = pending_indices[:batch_limit] if batch_limit else pending_indices
    attachments = (
        list(payload.get("attachments") or [])
        or _deserialize_campaign_attachments(campaign.get("attachments") or [])
    )
    one_document_config = _normalize_one_document_config(campaign.get("one_document") or {})
    one_document_active = bool(one_document_config.get("enabled"))
    one_document_base_attachment = _deserialize_single_campaign_attachment(
        one_document_config.get("base_document") or {}
    )
    if one_document_active and not one_document_base_attachment:
        return {
            "success": False,
            "campaign_id": campaign_id,
            "message": "One Document Mode braucht ein gespeichertes Basis-PDF.",
            "total": 0,
            "processed": 0,
            "sent_success": 0,
            "failed_count": 0,
        }, 400

    success_count = 0
    failed = []
    processed = 0
    run_total = len(indices_to_send)

    if progress_callback:
        initial_eta_seconds = _estimate_remaining_send_seconds(run_total, processed_items=0)
        progress_callback(
            {
                "campaign_id": campaign_id,
                "total": run_total,
                "processed": 0,
                "sent_success": 0,
                "failed_count": 0,
                "message": "Starte...",
                "estimated_remaining_seconds": initial_eta_seconds,
                "eta_at": (
                    datetime.now() + timedelta(seconds=initial_eta_seconds)
                ).isoformat() if initial_eta_seconds > 0 else datetime.now().isoformat(),
            }
        )

    def _persist_campaign_progress() -> Dict:
        campaign["sent_indices"] = sorted(sent_set)
        campaign["updated_at"] = datetime.now().isoformat()
        return _update_saved_email_campaign(campaign)

    def _stop_requested() -> bool:
        return bool(stop_requested_callback and stop_requested_callback())

    def _wait_if_paused(pause_message: str = "Versand pausiert") -> bool:
        if not wait_if_paused_callback:
            return not _stop_requested()
        return bool(wait_if_paused_callback(pause_message))

    def _build_stop_response() -> Tuple[Dict, int]:
        saved_campaign = _persist_campaign_progress()
        progress = _campaign_progress(saved_campaign)
        return {
            "success": True,
            "campaign_id": campaign_id,
            "message": (
                f"Versand gespeichert und gestoppt.\n"
                f"Fortschritt: {progress['sent']}/{progress['total']} gesendet, {progress['remaining']} offen."
            ),
            "total": run_total,
            "processed": processed,
            "sent_success": success_count,
            "failed_count": len(failed),
        }, 200

    def _sleep_between_send_attempts(send_pos: int) -> None:
        if send_pos >= run_total:
            return

        if batch_size and batch_pause_seconds > 0 and send_pos % batch_size == 0:
            if progress_callback:
                remaining_items = max(run_total - processed, 0)
                eta_seconds = _estimate_remaining_send_seconds(
                    remaining_items, processed_items=processed
                )
                progress_callback(
                    {
                        "campaign_id": campaign_id,
                        "total": run_total,
                        "processed": processed,
                        "sent_success": success_count,
                        "failed_count": len(failed),
                        "message": f"Batch pause: sleeping for {int(batch_pause_seconds)} seconds",
                        "estimated_remaining_seconds": eta_seconds,
                        "eta_at": (
                            datetime.now() + timedelta(seconds=eta_seconds)
                        ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                    }
                )
            remaining_sleep = batch_pause_seconds
            while remaining_sleep > 0:
                if not _wait_if_paused():
                    return
                if _stop_requested():
                    return
                sleep_step = min(1.0, remaining_sleep)
                time.sleep(sleep_step)
                remaining_sleep -= sleep_step
            return

        effective_delay = delay_seconds
        if jitter_max_seconds > 0 or jitter_min_seconds > 0:
            effective_delay = random.uniform(jitter_min_seconds, jitter_max_seconds)
        if effective_delay <= 0:
            return
        if progress_callback:
            remaining_items = max(run_total - processed, 0)
            eta_seconds = _estimate_remaining_send_seconds(
                remaining_items, processed_items=processed
            )
            progress_callback(
                {
                    "campaign_id": campaign_id,
                    "total": run_total,
                    "processed": processed,
                    "sent_success": success_count,
                    "failed_count": len(failed),
                    "message": f"Waiting {effective_delay:.1f}s before next email",
                    "estimated_remaining_seconds": eta_seconds,
                    "eta_at": (
                        datetime.now() + timedelta(seconds=eta_seconds)
                    ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                }
            )
        remaining_sleep = effective_delay
        while remaining_sleep > 0:
            if not _wait_if_paused():
                return
            if _stop_requested():
                return
            sleep_step = min(1.0, remaining_sleep)
            time.sleep(sleep_step)
            remaining_sleep -= sleep_step

    def _build_one_document_attachment_for_row(
        row: Dict,
        row_index: int,
        personalized_pdf: Optional[Tuple[str, bytes, str]] = None,
    ) -> Tuple[Optional[Tuple[str, bytes, str]], str]:
        if not one_document_active:
            return personalized_pdf, ""
        if not one_document_base_attachment:
            return None, "One Document Mode braucht ein Basis-PDF."

        if not personalized_pdf:
            personalized_pdf, load_error = _load_personalized_pdf_from_row(row, row_index)
            if load_error:
                return None, load_error

        try:
            base_filename, base_bytes, _base_mimetype = one_document_base_attachment
            _personalized_filename, personalized_bytes, _personalized_mimetype = personalized_pdf
            merged_bytes = _compose_one_document_pdf(
                base_pdf_bytes=base_bytes,
                personalized_pdf_bytes=personalized_bytes,
                page_number=int(one_document_config.get("page") or 1),
                action=str(one_document_config.get("action") or "replace"),
            )
        except Exception as exc:
            return None, f"Zeile {row_index + 1}: One Document PDF konnte nicht erstellt werden ({exc})"

        output_filename = _one_document_row_filename(base_filename, row, row_index)
        return (output_filename, merged_bytes, "application/pdf"), ""

    if campaign.get("mode") == "transfer":
        for send_pos, row_index in enumerate(indices_to_send, start=1):
            if not _wait_if_paused():
                return _build_stop_response()
            if _stop_requested():
                return _build_stop_response()
            row = rows[row_index]
            to_email = _normalize_email(row.get("recipient"))
            if not _is_valid_email(to_email):
                failed.append(f"Zeile {row_index + 1}: Ungültige Empfänger-E-Mail")
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            context = row.get("context") if isinstance(row.get("context"), dict) else {}
            company_name = str(row.get("company") or _extract_company_from_row(context) or "").strip()
            if not company_name:
                failed.append(f"Zeile {row_index + 1} ({to_email}): Firmenname fehlt")
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            pdf_path = str(row.get("pdf_path") or "").strip()
            if not pdf_path or not os.path.exists(pdf_path) or os.path.getsize(pdf_path) <= 0:
                failed.append(
                    f"Zeile {row_index + 1} ({to_email}): PDF fehlt für {company_name or 'Unternehmen'}"
                )
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            pdf_filename = str(row.get("filename") or "").strip() or Path(pdf_path).name
            if not pdf_filename.lower().endswith(".pdf"):
                pdf_filename = f"{pdf_filename}.pdf"

            with open(pdf_path, "rb") as fh:
                pdf_bytes = fh.read()
            if not pdf_bytes:
                failed.append(f"Zeile {row_index + 1} ({to_email}): PDF-Inhalt ist leer")
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            context.setdefault("company", company_name)
            context.setdefault("Unternehmen", company_name)
            context.setdefault("Firma", company_name)

            subject = _render_email_template_with_row(subject_template, context)
            body = _render_email_template_with_row(body_template, context)
            if not _has_meaningful_text(subject) or not _has_meaningful_text(body):
                failed.append(
                    f"Zeile {row_index + 1} ({to_email}): Betreff oder Nachricht ist nach Platzhaltern leer"
                )
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            personalized_pdf = (pdf_filename, pdf_bytes, "application/pdf")
            if one_document_active:
                row_pdf_attachment, one_document_error = _build_one_document_attachment_for_row(
                    row,
                    row_index,
                    personalized_pdf,
                )
                if one_document_error or not row_pdf_attachment:
                    failed.append(one_document_error or f"Zeile {row_index + 1}: One Document PDF fehlt")
                    processed += 1
                    if progress_callback:
                        remaining_items = max(run_total - processed, 0)
                        eta_seconds = _estimate_remaining_send_seconds(
                            remaining_items, processed_items=processed
                        )
                        progress_callback(
                            {
                                "campaign_id": campaign_id,
                                "total": run_total,
                                "processed": processed,
                                "sent_success": success_count,
                                "failed_count": len(failed),
                                "estimated_remaining_seconds": eta_seconds,
                                "eta_at": (
                                    datetime.now() + timedelta(seconds=eta_seconds)
                                ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                            }
                        )
                    continue
                row_attachments = [row_pdf_attachment] + attachments
            else:
                row_attachments = [personalized_pdf] + attachments
            ok, msg = sender.send(to_email, subject, body, attachments=row_attachments)
            if ok:
                success_count += 1
                sent_set.add(row_index)
                _persist_campaign_progress()
            else:
                failed.append(f"Row {row_index + 1} ({to_email}): {msg}")

            processed += 1
            if progress_callback:
                remaining_items = max(run_total - processed, 0)
                eta_seconds = _estimate_remaining_send_seconds(
                    remaining_items, processed_items=processed
                )
                progress_callback(
                    {
                        "campaign_id": campaign_id,
                        "total": run_total,
                        "processed": processed,
                        "sent_success": success_count,
                        "failed_count": len(failed),
                        "estimated_remaining_seconds": eta_seconds,
                        "eta_at": (
                            datetime.now() + timedelta(seconds=eta_seconds)
                        ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                    }
                )

            _sleep_between_send_attempts(send_pos)
            if _stop_requested():
                return _build_stop_response()
    else:
        for send_pos, row_index in enumerate(indices_to_send, start=1):
            if not _wait_if_paused():
                return _build_stop_response()
            if _stop_requested():
                return _build_stop_response()
            row = rows[row_index] if isinstance(rows[row_index], dict) else {}
            to_email = _normalize_email(row.get(recipient_column))
            if not _is_valid_email(to_email):
                failed.append(
                    f'Zeile {row_index + 1}: Fehlender oder ungültiger Empfänger in Spalte "{recipient_column}"'
                )
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            subject = _render_email_template_with_row(subject_template, row)
            body = _render_email_template_with_row(body_template, row)
            if not _has_meaningful_text(subject) or not _has_meaningful_text(body):
                failed.append(
                    f"Zeile {row_index + 1} ({to_email}): Betreff oder Nachricht ist nach Platzhaltern leer"
                )
                processed += 1
                if progress_callback:
                    remaining_items = max(run_total - processed, 0)
                    eta_seconds = _estimate_remaining_send_seconds(
                        remaining_items, processed_items=processed
                    )
                    progress_callback(
                        {
                            "campaign_id": campaign_id,
                            "total": run_total,
                            "processed": processed,
                            "sent_success": success_count,
                            "failed_count": len(failed),
                            "estimated_remaining_seconds": eta_seconds,
                            "eta_at": (
                                datetime.now() + timedelta(seconds=eta_seconds)
                            ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                        }
                    )
                continue

            row_attachments = attachments
            if one_document_active:
                row_pdf_attachment, one_document_error = _build_one_document_attachment_for_row(
                    row,
                    row_index,
                )
                if one_document_error or not row_pdf_attachment:
                    failed.append(one_document_error or f"Zeile {row_index + 1}: One Document PDF fehlt")
                    processed += 1
                    if progress_callback:
                        remaining_items = max(run_total - processed, 0)
                        eta_seconds = _estimate_remaining_send_seconds(
                            remaining_items, processed_items=processed
                        )
                        progress_callback(
                            {
                                "campaign_id": campaign_id,
                                "total": run_total,
                                "processed": processed,
                                "sent_success": success_count,
                                "failed_count": len(failed),
                                "estimated_remaining_seconds": eta_seconds,
                                "eta_at": (
                                    datetime.now() + timedelta(seconds=eta_seconds)
                                ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                            }
                        )
                    continue
                row_attachments = [row_pdf_attachment] + attachments
            elif str(row.get("pdf_path") or "").strip():
                personalized_pdf, _pdf_err = _load_personalized_pdf_from_row(row, row_index)
                if personalized_pdf:
                    row_attachments = [personalized_pdf] + list(attachments)

            ok, msg = sender.send(to_email, subject, body, attachments=row_attachments)
            if ok:
                success_count += 1
                sent_set.add(row_index)
                _persist_campaign_progress()
            else:
                failed.append(f"Row {row_index + 1} ({to_email}): {msg}")

            processed += 1
            if progress_callback:
                remaining_items = max(run_total - processed, 0)
                eta_seconds = _estimate_remaining_send_seconds(
                    remaining_items, processed_items=processed
                )
                progress_callback(
                    {
                        "campaign_id": campaign_id,
                        "total": run_total,
                        "processed": processed,
                        "sent_success": success_count,
                        "failed_count": len(failed),
                        "estimated_remaining_seconds": eta_seconds,
                        "eta_at": (
                            datetime.now() + timedelta(seconds=eta_seconds)
                        ).isoformat() if eta_seconds > 0 else datetime.now().isoformat(),
                    }
                )

            _sleep_between_send_attempts(send_pos)
            if _stop_requested():
                return _build_stop_response()

    campaign = _persist_campaign_progress()
    progress = _campaign_progress(campaign)

    if success_count == 0:
        details = "\n".join(failed[:20])
        summary = [
            f"0/{len(indices_to_send)} E-Mails in diesem Lauf gesendet.",
            f"Fortschritt: {progress['sent']}/{progress['total']} gesendet, {progress['remaining']} offen.",
        ]
        if details:
            summary.append(details)
        return {
            "success": False,
            "campaign_id": campaign_id,
            "message": "\n".join(summary),
            "total": run_total,
            "processed": processed,
            "sent_success": success_count,
            "failed_count": len(failed),
        }, 500

    summary = [
        f"{success_count}/{len(indices_to_send)} E-Mails in diesem Lauf erfolgreich gesendet.",
        f"Fortschritt: {progress['sent']}/{progress['total']} gesendet, {progress['remaining']} offen.",
    ]
    if failed:
        summary.append("Fehlgeschlagene Zeilen:")
        summary.extend(failed[:20])
        if len(failed) > 20:
            summary.append(f"... und {len(failed) - 20} weitere Fehler")

    return {
        "success": True,
        "campaign_id": campaign_id,
        "message": "\n".join(summary),
        "total": run_total,
        "processed": processed,
        "sent_success": success_count,
        "failed_count": len(failed),
    }, 200


def _build_bulk_payload_from_request() -> Dict:
    campaign_id = (request.form.get("campaign_id") or "").strip()
    transfer_session_id = (request.form.get("transfer_session_id") or "").strip()
    payload = {
        "full_name_input": request.form.get("full_name"),
        "sender_email_input": request.form.get("sender_email"),
        "app_password_input": request.form.get("app_password"),
        "campaign_id": campaign_id,
        "transfer_session_id": transfer_session_id,
        "recipient_column": request.form.get("recipient_column"),
        "subject_template": request.form.get("subject_template"),
        "body_template": request.form.get("body_template"),
        "limit_raw": request.form.get("limit"),
        "delay_raw": request.form.get("delay_seconds"),
        "jitter_min_raw": request.form.get("jitter_min_seconds"),
        "jitter_max_raw": request.form.get("jitter_max_seconds"),
        "batch_size_raw": request.form.get("batch_size"),
        "batch_pause_minutes_raw": request.form.get("batch_pause_minutes"),
        "attachments": _parse_uploaded_attachments(request.files.getlist("attachments")),
        "one_document": {
            "enabled": str(request.form.get("one_document_enabled") or "").lower()
            in {"1", "true", "on", "yes"},
            "page": request.form.get("one_document_page"),
            "action": request.form.get("one_document_action"),
            "base_document": _parse_uploaded_pdf_attachment(
                request.files.get("one_document_base_file"),
                "Basis-Dokument",
            ),
        },
    }
    pdf_batch_folder = (request.form.get("pdf_batch_folder") or "").strip()
    payload["pdf_batch_folder"] = pdf_batch_folder
    if not campaign_id and not transfer_session_id:
        uploaded_rows = _load_bulk_rows_from_upload(request.files.get("data_file"))
        if pdf_batch_folder and uploaded_rows:
            batch_dir = _resolve_generated_pdf_batch_dir(pdf_batch_folder)
            if batch_dir:
                pdf_index = _build_batch_pdf_index(batch_dir)
                for row in uploaded_rows:
                    if isinstance(row, dict) and not row.get("pdf_path"):
                        company_name = _extract_company_from_row(row)
                        matched_pdf = _match_company_pdf_in_batch(batch_dir, company_name, pdf_index)
                        if matched_pdf:
                            row["pdf_path"] = str(matched_pdf)
                            row["filename"] = matched_pdf.name
        payload["uploaded_rows"] = uploaded_rows
    return payload


@app.route("/send-bulk", methods=["POST"])
def send_bulk_email():
    try:
        payload = _build_bulk_payload_from_request()
        response_payload, status_code = _execute_bulk_send(payload)
        return jsonify(response_payload), status_code
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


@app.route("/api/campaign/save", methods=["POST"])
def save_campaign_template():
    try:
        payload = _build_bulk_payload_from_request()
        payload["save_only"] = True
        response_payload, status_code = _execute_bulk_send(payload)
        return jsonify(response_payload), status_code
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


def _run_async_bulk_send_job(job_id: str, payload: Dict):
    try:
        started_at = datetime.now()

        def _stop_requested():
            with email_send_jobs_lock:
                job = email_send_jobs.get(job_id) or {}
                return bool(job.get("stop_requested"))

        def _wait_if_paused(pause_message: str = "Versand pausiert") -> bool:
            pause_state_applied = False
            while True:
                with email_send_jobs_lock:
                    job = email_send_jobs.get(job_id) or {}
                    stop_requested = bool(job.get("stop_requested"))
                    pause_requested = bool(job.get("pause_requested"))
                    status = str(job.get("status") or "")

                if stop_requested:
                    return False

                if not pause_requested and status != "paused":
                    return True

                if not pause_state_applied:
                    _set_email_send_job_state(
                        job_id,
                        status="paused",
                        paused=True,
                        message=pause_message,
                        estimated_remaining_seconds=None,
                        eta_at="",
                    )
                    pause_state_applied = True

                time.sleep(0.35)

        def _progress(data: Dict):
            total = int(data.get("total") or 0)
            processed = int(data.get("processed") or 0)
            percent = round((processed / total) * 100, 2) if total else 0.0
            estimated_remaining_seconds = data.get("estimated_remaining_seconds")
            if processed > 0 and total > processed:
                elapsed_seconds = max((datetime.now() - started_at).total_seconds(), 0.0)
                rate_seconds = elapsed_seconds / processed if processed else 0.0
                runtime_eta_seconds = int(round(rate_seconds * (total - processed)))
                if estimated_remaining_seconds is None:
                    estimated_remaining_seconds = runtime_eta_seconds
                else:
                    estimated_remaining_seconds = max(
                        int(estimated_remaining_seconds), runtime_eta_seconds
                    )
            elif estimated_remaining_seconds is not None:
                estimated_remaining_seconds = int(estimated_remaining_seconds)

            eta_at = ""
            if estimated_remaining_seconds is not None:
                eta_at = (datetime.now() + timedelta(seconds=estimated_remaining_seconds)).isoformat()
            _set_email_send_job_state(
                job_id,
                status="running",
                paused=False,
                started_at=started_at.isoformat(),
                total=total,
                processed=processed,
                sent_success=int(data.get("sent_success") or 0),
                failed_count=int(data.get("failed_count") or 0),
                campaign_id=str(data.get("campaign_id") or ""),
                percent=percent,
                message=str(data.get("message") or ""),
                estimated_remaining_seconds=estimated_remaining_seconds,
                eta_at=eta_at,
            )

        response_payload, status_code = _execute_bulk_send(
            payload,
            progress_callback=_progress,
            stop_requested_callback=_stop_requested,
            wait_if_paused_callback=_wait_if_paused,
        )
        processed = int(response_payload.get("processed") or 0)
        total = int(response_payload.get("total") or 0)
        percent = round((processed / total) * 100, 2) if total else 100.0
        _set_email_send_job_state(
            job_id,
            status="completed" if status_code < 400 else "failed",
            paused=False,
            pause_requested=False,
            started_at=started_at.isoformat(),
            total=total,
            processed=processed,
            sent_success=int(response_payload.get("sent_success") or 0),
            failed_count=int(response_payload.get("failed_count") or 0),
            campaign_id=str(response_payload.get("campaign_id") or ""),
            percent=percent,
            success=bool(response_payload.get("success")),
            message=str(response_payload.get("message") or ""),
            estimated_remaining_seconds=0,
            eta_at=datetime.now().isoformat(),
            stop_requested=_stop_requested(),
            status_code=status_code,
            finished_at=datetime.now().isoformat(),
        )
    except Exception as exc:
        _set_email_send_job_state(
            job_id,
            status="failed",
            paused=False,
            pause_requested=False,
            success=False,
            message=f"Unerwarteter Fehler: {exc}",
            estimated_remaining_seconds=None,
            eta_at="",
            status_code=500,
            finished_at=datetime.now().isoformat(),
        )


@app.route("/api/send-bulk/start", methods=["POST"])
def start_bulk_email_job():
    try:
        campaign_id = (request.form.get("campaign_id") or "").strip()
        if campaign_id:
            active_job = _get_active_email_send_job_for_campaign(campaign_id)
            if active_job:
                return jsonify(
                    {
                        "success": True,
                        "job_id": active_job["job_id"],
                        "already_running": True,
                        "message": "Für diese Vorlage existiert bereits ein laufender oder pausierter Massenversand.",
                    }
                )

        payload = _build_bulk_payload_from_request()

        job_id = str(uuid.uuid4())
        _set_email_send_job_state(
            job_id,
            status="running",
            message="Starte...",
            started_at=datetime.now().isoformat(),
            campaign_id=campaign_id,
            estimated_remaining_seconds=None,
            eta_at="",
            pause_requested=False,
            paused=False,
        )
        thread = threading.Thread(target=_run_async_bulk_send_job, args=(job_id, payload), daemon=True)
        thread.start()
        return jsonify({"success": True, "job_id": job_id})
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


@app.route("/api/send-bulk/status/<job_id>", methods=["GET"])
def get_bulk_email_job_status(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        return jsonify({"success": True, "job": _serialize_email_send_job_for_response(job)})


@app.route("/api/send-bulk/active", methods=["GET"])
def get_active_bulk_email_job():
    campaign_id = (request.args.get("campaign_id") or "").strip()
    if not campaign_id:
        return jsonify({"success": False, "message": "campaign_id fehlt"}), 400

    job = _get_active_email_send_job_for_campaign(campaign_id)
    return jsonify({"success": True, "job": _serialize_email_send_job_for_response(job)})


@app.route("/api/send-bulk/pause/<job_id>", methods=["POST"])
def pause_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if str(job.get("status") or "") != "running":
            return jsonify({"success": False, "message": "Versandauftrag laeuft aktuell nicht"}), 400
        job["pause_requested"] = True
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Pause angefordert"})


@app.route("/api/send-bulk/continue/<job_id>", methods=["POST"])
def continue_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if str(job.get("status") or "") != "paused":
            return jsonify({"success": False, "message": "Versandauftrag ist nicht pausiert"}), 400
        job["pause_requested"] = False
        job["paused"] = False
        job["status"] = "running"
        job["message"] = "Versand wird fortgesetzt..."
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Versand wird fortgesetzt"})


@app.route("/api/send-bulk/stop/<job_id>", methods=["POST"])
def stop_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if not _is_email_send_job_active(job):
            return jsonify({"success": False, "message": "Versandauftrag laeuft nicht mehr"}), 400
        job["stop_requested"] = True
        job["pause_requested"] = False
        job["paused"] = False
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Speichern und Stoppen angefordert"})


@app.route("/api/send-bulk/preview-file", methods=["POST"])
def preview_bulk_upload_file():
    try:
        data_file = request.files.get("data_file")
        if not data_file or not data_file.filename:
            return jsonify({"success": False, "message": "Bitte wählen Sie eine CSV- oder Excel-Datei aus."}), 400

        rows = _load_bulk_rows_from_upload(data_file)
        if not rows:
            return jsonify({"success": False, "message": "Die Datei enthält keine Datenzeilen."}), 400

        columns = []
        for r in rows:
            for k in r.keys():
                if k not in columns:
                    columns.append(k)

        detected_col = ""
        email_keywords = ["email", "e-mail", "mail", "empfaenger", "recipient", "kontakt"]
        for col in columns:
            normalized = _normalize_field_name(col)
            if any(kw in normalized for kw in email_keywords):
                detected_col = col
                break

        if not detected_col:
            for col in columns:
                valid_count = sum(1 for r in rows[:20] if _is_valid_email(r.get(col, "")))
                if valid_count > 0:
                    detected_col = col
                    break
        if not detected_col and columns:
            detected_col = columns[0]

        seen_emails = set()
        duplicate_count = 0
        valid_email_count = 0
        for r in rows:
            val = _normalize_email(r.get(detected_col, ""))
            if _is_valid_email(val):
                valid_email_count += 1
                if val in seen_emails:
                    duplicate_count += 1
                else:
                    seen_emails.add(val)

        preview_rows = rows[:10]

        return jsonify({
            "success": True,
            "filename": Path(data_file.filename).name,
            "total_rows": len(rows),
            "columns": columns,
            "detected_recipient_column": detected_col,
            "valid_email_count": valid_email_count,
            "duplicate_count": duplicate_count,
            "preview_rows": preview_rows,
        })
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Fehler bei der Dateianalyse: {exc}"}), 500


@app.route("/api/send-bulk/test-email", methods=["POST"])
def send_test_email():
    try:
        campaign_id = (request.form.get("campaign_id") or "").strip()
        saved_campaign = _get_saved_email_campaign(campaign_id) if campaign_id else None
        sender_email = (request.form.get("sender_email") or "").strip()
        app_password = (request.form.get("app_password") or "").strip()
        full_name = (request.form.get("full_name") or "").strip()
        if saved_campaign:
            sender_email = sender_email or str(saved_campaign.get("sender_email") or "").strip()
            app_password = app_password or str(saved_campaign.get("app_password") or "").strip()
            full_name = full_name or str(saved_campaign.get("full_name") or "").strip()
        test_recipient = (request.form.get("test_recipient") or sender_email).strip()
        subject = (request.form.get("subject_template") or "JobScout Test-E-Mail").strip()
        body = (request.form.get("body_template") or "Dies ist eine Test-E-Mail von JobScout.").strip()

        if not sender_email:
            return jsonify({"success": False, "message": "Bitte Absender-E-Mail angeben."}), 400
        if not app_password:
            return jsonify({"success": False, "message": "Bitte Gmail App-Passwort angeben."}), 400
        if not test_recipient:
            return jsonify({"success": False, "message": "Bitte Test-Empfänger angeben."}), 400
        if not _is_valid_email(test_recipient):
            return jsonify({"success": False, "message": "Ungültige Test-Empfänger-E-Mail-Adresse."}), 400

        sample_context = {
            "email": test_recipient,
            "company": "JobScout Musterfirma GmbH",
            "Unternehmen": "JobScout Musterfirma GmbH",
            "person": full_name or "Max Mustermann",
            "name": full_name or "Max Mustermann",
            "city": "Köln",
            "Stadt": "Köln",
        }
        rendered_subject = _render_email_template_with_row(subject, sample_context)
        rendered_body = _render_email_template_with_row(body, sample_context)

        sender = _get_email_sender_instance(sender_email, app_password)
        uploaded_attachments = _parse_uploaded_attachments(request.files.getlist("attachments"))
        if not uploaded_attachments and saved_campaign:
            uploaded_attachments = _deserialize_campaign_attachments(saved_campaign.get("attachments") or [])
        ok, msg = sender.send(test_recipient, rendered_subject, rendered_body, attachments=uploaded_attachments, validate=False)
        if not ok:
            return jsonify({"success": False, "message": f"Versand fehlgeschlagen: {msg}"}), 400

        return jsonify({
            "success": True,
            "message": f"Test-E-Mail wurde erfolgreich an {test_recipient} gesendet!"
        })
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Fehler beim Senden der Test-E-Mail: {exc}"}), 500


def _sanitize_export_slug(value: str, fallback: str = "export") -> str:
    raw = (value or "").strip().lower()
    sanitized = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return sanitized or fallback


def _build_download_filename(keyword: str, fallback: str) -> str:
    raw = str(keyword or "").strip()
    cleaned = re.sub(r'[<>:"/\\|?*]+', " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    return f"{cleaned or fallback}.xlsx"


def _save_auto_extraction_export_records(
    records: List[Dict],
    keyword: str,
    fallback_slug: str,
    suffix: str = "",
    unconfirmed_records: Optional[List[Dict]] = None,
) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    slug = _sanitize_export_slug(keyword, fallback=fallback_slug)
    normalized_suffix = str(suffix or "").strip()
    file_stem = f"{timestamp}_{slug}"
    if normalized_suffix:
        file_stem = f"{file_stem}_{normalized_suffix}"

    file_path = AUTO_EXTRACTION_EXPORT_DIR / f"{file_stem}.xlsx"

    confirmed_rows: List[Dict] = []
    unconfirmed_rows: List[Dict] = list(unconfirmed_records or [])

    # Fallback to search_cache unconfirmed if not explicitly passed
    if not unconfirmed_rows:
        unconfirmed_rows = list(search_cache.get("unconfirmed_maps_companies") or [])

    for r in (records or []):
        src = str(r.get("source") or "").lower()
        is_maps = "maps" in src or "google" in src or bool(r.get("maps_url"))

        if is_maps:
            if r.get("is_verified_vacancy") is True or r.get("opportunity_type") == "VERIFIED_AUSBILDUNG":
                confirmed_rows.append(normalize_job_opportunity_row(r))
            elif r.get("opportunity_type") == "POTENTIAL_EMPLOYER":
                row = normalize_job_opportunity_row(r)
                if not row.get("Titel") or row.get("Titel") in {"k. A.", ""}:
                    cat = r.get("target_category") or r.get("category") or "Initiativbewerbung"
                    row["Titel"] = f"Potenzieller Ausbildungsbetrieb ({cat})"
                confirmed_rows.append(row)
            else:
                emails_val = r.get("email") or (
                    ", ".join(r.get("emails", [])) if isinstance(r.get("emails"), list) else ""
                )
                unconfirmed_rows.append({
                    "Unternehmen": r.get("company") or r.get("name") or "",
                    "Kategorie/Branche": r.get("target_category") or r.get("category") or "",
                    "Adresse": r.get("location") or r.get("address") or "",
                    "Stadt": r.get("city") or "",
                    "Website": r.get("website") or r.get("url") or "",
                    "E-Mail": emails_val,
                    "Telefon": r.get("phone") or "",
                    "Quelle": "Google Maps",
                    "Status": r.get("status") or "Unbestätigt: Keine verifizierte Ausschreibung",
                    "Verifizierungs-Notiz": r.get("verification_notes") or "Keine passende Ausbildung auf Website gefunden",
                    "Relevanz-Score": r.get("smart_relevance_score") or r.get("profession_relevance") or "",
                    "Google Maps URL": r.get("maps_url") or "",
                })
        else:
            confirmed_rows.append(normalize_job_opportunity_row(r))

    df_confirmed = _build_excel_export_dataframe(confirmed_rows)

    with pd.ExcelWriter(file_path, engine="openpyxl") as writer:
        df_confirmed.to_excel(writer, sheet_name="Ausbildungsplätze", index=False)
        if unconfirmed_rows:
            seen_unconfirmed = set()
            deduped_unconfirmed = []
            for item in unconfirmed_rows:
                key = (
                    str(item.get("Unternehmen") or item.get("company") or "").lower(),
                    str(item.get("Website") or item.get("website") or "").lower(),
                )
                if key not in seen_unconfirmed:
                    seen_unconfirmed.add(key)
                    deduped_unconfirmed.append({
                        "Unternehmen": item.get("Unternehmen") or item.get("company") or "",
                        "Kategorie/Branche": item.get("Kategorie/Branche") or item.get("target_category") or "",
                        "Adresse": item.get("Adresse") or item.get("location") or item.get("address") or "",
                        "Stadt": item.get("Stadt") or item.get("city") or "",
                        "Website": item.get("Website") or item.get("website") or item.get("url") or "",
                        "E-Mail": item.get("E-Mail") or item.get("email") or "",
                        "Telefon": item.get("Telefon") or item.get("phone") or "",
                        "Quelle": "Google Maps",
                        "Status": item.get("Status") or item.get("status") or "Unbestätigt: Keine verifizierte Ausschreibung",
                        "Verifizierungs-Notiz": item.get("Verifizierungs-Notiz") or item.get("verification_notes") or "Keine passende Ausbildung auf Website gefunden",
                        "Relevanz-Score": item.get("Relevanz-Score") or item.get("smart_relevance_score") or "",
                        "Google Maps URL": item.get("Google Maps URL") or item.get("maps_url") or "",
                    })
            unconfirmed_export_rows = [{
                "title": "Unbestätigter Ausbildungsbetrieb",
                "company": item.get("Unternehmen") or "",
                "city": item.get("Stadt") or "",
                "location": item.get("Adresse") or "",
                "email": item.get("E-Mail") or "",
                "phone": item.get("Telefon") or "",
                "employer_website": item.get("Website") or "",
                "source": item.get("Quelle") or "Google Maps",
                "extraction_status": item.get("Status") or "unconfirmed",
            } for item in deduped_unconfirmed]
            df_unconfirmed = _build_excel_export_dataframe(unconfirmed_export_rows)
            df_unconfirmed.to_excel(writer, sheet_name="Unbestätigte Betriebe (Maps)", index=False)

    return file_path


def _run_parallel_scrape_task(
    keyword: str, location: str, max_jobs: int, published_since: str = "all"
) -> List[Dict]:
    scraper = EnhancedJobScraper()
    return scraper.fetch_all_jobs(
        keyword,
        location,
        max_jobs=max_jobs,
        published_since_days=_published_since_to_days(published_since),
    )


def _run_parallel_scrape_job(job_id: str, tasks: List[Dict], max_jobs: int):
    try:
        with parallel_scrape_jobs_lock:
            job = parallel_scrape_jobs.get(job_id) or {}
            job["status"] = "running"
            job["started_at"] = datetime.now().isoformat()
            parallel_scrape_jobs[job_id] = job

        def _set_task_state(task_id: str, **kwargs):
            with parallel_scrape_jobs_lock:
                active_job = parallel_scrape_jobs.get(job_id)
                if not active_job:
                    return
                task_state = active_job["tasks"].get(task_id) or {}
                task_state.update(kwargs)
                task_state["updated_at"] = datetime.now().isoformat()
                active_job["tasks"][task_id] = task_state
                active_job["updated_at"] = datetime.now().isoformat()

        with ThreadPoolExecutor(max_workers=len(tasks)) as executor:
            future_map = {}
            for task in tasks:
                task_id = task["task_id"]
                _set_task_state(task_id, status="running")
                future = executor.submit(
                    _run_parallel_scrape_task,
                    task["keyword"],
                    task["location"],
                    max_jobs,
                    task.get("published_since", "all"),
                )
                future_map[future] = task

            for future in as_completed(future_map):
                task = future_map[future]
                task_id = task["task_id"]
                try:
                    jobs = future.result()
                    _set_task_state(
                        task_id,
                        status="completed",
                        total_jobs=len(jobs),
                        jobs=jobs,
                        email_file_name="",
                        email_file_path="",
                        extraction_status={
                            "is_running": False,
                            "completed": False,
                            "failed": False,
                            "current_index": 0,
                            "total_jobs": len(jobs),
                            "emails_found": 0,
                            "captchas_solved": 0,
                            "failed_jobs": 0,
                            "last_error": "",
                            "started_at": "",
                            "finished_at": "",
                        },
                    )
                except Exception as exc:
                    _set_task_state(task_id, status="failed", error=str(exc))

        with parallel_scrape_jobs_lock:
            active_job = parallel_scrape_jobs.get(job_id) or {}
            task_values = list((active_job.get("tasks") or {}).values())
            all_done = bool(task_values) and all(t.get("status") in {"completed", "failed"} for t in task_values)
            has_failures = any(t.get("status") == "failed" for t in task_values)
            active_job["status"] = "failed" if has_failures and all_done else "completed"
            active_job["finished_at"] = datetime.now().isoformat()
            active_job["updated_at"] = datetime.now().isoformat()
            parallel_scrape_jobs[job_id] = active_job
    except Exception as exc:
        with parallel_scrape_jobs_lock:
            active_job = parallel_scrape_jobs.get(job_id) or {}
            active_job["status"] = "failed"
            active_job["error"] = str(exc)
            active_job["finished_at"] = datetime.now().isoformat()
            active_job["updated_at"] = datetime.now().isoformat()
            parallel_scrape_jobs[job_id] = active_job


@app.route("/api/parallel-scrape/start", methods=["POST"])
def start_parallel_scrape():
    try:
        data = request.get_json(silent=True) or {}
        raw_tasks = data.get("tasks") or []
        if not isinstance(raw_tasks, list):
            return jsonify({"success": False, "message": "tasks must be a list"}), 400

        max_jobs_raw = data.get("max_jobs", DEFAULT_MAX_JOBS)
        try:
            max_jobs = int(max_jobs_raw)
            if max_jobs <= 0:
                raise ValueError
        except Exception:
            return jsonify({"success": False, "message": "max_jobs must be a positive number"}), 400

        tasks: List[Dict] = []
        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            keyword = str(item.get("keyword") or "").strip()
            location = str(item.get("location") or "").strip()
            published_since = _normalize_published_since(item.get("published_since", "all"))
            if not keyword:
                continue
            task_id = str(uuid.uuid4())
            tasks.append(
                {
                    "task_id": task_id,
                    "keyword": keyword,
                    "location": location,
                    "published_since": published_since,
                }
            )

        if len(tasks) < 2:
            return jsonify({"success": False, "message": "Provide at least 2 keywords to run in parallel"}), 400

        job_id = str(uuid.uuid4())
        with parallel_scrape_jobs_lock:
            parallel_scrape_jobs[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "max_jobs": max_jobs,
                "tasks": {
                    task["task_id"]: {
                        "task_id": task["task_id"],
                        "keyword": task["keyword"],
                        "location": task["location"],
                        "published_since": task.get("published_since", "all"),
                        "status": "queued",
                        "total_jobs": 0,
                        "jobs": [],
                        "email_file_name": "",
                        "email_file_path": "",
                        "extraction_status": {
                            "is_running": False,
                            "completed": False,
                            "failed": False,
                            "current_index": 0,
                            "total_jobs": 0,
                            "emails_found": 0,
                            "captchas_solved": 0,
                            "failed_jobs": 0,
                            "last_error": "",
                            "started_at": "",
                            "finished_at": "",
                        },
                        "error": "",
                        "updated_at": datetime.now().isoformat(),
                    }
                    for task in tasks
                },
            }

        thread = threading.Thread(
            target=_run_parallel_scrape_job,
            args=(job_id, tasks, max_jobs),
            daemon=True,
        )
        thread.start()
        return jsonify({"success": True, "job_id": job_id})
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 500


@app.route("/api/parallel-scrape/status/<job_id>", methods=["GET"])
def parallel_scrape_status(job_id: str):
    with parallel_scrape_jobs_lock:
        job = parallel_scrape_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Parallel scrape job not found"}), 404
        tasks_raw = list((job.get("tasks") or {}).values())
        tasks = []
        for item in tasks_raw:
            extraction = item.get("extraction_status") or {}
            tasks.append(
                {
                    "task_id": item.get("task_id"),
                    "keyword": item.get("keyword"),
                    "location": item.get("location"),
                    "published_since": item.get("published_since", "all"),
                    "status": item.get("status"),
                    "total_jobs": int(item.get("total_jobs") or 0),
                    "email_file_name": item.get("email_file_name", ""),
                    "has_email_file": bool(item.get("email_file_path")),
                    "error": item.get("error", ""),
                    "updated_at": item.get("updated_at", ""),
                    "extraction_status": {
                        "is_running": bool(extraction.get("is_running")),
                        "completed": bool(extraction.get("completed")),
                        "failed": bool(extraction.get("failed")),
                        "current_index": int(extraction.get("current_index") or 0),
                        "total_jobs": int(extraction.get("total_jobs") or 0),
                        "emails_found": int(extraction.get("emails_found") or 0),
                        "captchas_solved": int(extraction.get("captchas_solved") or 0),
                        "failed_jobs": int(extraction.get("failed_jobs") or 0),
                        "last_error": extraction.get("last_error", ""),
                        "started_at": extraction.get("started_at", ""),
                        "finished_at": extraction.get("finished_at", ""),
                    },
                }
            )
        total = len(tasks)
        completed = sum(1 for t in tasks if t.get("status") == "completed")
        failed = sum(1 for t in tasks if t.get("status") == "failed")
        running = sum(1 for t in tasks if t.get("status") == "running")
        payload = dict(job)
        payload["tasks"] = tasks
        payload["summary"] = {
            "total_tasks": total,
            "completed_tasks": completed,
            "failed_tasks": failed,
            "running_tasks": running,
            "percent": round(((completed + failed) / total) * 100, 2) if total else 0.0,
        }
        return jsonify({"success": True, "job": payload})


@app.route("/api/parallel-scrape/download/<job_id>/<task_id>", methods=["GET"])
def download_parallel_scrape_export(job_id: str, task_id: str):
    with parallel_scrape_jobs_lock:
        job = parallel_scrape_jobs.get(job_id)
        if not job:
            return jsonify({"error": "Parallel scrape job not found"}), 404
        task = (job.get("tasks") or {}).get(task_id)
        if not task:
            return jsonify({"error": "Task not found"}), 404
        extraction_status = task.get("extraction_status") or {}
        if not extraction_status.get("completed"):
            return jsonify({"error": "Emails are not collected yet for this task"}), 400
        file_path = str(task.get("email_file_path") or "").strip()
        file_name = str(task.get("email_file_name") or "").strip()

    if not file_path or not os.path.exists(file_path):
        return jsonify({"error": "Export file not found"}), 404
    return send_file(file_path, as_attachment=True, download_name=file_name or Path(file_path).name)


def _run_parallel_task_auto_extraction(job_id: str, task_id: str):
    extractor = None
    try:
        with parallel_scrape_jobs_lock:
            job = parallel_scrape_jobs.get(job_id)
            if not job:
                return
            task = (job.get("tasks") or {}).get(task_id)
            if not task:
                return
            jobs = task.get("jobs") or []
            extraction = task.get("extraction_status") or {}
            extraction.update(
                {
                    "is_running": True,
                    "completed": False,
                    "failed": False,
                    "current_index": int(extraction.get("current_index") or 0),
                    "total_jobs": len(jobs),
                    "last_error": "",
                    "started_at": datetime.now().isoformat(),
                    "finished_at": "",
                }
            )
            task["extraction_status"] = extraction
            task["updated_at"] = datetime.now().isoformat()
            job["updated_at"] = datetime.now().isoformat()

        start_index = int(extraction.get("current_index") or 0)
        existing_emails = _extract_valid_emails_from_records(jobs[:start_index])
        extractor = WorkingEmailExtractor(
            captcha_userid=CAPTCHA_USERID,
            captcha_apikey=CAPTCHA_APIKEY,
            headless=True,
            known_emails=existing_emails,
        )

        for i in range(start_index, len(jobs)):
            jobs[i] = extractor.process_job(jobs[i])
            with parallel_scrape_jobs_lock:
                job = parallel_scrape_jobs.get(job_id)
                if not job:
                    return
                task = (job.get("tasks") or {}).get(task_id)
                if not task:
                    return
                extraction = task.get("extraction_status") or {}
                extraction["current_index"] = i + 1
                extraction["emails_found"] = int(extractor.stats.get("emails_found") or 0)
                extraction["captchas_solved"] = int(extractor.stats.get("captchas_solved") or 0)
                extraction["failed_jobs"] = int(extractor.stats.get("failed") or 0)
                task["jobs"] = jobs
                task["extraction_status"] = extraction
                task["updated_at"] = datetime.now().isoformat()
                job["updated_at"] = datetime.now().isoformat()

        prepared_rows = _prepare_download_jobs(jobs)
        if prepared_rows:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = _sanitize_export_slug(task.get("keyword"), fallback=f"task_{task_id[:6]}")
            file_name = f"{timestamp}_{slug}_with_emails.xlsx"
            file_path = PARALLEL_EXPORT_DIR / file_name
            _build_excel_export_dataframe(prepared_rows).to_excel(file_path, index=False)
        else:
            file_name = ""
            file_path = ""

        with parallel_scrape_jobs_lock:
            job = parallel_scrape_jobs.get(job_id)
            if not job:
                return
            task = (job.get("tasks") or {}).get(task_id)
            if not task:
                return
            extraction = task.get("extraction_status") or {}
            extraction.update(
                {
                    "is_running": False,
                    "completed": True,
                    "failed": False,
                    "current_index": len(jobs),
                    "total_jobs": len(jobs),
                    "emails_found": int(extractor.stats.get("emails_found") or 0),
                    "captchas_solved": int(extractor.stats.get("captchas_solved") or 0),
                    "failed_jobs": int(extractor.stats.get("failed") or 0),
                    "finished_at": datetime.now().isoformat(),
                }
            )
            task["jobs"] = jobs
            task["email_file_name"] = file_name
            task["email_file_path"] = str(file_path) if file_path else ""
            task["extraction_status"] = extraction
            task["updated_at"] = datetime.now().isoformat()
            job["updated_at"] = datetime.now().isoformat()
    except Exception as exc:
        with parallel_scrape_jobs_lock:
            job = parallel_scrape_jobs.get(job_id)
            if job:
                task = (job.get("tasks") or {}).get(task_id)
                if task:
                    extraction = task.get("extraction_status") or {}
                    extraction.update(
                        {
                            "is_running": False,
                            "completed": False,
                            "failed": True,
                            "last_error": str(exc),
                            "finished_at": datetime.now().isoformat(),
                        }
                    )
                    task["extraction_status"] = extraction
                    task["updated_at"] = datetime.now().isoformat()
                    job["updated_at"] = datetime.now().isoformat()
    finally:
        if extractor:
            extractor.close()


@app.route("/api/parallel-scrape/collect-emails/<job_id>/<task_id>", methods=["POST"])
def parallel_collect_emails(job_id: str, task_id: str):
    with parallel_scrape_jobs_lock:
        job = parallel_scrape_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Parallel scrape job not found"}), 404
        task = (job.get("tasks") or {}).get(task_id)
        if not task:
            return jsonify({"success": False, "message": "Task not found"}), 404
        if task.get("status") != "completed":
            return jsonify({"success": False, "message": "Task scraping is not completed yet"}), 400
        extraction = task.get("extraction_status") or {}
        if extraction.get("is_running"):
            return jsonify({"success": True, "message": "Email collection already running"})
        if extraction.get("completed"):
            return jsonify({"success": True, "message": "Emails already collected"})

    thread = threading.Thread(
        target=_run_parallel_task_auto_extraction,
        args=(job_id, task_id),
        daemon=True,
    )
    thread.start()
    return jsonify({"success": True, "message": "Email collection started"})


@app.route("/api/parallel-scrape/use-for-anschreiben/<job_id>/<task_id>", methods=["POST"])
def parallel_use_for_anschreiben(job_id: str, task_id: str):
    with parallel_scrape_jobs_lock:
        job = parallel_scrape_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Parallel scrape job not found"}), 404
        task = (job.get("tasks") or {}).get(task_id)
        if not task:
            return jsonify({"success": False, "message": "Task not found"}), 404
        extraction = task.get("extraction_status") or {}
        if not extraction.get("completed"):
            return jsonify({"success": False, "message": "Collect emails first"}), 400
        jobs = list(task.get("jobs") or [])

    prepared_jobs = _prepare_download_jobs(jobs)
    if not prepared_jobs:
        return jsonify({"success": False, "message": "No collected jobs with valid emails found"}), 400

    with status_lock:
        auto_extraction_status["jobs"] = prepared_jobs
        auto_extraction_status["total_jobs"] = len(prepared_jobs)
        auto_extraction_status["current_index"] = len(prepared_jobs)
        auto_extraction_status["emails_found"] = len(prepared_jobs)
        auto_extraction_status["is_running"] = False
        auto_extraction_status["paused"] = False
        auto_extraction_status["stop_requested"] = False
        auto_extraction_status["continue_requested"] = False
        auto_extraction_status["last_error"] = ""

    return jsonify({"success": True, "redirect_url": "/create-anschreibens"})


def _fetch_combined_jobs(
    keyword: str,
    location: str,
    source: str = "all",
    mode: str = "ausbildung",
    radius: Optional[Union[int, str]] = None,
    max_jobs: int = DEFAULT_MAX_JOBS,
    published_since_days: Optional[int] = None,
    progress_callback: Optional[Any] = None,
    return_audit: bool = False,
    search_scope: str = "both",
    auto_categories: bool = True,
    custom_categories: Optional[Union[List[str], str]] = None,
) -> Union[List[Dict], Tuple[List[Dict], Dict[str, Any]]]:
    """Fetches jobs from enabled scrapers with real-time multi-portal instrumentation and audit metrics."""
    from scraper.search_filter_engine import (
        filter_and_deduplicate_jobs,
        filter_and_deduplicate_jobs_with_audit,
    )

    # 0. Intelligent Profession Classification & Geographic Target Resolution
    prof_info = profession_intelligence.classify_profession(keyword)
    search_cache["profession_intelligence"] = prof_info
    norm_keyword = prof_info.get("normalized_profession") or keyword

    geo_plan = geographic_batching.resolve_targets(location, max_hubs=3)
    search_cache["geographic_coverage"] = geo_plan

    mode_clean = str(mode or "ausbildung").strip().lower()
    if mode_clean not in {"ausbildung", "arbeit"}:
        mode_clean = "ausbildung"

    radius_val: Optional[int] = None
    if radius:
        try:
            radius_val = int(str(radius).strip())
        except (ValueError, TypeError):
            radius_val = None

    source_clean = str(source or "all").lower().strip()
    is_all = source_clean in {"all", "all_with_maps", "all_sources"}
    has_portals = is_all or source_clean in {"job_portals", "jobboersen", "jobbörsen", "portals"}
    has_gmaps = is_all or source_clean in {"google_maps", "google-maps", "maps"}

    # Scraper Monitoring Dashboard Tracker (thread-safe; portals run concurrently)
    import copy as _copy
    import re as _re
    from concurrent.futures import wait as _futures_wait

    try:
        _portal_soft_timeout = max(10, int(os.environ.get("PORTAL_SOFT_TIMEOUT_SECONDS", "45")))
    except (TypeError, ValueError):
        _portal_soft_timeout = 45
    try:
        _portal_hard_timeout = max(_portal_soft_timeout + 5, int(os.environ.get("PORTAL_TIMEOUT_SECONDS", "150")))
    except (TypeError, ValueError):
        _portal_hard_timeout = 150
    # Google Maps crawls many company websites, so it gets a larger budget.
    _portal_timeouts = {
        "google_maps": (_portal_soft_timeout * 2, int(_portal_hard_timeout * 1.6)),
    }

    _secret_re = _re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|key|auth)=)([^&\s'\"]+)"
    )

    def _redact(text: Any) -> str:
        """Strips credentials/tokens from any text that ends up in monitoring logs."""
        return _secret_re.sub(r"\1***", str(text or ""))

    state_lock = threading.RLock()

    class _ScraperMonitoringTracker:
        TERMINAL_STATES = {"completed", "failed", "timeout", "skipped"}

        def __init__(self):
            self.lock = threading.RLock()
            self.start_time = time.time()
            self.log_counter = 0
            portal_defs = [
                ("arbeitsagentur", "Arbeitsagentur", "https://rest.arbeitsagentur.de/opensearch/anti-robot/jobs"),
                ("ausbildung_de", "Ausbildung.de", "https://www.ausbildung.de/suche/"),
                ("azubiyo", "Azubiyo", "https://www.azubiyo.de/ausbildungsplaetze/"),
                ("aubi_plus", "AUBI-plus", "https://www.aubi-plus.de/suchmaschine/"),
                ("ihk", "IHK Lehrstellenbörse", "https://www.lehrstellen-boerse.de/"),
                ("google_maps", "Google Maps", "https://overpass-api.de/api/interpreter"),
            ]
            self.portals = {}
            for key, name, url in portal_defs:
                soft, hard = _portal_timeouts.get(key, (_portal_soft_timeout, _portal_hard_timeout))
                self.portals[key] = {
                    "key": key,
                    "name": name,
                    "url": url,
                    "state": "pending",
                    # `status` mirrors `state` for older frontends that read p.status
                    "status": "pending",
                    "scanned": 0,
                    "accepted": 0,
                    "rejected": 0,
                    "duplicates": 0,
                    "errors": 0,
                    "duration_ms": 0,
                    "elapsed_ms": 0,
                    "slow": False,
                    "soft_timeout_s": soft,
                    "timeout_s": hard,
                    "current_task": "Queued in pipeline",
                    "rejection_reasons": {},
                    "discovered_items": [],
                }
            self.google_maps_metrics = {
                "city": location or "Deutschland (Bundesweit)",
                "category": keyword,
                "companies_found": 0,
                "websites_visited": 0,
                "emails_extracted": 0,
                "verified_vacancies": 0,
                "potential_employers": 0,
                "regions_scanned": 0,
                "regions_total": 16,
                "current_region": "-",
                "municipalities_covered": 0,
                "failed_regions": 0,
                "deferred_regions": 0,
                "resume_status": "idle",
                "is_completed": False,
            }
            self.workers = {
                "active": 0,
                "running": 0,
                "active_names": [],
                "queued": 6,
                "completed": 0,
                "failed": 0,
                "timed_out": 0,
                "total": 6,
                "finished": 0,
                "parallel": True,
            }
            self.all_logs = []
            self.new_logs_buffer = []
            self.recent_items = []
            self._items_cursor = 0
            self._totals_cache = (-1, 0)

        # ---- state helpers -------------------------------------------------
        def _set_state(self, p, state):
            p["state"] = state
            p["status"] = state

        def is_abandoned(self, portal_key):
            with self.lock:
                p = self.portals.get(portal_key)
                return bool(p and p["state"] in ("timeout", "skipped"))

        def set_skipped(self, active_keys):
            with self.lock:
                for k, p in self.portals.items():
                    if k not in active_keys:
                        self._set_state(p, "skipped")
                        p["current_task"] = "Skipped (not selected in search source)"
                self._update_workers()

        def _update_workers(self):
            states = [p["state"] for p in self.portals.values()]
            running = [p["name"] for p in self.portals.values() if p["state"] == "running"]
            self.workers["queued"] = states.count("pending")
            self.workers["completed"] = states.count("completed")
            self.workers["failed"] = states.count("failed") + states.count("timeout")
            self.workers["timed_out"] = states.count("timeout")
            self.workers["running"] = len(running)
            self.workers["active"] = len(running)
            self.workers["active_names"] = running
            self.workers["total"] = sum(1 for s in states if s != "skipped")
            self.workers["finished"] = self.workers["completed"] + self.workers["failed"]

        def compute_percent(self):
            total = self.workers.get("total") or 0
            if total <= 0:
                return 100
            return int(5 + 90 * (self.workers.get("finished", 0) / total))

        def all_finished(self):
            with self.lock:
                return all(p["state"] in self.TERMINAL_STATES for p in self.portals.values())

        # ---- logging -------------------------------------------------------
        def log(self, portal_key, level, message, url=None, task=None, item=None, rejection_reason=None):
            with self.lock:
                self.log_counter += 1
                p_name = self.portals.get(portal_key, {}).get("name", str(portal_key).capitalize())
                clean_item = None
                if item and isinstance(item, dict):
                    clean_item = {
                        "title": item.get("title") or item.get("name") or "Position",
                        "company": item.get("company") or item.get("name") or "Unternehmen",
                        "location": item.get("location") or item.get("city") or "",
                        "url": _redact(item.get("apply_url") or item.get("url") or item.get("website") or ""),
                        "source": item.get("source") or p_name,
                        "status": "rejected" if rejection_reason else "accepted",
                        "rejection_reason": rejection_reason,
                        "application_method": item.get("application_method") or item.get("bewerbung_art") or ("email" if item.get("email") else "portal"),
                        "email": item.get("email") or "",
                    }

                entry = {
                    "id": self.log_counter,
                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                    "portal": portal_key,
                    "portal_name": p_name,
                    "level": level,
                    "message": _redact(message),
                    "url": _redact(url) if url else None,
                    "task": _redact(task) if task else None,
                    "rejection_reason": _redact(rejection_reason) if rejection_reason else None,
                    "item": clean_item,
                }
                self.all_logs.append(entry)
                self.new_logs_buffer.append(entry)
                if len(self.all_logs) > 500:
                    self.all_logs = self.all_logs[-500:]
                if len(self.new_logs_buffer) > 300:
                    self.new_logs_buffer = self.new_logs_buffer[-300:]

        # ---- lifecycle -----------------------------------------------------
        def start_portal(self, portal_key, task, url=None, **_legacy):
            with self.lock:
                p = self.portals.get(portal_key)
                if not p:
                    return
                self._set_state(p, "running")
                p["start_time"] = time.time()
                p["current_task"] = task
                if url:
                    p["url"] = url
                self._update_workers()
                self.log(portal_key, "info", task, url=url, task=task)
            self.emit_progress(portal_key, task, status="running")

        def set_task(self, portal_key, task, scanned=None, url=None, level="info"):
            with self.lock:
                p = self.portals.get(portal_key)
                if not p or p["state"] != "running":
                    return
                p["current_task"] = task
                if scanned is not None:
                    p["scanned"] = int(scanned)
                self.log(portal_key, level, task, url=url, task=task)
            self.emit_progress(portal_key, task, status="running")

        def finish_portal(
            self,
            portal_key,
            stage_desc,
            source_valid=0,
            source_raw=0,
            discovered_jobs=None,
            audit_exclusions=None,
            error=None,
            cross_duplicates=0,
            **_legacy,
        ):
            with self.lock:
                p = self.portals.get(portal_key)
                if not p or p["state"] in ("timeout", "skipped"):
                    # Late result from a portal that was already abandoned after its timeout.
                    if p is not None and p["state"] == "timeout":
                        self.log(portal_key, "warning", f"Late response ignored (portal exceeded {p['timeout_s']}s timeout)")
                    return

                if error:
                    self._set_state(p, "failed")
                    p["errors"] += 1
                    p["current_task"] = f"Failed: {_redact(error)}"
                    self.log(portal_key, "error", f"Scraper execution failed: {error}")
                    status = "source_error"
                else:
                    self._set_state(p, "completed")
                    p["scanned"] = source_raw
                    p["accepted"] = source_valid
                    p["rejected"] = max(0, source_raw - source_valid)
                    p["duplicates"] += int(cross_duplicates or 0)
                    p["current_task"] = f"Completed ({source_valid} verified of {source_raw} scanned)"
                    status = "source_done"

                    if audit_exclusions:
                        for ex in audit_exclusions:
                            stg = ex.get("stage") or "other"
                            p["rejection_reasons"][stg] = p["rejection_reasons"].get(stg, 0) + 1
                            if ex.get("stage") == "duplicate":
                                p["duplicates"] += 1
                            self.log(
                                portal_key,
                                "rejected",
                                f"Excluded: '{ex.get('title')}' at '{ex.get('company')}' — {ex.get('reason')}",
                                item=ex,
                                rejection_reason=ex.get("reason"),
                            )

                    if discovered_jobs:
                        for j in discovered_jobs[:25]:
                            clean = {
                                "title": j.get("title") or j.get("name") or "Position",
                                "company": j.get("company") or j.get("name") or "Unternehmen",
                                "location": j.get("location") or j.get("city") or "",
                                "url": _redact(j.get("apply_url") or j.get("url") or j.get("website") or ""),
                                "source": j.get("source") or p["name"],
                                "portal": portal_key,
                                "status": "accepted",
                                "application_method": j.get("application_method") or j.get("bewerbung_art") or ("email" if j.get("email") else "portal"),
                                "email": j.get("email") or "",
                                "has_form": bool(j.get("has_form")),
                            }
                            p["discovered_items"].append(clean)
                            self.recent_items.append(clean)
                            self.log(
                                portal_key,
                                "success",
                                f"Discovered matching position: '{clean['title']}' at '{clean['company']}' ({clean['location']})",
                                item=clean,
                            )

                if "start_time" in p:
                    p["duration_ms"] = int((time.time() - p["start_time"]) * 1000)
                    p["elapsed_ms"] = p["duration_ms"]
                if p["slow"] and not error:
                    p["slow"] = False

                self._update_workers()
                self.log(
                    portal_key,
                    "success" if not error else "error",
                    f"{p['name']} finished in {p['duration_ms'] / 1000:.1f}s — "
                    f"{self.workers['finished']}/{self.workers['total']} portals done",
                )

            self.emit_progress(
                portal_key,
                stage_desc,
                finished_source=portal_key,
                source_count=source_valid,
                source_raw_count=source_raw,
                status=status,
            )

        def check_timeouts(self):
            """Flags slow portals and abandons portals that exceeded their hard timeout."""
            timed_out = []
            now = time.time()
            with self.lock:
                for key, p in self.portals.items():
                    if p["state"] != "running" or "start_time" not in p:
                        continue
                    elapsed = now - p["start_time"]
                    p["elapsed_ms"] = int(elapsed * 1000)
                    if elapsed >= p["timeout_s"]:
                        self._set_state(p, "timeout")
                        p["errors"] += 1
                        p["slow"] = True
                        p["duration_ms"] = p["elapsed_ms"]
                        p["current_task"] = f"Timed out after {int(elapsed)}s — portal unresponsive, skipped"
                        self.log(key, "error", f"{p['name']} did not respond within {p['timeout_s']}s; continuing without it")
                        timed_out.append(key)
                    elif elapsed >= p["soft_timeout_s"] and not p["slow"]:
                        p["slow"] = True
                        self.log(key, "warning", f"{p['name']} is slow: still running after {int(elapsed)}s (timeout at {p['timeout_s']}s)")
                if timed_out:
                    self._update_workers()
            return timed_out

        def _current_totals(self):
            """Global (cross-portal, deduplicated) accepted/raw counts."""
            with state_lock:
                snapshot = list(jobs)
            if not snapshot:
                return 0, 0
            if self._totals_cache[0] == len(snapshot):
                return self._totals_cache[1], len(snapshot)
            try:
                valid_now = filter_and_deduplicate_jobs(
                    snapshot,
                    keyword=keyword,
                    location=location,
                    published_since_days=published_since_days,
                    mode=mode_clean,
                )
                valid_count = len(valid_now)
            except Exception as err:  # pragma: no cover - defensive
                logger.debug("live totals calculation failed: %s", err)
                valid_count = self._totals_cache[1]
            self._totals_cache = (len(snapshot), valid_count)
            return valid_count, len(snapshot)

        def emit_progress(
            self,
            source,
            stage,
            percent=None,
            found=None,
            raw_found=None,
            finished_source=None,
            source_count=None,
            source_raw_count=None,
            status="running",
            audit=None,
        ):
            if not callable(progress_callback):
                return

            if found is None or raw_found is None:
                live_found, live_raw = self._current_totals()
                found = live_found if found is None else found
                raw_found = live_raw if raw_found is None else raw_found

            with self.lock:
                now = time.time()
                for p in self.portals.values():
                    if p["state"] == "running" and "start_time" in p:
                        p["elapsed_ms"] = int((now - p["start_time"]) * 1000)
                if percent is None:
                    percent = self.compute_percent()

                total_scanned = sum(p["scanned"] for p in self.portals.values())
                total_rejected = sum(p["rejected"] for p in self.portals.values())
                total_duplicates = sum(p["duplicates"] for p in self.portals.values())
                total_errors = sum(p["errors"] for p in self.portals.values())
                running_names = list(self.workers.get("active_names") or [])

                new_items = self.recent_items[self._items_cursor:]
                self._items_cursor = len(self.recent_items)

                data = {
                    "source": source,
                    "stage": _redact(stage),
                    "percent": percent,
                    "found": found,
                    "raw_found": raw_found,
                    "finished_source": finished_source,
                    "source_count": source_count,
                    "source_raw_count": source_raw_count,
                    "status": status,
                    "audit": audit,
                    "portals": _copy.deepcopy(self.portals),
                    "live_metrics": {
                        # `scanned` kept for compatibility; `raw_scanned` is what the dashboard reads
                        "scanned": max(total_scanned, raw_found or 0),
                        "raw_scanned": max(total_scanned, raw_found or 0),
                        "accepted": found or 0,
                        "rejected": total_rejected,
                        "duplicates": total_duplicates,
                        "errors": total_errors,
                        "execution_time_seconds": round(now - self.start_time, 2),
                        "active_portal": ", ".join(running_names) if running_names else ("Done" if status == "complete" else "—"),
                    },
                    "google_maps_metrics": dict(self.google_maps_metrics),
                    "workers": _copy.deepcopy(self.workers),
                    "new_logs": list(self.new_logs_buffer),
                    # Only items discovered since the previous event (frontend appends them)
                    "recent_items": list(new_items[-50:]),
                    "elapsed_seconds": round(now - self.start_time, 1),
                }
                self.new_logs_buffer.clear()
            try:
                progress_callback(data)
            except Exception as e:
                logger.debug("progress_callback error: %s", e)

    tracker = _ScraperMonitoringTracker()

    active_keys = []
    if has_portals or source_clean in {"arbeitsagentur", "arbeitsagentur.de"}:
        active_keys.append("arbeitsagentur")
    if has_portals or source_clean in {"ausbildung_de", "ausbildung.de"}:
        active_keys.append("ausbildung_de")
    if has_portals or source_clean in {"azubiyo", "azubiyo.de"}:
        active_keys.append("azubiyo")
    if has_portals or source_clean in {"aubi_plus", "aubi-plus", "aubi_plus.de"}:
        active_keys.append("aubi_plus")
    if has_portals or source_clean in {"ihk", "ihk.de", "ihk_lehrstellenboerse"}:
        active_keys.append("ihk")
    if has_gmaps:
        active_keys.append("google_maps")

    tracker.set_skipped(active_keys)

    jobs: List[Dict] = []
    seen_refs = set()

    def _merge_portal_jobs(portal_key, new_jobs, default_source, ref_fn):
        """Thread-safely merges a portal's raw jobs into the shared list; returns cross-portal duplicates."""
        dup = 0
        with state_lock:
            if tracker.is_abandoned(portal_key):
                return 0
            for j in new_jobs:
                j.setdefault("source", default_source)
                ref = ref_fn(j)
                if ref and ref not in seen_refs:
                    seen_refs.add(ref)
                    jobs.append(j)
                elif ref:
                    dup += 1
        return dup

    def _simple_ref(j):
        return j.get("reference") or j.get("url")

    def _aa_ref(j):
        return j.get("reference") or j.get("url") or j.get("apply_url") or j.get("refnr") or f"{j.get('company')}_{j.get('title')}"

    def _run_standard_portal(portal_key, label, start_task, url, fetch_fn, default_source, ref_fn):
        tracker.start_portal(portal_key, start_task, url=url)
        try:
            portal_jobs = list(fetch_fn() or [])
            tracker.set_task(
                portal_key,
                f"{label}: received {len(portal_jobs)} listings — validating relevance, location & dates...",
                scanned=len(portal_jobs),
            )
            valid_jobs, p_audit = filter_and_deduplicate_jobs_with_audit(
                portal_jobs,
                keyword=keyword,
                location=location,
                published_since_days=published_since_days,
                mode=mode_clean,
            )
            dup = _merge_portal_jobs(portal_key, portal_jobs, default_source, ref_fn)
            tracker.finish_portal(
                portal_key,
                f"{label}: {len(portal_jobs)} scanned ({len(valid_jobs)} matching positions)",
                source_valid=len(valid_jobs),
                source_raw=len(portal_jobs),
                discovered_jobs=valid_jobs,
                audit_exclusions=(p_audit or {}).get("exclusions", []),
                cross_duplicates=dup,
            )
        except Exception as exc:
            logger.warning("%s search failed: %s", label, exc)
            tracker.finish_portal(portal_key, f"{label} failed: {exc}", error=exc)

    portal_runners = []

    # 1. Arbeitsagentur
    if "arbeitsagentur" in active_keys:
        aa_label = "Live Jobs" if mode_clean == "arbeit" else "Vocational / Apprenticeships"
        aa_limit = max_jobs if not is_all and not has_portals else max(15, max_jobs // 2)
        aa_angebotsart = 1 if mode_clean == "arbeit" else 4

        def _fetch_aa():
            return EnhancedJobScraper().fetch_all_jobs(
                keyword,
                location,
                max_jobs=aa_limit,
                published_since_days=published_since_days,
                angebotsart=aa_angebotsart,
                umkreis=radius_val,
            )

        portal_runners.append(("arbeitsagentur", lambda: _run_standard_portal(
            "arbeitsagentur", "Arbeitsagentur",
            f"Arbeitsagentur ({aa_label}): Fetching official live vacancies...",
            "https://rest.arbeitsagentur.de/opensearch/anti-robot/jobs",
            _fetch_aa, "Arbeitsagentur", _aa_ref,
        )))

    # 2. Ausbildung.de
    if "ausbildung_de" in active_keys:
        adb_limit = max_jobs if not is_all and not has_portals else max(15, max_jobs // 3)
        portal_runners.append(("ausbildung_de", lambda: _run_standard_portal(
            "ausbildung_de", "Ausbildung.de",
            "Ausbildung.de: Crawling apprenticeship listings...",
            "https://www.ausbildung.de/suche/",
            lambda: AusbildungDeScraper().fetch_jobs(
                keyword=keyword, location=location, max_jobs=adb_limit, published_since_days=published_since_days,
            ),
            "ausbildung.de", _simple_ref,
        )))

    # 3. Azubiyo.de
    if "azubiyo" in active_keys:
        az_limit = max_jobs if not is_all and not has_portals else max(12, max_jobs // 4)
        portal_runners.append(("azubiyo", lambda: _run_standard_portal(
            "azubiyo", "Azubiyo",
            "Azubiyo: Querying vocational listings...",
            "https://www.azubiyo.de/ausbildungsplaetze/",
            lambda: AzubiyoScraper().fetch_jobs(keyword=keyword, location=location, max_jobs=az_limit),
            "azubiyo.de", _simple_ref,
        )))

    # 4. AUBI-plus
    if "aubi_plus" in active_keys:
        aubi_limit = max_jobs if not is_all and not has_portals else max(12, max_jobs // 4)
        portal_runners.append(("aubi_plus", lambda: _run_standard_portal(
            "aubi_plus", "AUBI-plus",
            "AUBI-plus: Checking vocational database...",
            "https://www.aubi-plus.de/suchmaschine/",
            lambda: AubiPlusScraper().fetch_jobs(keyword=keyword, location=location, max_jobs=aubi_limit),
            "aubi-plus.de", _simple_ref,
        )))

    # 5. IHK Lehrstellenbörse
    if "ihk" in active_keys:
        ihk_limit = max_jobs if not is_all and not has_portals else max(12, max_jobs // 4)
        portal_runners.append(("ihk", lambda: _run_standard_portal(
            "ihk", "IHK",
            "IHK Lehrstellenbörse: Querying Chamber of Commerce registry...",
            "https://www.lehrstellen-boerse.de/",
            lambda: IhkScraper().fetch_jobs(keyword=keyword, location=location, max_jobs=ihk_limit),
            "ihk.de", _simple_ref,
        )))

    # 6. Google Maps (when selected explicitly or as part of all sources)
    def _run_google_maps():
        gmaps_label = "Local Employers & Websites" if mode_clean == "arbeit" else "Local Training Companies & Career Websites"
        tracker.start_portal(
            "google_maps",
            f"Google Maps ({gmaps_label}): Initiating nationwide discovery across cities & rural areas...",
            url="https://overpass-api.de/api/interpreter",
        )
        try:
            from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier
            from scraper.overpass_scraper import OverpassBusinessScraper
            from services.geographic_batching import geographic_batching
            from services.geographic_checkpoint_manager import geographic_checkpoint_manager

            unconfirmed_maps_companies = []
            gm = tracker.google_maps_metrics

            # 1. Determine target employer categories
            parsed_custom_cats = []
            if custom_categories:
                if isinstance(custom_categories, list):
                    parsed_custom_cats = [str(c).strip() for c in custom_categories if str(c).strip()]
                elif isinstance(custom_categories, str):
                    parsed_custom_cats = [c.strip() for c in custom_categories.split(",") if c.strip()]

            if parsed_custom_cats:
                categories_to_query = parsed_custom_cats
            elif auto_categories and prof_info.get("employer_categories"):
                categories_to_query = [
                    cat.get("search_term") or cat.get("category")
                    for cat in prof_info.get("employer_categories", [])
                ]
            else:
                categories_to_query = [keyword]
            categories_to_query = [c for c in categories_to_query if c] or [keyword]

            from services.profession_intelligence import profession_intelligence
            resolution = profession_intelligence.resolve_osm_tags_for_categories(
                categories_to_query, profession_context=prof_info
            )
            resolved_osm_tags = resolution.get("resolved_tags", [])
            unresolved_cats = resolution.get("unresolved_categories", [])

            # 2. Comprehensive Geographic Coverage Plan (All 16 Bundesländer, cities & rural municipalities)
            is_nationwide = geographic_batching.is_nationwide_query(location)
            geo_plan = geographic_batching.get_nationwide_coverage_plan(location=location)
            planned_regions = geo_plan.get("regions", [])

            with tracker.lock:
                gm["city"] = location or "Deutschland (Bundesweit)"
                gm["category"] = categories_to_query[0] if categories_to_query else keyword
                gm["regions_total"] = len(planned_regions)
                gm["regions_scanned"] = 0
                gm["municipalities_covered"] = 0
                gm["resume_status"] = "active"
                gm["is_completed"] = False

            tracker.log(
                "google_maps",
                "info",
                f"Google Maps AI: Starting {'nationwide discovery across ' + str(len(planned_regions)) + ' regions' if is_nationwide else 'localized search in ' + location} for '{norm_keyword}' ({len(resolved_osm_tags)} OSM tags).",
            )
            if unresolved_cats:
                tracker.log(
                    "google_maps",
                    "warning",
                    f"Google Maps AI: Categories without specific OSM tag mapping (omitted from query): {', '.join(unresolved_cats)}",
                )

            # Persistent Checkpoint
            search_checkpoint_id = f"gmaps_search_{int(time.time())}"
            geographic_checkpoint_manager.create_checkpoint(
                search_id=search_checkpoint_id,
                profession=norm_keyword,
                categories=categories_to_query,
                regions=planned_regions,
                resolved_osm_tags=resolved_osm_tags,
                scope=geo_plan.get("scope", "nationwide"),
                location=location,
            )

            overpass_scraper = OverpassBusinessScraper()
            discovered_raw = []
            seen_biz_keys = set()
            max_per_region = 30 if is_nationwide else 60
            max_nationwide_budget = 300 if is_nationwide else 100

            # 3. Phase 1: Geographic Discovery Loop across Regions & Municipalities (Zero 15-business cap!)
            for reg in planned_regions:
                if tracker.is_abandoned("google_maps"):
                    break
                if len(discovered_raw) >= max_nationwide_budget:
                    tracker.log("google_maps", "info", f"Nationwide discovery budget reached ({len(discovered_raw)} companies).")
                    break

                r_id = reg.get("region_id") or "REGION"
                r_name = reg.get("name") or r_id
                bbox = reg.get("bbox")
                target_cities = reg.get("target_cities") or reg.get("major_cities") or []

                with tracker.lock:
                    gm["current_region"] = r_name
                    gm["city"] = r_name
                tracker.set_task(
                    "google_maps",
                    f"Overpass: scanning '{r_name}' ({len(categories_to_query)} categories, cities & rural districts)...",
                    url="https://overpass-api.de/api/interpreter",
                )

                batch = []
                # Strategy A: BBox Query (Covers Großstädte, Mittelstädte, Kleinstädte & Dörfer in one spatial slice)
                if bbox:
                    try:
                        batch = overpass_scraper.search_businesses_bbox(
                            bbox=bbox,
                            osm_tags=resolved_osm_tags,
                            categories=categories_to_query,
                            limit=max_per_region,
                            default_city=r_name,
                            profession_context=norm_keyword,
                        ) or []
                    except Exception as b_err:
                        tracker.log("google_maps", "warning", f"BBox query for '{r_name}' failed: {b_err}")
                        batch = []

                # Strategy B: Municipal sampling across cities, small towns, and rural municipalities if bbox empty
                if not batch and target_cities:
                    for t_city in target_cities[:3]:
                        if tracker.is_abandoned("google_maps"):
                            break
                        try:
                            c_batch = overpass_scraper.search_businesses(
                                city=t_city,
                                category=categories_to_query[0] if categories_to_query else "handwerk",
                                categories=categories_to_query,
                                osm_tags=resolved_osm_tags,
                                limit=max(10, max_per_region // 2),
                                profession_context=norm_keyword,
                            ) or []
                            batch.extend(c_batch)
                        except Exception as c_err:
                            tracker.log("google_maps", "warning", f"Overpass query for '{t_city}' ({r_name}) failed: {c_err}")

                # Deduplicate and register newly discovered businesses
                new_in_reg = []
                for b in batch:
                    b_key = (
                        (b.get("name") or "").lower().strip(),
                        (b.get("website") or b.get("street") or b.get("city") or "").lower().strip(),
                    )
                    if b_key not in seen_biz_keys:
                        seen_biz_keys.add(b_key)
                        b["target_category"] = categories_to_query[0]
                        b["region_id"] = r_id
                        b["region_name"] = r_name
                        discovered_raw.append(b)
                        new_in_reg.append(b)

                with tracker.lock:
                    gm["companies_found"] = len(discovered_raw)
                    gm["regions_scanned"] += 1
                    distinct_mun = {b.get("city") for b in discovered_raw if b.get("city")}
                    gm["municipalities_covered"] = len(distinct_mun)

                # Persist checkpoint to disk
                geographic_checkpoint_manager.update_region_progress(
                    search_id=search_checkpoint_id,
                    region_id=r_id,
                    status="scanned",
                    discovered_batch=new_in_reg,
                )

                tracker.log(
                    "google_maps",
                    "info",
                    f"Overpass discovery in '{r_name}' returned {len(batch)} businesses ({len(discovered_raw)} total across Germany, {len(distinct_mun)} municipalities)",
                    url="https://overpass-api.de/api/interpreter",
                )

            if not discovered_raw and not tracker.is_abandoned("google_maps"):
                city_query = location or "Berlin"
                discovered_raw = overpass_scraper.search_businesses(city=city_query, category=keyword, limit=15) or []
                with tracker.lock:
                    gm["companies_found"] = len(discovered_raw)

            # 4. Phase 2: Separate Verification Queue
            tracker.set_task(
                "google_maps",
                f"Verifying {len(discovered_raw)} discovered businesses & career websites (6 parallel workers)...",
                scanned=len(discovered_raw),
            )

            _verifier_local = threading.local()

            def _get_verifier():
                v = getattr(_verifier_local, "v", None)
                if v is None:
                    v = GoogleMapsAusbildungVerifier()
                    _verifier_local.v = v
                return v

            def _verify(biz):
                if tracker.is_abandoned("google_maps"):
                    return None
                with tracker.lock:
                    gm["websites_visited"] += 1
                tracker.log(
                    "google_maps",
                    "info",
                    f"Inspecting {'company website' if mode_clean == 'arbeit' else 'training opportunities'}: {biz.get('name')} ({biz.get('website') or 'No site'})...",
                    url=biz.get("website"),
                )
                try:
                    if mode_clean == "arbeit":
                        return _get_verifier().verify_business_for_arbeit(biz, profession_keyword=norm_keyword)
                    return _get_verifier().verify_business(biz, profession_keyword=norm_keyword, deep_form_discovery=False)
                except Exception as err:
                    tracker.log("google_maps", "error", f"Website check failed for {biz.get('name')}: {err}", url=biz.get("website"))
                    return None

            verified_count = 0
            search_scope_clean = str(search_scope or "both").lower().strip()
            discovered_maps_jobs = []
            dup = 0

            # Register businesses without websites immediately as POTENTIAL_EMPLOYER (preserving small town initiative targets)
            for biz in discovered_raw:
                if not biz.get("website"):
                    biz["opportunity_type"] = "POTENTIAL_EMPLOYER"
                    biz["is_potential_employer"] = True
                    ref = biz.get("name") or f"gmaps_{abs(hash(biz.get('name', '')))}"
                    with state_lock:
                        if ref not in seen_refs:
                            seen_refs.add(ref)
                            jobs.append(biz)
                            discovered_maps_jobs.append(biz)
                            verified_count += 1
                    with tracker.lock:
                        gm["potential_employers"] += 1

            # Process businesses with websites concurrently in verification queue
            from concurrent.futures import as_completed
            businesses_to_verify = [b for b in discovered_raw if b.get("website")]
            with ThreadPoolExecutor(max_workers=6, thread_name_prefix="gmaps-verify") as v_pool:
                futures = {v_pool.submit(_verify, biz): biz for biz in businesses_to_verify[:60]}
                for fut in as_completed(futures):
                    if tracker.is_abandoned("google_maps"):
                        for f in futures:
                            f.cancel()
                        break
                    try:
                        verified_biz = fut.result()
                    except Exception as err:
                        logger.debug("Verification task failed: %s", err)
                        continue

                    if not verified_biz:
                        continue

                    if verified_biz.get("email"):
                        with tracker.lock:
                            gm["emails_extracted"] += 1
                        tracker.log(
                            "google_maps",
                            "success",
                            f"Extracted email '{verified_biz.get('email')}' for {verified_biz.get('name') or verified_biz.get('company')}",
                            item=verified_biz,
                        )

                    ref = verified_biz.get("apply_url") or verified_biz.get("website") or verified_biz.get("name")

                    if mode_clean == "arbeit":
                        accept = True
                    else:
                        opp_type = verified_biz.get("opportunity_type") or (
                            "VERIFIED_AUSBILDUNG" if verified_biz.get("is_verified_vacancy") else "POTENTIAL_EMPLOYER"
                        )
                        if verified_biz.get("is_verified_vacancy"):
                            with tracker.lock:
                                gm["verified_vacancies"] += 1
                            tracker.log(
                                "google_maps",
                                "success",
                                f"Confirmed verified Ausbildung: '{verified_biz.get('title')}' at '{verified_biz.get('name') or verified_biz.get('company')}'",
                                item=verified_biz,
                            )
                        elif opp_type == "POTENTIAL_EMPLOYER":
                            with tracker.lock:
                                gm["potential_employers"] += 1

                        if search_scope_clean == "verified_only":
                            accept = opp_type == "VERIFIED_AUSBILDUNG" or bool(verified_biz.get("is_verified_vacancy"))
                        elif search_scope_clean == "potential_only":
                            accept = opp_type == "POTENTIAL_EMPLOYER"
                        else:  # "both" (default)
                            accept = opp_type in ("VERIFIED_AUSBILDUNG", "POTENTIAL_EMPLOYER") or bool(verified_biz.get("is_verified_vacancy"))
                        if not accept:
                            unconfirmed_maps_companies.append(verified_biz)
                            continue

                    if not accept:
                        continue
                    # Stream directly into shared jobs collection progressively
                    with state_lock:
                        if ref and ref not in seen_refs:
                            seen_refs.add(ref)
                            jobs.append(verified_biz)
                            discovered_maps_jobs.append(verified_biz)
                            verified_count += 1
                        elif ref:
                            dup += 1

            search_cache["unconfirmed_maps_companies"] = unconfirmed_maps_companies

            with tracker.lock:
                gm["is_completed"] = True
                gm["resume_status"] = "completed"

            success_stage = (
                f"Google Maps: {verified_count} businesses verified across {gm.get('municipalities_covered', 0)} municipalities"
                if mode_clean == "arbeit"
                else f"Google Maps: {verified_count} matching training companies/positions ({gm.get('municipalities_covered', 0)} municipalities)"
            )
            tracker.finish_portal(
                "google_maps",
                success_stage,
                source_valid=verified_count,
                source_raw=len(discovered_raw),
                discovered_jobs=discovered_maps_jobs,
                cross_duplicates=dup,
            )
        except Exception as exc:
            logger.warning("Google Maps search failed: %s", exc)
            tracker.finish_portal("google_maps", f"Google Maps failed: {exc}", error=exc)

    if "google_maps" in active_keys:
        portal_runners.append(("google_maps", _run_google_maps))

    # Execute all selected portals concurrently, with heartbeats and per-portal timeouts.
    if portal_runners:
        tracker.log(
            "all",
            "info",
            f"Launching {len(portal_runners)} portal workers in parallel: "
            + ", ".join(tracker.portals[k]["name"] for k, _ in portal_runners),
        )
        tracker.emit_progress("all", f"Searching {len(portal_runners)} portals in parallel...", status="running")

        executor = ThreadPoolExecutor(max_workers=len(portal_runners), thread_name_prefix="portal")
        future_map = {executor.submit(fn): key for key, fn in portal_runners}
        pending_futures = set(future_map)
        last_heartbeat = time.time()
        try:
            while pending_futures:
                done, pending_futures = _futures_wait(pending_futures, timeout=1.0)
                for fut in done:
                    try:
                        fut.result()
                    except Exception as exc:  # runners catch their own errors; this is a safety net
                        key = future_map[fut]
                        logger.warning("Portal worker %s crashed: %s", key, exc)
                        tracker.finish_portal(key, f"{key} crashed: {exc}", error=exc)

                if tracker.check_timeouts():
                    pending_futures = {f for f in pending_futures if not tracker.is_abandoned(future_map[f])}

                # Safety net: a worker whose portal already reached a terminal state is no longer awaited.
                pending_futures = {
                    f for f in pending_futures
                    if tracker.portals[future_map[f]]["state"] not in _ScraperMonitoringTracker.TERMINAL_STATES
                }

                now = time.time()
                if pending_futures and now - last_heartbeat >= 2.0:
                    last_heartbeat = now
                    with tracker.lock:
                        running = list(tracker.workers.get("active_names") or [])
                    hb_stage = (
                        f"Running in parallel: {', '.join(running)}"
                        if running
                        else "Finalizing portal results..."
                    )
                    tracker.emit_progress("all", hb_stage, status="heartbeat")
        finally:
            # Never block on abandoned (timed-out) workers.
            executor.shutdown(wait=False)

    # Smart relevance ranking on collected jobs (after all portals have finished)
    if "google_maps" in active_keys:
        try:
            from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier

            with state_lock:
                jobs = GoogleMapsAusbildungVerifier().smart_rank_employers(list(jobs), profession=norm_keyword)
        except Exception as rank_err:
            logger.debug("smart ranking skipped: %s", rank_err)

    with state_lock:
        jobs = list(jobs)

    # Apply shared relevance validation, location filtering, publication date filtering and deduplication
    final_jobs, audit = filter_and_deduplicate_jobs_with_audit(
        jobs,
        keyword=keyword,
        location=location,
        published_since_days=published_since_days,
        mode=mode_clean,
    )
    search_cache["last_search_audit"] = audit
    search_cache["mode"] = mode_clean

    # Store full monitoring dashboard summary in audit and search_cache
    dashboard_summary = {
        "portals": tracker.portals,
        "live_metrics": {
            "scanned": sum(p["scanned"] for p in tracker.portals.values()) or len(jobs),
            "accepted": len(final_jobs),
            "rejected": len(audit.get("exclusions", [])),
            "duplicates": audit.get("exclusions_by_stage", {}).get("duplicate", 0),
            "errors": sum(p["errors"] for p in tracker.portals.values()),
            "execution_time_seconds": round(time.time() - tracker.start_time, 2),
        },
        "google_maps_metrics": tracker.google_maps_metrics,
        "workers": tracker.workers,
        "logs": tracker.all_logs,
        "recent_items": tracker.recent_items,
    }
    audit["dashboard"] = dashboard_summary
    search_cache["last_scraper_dashboard"] = dashboard_summary

    tracker.emit_progress(
        source="all",
        stage=f"Search complete: {len(final_jobs)} matching positions verified (from {len(jobs)} total offers scanned)",
        percent=100,
        found=len(final_jobs),
        raw_found=len(jobs),
        audit=audit,
        status="complete",
    )

    if return_audit:
        return final_jobs, audit
    return final_jobs
@app.route("/search", methods=["POST"])
def search():
    keyword = request.form.get("keyword", "").strip()
    location = request.form.get("location", "").strip()
    source = request.form.get("source", "all").strip().lower()
    mode = request.form.get("mode", "ausbildung").strip().lower()
    radius = request.form.get("radius", "").strip()
    published_since = _normalize_published_since(request.form.get("published_since", "all"))
    search_scope = request.form.get("search_scope", "both").strip().lower()
    auto_categories = request.form.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.form.get("custom_categories", "")

    try:
        fetch_res = _fetch_combined_jobs(
            keyword,
            location,
            source=source,
            mode=mode,
            radius=radius,
            max_jobs=DEFAULT_MAX_JOBS,
            published_since_days=_published_since_to_days(published_since),
            return_audit=True,
            search_scope=search_scope,
            auto_categories=auto_categories,
            custom_categories=custom_categories,
        )
        if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
            jobs, audit = fetch_res
        else:
            jobs = fetch_res
            audit = search_cache.get("last_search_audit") or {}

        search_cache["jobs"] = jobs
        search_cache["keyword"] = keyword
        search_cache["location"] = location
        search_cache["source"] = source
        search_cache["mode"] = mode
        search_cache["radius"] = radius
        search_cache["published_since"] = published_since
        search_cache["last_search_audit"] = audit
        _save_search_cache_to_disk(jobs, keyword, location, published_since)
        session["last_search_meta"] = {
            "keyword": keyword,
            "location": location,
            "source": source,
            "mode": mode,
            "radius": radius,
            "published_since": published_since,
            "total": len(jobs),
        }

        return render_template(
            "results.html",
            jobs=jobs,
            keyword=keyword,
            location=location,
            source=source,
            mode=mode,
            radius=radius,
            published_since=published_since,
            total=len(jobs),
            audit=audit,
        )
    except Exception as exc:
        return render_template("error.html", error=str(exc))


@app.route("/api/search")
def api_search():
    search_run_id = request.args.get("search_run_id", "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    source = request.args.get("source", "all").strip().lower()
    mode = request.args.get("mode", "ausbildung").strip().lower()
    radius = request.args.get("radius", "").strip()
    published_since = _normalize_published_since(request.args.get("published_since", "all"))
    max_jobs = int(request.args.get("max_jobs", DEFAULT_MAX_JOBS))
    search_scope = request.args.get("search_scope", "both").strip().lower()
    auto_categories = request.args.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.args.get("custom_categories", "")

    fetch_res = _fetch_combined_jobs(
        keyword,
        location,
        source=source,
        mode=mode,
        radius=radius,
        max_jobs=max_jobs,
        published_since_days=_published_since_to_days(published_since),
        return_audit=True,
        search_scope=search_scope,
        auto_categories=auto_categories,
        custom_categories=custom_categories,
    )
    if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
        jobs, audit = fetch_res
    else:
        jobs = fetch_res
        audit = search_cache.get("last_search_audit") or {}

    with search_runs_lock:
        search_runs[search_run_id] = {
            "search_run_id": search_run_id,
            "keyword": keyword,
            "location": location,
            "source": source,
            "mode": mode,
            "radius": radius,
            "published_since": published_since,
            "jobs": [dict(j) for j in jobs],
            "total": len(jobs),
            "audit": audit,
            "created_at": datetime.now().isoformat(),
            "auto_job_id": None,
        }
        _save_search_runs_to_disk()

    search_cache["search_run_id"] = search_run_id
    search_cache["jobs"] = jobs
    search_cache["keyword"] = keyword
    search_cache["location"] = location
    search_cache["source"] = source
    search_cache["mode"] = mode
    search_cache["radius"] = radius
    search_cache["published_since"] = published_since
    search_cache["last_search_audit"] = audit
    _save_search_cache_to_disk(jobs, keyword, location, published_since)

    # Save newly discovered results to corresponding Ausbildung dataset when mode is ausbildung
    if mode == "ausbildung" and jobs:
        try:
            _save_auto_extraction_export_records(
                jobs,
                keyword,
                fallback_slug="ausbildung_suche",
            )
        except Exception as save_err:
            logger.warning("Could not automatically save search results to Ausbildung dataset: %s", save_err)

    return jsonify(
        {
            "status": "success",
            "search_run_id": search_run_id,
            "total": len(jobs),
            "source": source,
            "mode": mode,
            "radius": radius,
            "published_since": published_since,
            "search_scope": search_scope,
            "jobs": jobs,
            "audit": audit,
            "profession_intelligence": search_cache.get("profession_intelligence"),
            "geographic_coverage": search_cache.get("geographic_coverage"),
        }
    )


@app.route("/api/search/audit", methods=["GET"])
def api_search_audit():
    """Returns the multi-stage diagnostic and exclusion audit from the most recent search."""
    audit = search_cache.get("last_search_audit") or {}
    return jsonify({
        "success": True,
        "audit": audit,
    })


@app.route("/api/profession/classify", methods=["GET", "POST"])
def api_classify_profession():
    """Classifies a user-provided profession title, returning normalized job title, sector, and employer categories."""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        keyword = data.get("keyword") or request.form.get("keyword") or ""
        location = data.get("location") or request.form.get("location") or ""
    else:
        keyword = request.args.get("keyword", "")
        location = request.args.get("location", "")

    keyword = str(keyword or "").strip()
    if not keyword:
        return jsonify({"status": "error", "message": "Stichwort/Beruf ist erforderlich."}), 400

    try:
        classification = profession_intelligence.classify_profession(keyword)
        geo_coverage = geographic_batching.resolve_targets(location, max_hubs=3) if location is not None else None
        search_queries = profession_intelligence.get_search_queries(keyword, location=location or "")
        return jsonify({
            "status": "success",
            "classification": classification,
            "geographic_coverage": geo_coverage,
            "search_queries": search_queries,
            "input": classification.get("input", keyword),
            "normalized_profession": classification.get("normalized_profession", keyword),
            "sector": classification.get("sector", "Allgemein"),
            "employer_categories": classification.get("employer_categories", []),
        })
    except Exception as exc:
        logger.warning("api_classify_profession error: %s", exc)
        return jsonify({"status": "error", "message": str(exc)}), 500


@app.route("/api/search/stream", methods=["GET"])
def api_search_stream():
    search_run_id = request.args.get("search_run_id", "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    source = request.args.get("source", "all").strip().lower()
    mode = request.args.get("mode", "ausbildung").strip().lower()
    radius = request.args.get("radius", "").strip()
    published_since = _normalize_published_since(request.args.get("published_since", "all"))
    max_jobs = int(request.args.get("max_jobs", DEFAULT_MAX_JOBS))
    search_scope = request.args.get("search_scope", "both").strip().lower()
    auto_categories = request.args.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.args.get("custom_categories", "")
    days = _published_since_to_days(published_since)

    if not keyword:
        return jsonify({"status": "error", "message": "Bitte ein Stichwort eingeben"}), 400

    @stream_with_context
    def generate_events():
        q = queue.Queue()

        def progress_cb(data):
            if isinstance(data, dict):
                data["search_run_id"] = search_run_id
            q.put(("progress", data))

        def worker():
            try:
                fetch_res = _fetch_combined_jobs(
                    keyword=keyword,
                    location=location,
                    source=source,
                    mode=mode,
                    radius=radius,
                    max_jobs=max_jobs,
                    published_since_days=days,
                    progress_callback=progress_cb,
                    return_audit=True,
                    search_scope=search_scope,
                    auto_categories=auto_categories,
                    custom_categories=custom_categories,
                )
                if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
                    jobs, audit = fetch_res
                else:
                    jobs = fetch_res
                    audit = search_cache.get("last_search_audit") or {}

                with search_runs_lock:
                    search_runs[search_run_id] = {
                        "search_run_id": search_run_id,
                        "keyword": keyword,
                        "location": location,
                        "source": source,
                        "mode": mode,
                        "radius": radius,
                        "published_since": published_since,
                        "jobs": [dict(j) for j in jobs],
                        "total": len(jobs),
                        "audit": audit,
                        "created_at": datetime.now().isoformat(),
                        "auto_job_id": None,
                    }
                    _save_search_runs_to_disk()

                search_cache["search_run_id"] = search_run_id
                search_cache["jobs"] = jobs
                search_cache["keyword"] = keyword
                search_cache["location"] = location
                search_cache["source"] = source
                search_cache["mode"] = mode
                search_cache["radius"] = radius
                search_cache["published_since"] = published_since
                search_cache["last_search_audit"] = audit
                _save_search_cache_to_disk(jobs, keyword, location, published_since)

                # Save newly discovered results to corresponding Ausbildung dataset when mode is ausbildung
                if mode == "ausbildung" and jobs:
                    try:
                        _save_auto_extraction_export_records(
                            jobs,
                            keyword,
                            fallback_slug="ausbildung_suche",
                        )
                    except Exception as save_err:
                        logger.warning("Could not automatically save stream search results to Ausbildung dataset: %s", save_err)

                q.put(("complete", {
                    "status": "success",
                    "search_run_id": search_run_id,
                    "total": len(jobs),
                    "source": source,
                    "mode": mode,
                    "radius": radius,
                    "published_since": published_since,
                    "search_scope": search_scope,
                    "jobs": jobs,
                    "audit": audit,
                    "profession_intelligence": search_cache.get("profession_intelligence"),
                    "geographic_coverage": search_cache.get("geographic_coverage"),
                }))
            except Exception as exc:
                logger.exception("Search stream error: %s", exc)
                q.put(("error", {"status": "error", "message": str(exc)}))
            finally:
                q.put(("done", None))

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        yield f"event: start\ndata: {json.dumps({'message': 'Suche gestartet', 'keyword': keyword, 'source': source, 'search_run_id': search_run_id})}\n\n"

        while True:
            try:
                msg_type, payload = q.get(timeout=25.0)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue

            if msg_type == "done":
                break
            elif msg_type == "progress":
                yield f"event: progress\ndata: {json.dumps(payload)}\n\n"
            elif msg_type == "complete":
                yield f"event: complete\ndata: {json.dumps(payload)}\n\n"
            elif msg_type == "error":
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                break

    response = Response(generate_events(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Connection"] = "keep-alive"
    return response


@app.route("/api/ausbildung-de/search", methods=["GET"])
def api_ausbildung_de_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 50))
    scraper = AusbildungDeScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify(
        {
            "success": True,
            "status": "success",
            "source": "ausbildung.de",
            "total": len(jobs),
            "jobs": jobs,
        }
    )


@app.route("/api/azubiyo/search", methods=["GET"])
def api_azubiyo_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 50))
    scraper = AzubiyoScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify(
        {
            "success": True,
            "status": "success",
            "source": "azubiyo.de",
            "total": len(jobs),
            "jobs": jobs,
        }
    )


@app.route("/api/aubi-plus/search", methods=["GET"])
def api_aubi_plus_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 40))
    scraper = AubiPlusScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify(
        {
            "success": True,
            "status": "success",
            "source": "aubi-plus.de",
            "total": len(jobs),
            "jobs": jobs,
        }
    )


@app.route("/api/ihk/search", methods=["GET"])
def api_ihk_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 40))
    scraper = IhkScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify(
        {
            "success": True,
            "status": "success",
            "source": "ihk.de",
            "total": len(jobs),
            "jobs": jobs,
        }
    )


@app.route("/api/inline/auto-jobs/start", methods=["POST"])
@app.route("/api/inline/start-auto-extraction", methods=["POST"])
def api_inline_start_auto_extraction():
    data = request.get_json(silent=True) or {}
    search_run_id = str(data.get("search_run_id") or "").strip()

    # Prevent duplicate extraction tasks for the same search run
    if search_run_id:
        with auto_extraction_jobs_lock:
            for existing_id, existing_job in auto_extraction_jobs.items():
                if existing_job.get("search_run_id") == search_run_id:
                    if existing_job.get("is_running"):
                        logger.info("Extraction task %s already running for search_run_id %s; returning existing task.", existing_id, search_run_id)
                        return jsonify({
                            "success": True,
                            "job_id": existing_id,
                            "search_run_id": search_run_id,
                            "total_jobs": existing_job.get("total_jobs", 0),
                            "message": "Extraction task already active for this search run.",
                        })
                    elif existing_job.get("paused"):
                        logger.info("Extraction task %s is paused for search_run_id %s; returning existing paused task.", existing_id, search_run_id)
                        return jsonify({
                            "success": True,
                            "job_id": existing_id,
                            "search_run_id": search_run_id,
                            "total_jobs": existing_job.get("total_jobs", 0),
                            "message": "Extraction task paused for this search run. Resume it to continue.",
                        })

    raw_jobs = data.get("jobs")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        if search_run_id:
            with search_runs_lock:
                s_run = search_runs.get(search_run_id)
                if s_run and isinstance(s_run.get("jobs"), list):
                    raw_jobs = s_run["jobs"]
        if not isinstance(raw_jobs, list) or not raw_jobs:
            raw_jobs = search_cache.get("jobs")
            if not isinstance(raw_jobs, list) or not raw_jobs:
                cache_disk = _load_search_cache_from_disk()
                raw_jobs = cache_disk.get("jobs") or []
    if not isinstance(raw_jobs, list) or not raw_jobs:
        return jsonify({"success": False, "message": "Keine Stellen für die Extraktion übergeben"}), 400

    jobs = [dict(item) for item in raw_jobs if isinstance(item, dict)]
    if not jobs:
        return jsonify({"success": False, "message": "Keine gültigen Stellen übergeben"}), 400

    keyword = str(data.get("keyword") or "").strip()
    location = str(data.get("location") or "").strip()
    published_since = _normalize_published_since(data.get("published_since", "all"))

    job_id = _create_auto_extraction_job(jobs, keyword, location, published_since, search_run_id=search_run_id)
    effective_run_id = auto_extraction_jobs[job_id].get("search_run_id")

    # Only update search_cache if it matches this search run
    if not search_cache.get("search_run_id") or search_cache.get("search_run_id") == effective_run_id:
        search_cache["search_run_id"] = effective_run_id
        search_cache["jobs"] = jobs
        search_cache["keyword"] = keyword
        search_cache["location"] = location
        search_cache["published_since"] = published_since
        _save_search_cache_to_disk(jobs, keyword, location, published_since)

    thread = threading.Thread(target=_run_auto_extraction_job, args=(job_id,), daemon=True)
    thread.start()

    return jsonify(
        {
            "success": True,
            "job_id": job_id,
            "search_run_id": effective_run_id,
            "total_jobs": len(jobs),
        }
    )


@app.route("/api/inline/auto-jobs/status/<job_id>", methods=["GET"])
def api_inline_auto_job_status(job_id: str):
    from services.captcha_monitor import get_captcha_tracker
    from services.manual_captcha_service import get_manual_captcha_manager
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        total = int(job.get("total_jobs") or 0)
        current = int(job.get("current_index") or 0)
        last_progress_at = str(job.get("last_progress_at") or "")
        stalled = False
        if job.get("is_running") and last_progress_at:
            try:
                stalled = (datetime.now() - datetime.fromisoformat(last_progress_at)).total_seconds() >= 60
            except (TypeError, ValueError):
                stalled = False
        raw_workers = job.get("workers") or {}
        safe_workers = {}
        for wid, wstate in raw_workers.items():
            if isinstance(wstate, dict):
                sw = dict(wstate)
                sw.pop("proxy_url", None)
                safe_workers[wid] = sw
            else:
                safe_workers[wid] = wstate

        payload = {
            "success": True,
            "job": {
                "job_id": job.get("job_id"),
                "search_run_id": str(job.get("search_run_id") or ""),
                "keyword": job.get("keyword", ""),
                "location": job.get("location", ""),
                "published_since": job.get("published_since", "all"),
                "is_running": bool(job.get("is_running")),
                "stop_requested": bool(job.get("stop_requested")),
                "paused": bool(job.get("paused")),
                "current_index": current,
                "total_jobs": total,
                "processed_jobs": current,
                "pending_jobs": max(0, total - current),
                "manual_review_count": len(job.get("manual_review_queue") or []),
                "manual_review_queue": list(job.get("manual_review_queue") or []),
                "emails_found": int(job.get("emails_found") or 0),
                "recruitment_emails": int(job.get("recruitment_emails") or 0),
                "forms_found": int(job.get("forms_found") or 0),
                "external_links": int(job.get("external_links") or 0),
                "fast_path_hits": int(job.get("fast_path_hits") or 0),
                "selenium_fallbacks": int(job.get("selenium_fallbacks") or 0),
                "rate_limited_count": int(job.get("rate_limited_count") or 0),
                "captchas_solved": int(job.get("captchas_solved") or 0),
                "truecaptcha_configured": bool(CAPTCHA_USERID and CAPTCHA_APIKEY),
                "active_challenges": get_manual_captcha_manager().get_challenges_for_job(job_id, active_only=True),
                "captcha_metrics": job.get("captcha_metrics") or get_captcha_tracker(job_id).get_summary(),
                "failed": int(job.get("failed") or 0),
                "avg_time_per_job": float(job.get("avg_time_per_job") or 0.0),
                "estimated_remaining_seconds": 0.0 if stalled else float(job.get("estimated_remaining_seconds") or 0.0),
                "throughput_jobs_per_minute": float(job.get("throughput_jobs_per_minute") or 0.0),
                "stalled": stalled,
                "active_workers": int(job.get("active_workers") or 0),
                "status_label": "Stalled" if stalled else str(job.get("status_label") or ("Running" if job.get("is_running") else ("Paused" if job.get("paused") else "Completed"))),
                "workers": safe_workers,
                "activity_feed": list(job.get("activity_feed") or [])[-35:],
                "last_error": str(job.get("last_error") or ""),
                "percentage": (current / total * 100) if total else 0,
                "updated_at": job.get("updated_at", ""),
                "finished_at": job.get("finished_at", ""),
                "network_summary": job.get("network_summary") or {
                    "capability": "4-Worker Independent Network Routing Supported",
                    "active_mode": "direct_shared",
                    "description": "All workers using direct host connection (no proxies configured in .env; shared IP expected)",
                },
            },
        }
    return jsonify(payload)


@app.route("/api/inline/auto-jobs/pause/<job_id>", methods=["POST"])
def api_inline_pause_auto_job(job_id: str):
    logger.info("[AutoJob %s] Pause requested.", job_id[:8])
    from services.manual_captcha_service import get_manual_captcha_manager
    get_manual_captcha_manager().cancel_all_for_job(job_id)
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404

        if job.get("paused") and not job.get("is_running"):
            return jsonify({"success": True, "message": "Bereits pausiert"})

        job["paused"] = True
        job["is_running"] = False
        job["continue_requested"] = False
        job["status_label"] = "Paused"
        job["updated_at"] = datetime.now().isoformat()

        if "workers" in job and isinstance(job["workers"], dict):
            for w in job["workers"].values():
                if isinstance(w, dict) and w.get("status") in ("working", "waiting"):
                    w["status"] = "paused"
                    w["current_stage"] = "Paused"
                    w["current_job"] = "Paused"
            job["active_workers"] = 0

        _sync_progress_into_job(job_id)
        _save_auto_extraction_jobs_to_disk()

        jobs = job.get("jobs") or []
        curr_idx = int(job.get("current_index") or 0)
        _persist_job_progress(job_id, jobs, curr_idx, job)

    return jsonify({"success": True, "message": "Pausieren angefordert"})


@app.route("/api/inline/auto-jobs/continue/<job_id>", methods=["POST"])
def api_inline_continue_auto_job(job_id: str):
    logger.info("[AutoJob %s] Continue/Resume requested.", job_id[:8])
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404

        # Idempotent: if already actively running, return success
        if job.get("is_running") and not job.get("paused"):
            with auto_extraction_threads_lock:
                existing_thread = auto_extraction_threads.get(job_id)
                if existing_thread and existing_thread.is_alive():
                    return jsonify({"success": True, "message": "Job läuft bereits"})

        total = int(job.get("total_jobs") or 0)
        curr = int(job.get("current_index") or 0)
        jobs = job.get("jobs") or []
        unfinished = [idx for idx, j in enumerate(jobs) if not _is_job_finished(j)]
        if total > 0 and curr >= total and (not jobs or not unfinished):
            return jsonify({"success": False, "message": "Job ist bereits vollständig abgeschlossen"}), 400

        job["is_running"] = True
        job["paused"] = False
        job["stop_requested"] = False
        job["continue_requested"] = True
        job["status_label"] = "Running"
        job["last_error"] = ""
        job["finished_at"] = ""
        job["updated_at"] = datetime.now().isoformat()
        _save_auto_extraction_jobs_to_disk()

    # Wait for previous thread to finish if still shutting down
    with auto_extraction_threads_lock:
        prev_thread = auto_extraction_threads.get(job_id)
        if prev_thread and prev_thread.is_alive():
            logger.info("[AutoJob %s] Waiting for previous thread to exit cleanly before resuming...", job_id[:8])
            prev_thread.join(timeout=5.0)

    t = threading.Thread(target=_run_auto_extraction_job, args=(job_id,), daemon=True)
    with auto_extraction_threads_lock:
        auto_extraction_threads[job_id] = t
    t.start()
    logger.info("[AutoJob %s] Worker thread started for resumption.", job_id[:8])

    return jsonify({"success": True, "message": "Fortsetzen angefordert"})


@app.route("/api/inline/auto-jobs/stop/<job_id>", methods=["POST"])
def api_inline_stop_auto_job(job_id: str):
    from services.manual_captcha_service import get_manual_captcha_manager
    get_manual_captcha_manager().cancel_all_for_job(job_id)
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        job["is_running"] = False
        job["stop_requested"] = True
        job["paused"] = False
        job["continue_requested"] = False
        job["status_label"] = "Stopped"
        job["updated_at"] = datetime.now().isoformat()
        _sync_progress_into_job(job_id)
        _save_auto_extraction_jobs_to_disk()
    with status_lock:
        auto_extraction_status["is_running"] = False
        auto_extraction_status["stop_requested"] = True
        auto_extraction_status["paused"] = False
    return jsonify({"success": True, "message": "Stop der Auto-Extraktion angefordert"})


@app.route("/api/inline/auto-jobs/<job_id>", methods=["DELETE"])
@app.route("/api/inline/auto-jobs/delete/<job_id>", methods=["POST", "DELETE"])
def api_inline_delete_auto_job(job_id: str):
    """Deletes an auto-extraction task from history, memory, and disk."""
    from services.manual_captcha_service import get_manual_captcha_manager
    get_manual_captcha_manager().cancel_all_for_job(job_id)

    deleted = False
    run_id = None
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if job:
            deleted = True
            run_id = str(job.get("search_run_id") or "")
            job["is_running"] = False
            job["stop_requested"] = True
            auto_extraction_jobs.pop(job_id, None)
            _save_auto_extraction_jobs_to_disk()

    # Clean up associated progress file
    try:
        p_file = Path("data") / "progress" / f"auto_extraction_progress_{job_id}.json"
        if p_file.exists():
            p_file.unlink()
    except Exception as exc:
        logger.debug("Failed deleting progress file for %s: %s", job_id, exc)

    # Disassociate from search runs if linked
    if run_id:
        try:
            with search_runs_lock:
                s_run = search_runs.get(run_id)
                if s_run and isinstance(s_run, dict) and s_run.get("auto_job_id") == job_id:
                    s_run["auto_job_id"] = None
                    _save_search_runs_to_disk()
        except Exception:
            pass

    with status_lock:
        if auto_extraction_status.get("job_id") == job_id:
            auto_extraction_status["job_id"] = None
            auto_extraction_status["is_running"] = False
            auto_extraction_status["stop_requested"] = False
            auto_extraction_status["paused"] = False

    if not deleted:
        return jsonify({"success": False, "message": "Aufgabe nicht gefunden"}), 404

    return jsonify({"success": True, "message": "Aufgabe erfolgreich gelöscht", "job_id": job_id})


@app.route("/api/inline/auto-jobs/clear", methods=["POST", "DELETE"])
def api_inline_clear_auto_jobs():
    """Deletes all completed/stopped tasks (or all tasks if requested)."""
    from services.manual_captcha_service import get_manual_captcha_manager
    include_running = request.args.get("all", "false").lower() in ("1", "true", "yes")
    data = request.get_json(silent=True) or {}
    if data.get("all"):
        include_running = True

    deleted_count = 0
    deleted_ids = []
    with auto_extraction_jobs_lock:
        to_delete = []
        for jid, job in list(auto_extraction_jobs.items()):
            if not isinstance(job, dict):
                to_delete.append(jid)
                continue
            if include_running or not job.get("is_running"):
                to_delete.append(jid)

        for jid in to_delete:
            get_manual_captcha_manager().cancel_all_for_job(jid)
            job = auto_extraction_jobs.pop(jid, None)
            if job and job.get("is_running"):
                job["stop_requested"] = True
                job["is_running"] = False
            try:
                p_file = Path("data") / "progress" / f"auto_extraction_progress_{jid}.json"
                if p_file.exists():
                    p_file.unlink()
            except Exception:
                pass
            deleted_count += 1
            deleted_ids.append(jid)

        _save_auto_extraction_jobs_to_disk()

    with status_lock:
        if auto_extraction_status.get("job_id") in deleted_ids:
            auto_extraction_status["job_id"] = None
            auto_extraction_status["is_running"] = False

    return jsonify({"success": True, "message": f"{deleted_count} Aufgaben gelöscht", "deleted_count": deleted_count})


@app.route("/api/inline/auto-jobs/download/<job_id>", methods=["GET"])
def api_inline_download_auto_job(job_id: str):
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        _sync_progress_into_job(job_id)
        jobs = list(job.get("jobs") or [])
        keyword = str(job.get("keyword") or "")

    filter_mode = request.args.get("filter", "all")
    prepared_jobs = _prepare_download_jobs(jobs, filter_mode=filter_mode)
    if not prepared_jobs:
        prepared_jobs = [normalize_job_opportunity_row(j) for j in jobs if isinstance(j, dict)]
    if not prepared_jobs:
        return jsonify({"success": False, "message": "Keine Stellenangebote verfügbar"}), 400

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = _sanitize_export_slug(keyword, fallback=f"auto_{job_id[:8]}")
    AUTO_EXTRACTION_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    file_path = AUTO_EXTRACTION_EXPORT_DIR / f"{timestamp}_{slug}_{job_id[:8]}.xlsx"
    df = _build_excel_export_dataframe(prepared_jobs)
    df.to_excel(file_path, index=False)
    return send_file(file_path, as_attachment=True, download_name=file_path.name)


@app.route("/api/inline/auto-jobs/history", methods=["GET"])
@app.route("/api/inline/auto-jobs/tasks", methods=["GET"])
def api_inline_auto_jobs_history():
    search_run_id = request.args.get("search_run_id", "").strip()
    with auto_extraction_jobs_lock:
        tasks = []
        for jid, job in auto_extraction_jobs.items():
            if not isinstance(job, dict):
                continue
            if search_run_id and job.get("search_run_id") != search_run_id:
                continue
            _sync_progress_into_job(jid)
            tasks.append({
                "job_id": jid,
                "search_run_id": str(job.get("search_run_id") or ""),
                "keyword": str(job.get("keyword") or ""),
                "location": str(job.get("location") or ""),
                "published_since": str(job.get("published_since") or "all"),
                "total_jobs": int(job.get("total_jobs") or 0),
                "processed_jobs": int(job.get("current_index") or 0),
                "emails_found": int(job.get("emails_found") or 0),
                "recruitment_emails": int(job.get("recruitment_emails") or 0),
                "forms_found": int(job.get("forms_found") or 0),
                "is_running": bool(job.get("is_running")),
                "paused": bool(job.get("paused")),
                "stop_requested": bool(job.get("stop_requested")),
                "status_label": str(job.get("status_label") or ("Running" if job.get("is_running") else ("Paused" if job.get("paused") else "Completed"))),
                "created_at": str(job.get("created_at") or ""),
                "updated_at": str(job.get("updated_at") or ""),
                "finished_at": str(job.get("finished_at") or ""),
            })
        tasks.sort(key=lambda t: t.get("updated_at") or t.get("created_at") or "", reverse=True)
    return jsonify({"success": True, "tasks": tasks, "total": len(tasks)})


@app.route("/api/inline/auto-jobs/active", methods=["GET"])
def api_inline_active_auto_job():
    search_run_id = request.args.get("search_run_id", "").strip()
    with auto_extraction_jobs_lock:
        running_jobs = []
        idle_jobs = []
        for jid, job in auto_extraction_jobs.items():
            if isinstance(job, dict):
                if search_run_id and job.get("search_run_id") != search_run_id:
                    continue
                t = str(job.get("updated_at") or job.get("created_at") or "")
                run_id = str(job.get("search_run_id") or "")
                if job.get("is_running"):
                    running_jobs.append((t, jid, run_id))
                else:
                    idle_jobs.append((t, jid, run_id))
        if running_jobs:
            running_jobs.sort(reverse=True)
            return jsonify({
                "success": True,
                "has_active": True,
                "job_id": running_jobs[0][1],
                "search_run_id": running_jobs[0][2],
                "status": "running"
            })
        if idle_jobs:
            idle_jobs.sort(reverse=True)
            return jsonify({
                "success": True,
                "has_active": True,
                "job_id": idle_jobs[0][1],
                "search_run_id": idle_jobs[0][2],
                "status": "idle"
            })
    return jsonify({"success": True, "has_active": False, "job_id": None, "search_run_id": None, "status": "none"})


@app.route("/api/inline/auto-jobs/challenges/<job_id>", methods=["GET"])
def api_inline_auto_job_challenges(job_id: str):
    from services.manual_captcha_service import get_manual_captcha_manager
    active_only = request.args.get("active", "false").lower() in ("1", "true", "yes")
    challenges = get_manual_captcha_manager().get_challenges_for_job(job_id, active_only=active_only)
    return jsonify({"success": True, "challenges": challenges, "count": len(challenges)})


@app.route("/api/inline/auto-jobs/challenges/solve", methods=["POST"])
def api_inline_auto_job_solve_challenge():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    solution = str(data.get("solution_text") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400
    if not solution:
        return jsonify({"success": False, "message": "Bitte geben Sie den CAPTCHA-Code ein."}), 400

    success, msg = get_manual_captcha_manager().submit_solution(ch_id, solution)
    ch = get_manual_captcha_manager().get_challenge(ch_id)
    return jsonify({
        "success": success,
        "message": msg,
        "challenge": ch.to_dict() if ch else None,
        "can_retry": ch.to_dict()["can_retry"] if ch else False,
    })


@app.route("/api/inline/auto-jobs/challenges/solve-truecaptcha", methods=["POST"])
def api_inline_auto_job_solve_with_truecaptcha():
    """Recognize an image challenge and return its code for the normal submit flow."""
    from scraper.true_captcha_solver import TrueCaptchaSolver
    from services.manual_captcha_service import get_manual_captcha_manager

    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400
    if not CAPTCHA_USERID or not CAPTCHA_APIKEY:
        return jsonify({
            "success": False,
            "message": "TrueCaptcha ist nicht konfiguriert. Bitte TRUECAPTCHA_USERID und TRUECAPTCHA_APIKEY setzen.",
        }), 503

    manager = get_manual_captcha_manager()
    ch = manager.get_challenge(ch_id)
    if not ch:
        return jsonify({"success": False, "message": "Challenge nicht gefunden."}), 404
    if ch.challenge_type != "image_text" or not ch.image_valid or not ch.captcha_image_base64:
        return jsonify({
            "success": False,
            "message": ch.image_error or "Diese Sicherheitsprüfung kann nicht mit TrueCaptcha gelöst werden.",
        }), 400
    if ch.is_expired():
        return jsonify({"success": False, "message": "Challenge ist abgelaufen. Bitte das Bild neu laden."}), 410

    solver = TrueCaptchaSolver(
        userid=CAPTCHA_USERID,
        apikey=CAPTCHA_APIKEY,
        worker_id=ch.worker_id,
        job_id=ch.job_id,
    )
    solution = solver.solve_captcha(ch.captcha_image_base64, context={
        "job_id": ch.job_id,
        "worker_id": ch.worker_id,
        "domain": ch.platform,
        "correlation_id": ch.challenge_id,
    })
    if not solution:
        return jsonify({
            "success": False,
            "message": "TrueCaptcha konnte keinen Code erkennen. Manuelle Eingabe ist weiterhin möglich.",
        }), 502

    ch.recognized_code = solution
    return jsonify({
        "success": True,
        "solution": solution,
        "provider": "TrueCaptcha",
    })


@app.route("/api/inline/auto-jobs/challenges/verify-interactive", methods=["POST"])
def api_inline_auto_job_verify_interactive():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    success, msg = get_manual_captcha_manager().verify_interactive(ch_id)
    ch = get_manual_captcha_manager().get_challenge(ch_id)
    return jsonify({
        "success": success,
        "message": msg,
        "challenge": ch.to_dict() if ch else None,
        "can_retry": ch.to_dict()["can_retry"] if ch else False,
    })


@app.route("/api/inline/auto-jobs/challenges/skip", methods=["POST"])
def api_inline_auto_job_skip_challenge():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    ok = get_manual_captcha_manager().skip_or_mark_manual(ch_id, reason="Manuell übersprungen")
    return jsonify({"success": ok, "message": "Prüfung übersprungen und als Manuell markiert."})


@app.route("/api/inline/auto-jobs/challenges/open-browser", methods=["POST"])
def api_inline_auto_job_open_browser_challenge():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    ok, url_or_err = get_manual_captcha_manager().open_in_system_browser(ch_id)
    return jsonify({"success": ok, "url": url_or_err if ok else "", "error": "" if ok else url_or_err})


@app.route("/api/inline/auto-jobs/challenges/refresh-image", methods=["POST"])
def api_inline_auto_job_refresh_challenge_image():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    ok, img_or_err = get_manual_captcha_manager().refresh_challenge_image(ch_id)
    return jsonify({
        "success": ok,
        "captcha_image_base64": img_or_err if ok else "",
        "message": "" if ok else img_or_err,
    })


@app.route("/api/search/runs/<search_run_id>", methods=["GET"])
def api_get_search_run(search_run_id: str):
    with search_runs_lock:
        s_run = search_runs.get(search_run_id)
        if not s_run:
            return jsonify({"success": False, "message": "Suchlauf nicht gefunden"}), 404
        return jsonify({
            "success": True,
            "search_run": {
                "search_run_id": s_run.get("search_run_id"),
                "keyword": s_run.get("keyword"),
                "location": s_run.get("location"),
                "total": s_run.get("total"),
                "jobs": s_run.get("jobs", []),
                "auto_job_id": s_run.get("auto_job_id"),
                "created_at": s_run.get("created_at"),
            }
        })


@app.route("/api/inline/auto-jobs/jobs/<job_id>", methods=["GET"])
def api_inline_get_auto_job_jobs(job_id: str):
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        _sync_progress_into_job(job_id)
        jobs = list(job.get("jobs") or [])
    prepared = [normalize_job_opportunity_row(j) for j in jobs if isinstance(j, dict)]
    return jsonify({"success": True, "jobs": prepared, "total": len(prepared)})


@app.route("/api/inline/auto-jobs/use-for-anschreiben/<job_id>", methods=["POST"])
def api_inline_use_auto_job_for_anschreiben(job_id: str):
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        jobs = list(job.get("jobs") or [])

    prepared_jobs = _prepare_download_jobs(jobs)
    if not prepared_jobs:
        prepared_jobs = [normalize_job_opportunity_row(j) for j in jobs if isinstance(j, dict)]
    if not prepared_jobs:
        return jsonify({"success": False, "message": "Keine gesammelten Stellen mit E-Mail oder Bewerbungsformular gefunden"}), 400

    with status_lock:
        auto_extraction_status["jobs"] = prepared_jobs
        auto_extraction_status["total_jobs"] = len(prepared_jobs)
        auto_extraction_status["current_index"] = len(prepared_jobs)
        auto_extraction_status["emails_found"] = len(prepared_jobs)
        auto_extraction_status["is_running"] = False
        auto_extraction_status["paused"] = False
        auto_extraction_status["stop_requested"] = False
        auto_extraction_status["continue_requested"] = False
        auto_extraction_status["last_error"] = ""

    return jsonify({"success": True, "redirect_url": "/create-anschreibens?autoload=auto"})


@app.route("/api/health", methods=["GET"])
def pdf_health_check():
    return jsonify({"status": "healthy", "timestamp": datetime.now().isoformat()})


@app.route("/api/upload-excel", methods=["POST"])
def pdf_upload_excel():
    try:
        ExcelService, _, _ = _load_pdf_backend_services()

        if "file" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        file = request.files["file"]
        if file.filename == "":
            return jsonify({"error": "No file selected"}), 400

        if not file.filename.lower().endswith((".xlsx", ".xls", ".csv")):
            return jsonify({"error": "File must be one of: .xlsx, .xls, .csv"}), 400

        session_id = str(uuid.uuid4())
        filename = secure_filename(f"{session_id}_{file.filename}")
        filepath = PDF_GENERATOR_UPLOAD_DIR / filename
        file.save(str(filepath))

        excel_service = ExcelService()
        parsed = excel_service.parse_excel(str(filepath))

        _pdf_sessions[session_id] = {
            "excel_data": parsed,
            "filepath": str(filepath),
            "columns": parsed["columns"],
            "rows": parsed["rows"],
            "template": "",
            "templates": [""],
            "active_template_index": 0,
            "filename_format": "{{Unternehmen}}",
            "design_pdf_path": None,
            "layout_options": dict(PDF_LAYOUT_DEFAULTS),
        }

        return jsonify(
            {
                "success": True,
                "session_id": session_id,
                "columns": parsed["columns"],
                "row_count": len(parsed["rows"]),
                "preview": parsed["rows"][:3],
                "templates": [""],
                "active_template_index": 0,
                "filename_format": "{{Unternehmen}}",
                "layout_options": dict(PDF_LAYOUT_DEFAULTS),
            }
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/load-collected-jobs", methods=["POST"])
def pdf_load_collected_jobs():
    try:
        data = request.get_json(silent=True) or {}
        payload, status_code = _build_pdf_autoload_session_payload(data.get("source", "latest"))
        return jsonify(payload), status_code
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/save-template", methods=["POST"])
def pdf_save_template():
    try:
        _, _, TemplateService = _load_pdf_backend_services()
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        raw_templates = data.get("templates")
        if isinstance(raw_templates, list):
            templates = [str(item or "") for item in raw_templates]
        else:
            templates = [str(data.get("template", "") or "")]
        if not templates:
            templates = [""]
        active_template_index = int(data.get("active_template_index", 0) or 0)
        active_template_index = max(0, min(active_template_index, len(templates) - 1))

        if session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        _pdf_sessions[session_id]["template"] = templates[active_template_index]
        _pdf_sessions[session_id]["templates"] = templates
        _pdf_sessions[session_id]["active_template_index"] = active_template_index
        _persist_linked_campaign_anschreiben(str(session_id))

        template_service = TemplateService()
        missing_placeholders = sorted(
            {
                placeholder
                for template in templates
                for placeholder in template_service.validate_placeholders(
                    template, _pdf_sessions[session_id]["columns"]
                )
            }
        )

        return jsonify(
            {
                "success": True,
                "message": "Template saved successfully",
                "missing_placeholders": missing_placeholders,
                "template_count": len(templates),
                "active_template_index": active_template_index,
            }
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/upload-design-pdf", methods=["POST"])
def pdf_upload_design_pdf():
    try:
        if "file" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        session_id = request.form.get("session_id")
        if not session_id or session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        file = request.files["file"]
        if file.filename == "":
            return jsonify({"error": "No file selected"}), 400

        if not file.filename.lower().endswith(".pdf"):
            return jsonify({"error": "File must be PDF format (.pdf)"}), 400

        old_path = _pdf_sessions[session_id].get("design_pdf_path")
        if old_path and os.path.exists(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass

        filename = secure_filename(f"{session_id}_design.pdf")
        filepath = PDF_GENERATOR_UPLOAD_DIR / filename
        file.save(str(filepath))

        _pdf_sessions[session_id]["design_pdf_path"] = str(filepath)
        _persist_linked_campaign_anschreiben(str(session_id))
        return jsonify({"success": True, "filename": filepath.name})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/pdf-background-templates", methods=["GET"])
def pdf_list_background_templates():
    try:
        from pdf_generator.services.background_templates import BACKGROUND_TEMPLATES, ensure_templates_generated
        ensure_templates_generated()
        return jsonify({"success": True, "templates": BACKGROUND_TEMPLATES})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/pdf-background-templates/<template_id>/pdf", methods=["GET"])
def pdf_get_background_template_pdf(template_id):
    try:
        from pdf_generator.services.background_templates import get_template_pdf_path
        path = get_template_pdf_path(template_id)
        if not path or not path.exists():
            return jsonify({"error": "Template not found"}), 404
        return send_file(str(path), mimetype="application/pdf", as_attachment=False, download_name=f"{template_id}.pdf")
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/set-background-template", methods=["POST"])
def pdf_set_background_template():
    try:
        import shutil
        from pdf_generator.services.background_templates import get_template_by_id, get_template_pdf_path
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        template_id = str(data.get("template_id") or "").strip()

        if not session_id or session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        old_path = _pdf_sessions[session_id].get("design_pdf_path")
        if old_path and os.path.exists(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass

        if not template_id or template_id in ("none", "null", "clear"):
            _pdf_sessions[session_id]["design_pdf_path"] = ""
            _persist_linked_campaign_anschreiben(str(session_id))
            return jsonify({"success": True, "cleared": True, "filename": ""})

        meta = get_template_by_id(template_id)
        source_path = get_template_pdf_path(template_id)
        if not meta or not source_path or not source_path.exists():
            return jsonify({"error": f"Template '{template_id}' not found"}), 404

        filename = secure_filename(f"{session_id}_design.pdf")
        target_path = PDF_GENERATOR_UPLOAD_DIR / filename
        shutil.copyfile(str(source_path), str(target_path))

        _pdf_sessions[session_id]["design_pdf_path"] = str(target_path)
        _persist_linked_campaign_anschreiben(str(session_id))

        return jsonify({
            "success": True,
            "filename": f"Vorlage: {meta['name']}",
            "template": meta,
            "recommendedMargins": meta.get("recommendedMargins")
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/preview-pdf", methods=["POST"])
def pdf_preview_pdf():
    try:
        _, PDFService, TemplateService = _load_pdf_backend_services()
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        row_index = int(data.get("row_index", 0))
        layout_options = data.get("layout_options") or {}

        if session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        session_data = _pdf_sessions[session_id]
        templates = [
            str(template or "")
            for template in (session_data.get("templates") or [session_data.get("template", "")])
        ]
        non_empty_templates = [template for template in templates if template.strip()]
        if not non_empty_templates:
            return jsonify({"error": "No template saved"}), 400

        rows = session_data["rows"]
        if row_index < 0 or row_index >= len(rows):
            return jsonify({"error": "row_index out of range"}), 400

        # Synchronize updated vacancy and candidate row data if passed directly in preview request
        incoming_row = data.get("row_data")
        if incoming_row and isinstance(incoming_row, dict):
            rows[row_index].update(incoming_row)
        for key in ["company", "Unternehmen", "Firma", "position", "Position", "city", "Ort", "contact_person", "Ansprechpartner"]:
            if data.get(key):
                rows[row_index][key] = str(data[key]).strip()

        row_data = rows[row_index]
        active_template_index = int(session_data.get("active_template_index", 0) or 0)
        if 0 <= active_template_index < len(templates) and templates[active_template_index].strip():
            preview_template = templates[active_template_index]
        else:
            preview_template = non_empty_templates[0]

        template_service = TemplateService()
        filled_content = template_service.replace_placeholders(
            preview_template, row_data, session_data["columns"]
        )
        if not _has_meaningful_text(filled_content):
            return jsonify({"error": "Generated anschreiben content is empty for this row."}), 400

        pdf_service = PDFService()
        company_raw = _extract_company_from_row(row_data)
        if not company_raw:
            return jsonify({"error": "Missing company name in this row. PDF was not created."}), 400
        company_name = _sanitize_pdf_name(company_raw, f"firma_{row_index + 1}")
        pdf_filename = f"preview_{company_name}.pdf"
        pdf_path = PDF_GENERATOR_TEMP_DIR / pdf_filename

        pdf_service.create_pdf(
            content=filled_content,
            output_path=str(pdf_path),
            metadata={"title": f"Bewerbung - {company_name}", "author": "PDF Generator"},
            design_pdf_path=session_data.get("design_pdf_path"),
            layout_options=layout_options,
        )

        return send_file(
            str(pdf_path),
            as_attachment=False,
            download_name=pdf_filename,
            mimetype="application/pdf",
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/create-anschreibens/sync-session-row", methods=["POST"])
def api_create_anschreibens_sync_session_row():
    """
    Synchronizes frontend vacancy and candidate inputs into the active PDF session row.
    Ensures that company, position, city, contact person, and candidate fields are
    immediately reflected in ReportLab rendering and TemplateService substitution.
    """
    try:
        data = request.get_json(silent=True) or {}
        session_id = str(data.get("session_id") or "").strip()
        row_index = int(data.get("row_index", 0))
        row_data = data.get("row_data") or {}

        if not session_id or session_id not in _pdf_sessions:
            return jsonify({"success": False, "error": "PDF session not found"}), 404

        session = _pdf_sessions[session_id]
        rows = session.setdefault("rows", [])
        if row_index < 0:
            return jsonify({"success": False, "error": "Invalid row_index"}), 400

        while len(rows) <= row_index:
            rows.append({})

        comp = str(data.get("company") or row_data.get("company") or row_data.get("Unternehmen") or "").strip()
        pos = str(data.get("position") or row_data.get("position") or row_data.get("Position") or "").strip()
        city = str(data.get("city") or row_data.get("city") or row_data.get("Ort") or "").strip()
        contact = str(data.get("contact_person") or row_data.get("contact_person") or row_data.get("Ansprechpartner") or "").strip()

        target_row = rows[row_index]
        if comp:
            target_row["company"] = comp
            target_row["Unternehmen"] = comp
            target_row["Firma"] = comp
            target_row["arbeitgeber"] = comp
        if pos:
            target_row["position"] = pos
            target_row["Position"] = pos
            target_row["title"] = pos
            target_row["job_title"] = pos
            target_row["stelle"] = pos
        if city:
            target_row["city"] = city
            target_row["Ort"] = city
            target_row["location"] = city
            target_row["standort"] = city
        if contact:
            target_row["contact_person"] = contact
            target_row["Ansprechpartner"] = contact
            target_row["ansprechpartner"] = contact

        for k, v in row_data.items():
            target_row[k] = v

        cols = session.setdefault("columns", [])
        for k in target_row.keys():
            if k not in cols:
                cols.append(k)

        return jsonify({
            "success": True,
            "session_id": session_id,
            "row_index": row_index,
            "updated_row": target_row
        })
    except Exception as exc:
        logger.error("api_sync_session_row error: %s", exc)
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/generate-pdfs", methods=["POST"])
def pdf_generate_pdfs():
    try:
        _, PDFService, TemplateService = _load_pdf_backend_services()
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        layout_options = data.get("layout_options") or {}

        if session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        session_data = _pdf_sessions[session_id]
        session_data["layout_options"] = _normalize_pdf_layout_options(layout_options)
        templates = [
            str(template or "")
            for template in (session_data.get("templates") or [session_data.get("template", "")])
        ]
        available_templates = [
            (index, template)
            for index, template in enumerate(templates)
            if template.strip()
        ]
        if not available_templates:
            return jsonify({"error": "No template saved"}), 400

        output_dir_name = f"pdfs_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{session_id[:8]}"
        output_dir = PDF_GENERATOR_OUTPUT_DIR / output_dir_name
        output_dir.mkdir(parents=True, exist_ok=True)

        template_service = TemplateService()
        pdf_service = PDFService()

        generated_files = []
        generated_records = []
        used_names = set()
        generation_errors = []

        for idx, row_data in enumerate(session_data["rows"]):
            try:
                chosen_template_index, chosen_template = random.choice(available_templates)
                filled_content = template_service.replace_placeholders(
                    chosen_template, row_data, session_data["columns"]
                )
                if not _has_meaningful_text(filled_content):
                    generation_errors.append(
                        f"Zeile {idx + 1}: Anschreiben-Inhalt ist leer nach Platzhalter-Ersatz."
                    )
                    continue

                company_raw = _extract_company_from_row(row_data)
                if not company_raw:
                    generation_errors.append(
                        f"Zeile {idx + 1}: Firmenname fehlt. PDF wurde nicht erstellt."
                    )
                    continue

                base_name = _sanitize_pdf_name(company_raw, f"firma_{idx + 1}")
                filename = f"{base_name}.pdf"
                duplicate_counter = 2
                while filename in used_names:
                    filename = f"{base_name}_{duplicate_counter}.pdf"
                    duplicate_counter += 1
                used_names.add(filename)

                pdf_path = output_dir / filename
                pdf_service.create_pdf(
                    content=filled_content,
                    output_path=str(pdf_path),
                    metadata={
                        "title": f"Bewerbung - {base_name}",
                        "author": "PDF Generator",
                        "subject": "Bewerbung",
                    },
                    design_pdf_path=session_data.get("design_pdf_path"),
                    layout_options=session_data.get("layout_options") or {},
                )
                if not pdf_path.exists() or pdf_path.stat().st_size <= 0:
                    generation_errors.append(
                        f"Zeile {idx + 1} ({company_raw}): PDF-Datei wurde nicht korrekt erstellt."
                    )
                    continue
                generated_files.append(str(pdf_path))

                # Sync generated document to candidate dossier & autofill
                target_client_id = session_data.get("client_id") or data.get("client_id")
                if target_client_id:
                    try:
                        from services.client_manager import client_manager
                        with open(pdf_path, "rb") as pf:
                            client_manager.save_document(target_client_id, pf.read(), f"Anschreiben_{filename}")
                    except Exception as sync_exc:
                        logger.warning("Could not sync generated PDF to client %s: %s", target_client_id, sync_exc)

                generated_records.append(
                    {
                        "row_index": idx,
                        "pdf_path": str(pdf_path),
                        "filename": filename,
                        "recipient": _extract_email_from_row(row_data),
                        "company": company_raw,
                        "template_index": chosen_template_index,
                        "template_label": f"Variante {chosen_template_index + 1}",
                        "context": dict(row_data),
                    }
                )
            except Exception as row_exc:
                logger.error("Error generating PDF for row %s: %s", idx, row_exc)
                generation_errors.append(f"Zeile {idx + 1}: {row_exc}")

        if not generated_files:
            error_text = "No PDFs were generated"
            if generation_errors:
                error_text = f"{error_text}. {generation_errors[0]}"
            return jsonify({"error": error_text}), 500

        session_data["last_generated_output_dir"] = str(output_dir)
        session_data["generated_records"] = generated_records
        _persist_linked_campaign_anschreiben(str(session_id))

        updated_campaign_id = ""
        campaign_id = str(session_data.get("editor_campaign_id") or "").strip()
        if campaign_id:
            campaign = _get_saved_email_campaign(campaign_id)
            if not campaign:
                return jsonify({"error": "Linked campaign not found"}), 404

            campaign_rows = list(campaign.get("rows") or [])
            row_index_map = list(session_data.get("campaign_row_indices") or [])
            for item in generated_records:
                try:
                    editor_row_index = int(item.get("row_index"))
                except (TypeError, ValueError):
                    continue
                if editor_row_index < 0 or editor_row_index >= len(row_index_map):
                    continue

                campaign_row_index = int(row_index_map[editor_row_index])
                if campaign_row_index < 0 or campaign_row_index >= len(campaign_rows):
                    continue

                campaign_row = campaign_rows[campaign_row_index]
                if not isinstance(campaign_row, dict):
                    campaign_row = {}
                    campaign_rows[campaign_row_index] = campaign_row

                campaign_row["pdf_path"] = str(item.get("pdf_path") or "")
                campaign_row["filename"] = str(item.get("filename") or "")
                if item.get("company"):
                    campaign_row["company"] = str(item.get("company") or "")
                if isinstance(item.get("context"), dict):
                    campaign_row["context"] = dict(item.get("context") or {})

            campaign["rows"] = campaign_rows
            campaign["anschreiben"] = _build_campaign_anschreiben_from_session(
                session_data, campaign_id=campaign_id
            )
            campaign["updated_at"] = datetime.now().isoformat()
            _update_saved_email_campaign(campaign)
            updated_campaign_id = campaign_id

        return jsonify(
            {
                "success": True,
                "message": "PDFs generated in data/pdf_generator",
                "output_folder": str(output_dir),
                "count": len(generated_files),
                "transfer_ready": sum(
                    1
                    for item in generated_records
                    if _is_valid_email(item.get("recipient"))
                    and item.get("pdf_path")
                    and os.path.exists(item.get("pdf_path"))
                ),
                "skipped": len(generation_errors),
                "errors": generation_errors[:20],
                "updated_campaign_id": updated_campaign_id,
            }
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/prepare-email-transfer", methods=["POST"])
def prepare_email_transfer():
    try:
        data = request.get_json(silent=True) or {}
        session_id = str(data.get("session_id") or "").strip()

        if session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        session_data = _pdf_sessions[session_id]
        generated_records = list(session_data.get("generated_records") or [])
        if not generated_records:
            return jsonify({"error": "No generated PDFs found. Generate PDFs first."}), 400

        application_summary = dict(session_data.get("application_summary") or {})
        application_data = dict(session_data.get("application_data") or {})

        transfer_rows = []
        skipped = 0
        for item in generated_records:
            recipient = _normalize_email(item.get("recipient"))
            pdf_path = str(item.get("pdf_path") or "").strip()
            if (
                not _is_valid_email(recipient)
                or not pdf_path
                or not os.path.exists(pdf_path)
                or os.path.getsize(pdf_path) <= 0
            ):
                skipped += 1
                continue

            context = dict(item.get("context") or {})
            company_name = str(
                item.get("company")
                or _extract_company_from_row(context)
                or ""
            ).strip()
            if not company_name:
                skipped += 1
                continue

            filename = str(item.get("filename") or "").strip()
            if not filename:
                filename = f"{_sanitize_pdf_name(company_name, f'firma_{len(transfer_rows) + 1}')}.pdf"
            elif not filename.lower().endswith(".pdf"):
                filename = f"{filename}.pdf"

            context.setdefault("email", recipient)
            context.setdefault("company", company_name)
            context.setdefault("Unternehmen", company_name)
            context.setdefault("Firma", company_name)

            transfer_rows.append(
                {
                    "recipient": recipient,
                    "company": company_name,
                    "pdf_path": pdf_path,
                    "filename": filename or Path(pdf_path).name,
                    "context": context,
                }
            )

        if not transfer_rows:
            return jsonify({"error": "No transferable rows with valid email and PDF."}), 400

        transfer_id = str(uuid.uuid4())
        job_title = str(
            application_summary.get("bereich")
            or application_summary.get("job_title")
            or application_data.get("bereich")
            or application_data.get("job_title")
            or session_data.get("job_title")
            or session_data.get("title")
            or ""
        ).strip()
        company_placeholder = str(
            application_summary.get("company")
            or application_summary.get("firma")
            or application_summary.get("organisation")
            or application_data.get("company")
            or application_data.get("firma")
            or application_data.get("organisation")
            or ""
        ).strip()
        full_name = _pick_best_first_value(
            {
                **application_data,
                **application_summary,
                "fullName": application_summary.get("full_name", ""),
                "full_name": application_summary.get("full_name", ""),
                "name": application_summary.get("full_name", ""),
            },
            ["fullName", "full_name", "name"],
        )
        sender_email = _pick_best_first_value(
            {
                **application_data,
                **application_summary,
                "email": application_summary.get("email", ""),
                "sender_email": application_summary.get("sender_email", ""),
                "gmail": application_summary.get("email", ""),
            },
            ["email", "sender_email", "gmail"],
        )
        anschreiben_text = "\n\n".join(
            str(template or "").strip()
            for template in (session_data.get("templates") or [session_data.get("template") or ""])
            if str(template or "").strip()
        )
        generated_templates = _build_email_templates_from_anschreiben(
            anschreiben_text,
            job_title=job_title,
            company=company_placeholder or "{{company}}",
        )
        anschreiben_snapshot = {
            "templates": list(session_data.get("templates") or [session_data.get("template") or ""]),
            "active_template_index": int(session_data.get("active_template_index") or 0),
            "layout_options": _normalize_pdf_layout_options(
                session_data.get("layout_options") or {}
            ),
            "filename_format": str(session_data.get("filename_format") or "{{Unternehmen}}"),
            "design_pdf": _read_binary_file_as_base64(session_data.get("design_pdf_path") or ""),
        }

        save_email_transfer_session(
            transfer_id,
            {
                "source_pdf_session_id": session_id,
                "rows": transfer_rows,
                "created_at": datetime.now().isoformat(),
                "anschreiben_snapshot": anschreiben_snapshot,
                "full_name": full_name,
                "sender_email": sender_email,
                "email_subject_template": generated_templates["subject"],
                "email_body_template": generated_templates["body"],
                "job_title": job_title,
                "company": company_placeholder,
                "application_summary": application_summary,
                "application_data": application_data,
            },
        )

        return jsonify(
            {
                "success": True,
                "transfer_id": transfer_id,
                "rows": len(transfer_rows),
                "skipped": skipped,
                "redirect_url": f"/send-emails?transfer={transfer_id}",
            }
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/update-filename-format", methods=["POST"])
def pdf_update_filename_format():
    try:
        data = request.get_json(silent=True) or {}
        session_id = data.get("session_id")
        filename_format = data.get("filename_format", "{{Unternehmen}}")

        if session_id not in _pdf_sessions:
            return jsonify({"error": "Session not found"}), 404

        _pdf_sessions[session_id]["filename_format"] = filename_format
        _persist_linked_campaign_anschreiben(str(session_id))
        return jsonify({"success": True, "message": "Filename format updated"})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/clear-session/<session_id>", methods=["DELETE"])
def pdf_clear_session(session_id):
    try:
        if session_id in _pdf_sessions:
            filepath = _pdf_sessions[session_id].get("filepath")
            if filepath and os.path.exists(filepath):
                os.remove(filepath)

            design_pdf_path = _pdf_sessions[session_id].get("design_pdf_path")
            if design_pdf_path and os.path.exists(design_pdf_path):
                os.remove(design_pdf_path)

            del _pdf_sessions[session_id]
        return jsonify({"success": True, "message": "Session cleared"})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/extract_emails", methods=["POST"])
def start_email_extraction():
    with status_lock:
        if extraction_status["is_running"]:
            return redirect(url_for("extraction_progress"))

    jobs = _get_jobs_for_extraction()
    if not jobs:
            return jsonify({"error": "Keine Stellen zum Verarbeiten. Bitte zuerst eine Suche ausfuehren."}), 400

    _set_status(
        is_running=True,
        stop_requested=False,
        paused=False,
        continue_requested=False,
        current_index=0,
        total_jobs=len(jobs),
        captcha_needed=False,
        captcha_solved=False,
        jobs=jobs,
        last_error="",
    )

    thread = threading.Thread(target=run_email_extraction, daemon=True)
    thread.start()

    return redirect(url_for("extraction_progress"))


@app.route("/auto_extract_emails", methods=["POST"])
def start_auto_extraction():
    with status_lock:
        if auto_extraction_status["is_running"]:
            return redirect(url_for("auto_extraction_progress"))

    jobs = _get_jobs_for_extraction()
    if not jobs:
            return jsonify({"error": "Keine Stellen zum Verarbeiten. Bitte zuerst eine Suche ausfuehren."}), 400

    _set_auto_status(
        is_running=True,
        stop_requested=False,
        paused=False,
        continue_requested=False,
        current_index=0,
        total_jobs=len(jobs),
        emails_found=0,
        captchas_solved=0,
        failed=0,
        jobs=[dict(job) for job in jobs],
        last_error="",
    )

    thread = threading.Thread(target=run_auto_extraction, daemon=True)
    thread.start()

    return redirect(url_for("auto_extraction_progress"))


@app.route("/extraction_progress")
def extraction_progress():
    with status_lock:
        status_snapshot = dict(extraction_status)
    return render_template("extraction_progress.html", status=status_snapshot)


@app.route("/auto_extraction_progress")
def auto_extraction_progress():
    with status_lock:
        status_snapshot = dict(auto_extraction_status)
    return render_template("auto_extraction_progress.html", status=status_snapshot)


@app.route("/api/extraction_status")
def api_extraction_status():
    with status_lock:
        total = extraction_status["total_jobs"]
        current = extraction_status["current_index"]
        payload = {
            "is_running": extraction_status["is_running"],
            "stop_requested": extraction_status["stop_requested"],
            "paused": extraction_status["paused"],
            "current_index": current,
            "total_jobs": total,
            "captcha_needed": extraction_status["captcha_needed"],
            "last_error": extraction_status["last_error"],
            "percentage": (current / total * 100) if total else 0,
        }
    return jsonify(payload)


@app.route("/api/auto_extraction_status")
def api_auto_extraction_status():
    with status_lock:
        total = auto_extraction_status["total_jobs"]
        current = auto_extraction_status["current_index"]
        payload = {
            "is_running": auto_extraction_status["is_running"],
            "stop_requested": auto_extraction_status["stop_requested"],
            "paused": auto_extraction_status["paused"],
            "current_index": current,
            "total_jobs": total,
            "emails_found": auto_extraction_status["emails_found"],
            "captchas_solved": auto_extraction_status["captchas_solved"],
            "failed": auto_extraction_status["failed"],
            "last_error": auto_extraction_status["last_error"],
            "percentage": (current / total * 100) if total else 0,
        }
    return jsonify(payload)


@app.route("/captcha_solve")
def captcha_solve():
    return render_template("captcha_solve.html")


@app.route("/api/captcha_solved", methods=["POST"])
def captcha_solved():
    context = _get_captcha_context()
    if context.get("scope") == "ausbildungen_update" and context.get("job_id"):
        if not _set_ausbildungen_update_job(
            context["job_id"],
            captcha_needed=False,
            paused=False,
            continue_requested=True,
            last_error="",
        ):
            return jsonify({"status": "error", "message": "Update-Job nicht gefunden"}), 404
        _clear_captcha_context("ausbildungen_update", context["job_id"])
        return jsonify({"status": "success"})

    _set_status(captcha_needed=False, captcha_solved=True)
    _clear_captcha_context("manual_extraction")
    return jsonify({"status": "success"})


@app.route("/api/stop_extraction", methods=["POST"])
def stop_extraction():
    with status_lock:
        if not extraction_status["jobs"]:
            return jsonify({"status": "error", "message": "Keine Extraktion aktiv."}), 400
    _set_status(
        is_running=False,
        stop_requested=True,
        captcha_needed=False,
        paused=False,
        continue_requested=False,
    )
    return jsonify({"status": "success", "message": "Stop der Extraktion angefordert."})


@app.route("/api/stop_auto_extraction", methods=["POST"])
def stop_auto_extraction():
    with status_lock:
        if not auto_extraction_status["jobs"]:
            return jsonify({"status": "error", "message": "Keine Auto-Extraktion aktiv."}), 400
    _set_auto_status(is_running=False, stop_requested=True, paused=False, continue_requested=False)
    return jsonify({"status": "success", "message": "Stop der Auto-Extraktion angefordert."})


@app.route("/api/continue_extraction", methods=["POST"])
def continue_extraction():
    with status_lock:
        if not extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Die Extraktion ist nicht pausiert."}), 400
    _set_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Fortsetzen angefordert."})


@app.route("/api/continue_auto_extraction", methods=["POST"])
def continue_auto_extraction():
    with status_lock:
        if not auto_extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Die Auto-Extraktion ist nicht pausiert."}), 400
    _set_auto_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Fortsetzen angefordert."})


@app.route("/download_results")
def download_results():
    with status_lock:
        jobs = list(extraction_status.get("jobs", []))
    if not jobs:
        jobs = list(search_cache.get("jobs", []))
    keyword = str(search_cache.get("keyword") or "").strip()

    if not jobs:
        return jsonify({"error": "Keine Extraktionsergebnisse verfügbar."}), 400

    filter_mode = request.args.get("filter", "all")
    jobs = _prepare_download_jobs(jobs, filter_mode=filter_mode)
    if not jobs:
        return jsonify({"error": "Keine passenden Stellenangebote zum Download verfügbar."}), 400

    temp_file = _save_auto_extraction_export_records(
        jobs,
        keyword,
        fallback_slug="manual_extraction",
    )

    return send_file(
        temp_file,
        as_attachment=True,
        download_name=_build_download_filename(keyword, fallback="stellenangebote"),
    )


@app.route("/download_auto_results")
def download_auto_results():
    with status_lock:
        jobs = list(auto_extraction_status.get("jobs", []))
    if not jobs:
        jobs = list(search_cache.get("jobs", []))
    keyword = str(search_cache.get("keyword") or "").strip()

    if not jobs:
        return jsonify({"error": "Keine Auto-Extraktionsergebnisse verfügbar."}), 400

    filter_mode = request.args.get("filter", "all")
    jobs = _prepare_download_jobs(jobs, filter_mode=filter_mode)
    if not jobs:
        return jsonify({"error": "Keine passenden Stellenangebote zum Download verfügbar."}), 400

    temp_file = _save_auto_extraction_export_records(
        jobs,
        keyword,
        fallback_slug="auto_extraction",
    )

    return send_file(
        temp_file,
        as_attachment=True,
        download_name=_build_download_filename(keyword, fallback="stellenangebote_auto"),
    )


@app.route("/api/search/download", methods=["GET"])
def api_search_download():
    """Direct Excel export of the matching search results using the exact 21-column schema."""
    search_run_id = request.args.get("search_run_id", "").strip()
    jobs = []
    keyword = ""
    if search_run_id:
        with search_runs_lock:
            s_run = search_runs.get(search_run_id)
            if s_run:
                jobs = list(s_run.get("jobs") or [])
                keyword = str(s_run.get("keyword") or "")
    if not jobs:
        jobs = list(search_cache.get("jobs", []))
        if not jobs:
            persisted = _load_search_cache_from_disk()
            jobs = persisted.get("jobs", [])
        if jobs and not keyword:
            keyword = str(search_cache.get("keyword") or "").strip()
    if not jobs:
        return jsonify({"error": "Keine Suchergebnisse zum Download vorhanden."}), 400

    filter_mode = request.args.get("filter", "all")
    prepared_jobs = _prepare_download_jobs(jobs, filter_mode=filter_mode)
    if not prepared_jobs:
        return jsonify({"error": "Keine passenden Stellenangebote zum Download verfügbar."}), 400

    temp_file = _save_auto_extraction_export_records(
        prepared_jobs,
        keyword,
        fallback_slug="suchergebnisse",
    )
    return send_file(
        temp_file,
        as_attachment=True,
        download_name=_build_download_filename(keyword, fallback="suchergebnisse"),
    )


@app.route("/job/<path:refnr>")
def job_detail(refnr):
    return f"Job details for reference: {refnr}"


@app.route("/api/extract-pdf-text", methods=["POST"])
def extract_pdf_text():
    try:
        import requests
        from pypdf import PdfReader
        import io
        
        data = request.get_json() or {}
        pdf_url = data.get("pdf_url")
        page_num = data.get("page", 1)
        
        if not pdf_url:
            return jsonify({"error": "No PDF URL provided"}), 400
            
        try:
            page_index = int(page_num) - 1
            if page_index < 0:
                raise ValueError()
        except ValueError:
            return jsonify({"error": "Invalid page number"}), 400
            
        # Download the PDF into memory
        response = requests.get(pdf_url, timeout=15)
        response.raise_for_status()
        
        pdf_file = io.BytesIO(response.content)
        reader = PdfReader(pdf_file)
        
        if page_index >= len(reader.pages):
            return jsonify({"error": f"Page {page_num} does not exist in the document (Total pages: {len(reader.pages)})"}), 400
            
        page = reader.pages[page_index]
        extracted_text = page.extract_text() or ""
        
        return jsonify({"text": extracted_text.strip()})
        
    except Exception as e:
        logger.error(f"Error extracting PDF text: {e}")
        return jsonify({"error": f"Failed to extract text: {str(e)}"}), 500


_AI_TEMPLATIZE_SYSTEM_PROMPT = (
    "You are an expert HR template editor.\n\n"
    "Your task is to convert an extracted Anschreiben / motivation letter page into a reusable template.\n\n"
    "The input text comes from one selected page of a PDF document. It may contain formatting issues, "
    "missing line breaks, repeated spaces, or OCR/PDF extraction errors.\n\n"
    "Your main goal:\n"
    "Keep the final letter very close to the original extracted text, but replace or insert suitable "
    "placeholders from the available placeholder list.\n\n"
    "You must:\n"
    "1. Preserve the original letter's meaning, structure, language, and tone as much as possible.\n"
    "2. Do not rewrite the letter into a completely new version.\n"
    "3. Only fix obvious extraction/formatting issues when needed.\n"
    "4. Insert placeholders using ONLY the available placeholders provided by the user.\n"
    "5. Use placeholders exactly in this format: {{placeholder_name}}.\n"
    "6. Do not invent new placeholders.\n"
    "7. Do not return explanations, comments, markdown, JSON, or code fences.\n"
    "8. Return only the final editable letter template text.\n\n"
    "Semantic placeholder rule:\n"
    "- Do not rely only on exact find-and-replace.\n"
    "- Understand the text semantically.\n"
    "- If a placeholder is useful and available, you may insert it even if the exact original value is unclear.\n"
    "- However, the final result must still look very similar to the original letter.\n\n"
    "Mandatory greeting rule:\n"
    "- If both {{anrede}} and {{arbeitsgeber}} are available, the greeting line MUST always be exactly:\n"
    "{{anrede}} {{arbeitsgeber}},\n"
    "- Do not use alternatives like 'Sehr geehrte Damen und Herren,' when both placeholders are available.\n"
    "- Do not add names, titles, company names, or extra words inside the greeting line.\n"
    "- The greeting line must appear before the body of the letter.\n\n"
"Mandatory company rule:\n- The placeholder {{company}} represents the company name / Unternehmensname.\n- You MUST ALWAYS use the {{company}} placeholder when referring to the employer, company, organization, institution, or place of work.\n- Do NOT keep or generate any specific company name. Replace it with {{company}}.\n- If the original text says \"in Ihrem Hause\", change it to \"in Ihrem Hause bei {{company}}\" or replace it entirely with \"bei {{company}}\".\n- Examples:\n  - Original: \"ich bewerbe mich um ein Praktikum bei der Firma Apple in Berlin\"\n  - Correct: \"ich bewerbe mich um ein Praktikum bei der Firma {{company}} in {{city}}\"\n  - Incorrect: \"ich bewerbe mich um ein Praktikum bei der Firma Apple in {{city}}\"\n- This is an absolute requirement.\n\n"
    "Placeholder guidance:\n"
    "- Use {{city}} for city names.\n"
    "- Use {{company}} for company names. THIS IS VERY IMPORTANT. Ensure the company placeholder is used if applicable.\n"
    "- Use {{hauptberuf}} for the applicant's main profession/current occupation when relevant.\n"
    "- Use {{start_date}} for start dates or availability dates.\n"
    "- Use {{arbeitsgeber}} for the employer/contact person in the greeting or where appropriate.\n"
    "- Use {{anrede}} for the salutation part.\n"
    "- Use {{heutigenDatum}} for today's date in the letter header/date line.\n\n"
    "Important:\n"
    "If the selected page contains a date/location header and {{city}} and {{heutigenDatum}} are available, "
    "prefer a header like:\n{{city}}, {{heutigenDatum}}\n\n"
    "If the selected page already contains a greeting, replace it according to the mandatory greeting rule.\n\n"
    "The result must be suitable to place directly into the 'Textvorlage bearbeiten' textarea."
)


@app.route("/api/ai-templatize", methods=["POST"])
def ai_templatize():
    """Convert extracted text into a template with placeholders using the central AI manager."""
    try:
        data = request.get_json(silent=True) or {}
        raw_text = str(data.get("text") or "").strip()
        placeholders = [
            "city", "company", "hauptberuf", 
            "start_date", "arbeitsgeber", "anrede", "heutigenDatum"
        ]

        if not raw_text:
            return jsonify({"error": "Kein Text zum Verarbeiten vorhanden."}), 400
        if not isinstance(placeholders, list) or not placeholders:
            return jsonify({"error": "Keine Platzhalter angegeben."}), 400

        placeholder_list = "\n".join(f"- {{{{{p}}}}}" for p in placeholders)
        user_prompt = (
            f"Available placeholders:\n{placeholder_list}\n\n"
            f"Extracted text from selected Anschreiben page:\n"
            f'"""\n{raw_text}\n"""\n\n'
            f"Convert this extracted text into a reusable Anschreiben template.\n\n"
            f"Remember:\n"
            f"- Keep it very close to the original.\n"
            f"- Add the available placeholders where they make sense.\n"
            f"- The {{{{company}}}} placeholder is VERY IMPORTANT. You MUST ALWAYS include it. If the text says 'in Ihrem Hause', append 'bei {{{{company}}}}' or similar. Example: 'ich bewerbe mich um ein Praktikum bei der Firma {{{{company}}}} in {{{{city}}}}'.\n"
            f"- If {{{{anrede}}}} and {{{{arbeitsgeber}}}} are available, the greeting must be exactly:\n"
            f"{{{{anrede}}}} {{{{arbeitsgeber}}}},\n"
            f"- Return only the final template text."
        )

        ai_res = ai_manager.complete(
            prompt=user_prompt,
            system_prompt=_AI_TEMPLATIZE_SYSTEM_PROMPT,
            max_output_tokens=700,
            temperature=0.2,
        )

        if not ai_res.get("success"):
            err_msg = ai_res.get("error", "Unbekannter Fehler")
            return jsonify({"error": f"KI-Verarbeitung fehlgeschlagen: {err_msg}"}), 502

        ai_text = str(ai_res.get("text") or "").strip()
        if not ai_text:
            return jsonify({"error": "KI hat leeren Text zurückgegeben."}), 502

        return jsonify({
            "success": True,
            "text": ai_text,
            "model": ai_res.get("model", "gpt-6-luna"),
            "usage": ai_res.get("usage", {})
        })

    except Exception as exc:
        logger.error("AI templatize error: %s", exc)
        return jsonify({"error": f"KI-Verarbeitung fehlgeschlagen: {exc}"}), 500


@app.route("/api/ai-status", methods=["GET"])
def api_ai_status():
    """Returns real-time status and active configuration of the AI engine."""
    from services.ai_provider_manager import ai_manager
    provider = getattr(ai_manager, "config", {}).get("primary_provider", "openai")
    model = (
        getattr(ai_manager, "config", {}).get("openai_model", "gpt-4o-mini")
        if provider == "openai"
        else getattr(ai_manager, "config", {}).get("gemini_model", "gemini-2.5-flash")
    )
    is_configured = getattr(ai_manager, "is_configured", False)
    return jsonify({
        "success": True,
        "is_configured": is_configured,
        "primary_provider": provider,
        "active_model": model,
        "status": "connected" if is_configured else "offline",
        "description": f"AI Engine: {provider.upper()} ({model})",
    })


@app.route("/api/ai-generate-anschreiben", methods=["POST"])
def api_ai_generate_anschreiben():
    """
    Generates an individualized, high-quality German cover letter (DIN 5008)
    using CoverLetterEngine with job analysis, evidence selection, and QA validation.
    """
    try:
        data = request.get_json(silent=True) or {}
        client_id = str(data.get("client_id") or "").strip()
        company = str(data.get("company") or "Unternehmen").strip()
        position = str(data.get("position") or "Auszubildender").strip()
        city = str(data.get("city") or "Deutschland").strip()
        contact_person = str(data.get("contact_person") or "").strip()
        job_description = str(data.get("job_description") or data.get("vacancy_text") or "").strip()
        mode = str(data.get("mode") or "ai").lower()

        from services.client_manager import client_manager
        client_data = {}
        if client_id:
            client_data = client_manager.get_client(client_id) or {}
            if not client_data:
                from services.onboarding_tracker import onboarding_tracker
                rec = onboarding_tracker.get_record(client_id)
                if rec and rec.get("client_id"):
                    client_data = client_manager.get_client(rec["client_id"]) or {}
            if not client_data:
                try:
                    from services.supabase_service import supabase_service
                    from services.onboarding_service import candidate_onboarding_service
                    sup_app = supabase_service.get_application(client_id)
                    if sup_app:
                        onb = candidate_onboarding_service.onboard_candidate(client_id)
                        actual_cid = onb.get("client_id")
                        if actual_cid:
                            client_data = client_manager.get_client(actual_cid) or {}
                except Exception:
                    pass

        # If user explicitly requests deterministic template mode instead of AI
        if mode == "template":
            applicant = client_data.get("applicant") or client_data
            personal = applicant.get("personal") or {}
            full_name = data.get("candidate_name") or personal.get("full_name") or "Bewerber"
            email = data.get("candidate_email") or applicant.get("contact", {}).get("email") or ""
            phone = data.get("candidate_phone") or applicant.get("contact", {}).get("phone_display") or ""
            city_cand = applicant.get("contact", {}).get("address", {}).get("city") or "Casablanca"
            country_cand = applicant.get("contact", {}).get("address", {}).get("country") or "Marokko"
            location_header = f"{city_cand}, {country_cand}"
            today_str = datetime.now().strftime("%d.%m.%Y")
            salutation = f"Sehr geehrte(r) {contact_person}," if contact_person else "Sehr geehrte Damen und Herren,"
            betreff = f"Bewerbung um einen Ausbildungsplatz als {position}" if "ausbildung" in position.lower() else f"Bewerbung als {position}"
            tpl_text = (
                f"{full_name}\n{location_header}\n{email} | {phone}\n\n"
                f"{company}\n{'z. H. ' + contact_person if contact_person else 'Personalabteilung'}\n{city}\n\n"
                f"{city_cand}, den {today_str}\n\n"
                f"{betreff}\n\n"
                f"{salutation}\n\n"
                f"gerne bewerbe ich mich bei {company} auf die ausgeschriebene Position als {position}.\n\n"
                f"Mit freundlichen Grüßen\n\n{full_name}"
            )
            return jsonify({
                "success": True,
                "text": tpl_text,
                "is_ai_generated": False,
                "generation_mode": "template_mode",
                "engine_used": "deterministic_template",
                "model": "deterministic_template",
                "word_count": len(tpl_text.split()),
                "candidate": {"name": full_name, "city": city_cand},
                "target": {"company": company, "position": position, "city": city},
            })

        # Execute CoverLetterEngine AI Generation
        from services.cover_letter_engine import CoverLetterEngine

        candidate_overrides = {
            "candidate_name": data.get("candidate_name"),
            "candidate_email": data.get("candidate_email"),
            "candidate_phone": data.get("candidate_phone"),
            "candidate_address": data.get("candidate_address"),
        }

        result = CoverLetterEngine.generate_cover_letter(
            candidate_profile=client_data,
            company=company,
            position=position,
            city=city,
            contact_person=contact_person,
            job_description=job_description,
            candidate_overrides=candidate_overrides,
        )

        status_code = 200 if result.get("success") else 503
        return jsonify(result), status_code

    except Exception as exc:
        logger.error("api_ai_generate_anschreiben error: %s", exc)
        return jsonify({"success": False, "is_ai_generated": False, "generation_mode": "error", "error": str(exc)}), 500


@app.route("/api/ai-refine-anschreiben", methods=["POST"])
def api_ai_refine_anschreiben():
    """
    Executes bounded, targeted refinement of existing cover letter text
    via CoverLetterEngine: 'improve', 'concise', 'formal', 'natural'.
    """
    try:
        data = request.get_json(silent=True) or {}
        text = str(data.get("text") or "").strip()
        action = str(data.get("action") or "improve").strip().lower()
        candidate_name = str(data.get("candidate_name") or "").strip()
        company = str(data.get("company") or "").strip()
        position = str(data.get("position") or "").strip()
        location_header = str(data.get("location_header") or "").strip()

        if not text:
            return jsonify({"success": False, "error": "Kein Text zur Überarbeitung übergeben."}), 400

        from services.cover_letter_engine import CoverLetterEngine
        refined = CoverLetterEngine.refine_letter(
            existing_text=text,
            action=action,
            candidate_name=candidate_name,
            company=company,
            position=position,
            location_header=location_header,
        )

        status_code = 200 if refined.get("success") else 502
        return jsonify(refined), status_code

    except Exception as exc:
        logger.error("api_ai_refine_anschreiben error: %s", exc)
        return jsonify({"success": False, "error": str(exc)}), 500
    except Exception as exc:
        logger.error("api_ai_generate_anschreiben error: %s", exc)
        return jsonify({"success": False, "error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Google Maps Business Email Scraper
# ---------------------------------------------------------------------------

def _create_google_maps_job(
    query: str,
    max_results: int,
    radius: int,
    verify_opportunities: bool = False,
    target_title: str = "",
    job_type: str = "both",
    client_id: str = "",
) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat()
    job = {
        "job_id": job_id,
        "query": query,
        "max_results": max_results,
        "radius": radius,
        "verify_opportunities": bool(verify_opportunities),
        "target_title": str(target_title or "").strip(),
        "job_type": str(job_type or "both").strip().lower(),
        "client_id": str(client_id or "").strip(),
        "phase": "queued",
        "is_running": False,
        "stop_requested": False,
        "current_index": 0,
        "total_businesses": 0,
        "emails_found": 0,
        "no_email": 0,
        "failed": 0,
        "vacancies_found": 0,
        "forms_found": 0,
        "results": [],
        "last_error": "",
        "created_at": now,
        "updated_at": now,
        "finished_at": "",
    }
    with google_maps_jobs_lock:
        google_maps_jobs[job_id] = job
    return job_id


def _set_google_maps_job(job_id: str, **kwargs) -> bool:
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return False
        job.update(kwargs)
        job["updated_at"] = datetime.now().isoformat()
        return True


def _run_google_maps_discovery(job_id: str) -> None:
    """Phase 1 only: Search Google Maps for businesses, return count.
    Does NOT process businesses or extract emails."""
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return
        query = str(job.get("query") or "")
        max_results = int(job.get("max_results") or 50)

    if not query:
        _set_google_maps_job(job_id, phase="error", last_error="Kein Suchbegriff angegeben")
        return

    _set_google_maps_job(job_id, is_running=True, phase="scraping_maps")

    scraper = None
    try:
        scraper = GoogleMapsBusinessScraper(headless=True)

        def stop_check():
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                return not j or j.get("stop_requested", False)

        businesses = scraper.search_businesses(
            query, max_results=max_results, stop_check=stop_check,
        )

        if stop_check():
            _set_google_maps_job(
                job_id,
                is_running=False,
                phase="stopped",
                total_businesses=len(businesses),
                results=businesses,
            )
            return

        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="ready_to_extract",
            total_businesses=len(businesses),
            results=businesses,
            finished_at=datetime.now().isoformat(),
        )

    except Exception as exc:
        logger.error("Google Maps discovery %s failed: %s", job_id, exc)
        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="error",
            last_error=str(exc),
            finished_at=datetime.now().isoformat(),
        )
    finally:
        if scraper:
            scraper.close()


def _run_google_maps_extraction(job_id: str) -> None:
    """Phase 2 only: Process each discovered business link by link."""
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return
        businesses = list(job.get("results") or [])
        verify_opportunities = bool(job.get("verify_opportunities"))
        target_title = str(job.get("target_title") or "")
        job_type = str(job.get("job_type") or "both")
        client_id = str(job.get("client_id") or "")

    if not businesses:
        _set_google_maps_job(job_id, phase="done", is_running=False)
        return

    _set_google_maps_job(job_id, is_running=True, phase="extracting_emails")

    candidate_profile = None
    if client_id:
        try:
            from services.client_manager import client_manager
            candidate_profile = client_manager.get_client(client_id)
        except Exception as c_exc:
            logger.warning("Could not load candidate profile for client %s: %s", client_id, c_exc)

    scraper = None
    try:
        scraper = GoogleMapsBusinessScraper(headless=True)

        def stop_check():
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                return not j or j.get("stop_requested", False)

        def on_progress(current_idx, biz):
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                if j:
                    j["current_index"] = current_idx
                    j["results"] = businesses
                    j["emails_found"] = scraper.stats.get("emails_found", 0)
                    j["vacancies_found"] = scraper.stats.get("vacancies_found", 0)
                    j["forms_found"] = scraper.stats.get("forms_found", 0)
                    j["no_email"] = scraper.stats.get("no_email", 0)
                    j["failed"] = scraper.stats.get("failed", 0)
                    j["updated_at"] = datetime.now().isoformat()

        # Concurrent website crawling with ThreadPoolExecutor (max_workers=8)
        scraper.process_businesses_concurrent(
            businesses,
            max_workers=8,
            on_progress=on_progress,
            stop_check=stop_check,
            verify_opportunities=verify_opportunities,
            target_title=target_title,
            job_type=job_type,
            client_id=client_id,
            candidate_profile=candidate_profile,
        )

        _save_google_maps_export(job_id, businesses, str(job.get("query") or ""))
        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="done",
            finished_at=datetime.now().isoformat(),
        )

    except Exception as exc:
        logger.error("Google Maps extraction %s failed: %s", job_id, exc)
        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="error",
            last_error=str(exc),
            finished_at=datetime.now().isoformat(),
        )
    finally:
        if scraper:
            scraper.close()


def _run_google_maps_job(job_id: str) -> None:
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return
        query = str(job.get("query") or "")
        max_results = int(job.get("max_results") or 50)
        verify_opportunities = bool(job.get("verify_opportunities"))
        target_title = str(job.get("target_title") or "")
        job_type = str(job.get("job_type") or "both")
        client_id = str(job.get("client_id") or "")

    if not query:
        _set_google_maps_job(job_id, phase="error", last_error="Kein Suchbegriff angegeben")
        return

    _set_google_maps_job(job_id, is_running=True, phase="scraping_maps")

    candidate_profile = None
    if client_id:
        try:
            from services.client_manager import client_manager
            candidate_profile = client_manager.get_client(client_id)
        except Exception as c_exc:
            logger.warning("Could not load candidate profile for client %s: %s", client_id, c_exc)

    scraper = None
    try:
        scraper = GoogleMapsBusinessScraper(headless=True)

        def stop_check():
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                return not j or j.get("stop_requested", False)

        # Phase 1: Search Google Maps for businesses
        businesses = scraper.search_businesses(
            query, max_results=max_results, stop_check=stop_check,
        )

        if stop_check():
            _set_google_maps_job(
                job_id,
                is_running=False,
                phase="stopped",
                total_businesses=len(businesses),
                results=businesses,
            )
            return

        _set_google_maps_job(
            job_id,
            phase="extracting_emails",
            total_businesses=len(businesses),
            results=businesses,
        )

        # Phase 2: Process each business concurrently (enrich details + parallel email crawling)
        def on_progress_job(current_idx, biz):
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                if j:
                    j["current_index"] = current_idx
                    j["results"] = businesses
                    j["emails_found"] = scraper.stats.get("emails_found", 0)
                    j["vacancies_found"] = scraper.stats.get("vacancies_found", 0)
                    j["forms_found"] = scraper.stats.get("forms_found", 0)
                    j["no_email"] = scraper.stats.get("no_email", 0)
                    j["failed"] = scraper.stats.get("failed", 0)
                    j["updated_at"] = datetime.now().isoformat()

        scraper.process_businesses_concurrent(
            businesses,
            max_workers=8,
            on_progress=on_progress_job,
            stop_check=stop_check,
            verify_opportunities=verify_opportunities,
            target_title=target_title,
            job_type=job_type,
            client_id=client_id,
            candidate_profile=candidate_profile,
        )

        # Done — save export file
        _save_google_maps_export(job_id, businesses, query)
        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="done",
            finished_at=datetime.now().isoformat(),
        )

    except Exception as exc:
        logger.error("Google Maps job %s failed: %s", job_id, exc)
        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="error",
            last_error=str(exc),
            finished_at=datetime.now().isoformat(),
        )
    finally:
        if scraper:
            scraper.close()


def _build_unified_export_rows(businesses: List[Dict]) -> List[Dict[str, Any]]:
    rows = []
    for biz in businesses:
        emails_str = ", ".join(biz.get("emails") or [])
        vacancies = biz.get("vacancies") or []
        if vacancies:
            for vac in vacancies:
                rows.append({
                    "Unternehmen": biz.get("name", ""),
                    "Adresse": biz.get("address", ""),
                    "Telefon": biz.get("phone", ""),
                    "Website": biz.get("website", ""),
                    "E-Mails": emails_str,
                    "Karriereseite": biz.get("career_page", ""),
                    "Stellenbezeichnung": vac.get("job_title", biz.get("primary_job_title", "")),
                    "Bewerbungslink": vac.get("direct_application_url", biz.get("primary_apply_url", "")),
                    "Bewerbungsart": vac.get("application_method", biz.get("primary_apply_method", "")),
                    "Ziel-URL-Typ": vac.get("application_url_type", biz.get("primary_url_type", "")),
                    "Verifizierungsstatus": vac.get("verification_status", biz.get("primary_verification_status", "")),
                    "Passungs-Score": vac.get("matching_score", biz.get("primary_matching_score", 0)),
                    "Score-Begründung": "; ".join(vac.get("matching_reasons") or biz.get("primary_matching_reasons") or []),
                    "Ausbildung": "Ja" if vac.get("is_ausbildung", biz.get("ausbildung_available")) else "Nein",
                    "Offene Stellen": biz.get("vacancies_count", len(vacancies)),
                    "Bewertung": biz.get("rating", ""),
                    "Rezensionen": biz.get("reviews_count", ""),
                    "Kategorie": biz.get("category", ""),
                    "Status": biz.get("status", ""),
                    "Google Maps URL": biz.get("maps_url", ""),
                    "Client ID": vac.get("client_id", biz.get("client_id", "")),
                    "Company ID": vac.get("company_id", biz.get("company_id", "")),
                    "Job ID": vac.get("job_id", ""),
                })
        else:
            rows.append({
                "Unternehmen": biz.get("name", ""),
                "Adresse": biz.get("address", ""),
                "Telefon": biz.get("phone", ""),
                "Website": biz.get("website", ""),
                "E-Mails": emails_str,
                "Karriereseite": biz.get("career_page", ""),
                "Stellenbezeichnung": biz.get("primary_job_title", ""),
                "Bewerbungslink": biz.get("primary_apply_url", ""),
                "Bewerbungsart": biz.get("primary_apply_method", ""),
                "Ziel-URL-Typ": biz.get("primary_url_type", ""),
                "Verifizierungsstatus": biz.get("primary_verification_status", ""),
                "Passungs-Score": biz.get("primary_matching_score", 0),
                "Score-Begründung": "; ".join(biz.get("primary_matching_reasons") or []),
                "Ausbildung": "Ja" if biz.get("ausbildung_available") else "Nein",
                "Offene Stellen": biz.get("vacancies_count", 0),
                "Bewertung": biz.get("rating", ""),
                "Rezensionen": biz.get("reviews_count", ""),
                "Kategorie": biz.get("category", ""),
                "Status": biz.get("status", ""),
                "Google Maps URL": biz.get("maps_url", ""),
                "Client ID": biz.get("client_id", ""),
                "Company ID": biz.get("company_id", ""),
                "Job ID": "",
            })
    return rows


def _save_google_maps_export(job_id: str, businesses: List[Dict], query: str) -> Optional[Path]:
    if not businesses:
        return None

    GOOGLE_MAPS_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    rows = _build_unified_export_rows(businesses)
    excel_rows = [{
        "title": row.get("Stellenbezeichnung") or "Google Maps Betrieb",
        "company": row.get("Unternehmen") or "",
        "location": row.get("Adresse") or "",
        "email": row.get("E-Mails") or "",
        "phone": row.get("Telefon") or "",
        "job_listing_url": row.get("Google Maps URL") or "",
        "employer_website": row.get("Website") or "",
        "direct_application_url": row.get("Bewerbungslink") or "",
        "application_method": row.get("Bewerbungsart") or "unknown",
        "source": "Google Maps",
        "extraction_status": row.get("Verifizierungsstatus") or row.get("Status") or "",
    } for row in rows]
    df = _build_excel_export_dataframe(excel_rows)
    safe_query = re.sub(r"[^\w\s-]", "", query)[:40].strip().replace(" ", "_")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"gmaps_{safe_query}_{timestamp}_{job_id[:8]}.xlsx"
    file_path = GOOGLE_MAPS_EXPORT_DIR / filename
    df.to_excel(file_path, index=False)

    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if job:
            job["export_filename"] = filename

    return file_path


@app.route("/google-maps")
def google_maps_page():
    return redirect(url_for("index", source="google_maps"), code=302)


@app.route("/api/google-maps/discover", methods=["POST"])
def api_google_maps_discover():
    """Phase 1 only: Search Google Maps for businesses, show count."""
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    if not query:
        return jsonify({"success": False, "message": "Bitte einen Suchbegriff eingeben"}), 400

    max_results = min(int(data.get("max_results") or 50), 500)
    if max_results < 1:
        max_results = 10
    radius = int(data.get("radius") or 10)
    verify_opps = bool(data.get("verify_opportunities"))
    target_title = str(data.get("target_title") or "").strip()
    job_type = str(data.get("job_type") or "both").strip().lower()
    client_id = str(data.get("client_id") or "").strip()

    job_id = _create_google_maps_job(
        query=query,
        max_results=max_results,
        radius=radius,
        verify_opportunities=verify_opps,
        target_title=target_title,
        job_type=job_type,
        client_id=client_id,
    )
    thread = threading.Thread(target=_run_google_maps_discovery, args=(job_id,), daemon=True)
    thread.start()

    return jsonify({
        "success": True,
        "job_id": job_id,
        "query": query,
        "max_results": max_results,
        "verify_opportunities": verify_opps,
        "target_title": target_title,
        "job_type": job_type,
        "client_id": client_id,
        "message": "Discovery gestartet. Status unter /api/google-maps/status/<job_id> abrufen.",
    })


@app.route("/api/google-maps/start", methods=["POST"])
def api_google_maps_start():
    data = request.get_json(silent=True) or {}
    query = str(data.get("query") or "").strip()
    if not query:
        return jsonify({"success": False, "message": "Bitte einen Suchbegriff eingeben"}), 400

    max_results = min(int(data.get("max_results") or 50), 500)
    if max_results < 1:
        max_results = 10
    radius = int(data.get("radius") or 10)
    verify_opps = bool(data.get("verify_opportunities"))
    target_title = str(data.get("target_title") or "").strip()
    job_type = str(data.get("job_type") or "both").strip().lower()
    client_id = str(data.get("client_id") or "").strip()

    job_id = _create_google_maps_job(
        query=query,
        max_results=max_results,
        radius=radius,
        verify_opportunities=verify_opps,
        target_title=target_title,
        job_type=job_type,
        client_id=client_id,
    )
    thread = threading.Thread(target=_run_google_maps_job, args=(job_id,), daemon=True)
    thread.start()

    return jsonify({
        "success": True,
        "job_id": job_id,
        "query": query,
        "max_results": max_results,
        "verify_opportunities": verify_opps,
        "target_title": target_title,
        "job_type": job_type,
        "client_id": client_id,
    })


@app.route("/api/google-maps/extract/<job_id>", methods=["POST"])
def api_google_maps_extract(job_id: str):
    """Phase 2: Start link-by-link email extraction and opportunity verification."""
    data = request.get_json(silent=True) or {}
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Job nicht gefunden"}), 404

        # Allow overriding verification options at Phase 2
        if "verify_opportunities" in data:
            job["verify_opportunities"] = bool(data["verify_opportunities"])
        if "target_title" in data:
            job["target_title"] = str(data["target_title"]).strip()
        if "job_type" in data:
            job["job_type"] = str(data["job_type"]).strip().lower()
        if "client_id" in data:
            job["client_id"] = str(data["client_id"]).strip()

        phase = str(job.get("phase") or "")
        if phase not in ("ready_to_extract", "done", "stopped"):
            return jsonify({
                "success": False,
                "message": f"Extraktion kann nicht gestartet werden. Aktuelle Phase: {phase}",
            }), 400
        total = int(job.get("total_businesses") or 0)

    if total == 0:
        return jsonify({"success": False, "message": "Keine Businesses zum Verarbeiten gefunden"}), 400

    thread = threading.Thread(target=_run_google_maps_extraction, args=(job_id,), daemon=True)
    thread.start()

    return jsonify({
        "success": True,
        "job_id": job_id,
        "total_businesses": total,
        "message": f"Extraktion gestartet. {total} Businesses werden verarbeitet.",
    })


@app.route("/api/google-maps/status/<job_id>", methods=["GET"])
def api_google_maps_status(job_id: str):
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Job nicht gefunden"}), 404

        total = int(job.get("total_businesses") or 0)
        current = int(job.get("current_index") or 0)

        # Build safe results payload (including rich opportunity data)
        results = []
        for biz in (job.get("results") or []):
            results.append({
                "name": biz.get("name", ""),
                "address": biz.get("address", ""),
                "phone": biz.get("phone", ""),
                "website": biz.get("website", ""),
                "maps_url": biz.get("maps_url", ""),
                "emails": biz.get("emails", []),
                "rating": biz.get("rating", ""),
                "reviews_count": biz.get("reviews_count", ""),
                "category": biz.get("category", ""),
                "status": biz.get("status", "pending"),
                # Recruitment & Opportunity verification
                "has_career_page": bool(biz.get("has_career_page")),
                "career_page": biz.get("career_page", ""),
                "has_verified_vacancy": bool(biz.get("has_verified_vacancy")),
                "primary_job_title": biz.get("primary_job_title", ""),
                "primary_apply_url": biz.get("primary_apply_url", ""),
                "primary_apply_method": biz.get("primary_apply_method", "None"),
                "primary_url_type": biz.get("primary_url_type", "UNKNOWN"),
                "primary_verification_status": biz.get("primary_verification_status", "UNKNOWN"),
                "primary_matching_score": int(biz.get("primary_matching_score") or 0),
                "primary_matching_reasons": biz.get("primary_matching_reasons", []),
                "ausbildung_available": bool(biz.get("ausbildung_available")),
                "employment_available": bool(biz.get("employment_available")),
                "vacancies_count": int(biz.get("vacancies_count") or len(biz.get("vacancies") or [])),
                "vacancies": biz.get("vacancies", []),
                # Queue integration IDs
                "client_id": biz.get("client_id", ""),
                "company_id": biz.get("company_id", ""),
            })

        payload = {
            "success": True,
            "job": {
                "job_id": job.get("job_id"),
                "query": job.get("query", ""),
                "phase": job.get("phase", "queued"),
                "is_running": bool(job.get("is_running")),
                "stop_requested": bool(job.get("stop_requested")),
                "current_index": current,
                "total_businesses": total,
                "emails_found": int(job.get("emails_found") or 0),
                "vacancies_found": int(job.get("vacancies_found") or 0),
                "forms_found": int(job.get("forms_found") or 0),
                "no_email": int(job.get("no_email") or 0),
                "failed": int(job.get("failed") or 0),
                "verify_opportunities": bool(job.get("verify_opportunities")),
                "target_title": str(job.get("target_title") or ""),
                "job_type": str(job.get("job_type") or "both"),
                "client_id": str(job.get("client_id") or ""),
                "last_error": str(job.get("last_error") or ""),
                "percentage": (current / total * 100) if total else 0,
                "results": results,
                "updated_at": job.get("updated_at", ""),
                "finished_at": job.get("finished_at", ""),
            },
        }
    return jsonify(payload)


@app.route("/api/google-maps/stop/<job_id>", methods=["POST"])
def api_google_maps_stop(job_id: str):
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Job nicht gefunden"}), 404
        job["stop_requested"] = True
        job["updated_at"] = datetime.now().isoformat()
    # Also notify checkpoint manager if active
    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    geographic_checkpoint_manager.pause_checkpoint(job_id)
    return jsonify({"success": True, "message": "Stop-Signal gesendet"})


@app.route("/api/google-maps/resume/<job_id>", methods=["POST"])
def api_google_maps_resume(job_id: str):
    """Resume an interrupted or paused nationwide discovery job from disk checkpoint."""
    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    cp = geographic_checkpoint_manager.resume_checkpoint(job_id)
    if not cp:
        return jsonify({"success": False, "message": f"Kein Checkpoint für Job {job_id} gefunden"}), 404
    return jsonify({
        "success": True,
        "job_id": job_id,
        "status": cp.get("status"),
        "pending_regions": len(cp.get("pending_regions") or []),
        "discovered_count": cp.get("stats", {}).get("discovered_count", 0),
        "message": f"Discovery {job_id} erfolgreich fortgesetzt.",
    })


@app.route("/api/google-maps/checkpoints", methods=["GET"])
def api_google_maps_checkpoints():
    """List all available persistent geographic discovery checkpoints."""
    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    cps = geographic_checkpoint_manager.list_checkpoints()
    return jsonify({"success": True, "checkpoints": cps})


@app.route("/api/google-maps/download/<job_id>", methods=["GET"])
def api_google_maps_download(job_id: str):
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Job nicht gefunden"}), 404
        export_filename = str(job.get("export_filename") or "").strip()
        results = list(job.get("results") or [])
        query = str(job.get("query") or "export")

    # If we have an export file, serve it
    if export_filename:
        file_path = GOOGLE_MAPS_EXPORT_DIR / export_filename
        if file_path.exists():
            return send_file(
                str(file_path),
                as_attachment=True,
                download_name=export_filename,
            )

    # Generate export on the fly
    if not results:
        return jsonify({"success": False, "message": "Keine Ergebnisse vorhanden"}), 404

    file_path = _save_google_maps_export(job_id, results, query)
    if file_path and file_path.exists():
        return send_file(
            str(file_path),
            as_attachment=True,
            download_name=file_path.name,
        )

    return jsonify({"success": False, "message": "Export fehlgeschlagen"}), 500


@app.route("/api/google-maps/export/<job_id>/<fmt>", methods=["GET"])
def api_google_maps_export(job_id: str, fmt: str):
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Job nicht gefunden"}), 404
        results = list(job.get("results") or [])
        query = str(job.get("query") or "export")

    if not results:
        return jsonify({"success": False, "message": "Keine Ergebnisse vorhanden"}), 404

    rows = _build_unified_export_rows(results)
    df = pd.DataFrame(rows)
    safe_query = re.sub(r"[^\w\s-]", "", query)[:40].strip().replace(" ", "_")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    fmt = str(fmt or "xlsx").strip().lower()

    if fmt == "csv":
        output = io.StringIO()
        df.to_csv(output, index=False, encoding="utf-8")
        output.seek(0)
        return send_file(
            io.BytesIO(output.getvalue().encode("utf-8-sig")),
            mimetype="text/csv",
            as_attachment=True,
            download_name=f"gmaps_{safe_query}_{timestamp}.csv",
        )

    if fmt == "json":
        json_data = json.dumps(rows, ensure_ascii=False, indent=2)
        return send_file(
            io.BytesIO(json_data.encode("utf-8")),
            mimetype="application/json",
            as_attachment=True,
            download_name=f"gmaps_{safe_query}_{timestamp}.json",
        )

    # Default: xlsx
    GOOGLE_MAPS_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    file_path = GOOGLE_MAPS_EXPORT_DIR / f"gmaps_{safe_query}_{timestamp}_{job_id[:8]}.xlsx"
    excel_rows = [{
        "title": row.get("Stellenbezeichnung") or "Google Maps Betrieb",
        "company": row.get("Unternehmen") or "",
        "location": row.get("Adresse") or "",
        "email": row.get("E-Mails") or "",
        "phone": row.get("Telefon") or "",
        "job_listing_url": row.get("Google Maps URL") or "",
        "employer_website": row.get("Website") or "",
        "direct_application_url": row.get("Bewerbungslink") or "",
        "application_method": row.get("Bewerbungsart") or "unknown",
        "source": "Google Maps",
        "extraction_status": row.get("Verifizierungsstatus") or row.get("Status") or "",
    } for row in rows]
    _build_excel_export_dataframe(excel_rows).to_excel(file_path, index=False)
    return send_file(
        str(file_path),
        as_attachment=True,
        download_name=file_path.name,
    )


if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    debug_mode = os.getenv("FLASK_DEBUG", "True").lower() in ("1", "true", "yes")
    # On Windows, Werkzeug's file reloader can close socket handles while selectors.select() polls,
    # causing WinError 10038. Defaulting use_reloader=False prevents this collision.
    use_reloader = os.getenv("FLASK_USE_RELOADER", "false").lower() in ("1", "true", "yes")
    try:
        app.run(host="127.0.0.1", port=port, debug=debug_mode, use_reloader=use_reloader)
    except OSError as e:
        if "10038" not in str(e) and "10048" in str(e):
            logger.warning(f"Port {port} is occupied, falling back to port {port + 1}")
            app.run(host="127.0.0.1", port=port + 1, debug=debug_mode, use_reloader=use_reloader)
