import copy
import io
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import pytest

import app as application
from services import multi_source_search as multi, search_state as state, search_exports as exports
from services.contact_quality import assess_record, website_identity
from services.vacancy_identity import merge_vacancies, opportunity_kind


def vacancy(**changes):
    return {"company": "Example Hotel", "title": "Ausbildung Hotelfachmann",
            "city": "Berlin", "start_date": "2027-08-01", "source": "ihk.de", **changes}


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "SEARCH_RUNS_FILE", tmp_path / "runs.json")
    monkeypatch.setattr(multi, "RUNS", {})
    monkeypatch.setattr(state, "search_runs", {})
    monkeypatch.setattr(application, "search_runs", state.search_runs)
    import routes.search as routes
    monkeypatch.setattr(routes, "search_runs", state.search_runs)
    monkeypatch.setattr(routes, "search_cache", {"jobs": [vacancy(company="Unrelated old employer")]})


def read_results(path_or_bytes):
    workbook = pd.ExcelFile(io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, bytes) else path_or_bytes)
    frames = {name: pd.read_excel(workbook, sheet_name=name, dtype=str).fillna("")
              for name in ("Ausbildungsplätze", "Stellenangebote", "Potenzielle Arbeitgeber")}
    workbook.close()
    return frames


def test_export_requires_exact_id_and_rejects_unknown_empty_and_foreign_runs():
    state.search_runs.update(empty={"jobs": []}, foreign={"jobs": [vacancy(search_run_id="other")]})
    client = application.app.test_client()
    assert client.get("/api/search/download").status_code == 400
    assert client.get("/api/search/download?search_run_id=missing").status_code == 404
    assert client.get("/api/search/download?search_run_id=empty").status_code == 400
    assert client.get("/api/search/download?search_run_id=foreign").status_code == 409


def test_run_files_never_read_or_modify_catalog_or_shared_cache(tmp_path, monkeypatch):
    catalog = tmp_path / "auto_extraction_exports"
    catalog.mkdir(exist_ok=True)
    old = catalog / "ausbildung_als_hotelfachmann.xlsx"
    pd.DataFrame([vacancy(company="Historic unrelated employer")]).to_excel(old, index=False)
    original = old.read_bytes()
    monkeypatch.setattr(application, "AUTO_EXTRACTION_EXPORT_DIR", catalog)
    monkeypatch.setitem(application.search_cache, "unconfirmed_maps_companies", [vacancy(company="Stale Maps company")])
    state.search_runs.update(a={"keyword": "Hotelfachmann", "jobs": [vacancy(company="Run A")]},
                             b={"keyword": "Fachinformatiker", "jobs": [vacancy(company="Run B", source="Arbeitsagentur")]})
    for run_id, expected in (("a", "Run A"), ("b", "Run B"), ("a", "Run A")):
        response = application.app.test_client().get(f"/api/search/download?search_run_id={run_id}")
        assert response.status_code == 200
        frames = read_results(response.data)
        assert pd.concat(frames.values())["company"].tolist() == [expected]
        assert run_id in response.headers["Content-Disposition"]
        response.close()
    assert old.read_bytes() == original
    assert len(list(exports.SEARCH_EXPORT_DIR.rglob("*.xlsx"))) == 3


def test_potential_employers_are_separate_even_with_ausbildung_title():
    records = [vacancy(), vacancy(company="Prospect", source="Google Maps", email="info@prospect.test"),
               vacancy(company="Employee", title="Hotelfachmann", vacancy_type="employment")]
    original = copy.deepcopy(records)
    path = exports.save_run_export(records, "Hotel", "run", application._build_excel_export_dataframe)
    frames = read_results(path)
    assert frames["Ausbildungsplätze"]["company"].tolist() == ["Example Hotel"]
    assert frames["Stellenangebote"]["company"].tolist() == ["Employee"]
    assert frames["Potenzielle Arbeitgeber"]["company"].tolist() == ["Prospect"]
    assert records == original


