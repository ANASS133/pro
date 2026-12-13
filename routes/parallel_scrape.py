"""Parallel multi-keyword scraping routes."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import uuid

from flask import Blueprint, jsonify, request, send_file

from services.excel_export_service import (
    _build_download_filename,
    _prepare_download_jobs,
)
from services.parallel_scrape_worker import (
    _run_parallel_scrape_job,
    _run_parallel_task_auto_extraction,
    parallel_scrape_jobs,
    parallel_scrape_jobs_lock,
)
from services.pdf_session_store import _create_pdf_session_from_rows
from services.search_state import _normalize_published_since

parallel_scrape_bp = Blueprint("parallel_scrape", __name__)
DEFAULT_MAX_JOBS = 8000


@parallel_scrape_bp.route("/api/parallel-scrape/start", methods=["POST"])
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


@parallel_scrape_bp.route("/api/parallel-scrape/status/<job_id>", methods=["GET"])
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


@parallel_scrape_bp.route("/api/parallel-scrape/download/<job_id>/<task_id>", methods=["GET"])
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


@parallel_scrape_bp.route("/api/parallel-scrape/collect-emails/<job_id>/<task_id>", methods=["POST"])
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


@parallel_scrape_bp.route("/api/parallel-scrape/use-for-anschreiben/<job_id>/<task_id>", methods=["POST"])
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
        auto_extraction_status["search_run_id"] = job.get("search_run_id")
        auto_extraction_status["keyword"] = job.get("keyword", "")
        auto_extraction_status["total_jobs"] = len(prepared_jobs)
        auto_extraction_status["current_index"] = len(prepared_jobs)
        auto_extraction_status["emails_found"] = len(prepared_jobs)
        auto_extraction_status["is_running"] = False
        auto_extraction_status["paused"] = False
        auto_extraction_status["stop_requested"] = False
        auto_extraction_status["continue_requested"] = False
        auto_extraction_status["last_error"] = ""

    return jsonify({"success": True, "redirect_url": "/create-anschreibens"})

