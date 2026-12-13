"""Google Maps discovery, extraction, checkpoint, and export routes."""
from __future__ import annotations

import copy
from datetime import datetime
import io
import json
from pathlib import Path
import re
import threading

from flask import Blueprint, jsonify, request, send_file
import pandas as pd

import config
from services.task_queue import dispatch_background_task, task_google_maps

from services.excel_export_service import (
    GOOGLE_MAPS_EXPORT_DIR,
    _build_download_filename,
    _build_excel_export_dataframe,
    _resolve_dir,
    _save_auto_extraction_export_records,
    _write_quality_workbook,
)
from services.google_maps_worker import (
    _build_unified_export_rows,
    _create_google_maps_job,
    _run_google_maps_discovery,
    _run_google_maps_extraction,
    _run_google_maps_job,
    _save_google_maps_export,
    google_maps_jobs,
    google_maps_jobs_lock,
)

google_maps_bp = Blueprint("google_maps", __name__)


@google_maps_bp.route("/api/google-maps/engine-status", methods=["GET"])
def api_google_maps_engine_status():
    """Return gosom/google-maps-scraper binary readiness, supported CLI flags, and catalog coverage."""
    from services.gosom_maps_scraper import GosomMapsScraper

    return jsonify({"success": True, **GosomMapsScraper.get_binary_status()})


@google_maps_bp.route("/api/google-maps/discover", methods=["POST"])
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
    location = str(data.get("location") or "").strip()
    concurrency = data.get("concurrency")
    depth = int(data.get("depth") or 1)
    extract_emails = bool(data.get("extract_emails", True))

    job_id = _create_google_maps_job(
        query=query,
        max_results=max_results,
        radius=radius,
        verify_opportunities=verify_opps,
        target_title=target_title,
        job_type=job_type,
        client_id=client_id,
        location=location,
        concurrency=concurrency,
        depth=depth,
        extract_emails=extract_emails,
    )
    if bool(getattr(config, "HUEY_ENABLED", False)):
        dispatch_background_task(task_google_maps, _run_google_maps_discovery, args=("discovery", job_id))
    else:
        dispatch_background_task(None, _run_google_maps_discovery, args=(job_id,), thread_cls=threading.Thread)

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


@google_maps_bp.route("/api/google-maps/start", methods=["POST"])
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
    location = str(data.get("location") or "").strip()
    concurrency = data.get("concurrency")
    depth = int(data.get("depth") or 1)
    extract_emails = bool(data.get("extract_emails", True))

    job_id = _create_google_maps_job(
        query=query,
        max_results=max_results,
        radius=radius,
        verify_opportunities=verify_opps,
        target_title=target_title,
        job_type=job_type,
        client_id=client_id,
        location=location,
        concurrency=concurrency,
        depth=depth,
        extract_emails=extract_emails,
    )
    if bool(getattr(config, "HUEY_ENABLED", False)):
        dispatch_background_task(task_google_maps, _run_google_maps_job, args=("scrape", job_id))
    else:
        dispatch_background_task(None, _run_google_maps_job, args=(job_id,), thread_cls=threading.Thread)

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


@google_maps_bp.route("/api/google-maps/extract/<job_id>", methods=["POST"])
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

    if bool(getattr(config, "HUEY_ENABLED", False)):
        dispatch_background_task(task_google_maps, _run_google_maps_extraction, args=("extraction", job_id))
    else:
        dispatch_background_task(None, _run_google_maps_extraction, args=(job_id,), thread_cls=threading.Thread)

    return jsonify({
        "success": True,
        "job_id": job_id,
        "total_businesses": total,
        "message": f"Extraktion gestartet. {total} Businesses werden verarbeitet.",
    })


@google_maps_bp.route("/api/google-maps/status/<job_id>", methods=["GET"])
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


@google_maps_bp.route("/api/google-maps/stop/<job_id>", methods=["POST"])
def api_google_maps_stop(job_id: str):
    active_scraper = None
    with google_maps_jobs_lock:
        job = google_maps_jobs.get(job_id)
        if job:
            job["stop_requested"] = True
            job["updated_at"] = datetime.now().isoformat()
            active_scraper = job.get("_active_scraper")

    if active_scraper is not None:
        try:
            active_scraper.cancel()
        except Exception as exc:
            logger.debug("Cancel active Google Maps scraper warning: %s", exc)

    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    from services.nationwide_discovery_engine import nationwide_discovery_engine

    cp_paused = geographic_checkpoint_manager.pause_checkpoint(job_id)
    engine_stopped = nationwide_discovery_engine.stop_job(job_id)
    if not job and not cp_paused and not engine_stopped:
        return jsonify({"success": False, "message": "Job nicht gefunden"}), 404
    return jsonify({"success": True, "message": "Stop-Signal gesendet"})


@google_maps_bp.route("/api/google-maps/resume/<job_id>", methods=["POST"])
def api_google_maps_resume(job_id: str):
    """Resume an interrupted or paused nationwide discovery job from disk checkpoint."""
    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    from services.nationwide_discovery_engine import nationwide_discovery_engine

    data = request.get_json(silent=True) or {}
    cp = geographic_checkpoint_manager.resume_checkpoint(job_id)
    if not cp:
        return jsonify({"success": False, "message": f"Kein Checkpoint für Job {job_id} gefunden"}), 404

    if cp.get("pending_regions"):
        nationwide_discovery_engine.create_and_start_job(
            search_id=job_id,
            keyword=str(cp.get("profession") or ""),
            location=str(cp.get("location") or ""),
            categories=list(cp.get("categories") or []),
            concurrency=data.get("concurrency"),
            depth=int(data.get("depth") or 1),
            resume_existing=True,
        )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "status": cp.get("status"),
        "pending_regions": len(cp.get("pending_regions") or []),
        "discovered_count": cp.get("stats", {}).get("discovered_count", 0),
        "message": f"Discovery {job_id} erfolgreich fortgesetzt.",
    })


@google_maps_bp.route("/api/google-maps/checkpoints", methods=["GET"])
def api_google_maps_checkpoints():
    """List all available persistent geographic discovery checkpoints."""
    from services.geographic_checkpoint_manager import geographic_checkpoint_manager
    cps = geographic_checkpoint_manager.list_checkpoints()
    return jsonify({"success": True, "checkpoints": cps})


@google_maps_bp.route("/api/google-maps/download/<job_id>", methods=["GET"])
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


@google_maps_bp.route("/api/google-maps/export/<job_id>/<fmt>", methods=["GET"])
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
    export_dir = _resolve_dir("GOOGLE_MAPS_EXPORT_DIR", GOOGLE_MAPS_EXPORT_DIR)
    export_dir.mkdir(parents=True, exist_ok=True)
    file_path = export_dir / f"gmaps_{safe_query}_{timestamp}_{job_id[:8]}.xlsx"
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

