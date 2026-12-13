"""Auto-Extract Contacts, CAPTCHA challenge review, and legacy extraction routes."""
from __future__ import annotations

import copy
from datetime import datetime
import json
import logging
from pathlib import Path
import sys
import threading

from flask import Blueprint, jsonify, redirect, render_template, request, send_file, url_for

from config import CAPTCHA_APIKEY, CAPTCHA_USERID
from scraper.application_form_discovery import normalize_job_opportunity_row
from services.task_queue import dispatch_background_task, task_auto_extraction

from services.auto_extraction_worker import (
    _app_override,
    _create_auto_extraction_job,
    _is_job_finished,
    _persist_job_progress,
    _recover_auto_job_from_progress,
    _run_auto_extraction_job as _default_run_auto_extraction_job,
    _save_auto_extraction_jobs_to_disk,
    _sync_auto_job_quality_counters,
    _sync_progress_into_job as _default_sync_progress_into_job,
    auto_extraction_cancel_events,
    auto_extraction_jobs,
    auto_extraction_jobs_lock,
    auto_extraction_status,
    auto_extraction_threads,
    auto_extraction_threads_lock,
    extraction_status,
    PROGRESS_DIR,
    run_auto_extraction,
    run_email_extraction,
    status_lock,
)
from services.captcha_context import _get_captcha_context
from services.excel_export_service import (
    _build_download_filename,
    _build_excel_export_dataframe,
    _prepare_download_jobs,
)
from services.manual_captcha_service import get_manual_captcha_manager
from services.pdf_session_store import _create_pdf_session_from_rows
from services.search_state import (
    _load_search_cache_from_disk,
    _normalize_published_since,
    _save_search_cache_to_disk,
    search_cache,
    search_runs,
    search_runs_lock,
)

logger = logging.getLogger(__name__)

auto_extraction_bp = Blueprint("auto_extraction", __name__)


def _run_auto_extraction_job(job_id: str):
    fn = _app_override("_run_auto_extraction_job", _default_run_auto_extraction_job)
    if fn is not _run_auto_extraction_job:
        return fn(job_id)
    return _default_run_auto_extraction_job(job_id)


def _sync_progress_into_job(job_id: str):
    fn = _app_override("_sync_progress_into_job", _default_sync_progress_into_job)
    if fn is not _sync_progress_into_job:
        return fn(job_id)
    return _default_sync_progress_into_job(job_id)


def _get_jobs_for_extraction():
    with status_lock:
        if search_cache.get("jobs"):
            return list(search_cache["jobs"])
    disk_cache = _load_search_cache_from_disk()
    if disk_cache.get("jobs"):
        with status_lock:
            search_cache.update(disk_cache)
        return list(disk_cache["jobs"])
    return []


@auto_extraction_bp.route("/api/inline/auto-jobs/start", methods=["POST"])
@auto_extraction_bp.route("/api/inline/start-auto-extraction", methods=["POST"])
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
    if search_run_id:
        active_runs = _app_override("search_runs", search_runs)
        with search_runs_lock:
            requested_run = active_runs.get(search_run_id)
            if requested_run is None:
                return jsonify(success=False, message="Search run not found"), 404
            # The run is authoritative. Client payloads and the latest cache may
            # belong to another tab, profession, or source selection.
            raw_jobs = copy.deepcopy(requested_run.get("jobs") or [])
            data = {**data, "keyword": requested_run.get("keyword", ""),
                    "location": requested_run.get("location", ""),
                    "published_since": requested_run.get("published_since", "all")}
        if not raw_jobs:
            return jsonify(success=False, message="This search run has no results"), 400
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

    dispatch_background_task(
        task_auto_extraction,
        _run_auto_extraction_job,
        args=(job_id,),
        thread_cls=threading.Thread,
        dedup_key=f"auto:{job_id}",
    )

    return jsonify(
        {
            "success": True,
            "job_id": job_id,
            "search_run_id": effective_run_id,
            "total_jobs": len(jobs),
        }
    )