def test_dates_references_sources_and_shared_forms_preserve_distinct_vacancies():
    common = vacancy(direct_application_url="https://example.test/apply", email="hr@example.test")
    rows = [dict(common, job_listing_url="https://ihk.test/job/1"),
            dict(common, job_listing_url="https://ihk.test/job/2"),
            dict(common, start_date="2028-08-01", job_listing_url="https://ihk.test/job/1"),
            dict(common, title="Ausbildung Koch", job_listing_url="https://another.test/job/4")]
    assert len(merge_vacancies(rows)) == 4
    assert len(merge_vacancies([vacancy(reference="1"), vacancy(reference="2")])) == 2
    assert len(merge_vacancies([vacancy(start_date="August 2027"), vacancy(start_date="August 2028")])) == 2
    assert len(merge_vacancies([vacancy(source="ihk.de"), vacancy(source="azubiyo.de")])) == 1
    assert len(merge_vacancies([vacancy(search_run_id="a"), vacancy(search_run_id="b")])) == 2
    assert len(merge_vacancies([vacancy(source="azubiyo.de", reference="a"),
                               vacancy(reference="ihk-1"), vacancy(reference="ihk-2")])) == 2
    assert len(merge_vacancies([vacancy(source="azubiyo.de", reference="a", start_date=""),
                               vacancy(reference="ihk-1", start_date="")])) == 2


def test_tracking_duplicates_and_contact_provenance_merge_without_input_mutation():
    rows = [vacancy(job_listing_url="http://www.example.test/job/1?utm_source=ihk", email_source_url="https://stale.test"),
            vacancy(source="azubiyo.de", job_listing_url="https://example.test/job/1",
                    email="hr@example.test", email_source_url="https://example.test/job/1", email_source_section="vacancy")]
    original = copy.deepcopy(rows)
    result = merge_vacancies(rows)
    assert len(result) == 1
    assert result[0]["email_source_url"] == "https://example.test/job/1"
    assert result[0]["sources"] == ["azubiyo.de", "ihk.de"]
    assert rows == original
    result[0]["sources"].append("edited")
    assert rows == original


def test_distinct_job_fragments_and_query_ids_are_preserved():
    rows = [vacancy(job_listing_url="https://hotel.test/career/jobs#job-offer-1"),
            vacancy(job_listing_url="https://hotel.test/career/jobs#job-offer-2")]
    assert len(merge_vacancies(rows)) == 2
    assert len(merge_vacancies([vacancy(job_listing_url="https://hotel.test/?jobid=1"),
                                vacancy(job_listing_url="https://hotel.test/?jobid=2")])) == 2


def test_unknown_date_cannot_bridge_two_different_start_dates():
    rows = [vacancy(start_date="unknown", reference="123-456-S"), vacancy(reference="123-456-S"),
            vacancy(start_date="2028-08-01", reference="123-456-S")]
    result = merge_vacancies(rows)
    assert len(result) == 2
    assert {row["start_date"] for row in result} == {"2027-08-01", "2028-08-01"}


def test_distinct_publisher_ids_beat_shared_urls_after_cross_source_merge():
    rows = [vacancy(source="azubiyo.de", reference="a", job_listing_url="https://hotel.test/job/1"),
            vacancy(reference="ihk-1", job_listing_url="https://hotel.test/job/1"),
            vacancy(reference="ihk-2", job_listing_url="https://hotel.test/job/1")]
    result = merge_vacancies(rows)
    assert len(result) == 2
    assert len(result[0]["vacancy_provenance"]) == 2


def test_source_collection_does_not_drop_reused_reference_with_different_start_dates():
    from services.search_engine import _fetch_combined_jobs
    rows = [vacancy(title="Ausbildung Koch", source="Arbeitsagentur (Original Scraper)", reference="123-456-S", url="https://arbeitsagentur.de/jobdetail/123-456-S"),
            vacancy(title="Ausbildung Koch", source="Arbeitsagentur (Original Scraper)", reference="123-456-S", url="https://arbeitsagentur.de/jobdetail/123-456-S", start_date="2028-08-01")]
    with patch("scraper.enhanced_api_scraper.EnhancedJobScraper.fetch_all_jobs", return_value=rows), patch(
            "services.search_engine.profession_intelligence.classify_profession", return_value={"normalized_profession": "Koch"}):
        result, audit = _fetch_combined_jobs("Koch", "Berlin", source="arbeitsagentur_scraper", return_audit=True)
    assert {row["start_date"] for row in result} == {"2027-08-01", "2028-08-01"}


