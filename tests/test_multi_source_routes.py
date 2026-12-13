import json
from unittest.mock import Mock, patch

import pytest
from bs4 import BeautifulSoup

from app import app
from services import multi_source_search as multi
from services.search_sources import SOURCES


@pytest.fixture(autouse=True)
def isolated_search_files(tmp_path, monkeypatch):
    import services.search_state as state
    monkeypatch.setattr(state, "SEARCH_CACHE_FILE", tmp_path / "cache.json")
    monkeypatch.setattr(state, "SEARCH_RUNS_FILE", tmp_path / "runs.json")


def test_rendered_selector_replaces_dropdown_and_contains_presets():
    response = app.test_client().get("/")
    soup = BeautifulSoup(response.data, "html.parser")
    assert soup.select_one("select#search_source_1") is None
    assert soup.select_one("#source-selector") is not None
    assert soup.select_one("#mon_stop_search_btn").get_text(strip=True) == "Stop & download"
    assert soup.select_one("#mon_download_search_btn").get_text(strip=True) == "Download results"
    assert {b["data-source-preset"] for b in soup.select("[data-source-preset]")} == {"all", "job_portals", "google_maps", "linkedin", "none"}
    scripts = [s.get("src", "") for s in soup.find_all("script")]
    assert next(i for i, src in enumerate(scripts) if "source-selector.js" in src) < next(i for i, src in enumerate(scripts) if "sections/search.js" in src)


def test_metadata_reports_capabilities_and_unverified_reachability():
    payload = app.test_client().get("/api/search/sources").get_json()
    assert set(payload["sources"]) == set(SOURCES)
    assert payload["sources"]["google_maps"]["publication"] is False
    assert payload["sources"]["linkedin"]["concurrency"] == 1
    assert set(payload["presets"]["job_portals"]) == set(SOURCES) - {"google_maps"}
    assert all("ready" in info and "checked_at" in info["health"] for info in payload["sources"].values())


@pytest.mark.parametrize("sources,settings", [("bad", {}), (["unknown"], {}), (["linkedin"], {"linkedin": {"limit": -1}})])
def test_invalid_selection_rejected_before_engine_dispatch(sources, settings):
    with patch("routes.search._fetch_combined_jobs") as engine:
        response = app.test_client().get("/api/search", query_string={"keyword": "Koch", "sources": json.dumps(sources), "source_settings": json.dumps(settings)})
    assert response.status_code == 400
    engine.assert_not_called()


def test_search_api_passes_explicit_selection_and_empty_selection():
    client = app.test_client()
    with patch("routes.search._fetch_combined_jobs", return_value=([], {})) as engine:
        for selected in (["linkedin", "ihk"], []):
            response = client.get("/api/search", query_string={"keyword": "Koch", "sources": json.dumps(selected), "execution_mode": "sequential"})
            assert response.status_code == 200
            assert engine.call_args.kwargs["sources"] == selected
            assert engine.call_args.kwargs["execution_mode"] == "sequential"


def test_source_controls_reject_unselected_and_unknown_runs(monkeypatch):
    run = multi.SourceRun(["ihk"], {}, "parallel", {"keyword": "Koch", "location": ""}, Mock())
    monkeypatch.setattr(multi, "RUNS", {run.id: run})
    client = app.test_client()
    assert client.post(f"/api/search/runs/{run.id}/sources/linkedin/cancel").status_code == 409
    assert client.post("/api/search/runs/missing/sources/ihk/retry").status_code == 404
    assert client.post(f"/api/search/runs/{run.id}/sources/ihk/cancel").status_code == 202
    state = client.get(f"/api/search/runs/{run.id}/sources").get_json()
    assert set(state["portals"]) == {"ihk"}
    assert state["portals"]["ihk"]["state"] == "cancelled"


def test_optional_reachability_probe_only_checks_selected_engines():
    response = Mock(status_code=200)
    with patch("services.search_sources.requests.head", return_value=response) as head:
        result = app.test_client().post("/api/search/sources/check", json={"sources": ["ihk"]})
    assert result.status_code == 200
    assert head.call_count == 1 and head.call_args.args[0] == SOURCES["ihk"]["url"]
    assert result.get_json()["sources"]["ihk"]["health"]["state"] == "reachable"


