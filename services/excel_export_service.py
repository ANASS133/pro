"""Excel export, deduplication, merging, and quality workbook generation service."""
from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlparse

import pandas as pd

from scraper.application_form_discovery import normalize_job_opportunity_row

logger = logging.getLogger(__name__)

# Public Excel contract only. Backend/extraction records intentionally retain
# their richer schema and are projected to these columns only when writing XLSX.
EXCEL_EXPORT_COLUMNS: List[str] = [
    "title",
    "company",
    "arbeitsgeber",
    "city",
    "location",
    "start_date",
    "email",
    "email_type",
    "phone",
    "contact_person",
    "anrede",
    "job_listing_url",
    "employer_website",
    "direct_application_url",
    "form_link",
    "application_method",
    "source",
    "extraction_status",
]

BASE_DIR = Path(__file__).resolve().parent.parent
AUTO_EXTRACTION_EXPORT_DIR = BASE_DIR / "data" / "auto_extraction_exports"
DOWNLOAD_EXPORT_DIR = BASE_DIR / "data" / "downloads"
EXPORT_BACKUP_DIR = BASE_DIR / "data" / "export_backups"
GOOGLE_MAPS_EXPORT_DIR = BASE_DIR / "data" / "google_maps_exports"

_EXPORT_ROW_COUNT_CACHE: Dict[Tuple[str, int, int], int] = {}
_EXPORT_CACHE_LOCK = threading.Lock()
_EXPORT_FILES_LIST_CACHE: Dict[str, Any] = {"timestamp": 0.0, "result": []}


def _resolve_dir(attr_name: str, default: Path) -> Path:
    app_mod = sys.modules.get("app")
    if app_mod is not None and hasattr(app_mod, attr_name):
        return Path(getattr(app_mod, attr_name))
    return default


def _format_auto_export_domain_name(file_path: Path) -> str:
    stem = str(file_path.stem or "").strip()
    if not stem:
        return "unbekannt"

    parts = stem.split("_")
    if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
        parts = parts[2:]
    if parts and re.fullmatch(r"[0-9a-fA-F]{8}", parts[-1]):
        parts = parts[:-1]

    normalized = " ".join(part for part in parts if part).strip().lower()
    if normalized.startswith("ausbildung als ausbildung "):
        normalized = "ausbildung als " + normalized[len("ausbildung als ausbildung "):]
    if normalized.startswith("ausbildungsplatz als ausbildungsplatz "):
        normalized = "ausbildungsplatz als " + normalized[len("ausbildungsplatz als ausbildungsplatz "):]
    return normalized or stem.replace("_", " ").strip().lower() or "unbekannt"


def _count_auto_export_rows(file_path: Path) -> Optional[int]:
    try:
        stat = file_path.stat()
        cache_key = (str(file_path.resolve()), stat.st_mtime_ns, stat.st_size)
        with _EXPORT_CACHE_LOCK:
            if cache_key in _EXPORT_ROW_COUNT_CACHE:
                return _EXPORT_ROW_COUNT_CACHE[cache_key]

        suffix = str(file_path.suffix or "").lower()
        count = None

        if suffix == ".csv":
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    lines = sum(1 for line in f if line.strip())
                    count = max(0, lines - 1)
            except Exception:
                count = int(pd.read_csv(file_path).shape[0])

        elif suffix in {".xlsx", ".xls"}:
            try:
                import openpyxl
                wb = openpyxl.load_workbook(file_path, read_only=True, keep_links=False)
                sheet = wb.active
                if sheet and sheet.max_row is not None:
                    count = max(0, sheet.max_row - 1)
                wb.close()
            except Exception:
                pass

            if count is None:
                try:
                    df = pd.read_excel(file_path)
                    count = int(df.shape[0])
                except Exception:
                    pass

        if count is not None:
            with _EXPORT_CACHE_LOCK:
                _EXPORT_ROW_COUNT_CACHE[cache_key] = count
            return count

    except Exception as exc:
        logger.warning("Could not count rows for auto extraction export %s: %s", file_path, exc)
    return None