def test_application_factory_exports_the_exact_run_dataset():
    state.search_runs["factory-run"] = {"keyword": "Hotel", "jobs": [vacancy()]}
    response = application.create_app({"TESTING": True}).test_client().get("/api/search/download?search_run_id=factory-run")
    assert response.status_code == 200
    assert pd.concat(read_results(response.data).values())["company"].tolist() == ["Example Hotel"]
    response.close()


def test_authoritative_run_store_wins_over_legacy_checkpoint():
    state.SEARCH_RUNS_FILE.write_text(json.dumps({"same": {"jobs": [vacancy(company="Current") ]}}), encoding="utf-8")
    application.SEARCH_RUNS_STORE_PATH.write_text(json.dumps({"same": {"jobs": [vacancy(company="Stale")]},
                                                            "legacy-only": {"jobs": [vacancy(company="Historic")]}}), encoding="utf-8")
    loaded = application._load_search_runs_from_disk()
    assert loaded["same"]["jobs"][0]["company"] == "Current"
    assert loaded["legacy-only"]["jobs"][0]["company"] == "Historic"


def test_app_and_source_workers_persist_to_one_run_store():
    application.SEARCH_RUNS_STORE_PATH.write_text('{"legacy": {"jobs": []}}', encoding="utf-8")
    original = application.SEARCH_RUNS_STORE_PATH.read_bytes()
    state.search_runs["owned"] = {"jobs": [vacancy()]}
    application._save_search_runs_to_disk()
    assert json.loads(state.SEARCH_RUNS_FILE.read_text(encoding="utf-8"))["owned"]["jobs"][0]["company"] == "Example Hotel"
    assert application.SEARCH_RUNS_STORE_PATH.read_bytes() == original


def test_chain_vacancy_for_another_property_cannot_verify_this_hotel():
    from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier
    verifier = GoogleMapsAusbildungVerifier()
    business = {"company": "MEININGER Hotel Berlin Tiergarten", "city": "Berlin",
                "website": "https://www.meininger-hotels.com/en/hotels/berlin/hotel-berlin-tiergarten/"}
    html = '<div class="job-card">Ausbildung Hotelfachmann MEININGER Berlin Alexanderplatz<a href="/career/job/1">Bewerben</a></div>'
    assert verifier.check_page_for_ausbildung("https://meininger-hotels.com/career", html, "Hotelfachmann", business=business) is None
    matching = html.replace("Alexanderplatz", "Tiergarten")
    assert verifier.check_page_for_ausbildung("https://meininger-hotels.com/career", matching, "Hotelfachmann", business=business)
    from services.employer_relationships import matches_hotel_branch
    city_business = {"company": "ibis Berlin", "city": "Berlin", "website": "https://all.accor.com"}
    assert not matches_hotel_branch(city_business, {"title": "Ausbildung Hotelfachmann ibis Hamburg", "vacancy_url": "https://all.accor.com/job/1"})
    assert matches_hotel_branch(city_business, {"title": "Ausbildung Hotelfachmann ibis Berlin", "vacancy_url": "https://all.accor.com/job/1"})


@pytest.mark.parametrize("company,url", [("ibis Berlin Messe", "https://all.accor.com/hotel/123"),
                                          ("IntercityHotel Berlin", "https://hrewards.com/en/intercityhotel")])
def test_official_brand_relationships_with_evidence(company, url):
    ok, evidence = website_identity(url, company)
    assert ok and "https://" in evidence
    assert not website_identity(url.replace(".com", ".com.evil.test"), company)[0]
    assert not website_identity(url, "Unrelated Employer GmbH")[0]


def test_new_subsidiary_requires_company_specific_supporting_evidence():
    row = vacancy(company="Harbor Hotel", employer_website="https://parent.test",
                  email="jobs@parent.test", email_source_url="https://parent.test/careers",
                  email_source_section="employer_website")
    assert not assess_record(copy.deepcopy(row))["email"]
    row["employer_relationships"] = [{"company": "Harbor Hotel", "related_company": "Parent Group",
        "domain": "parent.test", "relationship": "subsidiary", "source_url": "https://parent.test/our-hotels",
        "evidence_text": "Harbor Hotel is a subsidiary of Parent Group."}]
    checked = assess_record(copy.deepcopy(row))
    assert checked["email"] == "jobs@parent.test"
    assert "our-hotels" in checked["employer_website_evidence"]
    row["employer_relationships"][0]["company"] = "Other Hotel"
    assert not assess_record(copy.deepcopy(row))["email"]


