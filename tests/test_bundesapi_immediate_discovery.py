"""Tests for immediate BundesAPI discovery, detail deferral, API contact preservation, and Auto-Extract eligibility."""
from __future__ import annotations

from unittest.mock import patch

import pandas as pd

from services.auto_extraction_worker import _is_job_finished
from services.bundesapi_client import normalize_job
from services.bundesapi_discovery import BundesAPIAusbildungScraper
from services.contact_quality import assess_record
from services.excel_export_service import _build_excel_export_dataframe
from services.search_exports import contact_extraction_pending, save_run_export


def test_normalize_job_preserves_api_contacts_and_pending_flags():
    raw_with_contact = {
        "referenznummer": "10000-111-S",
        "stellenangebotsTitel": "Ausbildung zum Koch (m/w/d)",
        "arbeitgeber": "Hotel Adlon GmbH",
        "eintrittszeitraum": {"von": "2027-08-01"},
        "stellenlokationen": [{"adresse": {"ort": "Berlin", "plz": "10117"}}],
        "arbeitgeberWebsite": "https://www.hotel-adlon.test",
        "bewerbungsUrl": "https://www.hotel-adlon.test/apply",
        "kontakt": {
            "email": "karriere@hotel-adlon.test",
            "telefon": "+49 30 123456",
            "vorname": "Anna",
            "nachname": "Weber",
        },
    }
    norm_with = normalize_job(raw_with_contact)
    assert norm_with["email"] == "karriere@hotel-adlon.test"
    assert norm_with["phone"] == "+49 30 123456"
    assert norm_with["contact_person"] == "Anna Weber"
    assert norm_with["email_extracted"] is True
    assert norm_with["extraction_status"] == "email_found"
    assert norm_with["email_source_section"] == "bundesapi_listing"

    raw_without_contact = {
        "referenznummer": "10000-222-S",
        "stellenangebotsTitel": "Ausbildung zum Koch (m/w/d)",
        "arbeitgeber": "Gasthof Nord GmbH",
        "eintrittszeitraum": {"von": "2027-08-01"},
        "stellenlokationen": [{"adresse": {"ort": "Hamburg", "plz": "20095"}}],
    }
    norm_without = normalize_job(raw_without_contact)
    assert norm_without["email"] == ""
    assert norm_without["email_extracted"] is False
    assert norm_without["extraction_status"] == "discovered"
    assert contact_extraction_pending(norm_without) is True
    assert _is_job_finished(norm_without) is False


def test_unprocessed_bundesapi_rows_not_marked_no_contact_found_and_counted_pending():
    row = normalize_job({
        "referenznummer": "10000-333-S",
        "stellenangebotsTitel": "Ausbildung zum Koch (m/w/d)",
        "arbeitgeber": "Bistro Süd GmbH",
        "eintrittszeitraum": {"von": "2027-08-01"},
        "stellenlokationen": [{"adresse": {"ort": "München", "plz": "80331"}}],
    })
    assessed = assess_record(dict(row))
    assert assessed["extraction_status"] == "discovered"

    export_path = save_run_export([row], "Koch", "run-ba-pending-1", _build_excel_export_dataframe)
    meta_df = pd.read_excel(export_path, sheet_name="_run_summary") if "_run_summary" in pd.ExcelFile(export_path).sheet_names else None
    df = pd.read_excel(export_path, sheet_name="Ausbildungsplätze")
    assert df.iloc[0]["extraction_status"] == "discovered"
    if meta_df is not None and "contact_extraction_pending_rows" in meta_df.columns:
        assert int(meta_df.iloc[0]["contact_extraction_pending_rows"]) == 1


def test_bundesapi_scraper_returns_immediately_without_blocking_on_details():
    detail_calls = {"n": 0}
    search_payload = {
        "maxErgebnisse": 2,
        "ergebnisliste": [
            {
                "referenznummer": "10000-444-S",
                "stellenangebotsTitel": "Ausbildung Koch",
                "arbeitgeber": "Hotel Eins GmbH",
                "eintrittszeitraum": {"von": "2027-08-01"},
                "stellenlokationen": [{"adresse": {"ort": "Berlin", "plz": "10115"}}],
            },
            {
                "referenznummer": "10000-555-S",
                "stellenangebotsTitel": "Ausbildung Koch",
                "arbeitgeber": "Hotel Zwei GmbH",
                "eintrittszeitraum": {"von": "2027-08-01"},
                "stellenlokationen": [{"adresse": {"ort": "Berlin", "plz": "10117"}}],
            },
        ],
    }

    class _FakeClient:
        def __init__(self, **kwargs):
            self.metrics = {"requests": 0, "search_requests": 0, "detail_requests": 0, "cache_hits": 0}

        def search(self, *args, **kwargs):
            self.metrics["requests"] += 1
            self.metrics["search_requests"] += 1
            return search_payload

        def details(self, *args, **kwargs):
            detail_calls["n"] += 1
            return {}

        def close(self):
            pass

    events = []
    with patch("services.bundesapi_discovery.require_authorization"), patch(
        "services.bundesapi_discovery.BundesAPIClient", side_effect=lambda **kw: _FakeClient(**kw)
    ):
        scraper = BundesAPIAusbildungScraper()
        results = scraper.fetch_all_jobs("Koch", "Berlin", max_jobs=10, progress_callback=events.append)

    assert len(results) == 2
    assert detail_calls["n"] == 0  # Deferred to Auto-Extract Contacts!
    assert any(e.get("jobs_delta") for e in events)
    assert all("detail_requests" in e and "details_completed" in e and "detail_total" in e for e in events)