def _list_auto_extraction_export_files() -> List[Dict]:
    export_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR)
    now = time.time()
    with _EXPORT_CACHE_LOCK:
        if (
            _EXPORT_FILES_LIST_CACHE.get("dir") == str(export_dir)
            and now - _EXPORT_FILES_LIST_CACHE["timestamp"] < 3.0
        ):
            return [dict(item) for item in _EXPORT_FILES_LIST_CACHE["result"]]

    exports: List[Dict] = []
    supported_suffixes = {".xlsx", ".xls", ".csv"}

    if not export_dir.exists():
        return exports

    try:
        paths = sorted(
            export_dir.iterdir(),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except Exception:
        paths = []

    for file_path in paths:
        if not file_path.is_file():
            continue
        if str(file_path.suffix or "").lower() not in supported_suffixes:
            continue

        row_count = _count_auto_export_rows(file_path)
        exports.append(
            {
                "filename": file_path.name,
                "domain_name": _format_auto_export_domain_name(file_path),
                "row_count": row_count,
                "row_count_display": row_count if row_count is not None else "k. A.",
                "modified_at": datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%d.%m.%Y %H:%M"),
                "size_kb": round(file_path.stat().st_size / 1024, 1),
            }
        )

    with _EXPORT_CACHE_LOCK:
        _EXPORT_FILES_LIST_CACHE["dir"] = str(export_dir)
        _EXPORT_FILES_LIST_CACHE["timestamp"] = now
        _EXPORT_FILES_LIST_CACHE["result"] = exports

    return exports


def _invalidate_export_files_cache() -> None:
    with _EXPORT_CACHE_LOCK:
        _EXPORT_FILES_LIST_CACHE["timestamp"] = 0.0
        _EXPORT_FILES_LIST_CACHE["result"] = []


def _resolve_auto_extraction_export_path(filename: str) -> Optional[Path]:
    candidate_name = str(filename or "").strip()
    if not candidate_name:
        return None

    base_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR).resolve()
    try:
        resolved = (base_dir / candidate_name).resolve()
    except Exception:
        return None

    try:
        resolved.relative_to(base_dir)
    except ValueError:
        return None

    return resolved if resolved.exists() and resolved.is_file() else None


def _load_spreadsheet_records(file_path: Path) -> List[Dict]:
    suffix = str(file_path.suffix or "").lower()
    if suffix == ".csv":
        df = pd.read_csv(file_path, dtype=str)
    elif suffix in {".xlsx", ".xls"}:
        df = pd.read_excel(file_path, dtype=str)
    else:
        raise ValueError(f"Unsupported spreadsheet type: {file_path.suffix}")

    df = df.fillna("")
    rows: List[Dict] = []
    columns = [str(column).strip() for column in df.columns]
    for _, row in df.iterrows():
        record = {column: str(row.get(column, "")).strip() for column in columns if column}
        if any(record.values()):
            rows.append(record)
    return rows


def _is_valid_export_url(value: Any) -> bool:
    candidate = str(value or "").strip()
    if not candidate or candidate.lower() in {"nan", "none", "null", "#"}:
        return False
    if any(candidate.lower().startswith(prefix) for prefix in ("javascript:", "mailto:", "data:", "blob:")):
        return False
    try:
        parsed = urlparse(candidate)
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower()
    if "@" in (parsed.netloc or "") or "." not in host or host.startswith(("mailto", "tel")):
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc) and " " not in candidate


def _first_valid_export_url(*values: Any) -> str:
    for value in values:
        candidate = str(value or "").strip()
        if _is_valid_export_url(candidate):
            return candidate
    return ""