@auto_extraction_bp.route("/api/inline/auto-jobs/status/<job_id>", methods=["GET"])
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
                "truecaptcha_configured": bool(_app_override("CAPTCHA_USERID", CAPTCHA_USERID) and _app_override("CAPTCHA_APIKEY", CAPTCHA_APIKEY)),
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


@auto_extraction_bp.route("/api/inline/auto-jobs/pause/<job_id>", methods=["POST"])
def api_inline_pause_auto_job(job_id: str):
    logger.info("[AutoJob %s] Pause requested.", job_id[:8])
    from services.manual_captcha_service import get_manual_captcha_manager
    get_manual_captcha_manager().cancel_all_for_job(job_id)
    with auto_extraction_threads_lock:
        cev = auto_extraction_cancel_events.get(job_id)
        if cev is not None:
            cev.set()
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


@auto_extraction_bp.route("/api/inline/auto-jobs/continue/<job_id>", methods=["POST"])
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

    # Wait for previous thread to finish cleanly before resuming (prevent overlapping runners!)
    with auto_extraction_threads_lock:
        prev_ev = auto_extraction_cancel_events.get(job_id)
        if prev_ev is not None:
            prev_ev.set()
        prev_thread = auto_extraction_threads.get(job_id)
    if prev_thread and prev_thread.is_alive():
        logger.info("[AutoJob %s] Waiting for previous thread to exit cleanly before resuming...", job_id[:8])
        prev_thread.join(timeout=8.0)
        if prev_thread.is_alive():
            return jsonify({"success": False, "message": "Vorheriger Lauf wird noch beendet, bitte kurz warten"}), 409

    handle = dispatch_background_task(
        task_auto_extraction,
        _run_auto_extraction_job,
        args=(job_id,),
        thread_cls=threading.Thread,
        dedup_key=f"auto:{job_id}",
    )
    if isinstance(handle, threading.Thread):
        with auto_extraction_threads_lock:
            auto_extraction_threads[job_id] = handle
    logger.info("[AutoJob %s] Worker thread started for resumption.", job_id[:8])

    return jsonify({"success": True, "message": "Fortsetzen angefordert"})


@auto_extraction_bp.route("/api/inline/auto-jobs/stop/<job_id>", methods=["POST"])
def api_inline_stop_auto_job(job_id: str):
    from services.manual_captcha_service import get_manual_captcha_manager
    get_manual_captcha_manager().cancel_all_for_job(job_id)
    with auto_extraction_threads_lock:
        cev = auto_extraction_cancel_events.get(job_id)
        if cev is not None:
            cev.set()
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


