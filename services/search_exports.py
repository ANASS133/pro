"""Run-scoped, atomic search snapshots. Never reads a catalog or the shared cache."""
import copy
import hashlib
import json
import os
import re
import uuid
from collections import defaultdict
from pathlib import Path

import pandas as pd

from services.contact_quality import classify_vacancy_type, evidence_rows, EVIDENCE_COLUMNS, rejected_rows, REJECTED_COLUMNS
from services.vacancy_identity import merge_vacancies, opportunity_kind

SEARCH_EXPORT_DIR = (Path("data") / "search_exports").resolve()
EXPORT_FILTERS = {"all", "email", "form", "both", "missing"}
_EXPORT_FILTER_ALIASES = {
    "": "all",
    "all": "all",
    "alle": "all",
    "email": "email",
    "emails": "email",
    "e-mail": "email",
    "email_only": "email",
    "emails_only": "email",
    "form": "form",
    "forms": "form",
    "online": "form",
    "online-formular": "form",
    "external_link": "form",
    "both": "both",
    "beide": "both",
    "missing": "missing",
    "none": "missing",
    "unknown": "missing",
    "ohne": "missing",
}


def normalize_export_filter(raw_filter, emails_only: bool = False) -> str:
    """Normalize UI / query export filter aliases to canonical EXPORT_FILTERS."""
    if emails_only:
        return "email"
    key = str(raw_filter if raw_filter is not None else "all").strip().lower()
    if key in _EXPORT_FILTER_ALIASES:
        return _EXPORT_FILTER_ALIASES[key]
    raise ValueError(f"Unknown search export filter: {raw_filter}")


def _excel_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _contact_category(row):
    raw_email = str(row.get("email") or "").strip()
    email = bool(
        raw_email
        and "@" in raw_email
        and not raw_email.lower().startswith("error:")
    )
    form = bool(row.get("has_form") is True or str(row.get("form_link") or "").strip().startswith(("http://", "https://")))
    if email and form:
        return "both"
    if email:
        return "email"
    if form:
        return "form"
    return "missing"


def contact_extraction_pending(row):
    status = str(row.get("extraction_status") or "").lower()
    return (
        opportunity_kind(row) == "PUBLISHED_VACANCY"
        and not row.get("email")
        and not row.get("extraction_method")
        and status in {"", "pending", "not_started", "discovered", "details_pending"}
        and row.get("email_extracted") is not True
    )


def prepare_run_rows(records, run_id, selected_sources=None):
    rows = []
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("search_run_id") and record["search_run_id"] != run_id:
            raise ValueError("A record belongs to a different search run")
        if selected_sources is not None:
            from services.search_sources import SOURCES
            def normalized(value):
                return re.sub(r"[^a-z0-9]", "", str(value).lower())
            aliases = {normalized(key): key for key in SOURCES}
            aliases.update({normalized(value["label"]): key for key, value in SOURCES.items()})
            aliases.update({"ihkde": "ihk", "azubiyode": "azubiyo", "ausbildungde": "ausbildung_de",
                            "aubiplusde": "aubi_plus", "arbeitsagentur": "arbeitsagentur"})
            ids = record.get("source_ids") or [aliases.get(normalized(value)) for value in str(record.get("source") or "").split(";")]
            if not ids or any(source not in selected_sources for source in ids):
                raise ValueError("A record's source was not selected for this search run")
        row = copy.deepcopy(record)
        row["search_run_id"] = run_id
        row["opportunity_type"] = opportunity_kind(row)
        if row["opportunity_type"] == "POTENTIAL_EMPLOYER":
            row["vacancy_type"] = "potential_employer"
        rows.append(row)
    return merge_vacancies(rows)


