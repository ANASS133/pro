"""Ausbildungen catalog, file preview/download/delete/merge, and update routes."""
from __future__ import annotations

import copy
from datetime import datetime
import logging
from pathlib import Path
import re
import sys
import threading
from typing import Dict, List

from flask import Blueprint, jsonify, request, send_file

from services.task_queue import dispatch_background_task, task_ausbildungen_update

from services.ausbildungen_worker import (
    _create_ausbildungen_update_job,
    _get_running_ausbildungen_update_for_file as _default_get_running_ausbildungen_update,
    _run_ausbildungen_update_job,
    ausbildungen_update_jobs,
    ausbildungen_update_jobs_lock,
)


def _get_running_ausbildungen_update_for_file(filename: str):
    app_mod = sys.modules.get("app")
    fn = getattr(app_mod, "_get_running_ausbildungen_update_for_file", None)
    if callable(fn) and fn is not _get_running_ausbildungen_update_for_file:
        return fn(filename)
    return _default_get_running_ausbildungen_update(filename)
from services.captcha_context import _clear_captcha_context
from services.excel_export_service import (
    AUTO_EXTRACTION_EXPORT_DIR,
    _invalidate_export_files_cache,
    _list_auto_extraction_export_files,
    _load_spreadsheet_records,
    _resolve_auto_extraction_export_path,
    _resolve_dir,
    _write_spreadsheet_records,
)

logger = logging.getLogger(__name__)

ausbildungen_bp = Blueprint("ausbildungen", __name__)


@ausbildungen_bp.route("/api/ausbildungen/files", methods=["GET"])
def ausbildungen_files_api():
    from services.ausbildung_catalog import build_catalog_cards

    only_scraped = request.args.get("only_scraped", "false").lower() in {"1", "true", "yes"}
    export_files = _list_auto_extraction_export_files()
    cards = build_catalog_cards(export_files, active_job_lookup=_get_running_ausbildungen_update_for_file)
    scraped_count = sum(1 for c in cards if c.get("scraped"))
    total_leads = sum(int(c.get("row_count") or 0) for c in cards if c.get("scraped"))
    payload_files = [c for c in cards if c.get("scraped")] if only_scraped else cards

    return jsonify(
        {
            "success": True,
            "files": payload_files,
            "summary": {
                "total_catalog": len(cards),
                "scraped_count": scraped_count,
                "not_scraped_count": len(cards) - scraped_count,
                "total_leads": total_leads,
            },
            "updated_at": datetime.now().isoformat(),
        }
    )


@ausbildungen_bp.route("/api/ausbildungen/availability", methods=["GET", "POST"])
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


@ausbildungen_bp.route("/api/ausbildungen/update", methods=["POST"])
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

    from services.ausbildung_catalog import get_catalog_entry_by_filename

    export_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR)
    file_path = _resolve_auto_extraction_export_path(filename)
    catalog_entry = get_catalog_entry_by_filename(filename)
    if not file_path:
        if mode == "incremental" and catalog_entry:
            export_dir.mkdir(parents=True, exist_ok=True)
            file_path = (export_dir / catalog_entry["filename"]).resolve()
        else:
            return jsonify({"success": False, "message": "Exportdatei nicht gefunden"}), 404

    try:
        payload = _create_ausbildungen_update_job(file_path, mode=mode)
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 500

    dispatch_background_task(
        task_ausbildungen_update,
        _run_ausbildungen_update_job,
        args=(str(payload.get("job_id") or ""),),
        thread_cls=threading.Thread,
    )

    return jsonify(
        {
            "success": True,
            "job_id": payload.get("job_id"),
            "mode": payload.get("mode"),
            "message": "Update gestartet",
        }
    )


@ausbildungen_bp.route("/api/ausbildungen/update/<job_id>", methods=["GET"])
def ausbildungen_update_status(job_id: str):
    with ausbildungen_update_jobs_lock:
        job = ausbildungen_update_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Update-Job nicht gefunden"}), 404
        payload = dict(job)
    return jsonify({"success": True, "job": payload})


@ausbildungen_bp.route("/api/ausbildungen/update/<job_id>/stop", methods=["POST"])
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


@ausbildungen_bp.route("/api/ausbildungen/file/<filename>/preview", methods=["GET"])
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


@ausbildungen_bp.route("/api/ausbildungen/file/<filename>/download", methods=["GET"])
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


@ausbildungen_bp.route("/api/ausbildungen/file/<filename>/delete", methods=["POST", "DELETE"])
@ausbildungen_bp.route("/api/ausbildungen/file/<filename>", methods=["DELETE"])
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


