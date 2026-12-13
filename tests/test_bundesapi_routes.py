from io import BytesIO

import pandas as pd
import pytest
from flask import Flask

from routes import bundesapi as routes
from services.bundesapi_discovery import BundesAPIDiscovery, catalog_queries
from test_bundesapi import FakeClient, vacancy


@pytest.fixture
def api(tmp_path, monkeypatch):
    engine = BundesAPIDiscovery(tmp_path / "jobs.sqlite3", client_factory=FakeClient)
    monkeypatch.setattr(routes, "bundesapi_discovery", engine)
    app = Flask(__name__)
    app.register_blueprint(routes.bundesapi_bp)
    app.extensions["bundesapi_prepare_results"] = lambda rows: rows
    app.extensions["bundesapi_excel_dataframe"] = lambda rows: pd.DataFrame(rows)[["title", "company", "start_date"]]
    return app.test_client(), engine


def test_status_defaults_to_disabled(api):
    client, _ = api
    r = client.get("/api/bundesapi/status")
    assert len(r.json["categories"]) == 48 and not r.json["enabled"]
    assert r.json["settings"]["concurrency"] == 1
    assert "reference" not in r.get_data(as_text=True).lower()


def test_settings_and_authorization_endpoints(api):
    client, _ = api
    assert client.post("/api/bundesapi/settings", json={"page_size": 0}).status_code == 400
    assert client.post("/api/bundesapi/settings", json={"confirmed": True}).status_code == 400
    r = client.post("/api/bundesapi/settings", json={"page_size": 50, "min_interval_seconds": 1.5})
    assert r.status_code == 200 and r.json["settings"]["page_size"] == 50
    assert client.get("/api/bundesapi/settings").json["settings"]["min_interval_seconds"] == 1.5
    assert not client.get("/api/bundesapi/status").json["enabled"]
    assert client.post("/api/bundesapi/authorization", json={"confirmed": "yes"}).status_code == 400
    assert client.post("/api/bundesapi/authorization", json={"confirmed": True, "page_size": 1}).status_code == 400
    r = client.post("/api/bundesapi/authorization", json={"confirmed": True})
    assert r.status_code == 200 and r.json["enabled"]
    assert client.get("/api/bundesapi/status").json["defaults"]["page_size"] == 50
    assert not client.post("/api/bundesapi/authorization", json={"confirmed": False}).json["enabled"]


def test_disabled_start_creates_no_jobs(api):
    client, _ = api
    assert client.post("/api/bundesapi/jobs", json={}).status_code == 403


@pytest.mark.parametrize("value", [[], "wrong", {"page_size": 1000}])
def test_bad_request(api, value):
    assert api[0].post("/api/bundesapi/jobs", json=value).status_code == 400


def test_unknown_job_controls(api):
    client, _ = api
    assert client.get("/api/bundesapi/jobs/missing").status_code == 404
    assert client.post("/api/bundesapi/jobs/missing/cancel").status_code == 404
    assert client.get("/api/bundesapi/jobs/missing/results").status_code == 404


def test_durable_results_and_xlsx(api):
    from services.bundesapi_settings import set_authorization
    set_authorization(True)
    client, engine = api
    FakeClient.fail_ref = FakeClient.cancel_ref = None
    FakeClient.pages = {1: {"ergebnisliste": [vacancy()], "maxErgebnisse": 1}}
    job = engine.create({"category_ids": [catalog_queries()[0]["id"]], "crawl_websites": False}, background=False)
    url = f"/api/bundesapi/jobs/{job['id']}"
    assert client.get(url).json["job"]["status"] == "completed"
    assert client.get(url + "/results").json["total"] == 1
    result = client.get(url + "/results?format=xlsx")
    assert result.status_code == 200
    assert list(pd.read_excel(BytesIO(result.data)).columns) == ["title", "company", "start_date"]
    assert client.post(url + "/resume").status_code == 409
    assert client.get(url + "/results?offset=bad").status_code == 400


def test_host_preparation_preserves_full_api_metadata(tmp_path, monkeypatch):
    import app as host
    from services.bundesapi_client import normalize_job
    monkeypatch.setattr(host, "AUTO_EXTRACTION_EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(host, "GOOGLE_MAPS_EXPORT_DIR", tmp_path / "maps")
    monkeypatch.setattr(host, "search_cache", {"jobs": []})
    monkeypatch.setattr(host, "search_runs", {})
    row = normalize_job(vacancy(stellenangebotsBeschreibung="Full apprenticeship description"))
    prepared = host._prepare_bundesapi_results([row])[0]
    assert prepared["reference"] == row["reference"]
    assert prepared["description"] == row["description"]
    assert prepared["locations"] == row["locations"]