@auto_extraction_bp.route("/api/inline/auto-jobs/<job_id>", methods=["DELETE"])
@auto_extraction_bp.route("/api/inline/auto-jobs/delete/<job_id>", methods=["POST", "DELETE"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/clear", methods=["POST", "DELETE"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/download/<job_id>", methods=["GET"])
def api_inline_download_auto_job(job_id: str):
    with auto_extraction_jobs_lock:
        job = auto_extraction_jobs.get(job_id)
        if not job:
            job = _recover_auto_job_from_progress(job_id)
        if not job:
            return jsonify({"success": False, "message": "Auto-Extraktionsjob nicht gefunden"}), 404
        _sync_progress_into_job(job_id)
        jobs = copy.deepcopy(job.get("jobs") or [])
        keyword = str(job.get("keyword") or "")

    from services.search_exports import save_run_export, normalize_export_filter
    emails_only = request.args.get("emails_only", "").strip().lower() in ("1", "true", "yes")
    try:
        filter_mode = normalize_export_filter(request.args.get("filter", "all"), emails_only=emails_only)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400
    if not jobs:
        return jsonify({"success": False, "message": "Keine Stellenangebote verfügbar"}), 400

    # Counters shown in the UI are recomputed from exactly the rows this job exports.
    _sync_auto_job_quality_counters(job_id, jobs)
    run_id = str(job.get("search_run_id") or f"legacy_auto_{job_id}")
    with search_runs_lock:
        selected_sources = search_runs.get(run_id, {}).get("selected_sources")
    try:
        file_path = save_run_export(jobs, keyword, run_id, _build_excel_export_dataframe,
                                   metadata={"selected_sources": selected_sources, "filter": filter_mode,
                                             "emails_only": emails_only, "auto_job_id": job_id})
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400
    return send_file(file_path, as_attachment=True,
                     download_name=_build_download_filename(f"{keyword}_{run_id}_{job_id}", fallback="auto_extraction"))


@auto_extraction_bp.route("/api/inline/auto-jobs/history", methods=["GET"])
@auto_extraction_bp.route("/api/inline/auto-jobs/tasks", methods=["GET"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/active", methods=["GET"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/<job_id>", methods=["GET"])
def api_inline_auto_job_challenges(job_id: str):
    from services.manual_captcha_service import get_manual_captcha_manager
    active_only = request.args.get("active", "false").lower() in ("1", "true", "yes")
    challenges = get_manual_captcha_manager().get_challenges_for_job(job_id, active_only=active_only)
    return jsonify({"success": True, "challenges": challenges, "count": len(challenges)})


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/solve", methods=["POST"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/solve-truecaptcha", methods=["POST"])
def api_inline_auto_job_solve_with_truecaptcha():
    """Recognize an image challenge and return its code for the normal submit flow."""
    from scraper.true_captcha_solver import TrueCaptchaSolver
    from services.manual_captcha_service import get_manual_captcha_manager

    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400
    userid = _app_override("CAPTCHA_USERID", CAPTCHA_USERID)
    apikey = _app_override("CAPTCHA_APIKEY", CAPTCHA_APIKEY)
    if not userid or not apikey:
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
        userid=userid,
        apikey=apikey,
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


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/verify-interactive", methods=["POST"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/skip", methods=["POST"])
def api_inline_auto_job_skip_challenge():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    ok = get_manual_captcha_manager().skip_or_mark_manual(ch_id, reason="Manuell übersprungen")
    return jsonify({"success": ok, "message": "Prüfung übersprungen und als Manuell markiert."})


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/open-browser", methods=["POST"])
def api_inline_auto_job_open_browser_challenge():
    from services.manual_captcha_service import get_manual_captcha_manager
    data = request.get_json() or {}
    ch_id = str(data.get("challenge_id") or "").strip()
    if not ch_id:
        return jsonify({"success": False, "message": "Missing challenge_id"}), 400

    ok, url_or_err = get_manual_captcha_manager().open_in_system_browser(ch_id)
    return jsonify({"success": ok, "url": url_or_err if ok else "", "error": "" if ok else url_or_err})


