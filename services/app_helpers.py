"""Shared lightweight helpers used across Blueprints and workers."""
from __future__ import annotations

import csv
import html
import io
import os
from pathlib import Path
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

from flask import render_template
import pandas as pd

EMAIL_TEMPLATE_VAR_PATTERN = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*[^{}]+?\s*\}\}")
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
PDF_FILENAME_SPACE_PATTERN = re.compile(r"\s+")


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
        supabase_url=os.getenv("VITE_SUPABASE_URL", os.getenv("SUPABASE_URL", "")),
        supabase_anon_key=os.getenv("VITE_SUPABASE_ANON_KEY", os.getenv("SUPABASE_ANON_KEY", "")),
    )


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
    raw = str(value or "").strip()
    clean = re.sub(r'[\\/*?:"<>|]', "", raw)
    clean = PDF_FILENAME_SPACE_PATTERN.sub("_", clean).strip("_.")
    return clean or fallback


def _sanitize_pdf_name(value, fallback: str) -> str:
    return _normalize_pdf_base_name(value, str(fallback or "").strip() or "dokument")


def _is_valid_email(value) -> bool:
    email = _normalize_email(value)
    return bool(email and "@" in email and not email.startswith("error:") and email != "captcha_failed")


def _extract_valid_emails_from_records(records: Iterable[Dict]) -> Set[str]:
    emails: Set[str] = set()
    for job in records:
        email = _normalize_email(job.get("email"))
        if email and "@" in email and not email.startswith("error:") and email != "captcha_failed":
            emails.add(email)
    return emails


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
        "company", "companyname", "unternehmen", "unternehmenname", "firma", "firmenname",
    }
    fallback_keys = {
        "arbeitgeber", "arbeitgebername", "betrieb", "betriebname",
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


def _render_email_template_with_row(template_text: str, row: Dict) -> str:
    row_data = row if isinstance(row, dict) else {}
    from services.contact_quality import collapse_legacy_greeting
    template_text = collapse_legacy_greeting(template_text or "", row_data)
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
