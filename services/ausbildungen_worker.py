"""Background worker and state management for Ausbildungen catalog updates & enrichment."""
from __future__ import annotations

from datetime import datetime
import logging
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
import uuid

from scraper.enhanced_api_scraper import EnhancedJobScraper
from scraper.working_email_extractor import WorkingEmailExtractor
from services.app_helpers import _extract_valid_emails_from_records, _normalize_email
from services.captcha_context import _clear_captcha_context
from services.excel_export_service import (
    AUTO_EXTRACTION_EXPORT_DIR,
    _build_known_job_index,
    _enrich_existing_record,
    _format_auto_export_domain_name,
    _invalidate_export_files_cache,
    _is_job_already_in_index,
    _load_spreadsheet_records,
    _merge_job_records,
    _merge_records_by_email,
    _prepare_download_jobs,
    _resolve_dir,
    _row_needs_enrichment,
    _write_spreadsheet_records,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_JOBS = 8000
ausbildungen_update_jobs_lock = threading.Lock()
ausbildungen_update_jobs: Dict[str, Dict] = {}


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
    from services.ausbildung_catalog import get_catalog_entry_by_filename

    catalog_entry = get_catalog_entry_by_filename(file_path.name)
    existing_rows = _load_spreadsheet_records(file_path) if file_path.exists() else []
    domain_name = (catalog_entry or {}).get("title") or _format_auto_export_domain_name(file_path)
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


def _set_ausbildungen_update_job(job_id: str, **kwargs) -> bool:
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return False
        job.update(kwargs)
        job["updated_at"] = datetime.now().isoformat()
        return True


def _is_ausbildungen_job_stopped(job_id: str) -> bool:
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return True
        return (not bool(job.get("is_running"))) or bool(job.get("stop_requested"))


def _run_ausbildungen_update_job(job_id: str):
    extractor = None
    captcha_userid = os.getenv("TRUECAPTCHA_USERID", "") or os.getenv("CAPTCHA_USERID", "")
    captcha_apikey = os.getenv("TRUECAPTCHA_APIKEY", "") or os.getenv("CAPTCHA_APIKEY", "")
    export_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR)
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
            from services.ausbildung_catalog import get_catalog_entry_by_filename
            if mode == "incremental" and get_catalog_entry_by_filename(file_path.name):
                export_dir.mkdir(parents=True, exist_ok=True)
                existing_rows = []
            else:
                raise FileNotFoundError(f"Export file not found: {file_path.name}")
        else:
            existing_rows = _load_spreadsheet_records(file_path)
        existing_emails = _extract_valid_emails_from_records(existing_rows)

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
            for r in existing_rows:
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
                captcha_userid=captcha_userid,
                captcha_apikey=captcha_apikey,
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
            captcha_userid=captcha_userid,
            captcha_apikey=captcha_apikey,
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
