"""Background worker and campaign store for bulk email sending."""
from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta
import io
import json
import logging
import os
from pathlib import Path
import random
import re
import shutil
import threading
import time
from typing import Dict, List, Optional, Set, Tuple
import uuid

from flask import request
from pypdf import PdfReader, PdfWriter
from werkzeug.utils import secure_filename

from email_sender import EmailSender
from services.app_helpers import (
    _extract_company_from_row,
    _extract_email_from_row,
    _has_meaningful_text,
    _is_valid_email,
    _load_bulk_rows_from_upload,
    _normalize_email,
    _normalize_field_name,
    _parse_uploaded_attachments,
    _parse_uploaded_pdf_attachment,
    _render_email_template_with_row,
    _sanitize_pdf_name,
)
from services.pdf_session_store import (
    PDF_GENERATOR_OUTPUT_DIR,
    _restore_design_pdf_for_session,
    get_email_transfer_session,
)

logger = logging.getLogger(__name__)

EMAIL_CAMPAIGN_STORE_VERSION = 1
EMAIL_CAMPAIGN_STORE_FILE = Path("data") / "email_campaigns.json"
EMAIL_CAMPAIGN_ASSET_DIR = Path("data") / "email_campaign_assets"


def _empty_email_campaign_store() -> Dict:
    return {"version": EMAIL_CAMPAIGN_STORE_VERSION, "campaigns": []}
EMAIL_CAMPAIGN_ASSET_DIR.mkdir(parents=True, exist_ok=True)
ONE_DOCUMENT_ACTIONS = {"replace", "add"}
PDF_INVALID_FILENAME_CHARS_PATTERN = re.compile(r"[<>:\"/\\|?*\x00-\x1f]")
PDF_FILENAME_SPACE_PATTERN = re.compile(r"\s+")
PDF_FILENAME_DASH_PATTERN = re.compile(r"-{2,}")
WINDOWS_RESERVED_FILENAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

email_send_jobs_lock = threading.Lock()
email_send_jobs: Dict[str, Dict] = {}
_email_campaign_store_lock = threading.Lock()
_email_sender_default = None


def _get_campaign_store_path() -> Path:
    from services.campaign_store import CAMPAIGN_STORE_PATH
    return CAMPAIGN_STORE_PATH


def _normalize_campaign_anschreiben_metadata(raw: Optional[Dict]) -> Dict:
    data = raw if isinstance(raw, dict) else {}
    templates = [str(t) for t in (data.get("templates") or [""]) if t is not None] or [""]
    try:
        active_idx = int(data.get("active_template_index") or 0)
    except (TypeError, ValueError):
        active_idx = 0
    active_idx = max(0, min(active_idx, len(templates) - 1))
    return {
        "templates": templates,
        "active_template_index": active_idx,
        "layout_options": dict(data.get("layout_options") or {}),
        "filename_format": str(data.get("filename_format") or "{{Unternehmen}}").strip() or "{{Unternehmen}}",
        "design_pdf_path": str(data.get("design_pdf_path") or "").strip(),
    }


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
        return float(default)
    return parsed if parsed >= 0 else float(default)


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

    excluded_emails = {
        _normalize_email(e)
        for e in (payload.get("excluded_emails") or [])
        if _normalize_email(e)
    }
    if excluded_emails:
        rec_col = str(recipient_column or "").strip()
        source_rows = [
            row
            for row in source_rows
            if _normalize_email(
                (row.get(rec_col) if rec_col and isinstance(row, dict) else None)
                or _extract_email_from_row(row)
            ) not in excluded_emails
        ]
        if not source_rows:
            return {"success": False, "message": "Alle Empfänger wurden ausgeschlossen."}, 400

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
    raw_excluded = (request.form.get("excluded_emails") or "").strip()
    if raw_excluded:
        try:
            parsed_excluded = json.loads(raw_excluded)
            if isinstance(parsed_excluded, list):
                payload["excluded_emails"] = [str(x).strip() for x in parsed_excluded if str(x).strip()]
            else:
                payload["excluded_emails"] = []
        except Exception:
            payload["excluded_emails"] = [x.strip() for x in re.split(r"[,;\n]+", raw_excluded) if x.strip()]
    else:
        payload["excluded_emails"] = []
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