def test_completed_source_results_persist_without_replacing_existing_runs(monkeypatch):
    import services.search_state as state
    monkeypatch.setattr(state, "search_runs", {"old-run": {"jobs": [{"company": "Existing employer"}]}})
    run = multi.SourceRun(["ihk"], {}, "parallel", {"keyword": "Koch", "location": "München"}, Mock())
    run.records["ihk"] = [{"company": "New employer", "title": "Koch", "city": "München"}]
    run.sync_results()
    saved = json.loads(state.SEARCH_RUNS_FILE.read_text(encoding="utf-8"))
    assert saved["old-run"]["jobs"][0]["company"] == "Existing employer"
    assert saved[run.id]["jobs"][0]["company"] == "New employer"


def test_unapproved_bundesapi_selection_cannot_fall_back_to_legacy_api():
    from services.search_engine import _fetch_combined_jobs
    with patch("services.bundesapi_client.authorization_status", return_value={"enabled": False}), patch(
        "services.bundesapi_discovery.BundesAPIAusbildungScraper.fetch_all_jobs") as bundesapi, patch(
        "scraper.enhanced_api_scraper.EnhancedJobScraper.fetch_all_jobs") as legacy:
        rows, audit = _fetch_combined_jobs("Koch", "München", sources=["arbeitsagentur"], return_audit=True)
    assert rows == [] and audit["dashboard"]["portals"]["arbeitsagentur"]["state"] == "blocked"
    bundesapi.assert_not_called()
    legacy.assert_not_called()


def test_both_arbeitsagentur_implementations_are_separate_source_cards():
    payload = app.test_client().get('/api/search/sources').get_json()
    assert payload['sources']['arbeitsagentur']['label'] == 'Arbeitsagentur (BundesAPI)'
    assert payload['sources']['arbeitsagentur_scraper']['label'] == 'Arbeitsagentur (Original Scraper)'
    assert {'arbeitsagentur', 'arbeitsagentur_scraper'} <= set(payload['presets']['job_portals'])
    soup = BeautifulSoup(app.test_client().get('/').data, 'html.parser')
    assert soup.select_one('[data-portal-card="arbeitsagentur"]') is not None
    assert soup.select_one('[data-portal-card="arbeitsagentur_scraper"]') is not None


def test_stop_signals_all_sources_even_after_parent_request_ends(monkeypatch):
    run = multi.SourceRun(["ihk", "linkedin"], {}, "parallel", {"keyword": "Koch", "location": ""}, Mock())
    monkeypatch.setattr(multi, "RUNS", {run.id: run})
    response = app.test_client().post(f"/api/search/cancel/{run.id}")
    assert response.get_json()["cancelled"] is True
    assert run.parent_cancel.is_set()
    assert all(event.is_set() for event in run.events.values())
    assert all(p["state"] == "cancelled" for p in run.portals.values())


def test_download_uses_live_run_results(monkeypatch, tmp_path):
    run = multi.SourceRun(["ihk"], {}, "parallel", {"keyword": "Koch", "location": ""}, Mock())
    run.records["ihk"] = [{"company": "Collected employer", "title": "Koch"}]
    monkeypatch.setattr(multi, "RUNS", {run.id: run})
    export = tmp_path / "results.xlsx"
    export.write_bytes(b"excel-export")
    with patch("routes.search._prepare_download_jobs", side_effect=lambda jobs: jobs), patch(
        "routes.search._save_auto_extraction_export_records", return_value=export
    ) as save:
        response = app.test_client().get("/api/search/download", query_string={"search_run_id": run.id})
    assert response.status_code == 200
    assert save.call_args.args[0][0]["company"] == "Collected employer"
    assert "attachment" in response.headers["Content-Disposition"]
    response.close()


def test_empty_or_missing_run_never_downloads_previous_search(monkeypatch):
    import routes.search as search_routes
    run = multi.SourceRun(["ihk"], {}, "parallel", {"keyword": "Koch", "location": ""}, Mock())
    monkeypatch.setattr(multi, "RUNS", {run.id: run})
    monkeypatch.setattr(search_routes, "search_cache", {"jobs": [{"company": "Unrelated employer"}]})
    monkeypatch.setattr(search_routes, "search_runs", {})
    client = app.test_client()
    with patch("routes.search._save_auto_extraction_export_records") as save:
        assert client.get("/api/search/download", query_string={"search_run_id": run.id}).status_code == 400
        assert client.get("/api/search/download?search_run_id=missing").status_code == 404
        save.assert_not_called()