@auto_extraction_bp.route("/api/inline/auto-jobs/challenges/refresh-image", methods=["POST"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/jobs/<job_id>", methods=["GET"])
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


@auto_extraction_bp.route("/api/inline/auto-jobs/use-for-anschreiben/<job_id>", methods=["POST"])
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


@auto_extraction_bp.route("/extract_emails", methods=["POST"])
def start_email_extraction():
    with status_lock:
        if extraction_status["is_running"]:
            return redirect(url_for("auto_extraction.extraction_progress"))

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

    return redirect(url_for("auto_extraction.extraction_progress"))


@auto_extraction_bp.route("/auto_extract_emails", methods=["POST"])
def start_auto_extraction():
    with status_lock:
        if auto_extraction_status["is_running"]:
            return redirect(url_for("auto_extraction.auto_extraction_progress"))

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

    return redirect(url_for("auto_extraction.auto_extraction_progress"))


@auto_extraction_bp.route("/extraction_progress")
def extraction_progress():
    with status_lock:
        status_snapshot = dict(extraction_status)
    return render_template("extraction_progress.html", status=status_snapshot)


@auto_extraction_bp.route("/auto_extraction_progress")
def auto_extraction_progress():
    with status_lock:
        status_snapshot = dict(auto_extraction_status)
    return render_template("auto_extraction_progress.html", status=status_snapshot)


@auto_extraction_bp.route("/api/extraction_status")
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


@auto_extraction_bp.route("/api/auto_extraction_status")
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


@auto_extraction_bp.route("/captcha_solve")
def captcha_solve():
    return render_template("captcha_solve.html")


@auto_extraction_bp.route("/api/captcha_solved", methods=["POST"])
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


@auto_extraction_bp.route("/api/stop_extraction", methods=["POST"])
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


@auto_extraction_bp.route("/api/stop_auto_extraction", methods=["POST"])
def stop_auto_extraction():
    with status_lock:
        if not auto_extraction_status["jobs"]:
            return jsonify({"status": "error", "message": "Keine Auto-Extraktion aktiv."}), 400
    _set_auto_status(is_running=False, stop_requested=True, paused=False, continue_requested=False)
    return jsonify({"status": "success", "message": "Stop der Auto-Extraktion angefordert."})


@auto_extraction_bp.route("/api/continue_extraction", methods=["POST"])
def continue_extraction():
    with status_lock:
        if not extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Die Extraktion ist nicht pausiert."}), 400
    _set_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Fortsetzen angefordert."})


@auto_extraction_bp.route("/api/continue_auto_extraction", methods=["POST"])
def continue_auto_extraction():
    with status_lock:
        if not auto_extraction_status["paused"]:
            return jsonify({"status": "error", "message": "Die Auto-Extraktion ist nicht pausiert."}), 400
    _set_auto_status(is_running=True, continue_requested=True, paused=False)
    return jsonify({"status": "success", "message": "Fortsetzen angefordert."})


def _download_extraction_snapshot(status, kind):
    """Legacy integrations export only their own extraction snapshot, never latest search data."""
    import hashlib
    from services.search_exports import save_run_export
    with status_lock:
        snapshot = copy.deepcopy(status)
    jobs = snapshot.get("jobs") or []
    if not jobs:
        return jsonify(error="No results belong to this extraction"), 400
    row_runs = {row.get("search_run_id") for row in jobs if isinstance(row, dict) and row.get("search_run_id")}
    if len(row_runs) > 1:
        return jsonify(error="Extraction contains records from different search runs"), 409
    run_id = snapshot.get("search_run_id") or next(iter(row_runs), "")
    requested = request.args.get("search_run_id", "").strip()
    if requested and requested != run_id:
        return jsonify(error="Requested run does not own this extraction"), 409
    if not run_id:
        fingerprint = hashlib.sha256(json.dumps(jobs, sort_keys=True, default=str).encode()).hexdigest()[:20]
        run_id = f"legacy_{kind}_{fingerprint}"
    with search_runs_lock:
        origin = copy.deepcopy(search_runs.get(run_id, {}))
    keyword = str(origin.get("keyword") or snapshot.get("keyword") or kind)
    try:
        emails_only = request.args.get("emails_only", "").strip().lower() in ("1", "true", "yes")
        path = save_run_export(jobs, keyword, run_id, _build_excel_export_dataframe,
            metadata={"filter": request.args.get("filter", "all"), "emails_only": emails_only,
                      "selected_sources": origin.get("selected_sources"), "extraction_kind": kind})
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return send_file(path, as_attachment=True, download_name=_build_download_filename(f"{keyword}_{run_id}", fallback=kind))


@auto_extraction_bp.route("/download_results")
def download_results():
    return _download_extraction_snapshot(extraction_status, "manual_extraction")


@auto_extraction_bp.route("/download_auto_results")
def download_auto_results():
    return _download_extraction_snapshot(auto_extraction_status, "auto_extraction")