@ausbildungen_bp.route("/api/ausbildungen/file/<filename>/clear", methods=["POST"])
def ausbildungen_file_clear(filename: str):
    """Clear a single profession's scraped dataset while preserving its Excel schema and catalog entry."""
    from services.ausbildung_catalog import (
        AUSBILDUNG_CATALOG,
        build_catalog_cards,
        export_profession_key,
        get_catalog_entry_by_filename,
        match_catalog_entry,
    )
    from services.excel_export_service import EXCEL_EXPORT_COLUMNS, _write_quality_workbook
    import pandas as pd

    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify({"success": False, "message": "User confirmation (confirm=true) is required to clear data."}), 400

    clean_name = Path(str(filename or "")).name
    if not clean_name or clean_name.lower().startswith("stellen_") or "_stellen_" in clean_name.lower():
        return jsonify({"success": False, "message": "Only profession apprenticeship datasets can be cleared."}), 400

    pkey = export_profession_key(clean_name)
    catalog_entry = (
        get_catalog_entry_by_filename(clean_name)
        or match_catalog_entry(clean_name)
        or (next((e for e in AUSBILDUNG_CATALOG if e["id"] == pkey), None) if pkey else None)
    )
    if not catalog_entry:
        return jsonify({"success": False, "message": "Historical search runs or non-catalog files cannot be cleared here."}), 400

    requested_catalog_id = str(data.get("catalog_id") or "").strip()
    if requested_catalog_id and requested_catalog_id != catalog_entry["id"]:
        return jsonify({"success": False, "message": "Profession mismatch: refusing to clear a different profession's dataset."}), 400

    file_path = _resolve_auto_extraction_export_path(clean_name)
    running_job = _get_running_ausbildungen_update_for_file(clean_name)
    if running_job and running_job.get("is_running"):
        return jsonify({"success": False, "message": "Cannot clear dataset while an update process is running."}), 400

    try:
        if file_path and file_path.exists():
            empty_df = pd.DataFrame(columns=list(EXCEL_EXPORT_COLUMNS))
            _write_quality_workbook(file_path, empty_df, sheet_name="Ausbildungsplätze")
        _invalidate_export_files_cache()

        export_files = _list_auto_extraction_export_files()
        cards = build_catalog_cards(export_files, active_job_lookup=_get_running_ausbildungen_update_for_file)
        updated_card = next((c for c in cards if c.get("catalog_id") == catalog_entry["id"]), None)
        scraped_count = sum(1 for c in cards if c.get("scraped"))
        total_leads = sum(int(c.get("row_count") or 0) for c in cards if c.get("scraped"))
        return jsonify({
            "success": True,
            "message": f"Cleared scraped data for '{catalog_entry['title']}'.",
            "card": updated_card,
            "summary": {
                "total_catalog": len(cards),
                "scraped_count": scraped_count,
                "not_scraped_count": len(cards) - scraped_count,
                "total_leads": total_leads,
            },
        })
    except Exception as exc:
        logger.error("Error clearing dataset %s: %s", filename, exc)
        return jsonify({"success": False, "message": str(exc)}), 500


@ausbildungen_bp.route("/api/ausbildungen/merge", methods=["POST"])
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

    from services.ausbildung_catalog import export_profession_key

    if len({p.resolve() for p in resolved_paths}) < 2:
        return jsonify({"success": False, "message": "At least 2 different files must be selected for merging."}), 400
    profession_keys = {p.name: export_profession_key(p.name) for p in resolved_paths}
    unknown = sorted(name for name, key in profession_keys.items() if not key)
    if unknown:
        return jsonify({
            "success": False,
            "message": f"Cannot determine the profession of: {', '.join(unknown)}. Only files of the same profession can be merged.",
        }), 400
    distinct_professions = sorted(set(profession_keys.values()))
    if len(distinct_professions) != 1:
        return jsonify({
            "success": False,
            "message": "Files from different professions cannot be merged: " + ", ".join(distinct_professions),
        }), 400
    profession_id = distinct_professions[0]
    if output_name and export_profession_key(f"{re.sub(r'[^\w\-_]', '_', output_name)}.xlsx") != profession_id:
        return jsonify({
            "success": False,
            "message": "The output file name must belong to the same profession as the merged files.",
        }), 400

    try:
        all_records: List[Dict] = []
        total_input_rows = 0

        for p in resolved_paths:
            recs = _load_spreadsheet_records(p)
            total_input_rows += len(recs)
            all_records.extend(recs)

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
            merged_filename = f"merged_{profession_id}_{timestamp_str}.xlsx"

        export_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR)
        merged_path = export_dir / merged_filename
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
