"""Background worker and persistence for Auto-Extract Contacts & legacy extraction."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import copy
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

from scraper.working_email_extractor import WorkingEmailExtractor
from services.app_helpers import _extract_valid_emails_from_records
from services.captcha_context import _clear_captcha_context, _set_captcha_context
from services.debounced_writer import get_debounced_writer
from services.excel_export_service import (
    _build_excel_export_dataframe,
    _export_quality_metrics,
    _prepare_download_jobs,
    _save_auto_extraction_export_records,
)
from services.search_state import (
    _normalize_published_since,
    search_cache,
    search_runs,
    search_runs_lock,
    _save_search_runs_to_disk,
)

logger = logging.getLogger(__name__)

status_lock = threading.Lock()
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

auto_extraction_jobs_lock = threading.RLock()
auto_extraction_threads_lock = threading.RLock()
auto_extraction_threads: Dict[str, threading.Thread] = {}
auto_extraction_cancel_events: Dict[str, threading.Event] = {}
auto_extraction_run_tokens: Dict[str, str] = {}
AUTO_JOBS_STORE_PATH = Path("data") / "progress" / "auto_extraction_jobs.json"
PROGRESS_DIR = Path("data") / "progress"
auto_extraction_jobs: Dict[str, Dict] = {}


def _app_override(name: str, default: Any):
    """Allow unit tests patching `app.<name>` to transparently override worker dependencies."""
    app_mod = sys.modules.get("app")
    if app_mod is not None and hasattr(app_mod, name):
        return getattr(app_mod, name)
    return default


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


def _save_auto_extraction_jobs_to_disk(immediate: bool = False) -> None:
    try:
        from services.debounced_writer import get_debounced_writer
        _app_override("AUTO_JOBS_STORE_PATH", AUTO_JOBS_STORE_PATH).parent.mkdir(parents=True, exist_ok=True)
        with auto_extraction_jobs_lock:
            serializable_jobs = {}
            for jid, jdata in auto_extraction_jobs.items():
                if isinstance(jdata, dict):
                    serializable_jobs[jid] = {
                        k: v for k, v in jdata.items()
                        if not k.startswith("_") and k != "thread"
                    }
        writer = get_debounced_writer(_app_override("AUTO_JOBS_STORE_PATH", AUTO_JOBS_STORE_PATH), min_interval_seconds=1.5)
        writer.schedule_write(serializable_jobs, immediate=immediate)
    except Exception as exc:
        logger.warning("Could not persist auto extraction jobs: %s", exc)


def _load_auto_extraction_jobs_from_disk() -> Dict[str, Dict]:
    if not _app_override("AUTO_JOBS_STORE_PATH", AUTO_JOBS_STORE_PATH).exists():
        return {}
    try:
        with _app_override("AUTO_JOBS_STORE_PATH", AUTO_JOBS_STORE_PATH).open("r", encoding="utf-8") as f:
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
    if any(k in raw for k in ["google_maps", "google-maps", "google maps", "maps", "gmaps"]):
        return "Google Maps"
    if "linkedin" in raw:
        return "LinkedIn"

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
        if "linkedin.com" in url:
            return "LinkedIn"
        if "google.com/maps" in url or "maps.google" in url or bool(job_record.get("maps_url")):
            return "Google Maps"

    if raw:
        return raw.title()
    return "Arbeitsagentur"


def _persist_job_progress(job_id: str, jobs: List[Dict], current_index: int, job_meta: Optional[Dict] = None, immediate: bool = False) -> None:
    """Persists progress to disk, ensuring all jobs and stats are preserved with debounced atomic writes."""
    try:
        from services.debounced_writer import get_debounced_writer
        _app_override("PROGRESS_DIR", PROGRESS_DIR).mkdir(parents=True, exist_ok=True)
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
        spec_path = _app_override("PROGRESS_DIR", PROGRESS_DIR) / f"auto_extraction_progress_{job_id}.json"
        gen_path = _app_override("PROGRESS_DIR", PROGRESS_DIR) / "auto_extraction_progress.json"
        get_debounced_writer(spec_path, min_interval_seconds=1.5).schedule_write(payload, immediate=is_terminal)
        get_debounced_writer(gen_path, min_interval_seconds=1.5).schedule_write(payload, immediate=is_terminal)
    except Exception as exc:
        logger.warning("[AutoJob %s] Could not persist progress file: %s", job_id[:8], exc)


def _recover_auto_job_from_progress(job_id: str) -> Optional[Dict]:
    job_specific_file = _app_override("PROGRESS_DIR", PROGRESS_DIR) / f"auto_extraction_progress_{job_id}.json"
    fallback_file = _app_override("PROGRESS_DIR", PROGRESS_DIR) / "auto_extraction_progress.json"
    progress_file = job_specific_file if job_specific_file.exists() else fallback_file
    if not progress_file.exists():
        return None
    try:
        with progress_file.open("r", encoding="utf-8") as f:
            pdata = json.load(f)
        file_job_id = pdata.get("job_id")
        if (file_job_id and file_job_id != job_id) or (progress_file == fallback_file and file_job_id != job_id):
            return None
        last_index = int(pdata.get("last_index", -1))
        total = int(pdata.get("total", 0))
        stats = pdata.get("stats", {}) or {}
        extracted_jobs = pdata.get("jobs", []) or []

        all_jobs = []
        origin_run = {}
        with search_runs_lock:
            for s_run in search_runs.values():
                if isinstance(s_run, dict) and s_run.get("auto_job_id") == job_id:
                    if pdata.get("search_run_id") and pdata["search_run_id"] != s_run.get("search_run_id"):
                        return None
                    origin_run = s_run
                    all_jobs = copy.deepcopy(s_run.get("jobs") or [])
                    break
        cached = origin_run  # Only metadata belonging to this extraction's run.

        if not all_jobs:
            all_jobs = extracted_jobs
        else:
            from services.vacancy_identity import _can_merge
            for target in all_jobs:
                update = next((ej for ej in extracted_jobs if isinstance(ej, dict) and _can_merge(target, ej)), None)
                if update:
                    target.update(copy.deepcopy(update))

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
            "search_run_id": pdata.get("search_run_id") or origin_run.get("search_run_id") or "",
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
    job_specific_file = _app_override("PROGRESS_DIR", PROGRESS_DIR) / f"auto_extraction_progress_{job_id}.json"
    fallback_file = _app_override("PROGRESS_DIR", PROGRESS_DIR) / "auto_extraction_progress.json"
    progress_file = job_specific_file if job_specific_file.exists() else fallback_file
    if not progress_file.exists():
        return
    try:
        with progress_file.open("r", encoding="utf-8") as f:
            pdata = json.load(f)
        file_job_id = pdata.get("job_id")
        if (file_job_id and file_job_id != job_id) or (progress_file == fallback_file and file_job_id != job_id):
            return
        extracted_jobs = pdata.get("jobs", []) or []
        if not extracted_jobs:
            return
        job = auto_extraction_jobs.get(job_id)
        if not job:
            return
        if pdata.get("search_run_id") and pdata["search_run_id"] != job.get("search_run_id"):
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
                "rejected_contacts",
                "employer_website",
                "employer_relationships",
            )
            from services.vacancy_identity import _can_merge
            for target in existing_jobs:
                if isinstance(target, dict):
                    ej = next((row for row in extracted_jobs if isinstance(row, dict) and _can_merge(target, row)), None)
                    if ej:
                        for k in set(fields_to_sync) | {key for key in ej if key.startswith(("email_", "phone_", "contact_person_", "application_url_", "form_link_"))}:
                            if k in ej and ej[k] is not None:
                                target[k] = ej[k]
    except Exception as exc:
        logger.debug("Syncing progress into job %s: %s", job_id, exc)


def _create_auto_extraction_job(
    jobs: List[Dict], keyword: str, location: str, published_since: str, search_run_id: Optional[str] = None
) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat()
    effective_run_id = str(search_run_id or "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    from services.search_exports import prepare_run_rows
    jobs = prepare_run_rows(jobs, effective_run_id)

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
            "jobs": copy.deepcopy(jobs),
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
                "jobs": copy.deepcopy(jobs),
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


def _run_auto_extraction_job(job_id: str):
    worker_extractors = {}
    retired_extractors = []
    cancel_event = threading.Event()
    run_token = uuid.uuid4().hex
    with auto_extraction_threads_lock:
        auto_extraction_threads[job_id] = threading.current_thread()
        auto_extraction_cancel_events[job_id] = cancel_event
        auto_extraction_run_tokens[job_id] = run_token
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

        from services.extraction_runtime import get_browser_pool_limiter

        raw_workers = int(os.getenv("AUTO_EXTRACTION_WORKERS", os.getenv("AUTO_EXTRACTION_HTTP_WORKERS", "8")))
        max_workers = max(1, min(16, raw_workers))
        max_browsers = max(1, int(os.getenv("AUTO_EXTRACTION_MAX_BROWSERS", "2")))
        get_browser_pool_limiter(max_browsers=max_browsers)

        worker_profiles = load_worker_network_profiles(max_workers=max_workers)
        verify_all_worker_connections(worker_profiles)
        # Respect mocked/smaller worker_profiles dicts in unit tests
        if worker_profiles:
            max_workers = min(max_workers, len(worker_profiles))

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
                    w_ext = _app_override("WorkingEmailExtractor", WorkingEmailExtractor)(
                        captcha_userid=_app_override("CAPTCHA_USERID", os.getenv("TRUECAPTCHA_USERID", "").strip()),
                        captcha_apikey=_app_override("CAPTCHA_APIKEY", os.getenv("TRUECAPTCHA_APIKEY", "").strip()),
                        headless=True,
                        known_emails=existing_emails,
                        initial_stats=initial_stats if w_id == 1 else None,
                        worker_id=w_id,
                        network_profile=prof,
                        job_id=job_id,
                        lazy_driver=True,
                    )
                except TypeError:
                    w_ext = _app_override("WorkingEmailExtractor", WorkingEmailExtractor)(
                        captcha_userid=_app_override("CAPTCHA_USERID", os.getenv("TRUECAPTCHA_USERID", "").strip()),
                        captcha_apikey=_app_override("CAPTCHA_APIKEY", os.getenv("TRUECAPTCHA_APIKEY", "").strip()),
                        headless=True,
                        known_emails=existing_emails,
                        initial_stats=initial_stats if w_id == 1 else None,
                        worker_id=w_id,
                        network_profile=prof,
                        job_id=job_id,
                    )
                if hasattr(w_ext, "cancel_event"):
                    w_ext.cancel_event = cancel_event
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
            if cancel_event.is_set():
                return i, job_record
            with auto_extraction_jobs_lock:
                current_job = auto_extraction_jobs.get(job_id)
                if not current_job or not current_job.get("is_running") or current_job.get("paused") or current_job.get("stop_requested"):
                    return i, job_record

            w_id = worker_slots.get()
            slot_released = False
            if cancel_event.is_set():
                worker_slots.put(w_id)
                return i, job_record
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
                    if (
                        isinstance(job_record, dict)
                        and job_record.get("discovery_engine") == "BundesAPI"
                        and job_record.get("detail_status") in ("pending", None, "")
                        and (job_record.get("refnr") or job_record.get("reference"))
                    ):
                        try:
                            from services.bundesapi_client import BundesAPIClient, authorization_status, normalize_job

                            if authorization_status()["enabled"]:
                                ref_id = str(job_record.get("refnr") or job_record.get("reference") or "").strip()
                                report_worker_stage("BundesAPI Details")
                                ba_client = BundesAPIClient(cancel_event=cancel_event)
                                try:
                                    ba_details = ba_client.details(ref_id, listing=job_record)
                                finally:
                                    ba_client.close()
                                if isinstance(ba_details, dict):
                                    det_norm = normalize_job(ba_details)
                                    for field in (
                                        "email", "emails", "phone", "contact_person",
                                        "employer_website", "website", "direct_application_url",
                                        "description", "email_source_url", "email_source_section",
                                    ):
                                        if det_norm.get(field) and not job_record.get(field):
                                            job_record[field] = det_norm[field]
                                    if job_record.get("email"):
                                        job_record["email_extracted"] = True
                                        job_record["extraction_status"] = "email_found"
                                job_record["detail_status"] = "complete"
                        except Exception as ba_exc:
                            logger.debug("[AutoJob %s] BundesAPI detail enrichment skipped: %s", job_id[:8], ba_exc)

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
                            if email_type in ("direct", "official_listing", "recruitment"):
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
                        badge = {"recruitment": "Recruitment", "impressum": "Impressum"}.get(email_type, "General")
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

                    # 3. Second attempt (after grace period): force-evict wedged task, isolate wedged extractor, and replenish slot
                    term_at = float(active_meta.get("terminated_at") or now_ts)
                    if now_ts - term_at >= min(2.0, task_timeout * 0.25):
                        # Retire wedged extractor so the next task NEVER overlaps on the same instance/driver/session
                        old_ext = worker_extractors.get(w_id)
                        if old_ext is not None:
                            retired_extractors.append(old_ext)
                        _, fresh_ext, _ = _init_single_worker(w_id)
                        if fresh_ext is not None:
                            worker_extractors[w_id] = fresh_ext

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
                        if fresh_ext is not None:
                            worker_slots.put(w_id)
                        wedged_fut = idx_to_future.get(stalled_idx)
                        if wedged_fut in pending_futures:
                            pending_futures.discard(wedged_fut)
        finally:
            # Let in-flight (non-evicted) tasks finish briefly; on pause/stop abort quickly via cancel_event.
            in_flight = [f for f, f_idx in futures.items() if not f.done() and f_idx not in evicted_job_indices]
            if in_flight:
                shutdown_wait = min(3.0, task_timeout) if cancel_event.is_set() else task_timeout
                wait(in_flight, timeout=shutdown_wait)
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

        # Live tallies are provisional; the final counters match the exported rows.
        _sync_auto_job_quality_counters(job_id, [j for j in jobs if isinstance(j, dict)])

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
        cancel_event.set()
        with auto_extraction_threads_lock:
            if auto_extraction_run_tokens.get(job_id) == run_token:
                auto_extraction_threads.pop(job_id, None)
                auto_extraction_cancel_events.pop(job_id, None)
                auto_extraction_run_tokens.pop(job_id, None)
        for ext in list(worker_extractors.values()) + retired_extractors:
            try:
                ext.close()
            except Exception:
                pass


def _sync_auto_job_quality_counters(job_id: str, records: List[Dict]) -> Dict[str, Any]:
    """Set a job's UI counters from the same quality pass the Excel export uses."""
    try:
        metrics = _export_quality_metrics(_build_excel_export_dataframe(records))
    except Exception as exc:
        logger.warning("[AutoJob %s] Could not compute export quality metrics: %s", str(job_id)[:8], exc)
        return {}
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if job is not None:
            job["emails_found"] = metrics["unique_emails"]
            job["recruitment_emails"] = metrics["valid_recruitment_emails"]
            job["forms_found"] = metrics["verified_forms"]
            job["external_links"] = metrics["direct_application_links"]
            job["quality_metrics"] = metrics
    return metrics


def run_email_extraction():
    extractor = None
    try:
        with status_lock:
            jobs = extraction_status["jobs"]
        # Only dedupe inside the current extraction run.
        seen_emails = _extract_valid_emails_from_records(jobs)
        extractor = _app_override("WorkingEmailExtractor", WorkingEmailExtractor)(
            captcha_userid=_app_override("CAPTCHA_USERID", os.getenv("TRUECAPTCHA_USERID", "").strip()),
            captcha_apikey=_app_override("CAPTCHA_APIKEY", os.getenv("TRUECAPTCHA_APIKEY", "").strip()),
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
        extractor = _app_override("WorkingEmailExtractor", WorkingEmailExtractor)(
            captcha_userid=_app_override("CAPTCHA_USERID", os.getenv("TRUECAPTCHA_USERID", "").strip()),
            captcha_apikey=_app_override("CAPTCHA_APIKEY", os.getenv("TRUECAPTCHA_APIKEY", "").strip()),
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