def _neutralize_excel_formula(value: Any) -> Any:
    """Keep untrusted export text from being interpreted as a spreadsheet formula."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip()
    if stripped.startswith(("=", "+", "-", "@")):
        leading_space_count = len(value) - len(stripped)
        return value[:leading_space_count] + "'" + stripped
    return value


def _build_excel_export_dataframe(
    records: Iterable[Dict],
    include_diagnostic_columns: bool = False,
) -> pd.DataFrame:
    """Project rich job records into the exact Excel-only 18-column contract after cross-employer contamination check."""
    from services.contamination_detector import (
        detect_and_clean_cross_employer_contamination,
        is_url_compatible_with_job,
    )
    from services.data_validator import validate_application_url
    from services.application_url_validator import is_structural_generic_homepage
    from services.contact_quality import assess_record

    input_records = [dict(r) for r in (records or []) if isinstance(r, dict)]
    quality_records: List[Dict] = []
    cleaned_records, _ = detect_and_clean_cross_employer_contamination(input_records)

    rows: List[Dict] = []
    for raw_record in cleaned_records:
        if not isinstance(raw_record, dict):
            continue
        normalized = normalize_job_opportunity_row(raw_record)

        normalized["job_listing_url"] = _first_valid_export_url(
            normalized.get("job_listing_url"),
            raw_record.get("job_listing_url"),
            raw_record.get("url"),
            raw_record.get("original_url"),
        )
        normalized["employer_website"] = _first_valid_export_url(
            normalized.get("employer_website"),
            normalized.get("employer_website_url"),
            raw_record.get("employer_website"),
            raw_record.get("employer_website_url"),
            raw_record.get("website"),
            raw_record.get("company_website"),
        )
        normalized["form_link"] = _first_valid_export_url(
            normalized.get("form_link"),
        )
        normalized["direct_application_url"] = _first_valid_export_url(
            normalized.get("direct_application_url"),
            normalized.get("form_link"),
        )
        if normalized["direct_application_url"]:
            d_url = normalized["direct_application_url"]
            is_app_valid, _, _ = validate_application_url(d_url)
            is_azubiyo_wrapper = "azubiyo.de/stellenanzeigen/" in d_url.lower() and d_url.lower().rstrip("/").endswith("/bewerben")
            if not is_app_valid or is_structural_generic_homepage(d_url) or is_azubiyo_wrapper:
                if is_structural_generic_homepage(d_url) and not normalized["employer_website"]:
                    normalized["employer_website"] = d_url
                normalized["direct_application_url"] = ""
                if normalized["form_link"] == d_url:
                    normalized["form_link"] = ""

        if not normalized["direct_application_url"] and raw_record.get("validation_status") != "rejected_contamination":
            excluded_destinations = {
                normalized.get("job_listing_url"),
                normalized.get("employer_website"),
            }
            for legacy_link in (raw_record.get("bewerbung_link"), raw_record.get("apply_url")):
                candidate = _first_valid_export_url(legacy_link)
                if candidate and candidate not in excluded_destinations:
                    is_azubiyo_wrapper = "azubiyo.de/stellenanzeigen/" in candidate.lower() and candidate.lower().rstrip("/").endswith("/bewerben")
                    if is_azubiyo_wrapper:
                        continue
                    if is_structural_generic_homepage(candidate):
                        if not normalized["employer_website"]:
                            normalized["employer_website"] = candidate
                        continue
                    ok_app, clean_cand, _ = validate_application_url(candidate)
                    if not ok_app:
                        continue
                    ok_leg, _ = is_url_compatible_with_job(
                        clean_cand,
                        company=str(normalized.get("company") or ""),
                        job_listing_url=str(normalized.get("job_listing_url") or ""),
                    )
                    if ok_leg:
                        normalized["direct_application_url"] = clean_cand
                        break
        normalized = assess_record(normalized)

        if normalized.get("direct_application_url"):
            if normalized.get("email"):
                normalized["application_method"] = "both"
            elif str(normalized.get("application_method") or "").lower() in {"", "none", "unknown"}:
                normalized["application_method"] = "external_link"

        src_name = str(normalized.get("source") or "").lower()
        if src_name == "ausbildung.de" and normalized.get("email"):
            normalized["direct_application_url"] = ""
            normalized["form_link"] = ""

        ex_status = str(normalized.get("extraction_status") or "").strip().lower()
        ap_method = str(normalized.get("application_method") or "").strip().lower()
        has_em = bool(normalized.get("email") and "@" in str(normalized.get("email")))
        has_app_url = bool(normalized.get("direct_application_url"))
        has_fm = bool(normalized.get("form_link")) or has_app_url

        if ex_status == "verified_email" and not has_em:
            normalized["extraction_status"] = "manual_review_required"
        elif ex_status == "verified_application_link" and not has_app_url:
            normalized["extraction_status"] = "manual_review_required"
        elif ex_status == "verified_application_form" and not has_fm:
            normalized["extraction_status"] = "manual_review_required"

        if ap_method == "portal_login_required" and not (has_app_url or has_fm):
            normalized["application_method"] = "unknown"
            normalized["bewerbung_art"] = "Unbekannt"
            if normalized.get("extraction_status") in ("completed", "verified_application_link", "verified_application_form"):
                normalized["extraction_status"] = "manual_review_required"

        target_cols = list(EXCEL_EXPORT_COLUMNS)
        if include_diagnostic_columns:
            for extra_c in (
                "application_url_original",
                "application_url_final",
                "application_url_type",
                "application_url_verified",
                "application_url_validation_reason",
                "application_url_redirect_chain",
                "application_url_job_match",
                "application_url_employer_match",
                "employer_website_url",
                "search_query",
                "normalized_requested_occupation",
                "detected_job_occupation",
                "occupation_match_type",
                "relevance_score",
                "relevance_decision_reason",
            ):
                if extra_c not in target_cols:
                    target_cols.append(extra_c)

        rows.append({
            column: _neutralize_excel_formula(normalized.get(column, ""))
            for column in target_cols
        })
        quality_records.append(normalized)

    final_cols = list(EXCEL_EXPORT_COLUMNS)
    if include_diagnostic_columns and rows:
        final_cols = list(rows[0].keys())
    df = pd.DataFrame(rows, columns=final_cols)
    df.attrs["quality_records"] = quality_records
    return df


def _export_quality_metrics(df: pd.DataFrame) -> Dict[str, Any]:
    from services.contact_quality import quality_metrics
    return quality_metrics(df.attrs.get("quality_records") or [])


def _write_quality_workbook(
    file_path: Path,
    df: pd.DataFrame,
    sheet_name: str = "Stellenangebote",
    extra_sheets: Optional[List[Tuple[str, pd.DataFrame]]] = None,
) -> Dict[str, Any]:
    from services.contact_quality import (
        EVIDENCE_COLUMNS, REJECTED_COLUMNS, evidence_rows, metrics_rows, rejected_rows,
    )
    records = df.attrs.get("quality_records") or []
    metrics = _export_quality_metrics(df)
    with pd.ExcelWriter(file_path, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=sheet_name[:31], index=False)
        for name, frame in extra_sheets or []:
            frame.to_excel(writer, sheet_name=name[:31], index=False)
        pd.DataFrame(evidence_rows(records), columns=EVIDENCE_COLUMNS).map(
            _neutralize_excel_formula).to_excel(writer, sheet_name="Kontaktnachweise", index=False)
        pd.DataFrame(rejected_rows(records), columns=REJECTED_COLUMNS).map(
            _neutralize_excel_formula).to_excel(writer, sheet_name="Abgelehnte Kontakte", index=False)
        pd.DataFrame(metrics_rows(metrics), columns=["metric", "value"]).to_excel(
            writer, sheet_name="Qualität", index=False)
    return metrics


def _write_spreadsheet_records(file_path: Path, records: List[Dict]) -> None:
    suffix = str(file_path.suffix or "").lower()
    if suffix == ".csv":
        df = pd.DataFrame(records or [])
        df.to_csv(file_path, index=False, encoding="utf-8")
        return
    if suffix in {".xlsx", ".xls"}:
        df = _build_excel_export_dataframe(records)
        _write_quality_workbook(file_path, df)
        return
    raise ValueError(f"Unsupported spreadsheet type: {file_path.suffix}")


def _build_job_dedupe_key(job: Dict) -> str:
    """Builds a unique deduplication key for job opportunities without dropping unique vacancies."""
    if not isinstance(job, dict):
        return f"invalid:{id(job)}"

    for id_field in ("refnr", "job_id", "reference", "id", "external_id"):
        val = job.get(id_field)
        if val:
            source = str(job.get("source") or "").strip().lower()
            return f"ref:{source}:{str(val).strip().lower()}"

    company = str(job.get("company") or "").strip().lower()
    title = str(job.get("title") or "").strip().lower()
    loc = str(job.get("city") or job.get("location") or "").strip().lower()
    start = str(job.get("start_date") or "").strip().lower()
    if start in {"n/a", "nan", "none", "k. a.", "k.a."}:
        start = ""

    if company and title:
        return f"tuple:{company}|{title}|{loc}|{start}"

    url = str(job.get("apply_url") or job.get("form_link") or job.get("url") or "").strip().lower()
    if url:
        return f"url:{url}"

    return f"obj:{id(job)}"


def _is_placeholder_field_value(val: Any) -> bool:
    if val is None:
        return True
    s = str(val).strip()
    if not s:
        return True
    lower = s.lower()
    if lower in {"n/a", "k. a.", "k.a.", "none", "null", "nan", "unbekannt", "unknown", "keine", "kein email gefunden"}:
        return True
    if lower.startswith("error:"):
        return True
    return False


def _enrich_existing_record(target: Dict, incoming: Dict) -> bool:
    changed = False
    enrichable_fields = (
        "email", "phone", "contact_person", "arbeitsgeber",
        "employer_website", "direct_application_url", "form_link",
        "job_listing_url", "postal_code", "city", "location",
        "start_date", "published_date",
    )
    for field in enrichable_fields:
        incoming_val = incoming.get(field)
        if _is_placeholder_field_value(incoming_val):
            continue
        if field == "email" and "@" not in str(incoming_val):
            continue
        if _is_placeholder_field_value(target.get(field)):
            target[field] = incoming_val
            changed = True

    if changed:
        rewritten = normalize_job_opportunity_row(target)
        target.update(rewritten)
    return changed


def _extract_arbeitsagentur_ref_from_url(url_value: Any) -> str:
    s = str(url_value or "").strip()
    if not s:
        return ""
    m = re.search(r"/jobdetail/([^/?#]+)", s, flags=re.IGNORECASE)
    return m.group(1).strip().lower() if m else ""


def _build_known_job_index(existing_rows: List[Dict]) -> Dict[str, Set[str]]:
    urls: Set[str] = set()
    refs: Set[str] = set()
    tuples: Set[str] = set()
    complete_keys: Set[str] = set()

    for row in existing_rows or []:
        if not isinstance(row, dict):
            continue
        has_valid_contact = (
            (not _is_placeholder_field_value(row.get("email")) and "@" in str(row.get("email") or ""))
            or not _is_placeholder_field_value(row.get("direct_application_url"))
            or not _is_placeholder_field_value(row.get("form_link"))
        )
        dedupe_key = _build_job_dedupe_key(row)
        if has_valid_contact:
            complete_keys.add(dedupe_key)

        for uf in ("job_listing_url", "url", "original_url", "apply_url"):
            u = str(row.get(uf) or "").strip().lower().rstrip("/")
            if u and u not in {"n/a", "none"}:
                if has_valid_contact:
                    urls.add(u)
                ref_from_url = _extract_arbeitsagentur_ref_from_url(u)
                if ref_from_url and has_valid_contact:
                    refs.add(ref_from_url)

        for rf in ("refnr", "reference", "job_id", "external_id"):
            rv = str(row.get(rf) or "").strip().lower()
            if rv and rv not in {"n/a", "none", "k. a."} and has_valid_contact:
                refs.add(rv)

        company = str(row.get("company") or "").strip().lower()
        title = str(row.get("title") or "").strip().lower()
        city = str(row.get("city") or row.get("location") or "").strip().lower()
        if company and title and company not in {"n/a", "unbekannt"} and has_valid_contact:
            tuples.add(f"{company}|{title}|{city}")

    return {"urls": urls, "refs": refs, "tuples": tuples, "complete_keys": complete_keys}


def _is_job_already_in_index(job_row: Dict, index: Dict[str, Set[str]]) -> bool:
    if not isinstance(job_row, dict) or not index:
        return False

    dk = _build_job_dedupe_key(job_row)
    if dk in index.get("complete_keys", set()):
        return True

    for rf in ("reference", "refnr", "job_id", "external_id"):
        rv = str(job_row.get(rf) or "").strip().lower()
        if rv and rv not in {"n/a", "none", "k. a."} and rv in index.get("refs", set()):
            return True

    for uf in ("url", "job_listing_url", "original_url", "apply_url"):
        u = str(job_row.get(uf) or "").strip().lower().rstrip("/")
        if u and u in index.get("urls", set()):
            return True
        ref_from_url = _extract_arbeitsagentur_ref_from_url(u)
        if ref_from_url and ref_from_url in index.get("refs", set()):
            return True

    company = str(job_row.get("company") or "").strip().lower()
    title = str(job_row.get("title") or "").strip().lower()
    city = str(job_row.get("city") or job_row.get("location") or "").strip().lower()
    if company and title and f"{company}|{title}|{city}" in index.get("tuples", set()):
        return True

    return False


def _row_needs_enrichment(row: Dict) -> bool:
    if not isinstance(row, dict):
        return False
    email_val = str(row.get("email") or "").strip()
    has_valid_email = bool(email_val and "@" in email_val and not email_val.lower().startswith("error:"))
    has_app_url = not _is_placeholder_field_value(row.get("direct_application_url")) or not _is_placeholder_field_value(row.get("form_link"))
    if has_valid_email or has_app_url:
        return False
    has_crawlable_url = (
        not _is_placeholder_field_value(row.get("job_listing_url"))
        or not _is_placeholder_field_value(row.get("url"))
        or not _is_placeholder_field_value(row.get("employer_website"))
    )
    return has_crawlable_url


def _merge_job_records(existing_rows: List[Dict], new_rows: List[Dict]) -> List[Dict]:
    from services.vacancy_identity import merge_vacancies
    normalized = [normalize_job_opportunity_row(row)
                  for row in list(existing_rows or []) + list(new_rows or []) if isinstance(row, dict)]
    return merge_vacancies(normalized)


_merge_records_by_email = _merge_job_records


def _prepare_download_jobs(
    jobs: Iterable[Dict],
    emails_only: bool = False,
    filter_mode: Optional[str] = None,
) -> List[Dict]:
    filtered: List[Dict] = []
    seen_identifiers: Set[str] = set()

    for job in jobs:
        if not isinstance(job, dict):
            continue

        row = normalize_job_opportunity_row(job)
        dedupe_key = _build_job_dedupe_key(row)
        if dedupe_key in seen_identifiers:
            continue
        seen_identifiers.add(dedupe_key)

        src = str(job.get("source") or "").lower()
        if ("maps" in src or "google" in src) and job.get("is_verified_vacancy") is False:
            continue

        has_valid_email = bool(row.get("email") and "@" in str(row.get("email")))
        has_verified_form = bool(row.get("has_form"))
        app_method = str(row.get("application_method") or "unknown").lower()

        if emails_only and not has_valid_email:
            continue

        if filter_mode:
            f = str(filter_mode).lower().strip()
            if f in {"email", "emails"} and not (app_method == "email" or (has_valid_email and not has_verified_form)):
                continue
            elif f in {"form", "online", "online-formular"} and not (app_method in {"form", "external_link"} or (has_verified_form and not has_valid_email)):
                continue
            elif f in {"both", "beide"} and not (app_method == "both" or (has_valid_email and (has_verified_form or row.get("direct_application_url")))):
                continue
            elif f in {"missing", "unknown", "none", "ohne"} and not (app_method == "unknown" or (not has_valid_email and not has_verified_form and not row.get("direct_application_url"))):
                continue

        filtered.append(row)

    return filtered


def _sanitize_export_slug(value: str, fallback: str = "export") -> str:
    raw = (value or "").strip().lower()
    sanitized = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    return sanitized or fallback


def _build_download_filename(keyword: str, fallback: str) -> str:
    raw = str(keyword or "").strip()
    cleaned = re.sub(r'[<>:"/\\|?*]+', " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    return f"{cleaned or fallback}.xlsx"


def _backup_export_file(file_path: Path) -> Optional[Path]:
    try:
        if not file_path.exists():
            return None
        backup_dir = _resolve_dir("EXPORT_BACKUP_DIR", EXPORT_BACKUP_DIR)
        target_dir = backup_dir / datetime.now().strftime("%Y%m%d_%H%M%S")
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / file_path.name
        shutil.copy2(file_path, target)
        return target
    except Exception as exc:
        logger.warning("Could not back up %s before moving rows: %s", file_path, exc)
        return None


def _employment_export_filename(keyword: str, catalog_entry: Optional[Dict] = None) -> str:
    core = str((catalog_entry or {}).get("title") or keyword or "").strip()
    core = re.sub(r"^\s*ausbildung\s+(?:als|zum|zur|f(?:ü|ue)r)\s+", "", core, flags=re.I)
    slug = _sanitize_export_slug(core.replace("ü", "ue").replace("ö", "oe").replace("ä", "ae").replace("ß", "ss"),
                                 fallback="stellen")
    return f"stellen_{slug}.xlsx"


def _split_rows_by_vacancy_type(rows: List[Dict]) -> Tuple[List[Dict], List[Dict]]:
    from services.contact_quality import classify_vacancy_type
    ausbildung: List[Dict] = []
    employment: List[Dict] = []
    for row in rows:
        (employment if classify_vacancy_type(row) == "employment" else ausbildung).append(row)
    return ausbildung, employment


def _save_auto_extraction_export_records(
    records: List[Dict],
    keyword: str,
    fallback_slug: str,
    suffix: str = "",
    unconfirmed_records: Optional[List[Dict]] = None,
    mode: Optional[str] = None,
    include_cached_unconfirmed: bool = False,
    search_run_id: Optional[str] = None,
) -> Path:
    if search_run_id:
        from services.search_exports import save_run_export
        return save_run_export(records, keyword, search_run_id, _build_excel_export_dataframe,
                               metadata={"mode": mode or "", "export_kind": "search_run"})
    from services.ausbildung_catalog import match_catalog_entry

    export_dir = _resolve_dir("AUTO_EXTRACTION_EXPORT_DIR", AUTO_EXTRACTION_EXPORT_DIR)
    mode_clean = str(mode or "").strip().lower()
    if mode_clean == "arbeit":
        records = [dict(r, search_mode=r.get("search_mode") or "arbeit") for r in (records or []) if isinstance(r, dict)]
    catalog_entry = match_catalog_entry(keyword)
    export_dir.mkdir(parents=True, exist_ok=True)
    if catalog_entry:
        file_path = export_dir / catalog_entry["filename"]
    else:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        slug = _sanitize_export_slug(keyword, fallback=fallback_slug)
        normalized_suffix = str(suffix or "").strip()
        file_stem = f"{timestamp}_{slug}"
        if normalized_suffix:
            file_stem = f"{file_stem}_{normalized_suffix}"

        file_path = export_dir / f"{file_stem}.xlsx"

    confirmed_rows: List[Dict] = []
    unconfirmed_rows: List[Dict] = list(unconfirmed_records or [])

    for r in (records or []):
        src = str(r.get("source") or "").lower()
        is_maps = "maps" in src or "google" in src or bool(r.get("maps_url"))

        if is_maps:
            if r.get("is_verified_vacancy") is True or r.get("opportunity_type") == "VERIFIED_AUSBILDUNG":
                confirmed_rows.append(normalize_job_opportunity_row(r))
            elif r.get("opportunity_type") == "POTENTIAL_EMPLOYER":
                unconfirmed_rows.append(dict(r))
            else:
                emails_val = r.get("email") or (
                    ", ".join(r.get("emails", [])) if isinstance(r.get("emails"), list) else ""
                )
                unconfirmed_rows.append({
                    "Unternehmen": r.get("company") or r.get("name") or "",
                    "Kategorie/Branche": r.get("target_category") or r.get("category") or "",
                    "Adresse": r.get("location") or r.get("address") or "",
                    "Stadt": r.get("city") or "",
                    "Website": r.get("website") or r.get("url") or "",
                    "E-Mail": emails_val,
                    "Telefon": r.get("phone") or "",
                    "Quelle": "Google Maps",
                    "Status": r.get("status") or "Unbestätigt: Keine verifizierte Ausschreibung",
                    "Verifizierungs-Notiz": r.get("verification_notes") or "Keine passende Ausbildung auf Website gefunden",
                    "Relevanz-Score": r.get("smart_relevance_score") or r.get("profession_relevance") or "",
                    "Google Maps URL": r.get("maps_url") or "",
                })
        else:
            confirmed_rows.append(normalize_job_opportunity_row(r))

    targets: List[Tuple[Path, List[Dict], str, bool]] = []
    primary_path = file_path
    if catalog_entry:
        ausbildung_rows, employment_rows = _split_rows_by_vacancy_type(confirmed_rows)
        if ausbildung_rows or (not employment_rows and (file_path.exists() or unconfirmed_rows)):
            targets.append((file_path, ausbildung_rows, "Ausbildungsplätze", True))
        if employment_rows:
            emp_path = export_dir / _employment_export_filename(keyword, catalog_entry)
            targets.append((emp_path, employment_rows, "Stellenangebote", False))
            if len(employment_rows) >= len(ausbildung_rows):
                primary_path = emp_path
    else:
        targets.append((file_path, confirmed_rows, "Ausbildungsplätze" if mode_clean != "arbeit" else "Stellenangebote", True))

    unconfirmed_frame: Optional[pd.DataFrame] = None
    if unconfirmed_rows:
        seen_unconfirmed = set()
        deduped_unconfirmed = []
        for item in unconfirmed_rows:
            key = (
                str(item.get("Unternehmen") or item.get("company") or "").lower(),
                str(item.get("Website") or item.get("website") or "").lower(),
            )
            if key not in seen_unconfirmed:
                seen_unconfirmed.add(key)
                deduped_unconfirmed.append({
                    "Unternehmen": item.get("Unternehmen") or item.get("company") or "",
                    "Kategorie/Branche": item.get("Kategorie/Branche") or item.get("target_category") or "",
                    "Adresse": item.get("Adresse") or item.get("location") or item.get("address") or "",
                    "Stadt": item.get("Stadt") or item.get("city") or "",
                    "Website": item.get("Website") or item.get("website") or item.get("url") or "",
                    "E-Mail": item.get("E-Mail") or item.get("email") or "",
                    "Telefon": item.get("Telefon") or item.get("phone") or "",
                    "Quelle": "Google Maps",
                    "Status": item.get("Status") or item.get("status") or "Unbestätigt: Keine verifizierte Ausschreibung",
                    "Verifizierungs-Notiz": item.get("Verifizierungs-Notiz") or item.get("verification_notes") or "Keine passende Ausbildung auf Website gefunden",
                    "Relevanz-Score": item.get("Relevanz-Score") or item.get("smart_relevance_score") or "",
                    "Google Maps URL": item.get("Google Maps URL") or item.get("maps_url") or "",
                })
        unconfirmed_export_rows = [{
            "title": "Unbestätigter Ausbildungsbetrieb",
            "company": item.get("Unternehmen") or "",
            "city": item.get("Stadt") or "",
            "location": item.get("Adresse") or "",
            "email": item.get("E-Mail") or "",
            "phone": item.get("Telefon") or "",
            "employer_website": item.get("Website") or "",
            "source": item.get("Quelle") or "Google Maps",
            "extraction_status": item.get("Status") or "unconfirmed",
        } for item in deduped_unconfirmed]
        unconfirmed_frame = _build_excel_export_dataframe(unconfirmed_export_rows)

    if catalog_entry and file_path.exists():
        try:
            existing_catalog_rows = _load_spreadsheet_records(file_path)
            _, moved_rows = _split_rows_by_vacancy_type(
                [normalize_job_opportunity_row(r) for r in existing_catalog_rows]
            )
            if moved_rows:
                _backup_export_file(file_path)
                emp_path = export_dir / _employment_export_filename(keyword, catalog_entry)
                emp_target = next((t for t in targets if t[0] == emp_path), None)
                if emp_target is None:
                    targets.append((emp_path, [], "Stellenangebote", False))
                    emp_target = targets[-1]
                emp_target[1].extend(moved_rows)
                if not any(t[0] == file_path for t in targets):
                    targets.insert(0, (file_path, [], "Ausbildungsplätze", True))
                logger.info("Moved %d direct-employment rows from %s to %s",
                            len(moved_rows), file_path.name, emp_path.name)
        except Exception as split_err:
            logger.warning("Could not separate employment rows in %s: %s", file_path.name, split_err)

    for target_path, target_rows, sheet_name, with_unconfirmed in targets:
        rows_to_write = list(target_rows)
        is_canonical = bool(catalog_entry) or target_path.name.startswith("stellen_")
        if is_canonical and not target_path.exists():
            rows_to_write = _merge_records_by_email([], rows_to_write)
        if is_canonical and target_path.exists():
            try:
                existing_rows = _load_spreadsheet_records(target_path)
                if catalog_entry and target_path == file_path:
                    existing_rows, _ = _split_rows_by_vacancy_type(
                        [normalize_job_opportunity_row(r) for r in existing_rows]
                    )
                if not rows_to_write and existing_rows:
                    rows_to_write = list(existing_rows)
                else:
                    rows_to_write = _merge_records_by_email(existing_rows, rows_to_write)
            except Exception as merge_err:
                logger.warning("Could not merge existing canonical export %s: %s", target_path.name, merge_err)
        if catalog_entry and not rows_to_write and not (with_unconfirmed and unconfirmed_frame is not None) and not target_path.exists():
            continue
        df_confirmed = _build_excel_export_dataframe(rows_to_write)
        extra = []
        if with_unconfirmed and unconfirmed_frame is not None:
            extra.append(("Unbestätigte Betriebe (Maps)", unconfirmed_frame))
        _write_quality_workbook(target_path, df_confirmed, sheet_name=sheet_name, extra_sheets=extra)

    _invalidate_export_files_cache()
    return primary_path
