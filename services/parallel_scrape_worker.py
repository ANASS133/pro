"""Background worker for parallel multi-keyword scraping & extraction."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import logging
import os
from pathlib import Path
import threading
from typing import Dict, List

from scraper.enhanced_api_scraper import EnhancedJobScraper
from scraper.working_email_extractor import WorkingEmailExtractor
from services.app_helpers import _extract_valid_emails_from_records, _normalize_email
from services.excel_export_service import (
    _build_excel_export_dataframe,
    _prepare_download_jobs,
    _sanitize_export_slug,
    _save_auto_extraction_export_records,
    _write_quality_workbook,
)
from services.search_state import _published_since_to_days

logger = logging.getLogger(__name__)

parallel_scrape_jobs_lock = threading.Lock()
parallel_scrape_jobs: Dict[str, Dict] = {}
PARALLEL_EXPORT_DIR = Path("data") / "parallel_exports"
PARALLEL_EXPORT_DIR.mkdir(parents=True, exist_ok=True)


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
            captcha_userid=(os.getenv("TRUECAPTCHA_USERID", "") or os.getenv("CAPTCHA_USERID", "")),
            captcha_apikey=(os.getenv("TRUECAPTCHA_APIKEY", "") or os.getenv("CAPTCHA_APIKEY", "")),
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

