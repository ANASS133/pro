"""Background worker and export helpers for Google Maps discovery & extraction."""
from __future__ import annotations

import copy
from datetime import datetime
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

import pandas as pd

from scraper.application_form_discovery import normalize_job_opportunity_row
from scraper.google_maps_scraper import GoogleMapsBusinessScraper
from scraper.working_email_extractor import WorkingEmailExtractor
from services.excel_export_service import (
    GOOGLE_MAPS_EXPORT_DIR,
    _build_excel_export_dataframe,
    _build_job_dedupe_key,
    _resolve_dir,
    _sanitize_export_slug,
    _write_quality_workbook,
)
from services.geographic_batching import geographic_batching
from services.profession_intelligence import profession_intelligence

logger = logging.getLogger(__name__)

google_maps_jobs_lock = threading.Lock()
google_maps_jobs: Dict[str, Dict] = {}


def _get_gmaps_jobs_store():
    app_mod = sys.modules.get("app")
    if app_mod is not None and hasattr(app_mod, "google_maps_jobs"):
        return getattr(app_mod, "google_maps_jobs"), getattr(app_mod, "google_maps_jobs_lock", google_maps_jobs_lock)
    return google_maps_jobs, google_maps_jobs_lock


def _create_google_maps_job(
    query: str,
    max_results: int,
    radius: int,
    verify_opportunities: bool = False,
    target_title: str = "",
    job_type: str = "both",
    client_id: str = "",
    location: str = "",
    concurrency: Optional[int] = None,
    depth: int = 1,
    extract_emails: bool = True,
) -> str:
    from services.gosom_maps_scraper import clamp_concurrency, clamp_depth, get_default_concurrency

    job_id = str(uuid.uuid4())
    now = datetime.now().isoformat()
    job = {
        "job_id": job_id,
        "query": query,
        "location": str(location or "").strip(),
        "max_results": max_results,
        "radius": radius,
        "concurrency": clamp_concurrency(concurrency) if concurrency is not None else get_default_concurrency(),
        "depth": clamp_depth(depth, default=1),
        "extract_emails": bool(extract_emails),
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
        "_active_scraper": None,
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
    """Phase 1: Search Google Maps via gosom/google-maps-scraper and return discovered businesses."""
    from services.gosom_maps_scraper import GosomMapsScraper, build_german_queries

    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return
        query = str(job.get("query") or "")
        location = str(job.get("location") or "").strip()
        max_results = int(job.get("max_results") or 50)
        concurrency = int(job.get("concurrency") or 2)
        depth = int(job.get("depth") or 1)
        extract_emails = bool(job.get("extract_emails", True))

    if not query:
        _set_google_maps_job(job_id, phase="error", last_error="Kein Suchbegriff angegeben")
        return

    _set_google_maps_job(job_id, is_running=True, phase="scraping_maps")

    scraper = GosomMapsScraper(concurrency=concurrency, depth=depth)
    _set_google_maps_job(job_id, _active_scraper=scraper)

    def stop_check():
        with google_maps_jobs_lock:
            j = google_maps_jobs.get(job_id)
            return not j or j.get("stop_requested", False)

    def on_business(biz: Dict[str, Any]):
        with google_maps_jobs_lock:
            j = google_maps_jobs.get(job_id)
            if j is not None:
                res = list(j.get("results") or [])
                res.append(biz)
                j["results"] = res
                j["total_businesses"] = len(res)
                j["emails_found"] = sum(1 for r in res if r.get("email") or r.get("emails"))
                j["updated_at"] = datetime.now().isoformat()

    try:
        if location:
            queries = build_german_queries(
                profession=query,
                location=location,
                cities=[location],
                max_terms=4,
                max_cities=1,
            )
        else:
            queries = [{"query": query, "city": "", "profession": query}]

        run_res = scraper.run_queries(
            queries,
            concurrency=concurrency,
            depth=depth,
            extract_emails=extract_emails,
            max_results=max_results,
            stop_check=stop_check,
            on_business=on_business,
            default_city=location,
            profession_context=query,
        )
        businesses = run_res.get("businesses") or []

        if run_res.get("cancelled") or stop_check():
            _set_google_maps_job(
                job_id,
                is_running=False,
                phase="stopped",
                total_businesses=len(businesses),
                emails_found=sum(1 for r in businesses if r.get("email") or r.get("emails")),
                results=businesses,
            )
            return

        _set_google_maps_job(
            job_id,
            is_running=False,
            phase="ready_to_extract",
            total_businesses=len(businesses),
            emails_found=sum(1 for r in businesses if r.get("email") or r.get("emails")),
            results=businesses,
            last_error=run_res.get("error") or "",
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
        _set_google_maps_job(job_id, _active_scraper=None)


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
    from services.gosom_maps_scraper import GosomMapsScraper, build_german_queries

    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if not job:
            return
        query = str(job.get("query") or "")
        location = str(job.get("location") or "").strip()
        max_results = int(job.get("max_results") or 50)
        concurrency = int(job.get("concurrency") or 2)
        depth = int(job.get("depth") or 1)
        extract_emails = bool(job.get("extract_emails", True))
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

    gmaps_scraper = GosomMapsScraper(concurrency=concurrency, depth=depth)
    _set_google_maps_job(job_id, _active_scraper=gmaps_scraper)

    verify_scraper = None
    try:
        def stop_check():
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                return not j or j.get("stop_requested", False)

        # Phase 1: Discover businesses + emails via gosom/google-maps-scraper
        if location:
            queries = build_german_queries(
                profession=query,
                location=location,
                cities=[location],
                max_terms=4,
                max_cities=1,
            )
        else:
            queries = [{"query": query, "city": "", "profession": query}]

        run_res = gmaps_scraper.run_queries(
            queries,
            concurrency=concurrency,
            depth=depth,
            extract_emails=extract_emails,
            max_results=max_results,
            stop_check=stop_check,
            default_city=location,
            profession_context=query,
        )
        businesses = run_res.get("businesses") or []

        if run_res.get("cancelled") or stop_check():
            _set_google_maps_job(
                job_id,
                is_running=False,
                phase="stopped",
                total_businesses=len(businesses),
                emails_found=sum(1 for r in businesses if r.get("email") or r.get("emails")),
                results=businesses,
            )
            return

        _set_google_maps_job(
            job_id,
            phase="extracting_emails",
            total_businesses=len(businesses),
            emails_found=sum(1 for r in businesses if r.get("email") or r.get("emails")),
            results=businesses,
        )

        # Phase 2: Verify websites for Ausbildung opportunities while preserving gosom emails
        verify_scraper = GoogleMapsBusinessScraper(headless=True)

        def on_progress_job(current_idx, biz):
            with google_maps_jobs_lock:
                j = google_maps_jobs.get(job_id)
                if j:
                    j["current_index"] = current_idx
                    j["results"] = businesses
                    j["emails_found"] = sum(1 for r in businesses if r.get("email") or r.get("emails"))
                    j["vacancies_found"] = verify_scraper.stats.get("vacancies_found", 0)
                    j["forms_found"] = verify_scraper.stats.get("forms_found", 0)
                    j["no_email"] = sum(1 for r in businesses if not (r.get("email") or r.get("emails")))
                    j["failed"] = verify_scraper.stats.get("failed", 0)
                    j["updated_at"] = datetime.now().isoformat()

        verify_scraper.process_businesses_concurrent(
            businesses,
            max_workers=min(8, max(2, concurrency * 2)),
            on_progress=on_progress_job,
            stop_check=stop_check,
            verify_opportunities=verify_opportunities,
            target_title=target_title,
            job_type=job_type,
            client_id=client_id,
            candidate_profile=candidate_profile,
        )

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
        _set_google_maps_job(job_id, _active_scraper=None)
        if verify_scraper:
            verify_scraper.close()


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

    _resolve_dir("GOOGLE_MAPS_EXPORT_DIR", GOOGLE_MAPS_EXPORT_DIR).mkdir(parents=True, exist_ok=True)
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
    file_path = _resolve_dir("GOOGLE_MAPS_EXPORT_DIR", GOOGLE_MAPS_EXPORT_DIR) / filename
    df.to_excel(file_path, index=False)

    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if job:
            job["export_filename"] = filename

    return file_path