def test_foreign_portal_listing_cannot_validate_an_unrelated_email():
    row = vacancy(job_listing_url="https://azubiyo.de/job/1", email="jobs@unrelated.test",
                  email_source_url="https://azubiyo.de/job/2", email_source_section="job_detail_page")
    assert not assess_record(row)["email"]


def test_generic_hotel_word_and_foreign_website_provenance_do_not_prove_ownership():
    assert not website_identity("https://unrelated-hotels.test", "Hotel Central")[0]
    row = vacancy(company="Central Hotel", employer_website="https://central.test", email="jobs@foreign.test",
                  email_source_url="https://foreign.test", email_source_section="employer_website")
    assert not assess_record(row)["email"]


def test_extraction_start_never_falls_back_from_requested_run_to_other_results():
    state.search_runs["empty"] = {"jobs": [], "keyword": "Hotelfachmann"}
    client = application.app.test_client()
    with patch("app._run_auto_extraction_job") as worker:
        assert client.post("/api/inline/auto-jobs/start", json={}).status_code == 400
        assert client.post("/api/inline/auto-jobs/start", json={"search_run_id": "empty"}).status_code == 400
        assert client.post("/api/inline/auto-jobs/start", json={"search_run_id": "missing"}).status_code == 404
        worker.assert_not_called()


def test_unselected_source_cannot_be_exported():
    state.search_runs["source-bound"] = {"keyword": "Hotel", "selected_sources": ["ihk"],
                                        "jobs": [vacancy(source="Google Maps")]}
    response = application.app.test_client().get("/api/search/download?search_run_id=source-bound")
    assert response.status_code == 409


def test_search_export_filter_is_bound_to_this_runs_validated_rows():
    state.search_runs["filtered"] = {"keyword": "Hotel", "jobs": [vacancy(company="Hotelunit GmbH", email="hr@hotelunit.test"), vacancy(company="Without email")]}
    client = application.app.test_client()
    response = client.get("/api/search/download?search_run_id=filtered&filter=email")
    assert response.status_code == 200
    assert pd.concat(read_results(response.data).values())["company"].tolist() == ["Hotelunit GmbH"]
    response.close()
    assert client.get("/api/search/download?search_run_id=filtered&filter=form").status_code == 400
    assert client.get("/api/search/download?search_run_id=filtered&filter=invalid").status_code == 400


def test_auto_job_empty_filter_does_not_fall_back_to_unfiltered_or_historical_rows():
    application.auto_extraction_jobs["filter-job"] = {"search_run_id": "filtered", "keyword": "Hotel",
                                                    "jobs": [vacancy(email="hr@example.test")]}
    with patch("app._sync_progress_into_job"):
        response = application.app.test_client().get("/api/inline/auto-jobs/download/filter-job?filter=form")
    assert response.status_code == 400


def test_legacy_downloads_do_not_fall_back_to_another_search(monkeypatch):
    monkeypatch.setitem(application.extraction_status, "jobs", [])
    monkeypatch.setitem(application.auto_extraction_status, "jobs", [])
    monkeypatch.setitem(application.search_cache, "jobs", [vacancy(company="Other profession")])
    client = application.app.test_client()
    assert client.get("/download_results").status_code == 400
    assert client.get("/download_auto_results").status_code == 400


def test_legacy_extraction_keeps_its_run_and_cannot_use_a_different_requested_id(monkeypatch):
    monkeypatch.setitem(application.extraction_status, "jobs", [vacancy(company="Own employer", search_run_id="own")])
    monkeypatch.setitem(application.extraction_status, "search_run_id", "own")
    state.search_runs["own"] = {"keyword": "Hotel"}
    client = application.app.test_client()
    assert client.get("/download_results?search_run_id=other").status_code == 409
    response = client.get("/download_results?search_run_id=own")
    assert response.status_code == 200
    assert pd.concat(read_results(response.data).values())["company"].tolist() == ["Own employer"]
    response.close()


def test_progress_sync_can_clear_a_rejected_email():
    row = vacancy(email="hr@wrong.test", job_listing_url="https://example.test/job/1")
    application.auto_extraction_jobs["clear-job"] = {"search_run_id": "run", "jobs": [row]}
    path = application.PROGRESS_DIR / "auto_extraction_progress_clear-job.json"
    path.write_text(json.dumps({"job_id": "clear-job", "search_run_id": "run", "jobs": [{**row, "email": "", "email_status": "rejected"}]}), encoding="utf-8")
    application._sync_progress_into_job("clear-job")
    assert row["email"] == ""
    assert row["email_status"] == "rejected"


