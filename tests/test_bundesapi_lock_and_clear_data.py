"""Regression tests for BundesAPI lock lifecycle, stale-lock recovery, dataset persistence, and Clear Data."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import app as _app_module
from app import app, _invalidate_export_files_cache
from services import bundesapi_discovery as ba_mod
from services.ausbildung_catalog import AUSBILDUNG_CATALOG, build_catalog_cards
from services.bundesapi_discovery import BundesAPIDiscovery, BundesAPILockError
from services.excel_export_service import (
    EXCEL_EXPORT_COLUMNS,
    _load_spreadsheet_records,
    _save_auto_extraction_export_records,
)
from services.system_monitor import system_monitor


class _FakeClient:
    def __init__(self, *, rows=None, error=None, delay_s=0.0, cancel_event=None):
        self.rows = rows if rows is not None else []
        self.error = error
        self.delay_s = delay_s
        self.cancel_event = cancel_event
        self.metrics = {"search_requests": 0, "detail_requests": 0}

    def search(self, keyword, **kwargs):
        self.metrics["search_requests"] += 1
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.error:
            raise self.error
        return {"ergebnisliste": self.rows, "maxErgebnisse": len(self.rows)}

    def details(self, ref, listing=None):
        self.metrics["detail_requests"] += 1
        return {}

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _clean_ba_workers():
    ba_mod._ACTIVE_WORKERS.clear()
    yield
    ba_mod._ACTIVE_WORKERS.clear()


def _sample_ba_row(ref="ref-1"):
    return {
        "refnr": ref,
        "referenznummer": ref,
        "titel": "Ausbildung als Elektroniker",
        "beruf": "Elektroniker",
        "arbeitgeber": "Elektro Test GmbH",
        "stellenangebotsart": "AUSBILDUNG",
        "arbeitsort": {"ort": "Berlin", "plz": "10115", "land": "DE"},
        "aktuelleVeroeffentlichungsdatum": "2026-12-01",
        "eintrittsdatum": "2027-08-01",
    }


def test_consecutive_searches_and_cancel_release_lock(tmp_path):
    db = tmp_path / "ba.sqlite3"
    with patch("services.bundesapi_discovery.require_authorization"):
        eng = BundesAPIDiscovery(
            db_path=db,
            client_factory=lambda **kw: _FakeClient(rows=[_sample_ba_row("r1")], **kw),
        )
        j1 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j1["status"] == "completed"
        assert not eng.workers

        # Second consecutive search succeeds immediately
        j2 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j2["status"] == "completed"
        assert not eng.workers

        # Cancelled search releases lock and allows a new search
        ev = threading.Event()
        ev.set()
        eng_cancel = BundesAPIDiscovery(
            db_path=db,
            client_factory=lambda **kw: _FakeClient(rows=[_sample_ba_row("r2")], **kw),
            cancel_event=ev,
        )
        j3 = eng_cancel.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j3["status"] == "cancelled"
        assert not eng_cancel.workers

        j4 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j4["status"] == "completed"


def test_exception_releases_lock_even_if_close_or_save_fails(tmp_path):
    db = tmp_path / "ba_exc.sqlite3"

    class _BadCloseClient(_FakeClient):
        def close(self):
            raise RuntimeError("close boom")

    with patch("services.bundesapi_discovery.require_authorization"):
        eng = BundesAPIDiscovery(
            db_path=db,
            client_factory=lambda **kw: _BadCloseClient(error=RuntimeError("search boom"), **kw),
        )
        j1 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j1["status"] == "failed"
        assert not eng.workers

        # Subsequent search is not blocked
        eng.client_factory = lambda **kw: _FakeClient(rows=[_sample_ba_row("r-ok")], **kw)
        j2 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j2["status"] == "completed"


def test_stale_worker_reaped_while_live_worker_blocks_and_reports_details(tmp_path):
    db = tmp_path / "ba_stale.sqlite3"
    with patch("services.bundesapi_discovery.require_authorization"):
        eng = BundesAPIDiscovery(
            db_path=db,
            client_factory=lambda **kw: _FakeClient(rows=[_sample_ba_row("r1")], **kw),
        )
        # Inject a dead thread stale worker into _ACTIVE_WORKERS
        dead_t = threading.Thread(target=lambda: None)
        dead_t.start()
        dead_t.join()
        eng.workers["stale_job_1"] = {
            "event": threading.Event(),
            "thread": dead_t,
            "owner_token": "tok1",
            "started_at": "2026-12-13T10:00:00+00:00",
            "heartbeat_at": time.monotonic() - 400,
            "profession": "Ausbildung als Elektroniker",
        }
        # Stale lock is reaped automatically; new search succeeds
        j1 = eng.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
        assert j1["status"] == "completed"
        assert "stale_job_1" not in eng.workers

        # Now start a genuinely live background worker and verify it blocks + is counted by SystemMonitor
        gate = threading.Event()

        class _SlowClient(_FakeClient):
            def search(self, keyword, **kwargs):
                gate.wait(timeout=2.0)
                return {"ergebnisliste": [], "maxErgebnisse": 0}

        eng_live = BundesAPIDiscovery(
            db_path=db,
            client_factory=lambda **kw: _SlowClient(**kw),
        )
        live_job = eng_live.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=True)
        try:
            with pytest.raises(BundesAPILockError) as exc_info:
                eng_live.create({"category_ids": ["ausbildung_als_elektroniker"], "fetch_details": False}, background=False)
            assert exc_info.value.blocking_job["id"] == live_job["id"]
            assert "Elektroniker" in exc_info.value.blocking_job["profession"]

            # SystemMonitor must report >= 1 active worker (not 0)
            assert system_monitor._count_active_workers(0) >= 1
        finally:
            gate.set()
            for _ in range(40):
                if live_job["id"] not in eng_live.workers:
                    break
                time.sleep(0.05)


def test_app_restart_recovers_orphaned_running_jobs(tmp_path):
    db = tmp_path / "ba_restart.sqlite3"
    eng = BundesAPIDiscovery(db_path=db)
    with eng._connect() as conn, conn:
        conn.execute(
            "INSERT INTO discovery_jobs VALUES (?, ?)",
            ("orphan_1", json.dumps({"id": "orphan_1", "status": "running", "queries": []})),
        )
    recovered = eng.recover_orphaned_jobs()
    assert recovered == 1
    st = eng.status("orphan_1")
    assert st["status"] == "interrupted"


def test_pflegefachmann_zero_rows_not_scraped_and_empty_search_never_overwrites(tmp_path):
    export_dir = _app_module.AUTO_EXTRACTION_EXPORT_DIR
    export_dir.mkdir(parents=True, exist_ok=True)
    pf_file = export_dir / "ausbildung_als_pflegefachmann.xlsx"
    if pf_file.exists():
        pf_file.unlink()
    _invalidate_export_files_cache()

    # Empty search for Pflegefachmann must NOT create an empty .xlsx file
    _save_auto_extraction_export_records([], "Ausbildung als Pflegefachmann", "pflegefachmann")
    assert not pf_file.exists()

    # Even if an empty 0-row file exists on disk, build_catalog_cards must mark it Not Scraped Yet
    pd.DataFrame(columns=list(EXCEL_EXPORT_COLUMNS)).to_excel(pf_file, index=False)
    _invalidate_export_files_cache()
    cards = build_catalog_cards([{"filename": pf_file.name, "row_count": 0, "size_kb": 5.0}])
    pf_card = next(c for c in cards if c["catalog_id"] == "ausbildung_als_pflegefachmann")
    assert pf_card["scraped"] is False
    assert pf_card["status"] == "not_scraped"
    assert pf_card["row_count"] == 0

    # Existing non-empty dataset must NEVER be overwritten by an empty search
    _save_auto_extraction_export_records(
        [{"title": "Pflegeazubi", "company": "Klinik A", "email": "hr@klinik-a.de", "city": "Berlin"}],
        "Ausbildung als Pflegefachmann",
        "pflegefachmann",
    )
    assert len(_load_spreadsheet_records(pf_file)) == 1
    _save_auto_extraction_export_records([], "Ausbildung als Pflegefachmann", "pflegefachmann")
    assert len(_load_spreadsheet_records(pf_file)) == 1


def test_clear_data_empties_only_selected_profession_and_preserves_catalog(tmp_path):
    export_dir = _app_module.AUTO_EXTRACTION_EXPORT_DIR
    export_dir.mkdir(parents=True, exist_ok=True)

    _save_auto_extraction_export_records(
        [{"title": "Ausbildung Elektroniker", "company": "Strom GmbH", "email": "jobs@strom.de", "city": "Berlin"}],
        "Ausbildung als Elektroniker",
        "elektroniker",
    )
    _save_auto_extraction_export_records(
        [{"title": "Ausbildung Koch", "company": "Bistro GmbH", "email": "jobs@bistro.de", "city": "Berlin"}],
        "Ausbildung als Koch",
        "koch",
    )
    el_file = export_dir / "ausbildung_als_elektroniker.xlsx"
    koch_file = export_dir / "ausbildung_als_koch.xlsx"
    assert len(_load_spreadsheet_records(el_file)) == 1
    assert len(_load_spreadsheet_records(koch_file)) == 1

    app.config["TESTING"] = True
    client = app.test_client()

    # Confirmation required
    r_no_confirm = client.post(f"/api/ausbildungen/file/{el_file.name}/clear", json={})
    assert r_no_confirm.status_code == 400

    # Profession mismatch blocked
    r_mismatch = client.post(
        f"/api/ausbildungen/file/{el_file.name}/clear",
        json={"confirm": True, "catalog_id": "ausbildung_als_koch"},
    )
    assert r_mismatch.status_code == 400

    # Valid clear empties Elektroniker while preserving schema, catalog (48), and Koch dataset
    r_ok = client.post(
        f"/api/ausbildungen/file/{el_file.name}/clear",
        json={"confirm": True, "catalog_id": "ausbildung_als_elektroniker"},
    )
    assert r_ok.status_code == 200
    payload = r_ok.get_json()
    assert payload["success"] is True
    assert payload["card"]["scraped"] is False
    assert payload["card"]["status"] == "not_scraped"
    assert payload["card"]["row_count"] == 0
    assert payload["summary"]["total_catalog"] == len(AUSBILDUNG_CATALOG) == 48

    # File still exists with 18-column Excel schema and 0 rows
    assert el_file.exists()
    df_cleared = pd.read_excel(el_file)
    assert len(df_cleared) == 0
    assert list(df_cleared.columns) == list(EXCEL_EXPORT_COLUMNS)

    # Other profession's dataset is untouched
    assert len(_load_spreadsheet_records(koch_file)) == 1