def save_run_export(records, keyword, run_id, dataframe_builder, metadata=None):
    if not run_id:
        raise ValueError("search_run_id is required")
    rows = prepare_run_rows(records, run_id, (metadata or {}).get("selected_sources"))
    filter_mode = normalize_export_filter(
        (metadata or {}).get("filter", "all"),
        emails_only=bool((metadata or {}).get("emails_only")),
    )
    groups = {"Ausbildungsplätze": [], "Stellenangebote": [], "Potenzielle Arbeitgeber": []}
    for row in rows:
        sheet = ("Potenzielle Arbeitgeber" if opportunity_kind(row) == "POTENTIAL_EMPLOYER" else
                 "Ausbildungsplätze" if classify_vacancy_type(row) == "ausbildung" else "Stellenangebote")
        groups[sheet].append(row)
    frames, quality = {}, []
    stats = defaultdict(lambda: {"rows": 0, "raw_email_rows": 0, "exported_email_rows": 0,
                                 "rejected_email_rows": 0, "contact_extraction_pending_rows": 0})
    for name, members in groups.items():
        frame = dataframe_builder(members)
        normalized = frame.attrs.get("quality_records", [])
        if filter_mode != "all":
            indices = [i for i, row in enumerate(normalized) if _contact_category(row) == filter_mode]
            frame = frame.iloc[indices].reset_index(drop=True)
            members = [members[i] for i in indices]
            normalized = [normalized[i] for i in indices]
            groups[name] = members
        # Classification and run identity are recorded separately to preserve the
        # legacy 18-column contract used by existing integrations.
        frames[name] = frame
        quality.extend(normalized)
        for raw, clean in zip(members, normalized):
            counts = stats[str(raw.get("source") or "unknown")]
            counts["rows"] += 1
            counts["raw_email_rows"] += bool(raw.get("email"))
            counts["exported_email_rows"] += bool(clean.get("email"))
            counts["rejected_email_rows"] += bool(raw.get("email") and not clean.get("email"))
            counts["contact_extraction_pending_rows"] += contact_extraction_pending(raw)
    if filter_mode != "all" and not any(groups.values()):
        raise ValueError("No results match the selected export filter")
    digest = hashlib.sha256(run_id.encode()).hexdigest()[:20]
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", run_id)[:80]
    folder = SEARCH_EXPORT_DIR / f"{slug}_{digest}"
    folder.mkdir(parents=True, exist_ok=True)
    # Concurrent downloads (and partial snapshots) cannot overwrite a file being sent.
    path = folder / f"results_{uuid.uuid4().hex}.xlsx"
    temporary = path.with_suffix(".tmp.xlsx")
    try:
        with pd.ExcelWriter(temporary, engine="openpyxl") as writer:
            for name, frame in frames.items():
                frame.to_excel(writer, sheet_name=name, index=False)
            pd.DataFrame([{"search_run_id": run_id, "sheet": name, "row": index + 2,
                           "opportunity_type": row["opportunity_type"], "vacancy_type": classify_vacancy_type(row),
                           "source_ids": json.dumps(row.get("source_ids", [])),
                           "vacancy_provenance": json.dumps(row.get("vacancy_provenance", []), ensure_ascii=False),
                           "title": row.get("title", ""), "company": row.get("company", ""),
                           "job_listing_url": row.get("job_listing_url", ""), "start_date": row.get("start_date", "")}
                          for name, members in groups.items() for index, row in enumerate(members)]).map(_excel_safe).to_excel(
                              writer, sheet_name="Result provenance", index=False)
            pd.DataFrame(evidence_rows(quality), columns=EVIDENCE_COLUMNS).map(_excel_safe).to_excel(writer, sheet_name="Kontaktnachweise", index=False)
            pd.DataFrame(rejected_rows(quality), columns=REJECTED_COLUMNS).map(_excel_safe).to_excel(writer, sheet_name="Abgelehnte Kontakte", index=False)
            pd.DataFrame([{"source": source, **counts} for source, counts in sorted(stats.items())]).map(_excel_safe).to_excel(writer, sheet_name="Source diagnostics", index=False)
            info = {**(metadata or {}), "search_run_id": run_id, "keyword": keyword,
                    "dataset_total": len(rows), "exported_total": sum(len(members) for members in groups.values())}
            pd.DataFrame([{"key": k, "value": json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (list, dict)) else v}
                          for k, v in info.items()]).map(_excel_safe).to_excel(writer, sheet_name="Search run", index=False)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