def test_run_id_cannot_be_reused_for_another_profession():
    state.search_runs["already-used"] = {"keyword": "Hotel", "jobs": [vacancy()]}
    with patch("routes.search._fetch_combined_jobs") as fetch:
        response = application.app.test_client().get("/api/search?keyword=Koch&search_run_id=already-used")
        assert response.status_code == 409
        fetch.assert_not_called()
    assert state.search_runs["already-used"]["keyword"] == "Hotel"


def test_unscoped_progress_file_cannot_recover_another_jobs_dataset(tmp_path):
    (application.PROGRESS_DIR / "auto_extraction_progress.json").write_text(json.dumps({"jobs": [vacancy()]}), encoding="utf-8")
    assert application._recover_auto_job_from_progress("unknown-job") is None


def test_progress_sync_uses_vacancy_identity_and_preserves_contact_evidence():
    first = vacancy(reference="1", job_listing_url="https://example.test/job/1")
    second = vacancy(reference="2", job_listing_url="https://example.test/job/2", title="Ausbildung Koch")
    application.auto_extraction_jobs["progress-job"] = {"search_run_id": "run", "jobs": [first, second]}
    update = {**second, "email": "hr@example.test", "email_source_url": second["job_listing_url"], "email_source_section": "vacancy"}
    path = application.PROGRESS_DIR / "auto_extraction_progress_progress-job.json"
    path.write_text(json.dumps({"job_id": "progress-job", "search_run_id": "run", "jobs": [update]}), encoding="utf-8")
    application._sync_progress_into_job("progress-job")
    assert not first.get("email")
    assert second["email"] == "hr@example.test"
    assert second["email_source_url"] == second["job_listing_url"]


def test_bundesapi_preparation_cannot_borrow_contacts_from_historical_runs(monkeypatch):
    row = vacancy(source="Arbeitsagentur", reference="123-456-S")
    monkeypatch.setitem(application.search_cache, "jobs", [{**row, "email": "hr@old.test"}])
    state.search_runs["old"] = {"jobs": [{**row, "email": "hr@old.test"}]}
    assert not application._prepare_bundesapi_results([row])[0].get("email")


REGRESSION = Path(__file__).parent / "fixtures" / "search_export_isolation" / "search_results.xlsx"


@pytest.mark.skipif(not REGRESSION.exists(), reason="Local private workbook is not present")
def test_reported_workbook_email_distribution_and_separation():
    rows = pd.read_excel(REGRESSION, dtype=str).fillna("").to_dict("records")
    assert len(rows) == 75
    assert sum(bool(r["email"]) for r in rows) == 32
    assert {r["source"] for r in rows if r["email"]} == {"Google Maps"}
    path = exports.save_run_export(rows, "Hotel", "regression", application._build_excel_export_dataframe)
    frames = read_results(path)
    assert len(frames["Potenzielle Arbeitgeber"]) == 38
    assert len(frames["Ausbildungsplätze"]) + len(frames["Stellenangebote"]) == 37
    assert not frames["Ausbildungsplätze"]["source"].str.contains("Maps").any()
    assert sum(len(f) for f in frames.values()) <= 75


@pytest.mark.skipif(not REGRESSION.with_name("raw_run.json").exists(), reason="Local raw regression run is not present")
def test_raw_regression_retains_33_evidenced_maps_emails_without_inventing_portal_contacts():
    run = json.loads(REGRESSION.with_name("raw_run.json").read_text(encoding="utf-8"))
    path = exports.save_run_export(run["jobs"], run["keyword"], run["search_run_id"], application._build_excel_export_dataframe)
    frames = read_results(path)
    assert len(frames["Ausbildungsplätze"]) == 37
    assert len(frames["Potenzielle Arbeitgeber"]) == 38
    assert frames["Ausbildungsplätze"]["email"].eq("").all()
    assert frames["Potenzielle Arbeitgeber"]["email"].ne("").sum() == 33
    diagnostics = pd.read_excel(path, sheet_name="Source diagnostics")
    assert diagnostics["contact_extraction_pending_rows"].sum() == 37
