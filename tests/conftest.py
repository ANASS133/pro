import pytest
import responses

import config


@pytest.fixture(autouse=True)
def _offline_network_guard():
    """Block unmocked outbound HTTP requests during tests using `responses`."""
    if not getattr(config, "TEST_BLOCK_NETWORK", True):
        yield None
        return

    mock = responses._default_mock
    mock.reset()
    mock.assert_all_requests_are_fired = False
    # Allow local test servers (127.0.0.1 / localhost) if any test spins one up,
    # while blocking all external network HTTP requests.
    mock.add_passthru("http://127.0.0.1")
    mock.add_passthru("http://localhost")
    mock.start()
    try:
        yield mock
    finally:
        try:
            mock.stop()
        except RuntimeError:
            pass
        mock.reset()


@pytest.fixture(autouse=True)
def _isolated_search_storage(tmp_path, monkeypatch):
    """Search/export tests cannot persist to the operator's live run/progress files."""
    import copy
    import sys
    from services import search_state
    stores = []
    seen = set()
    for name in ("services.search_state", "app", "routes.search", "config", "scraper.working_email_extractor"):
        module = sys.modules.get(name)
        if module is None:
            continue
        for attr, filename in (("SEARCH_RUNS_FILE", "runs.json"), ("SEARCH_CACHE_FILE", "cache.json"),
                               ("AUTO_JOBS_STORE_PATH", "auto_jobs.json"), ("PROGRESS_DIR", "progress"),
                               ("SEARCH_RUNS_STORE_PATH", "legacy_runs.json")):
            if hasattr(module, attr):
                monkeypatch.setattr(module, attr, tmp_path / filename)
        for attr in ("search_runs", "search_cache", "auto_extraction_jobs"):
            value = getattr(module, attr, None)
            if isinstance(value, dict) and id(value) not in seen:
                seen.add(id(value))
                stores.append((value, copy.deepcopy(value)))
                value.clear()
    (tmp_path / "progress").mkdir(exist_ok=True)
    yield
    for value, original in stores:
        value.clear()
        value.update(original)


@pytest.fixture(autouse=True)
def _isolated_bundesapi_settings(tmp_path, monkeypatch):
    """Never let tests read or write the operator's real BundesAPI settings."""
    from services import bundesapi_settings
    monkeypatch.setattr(bundesapi_settings, "SETTINGS_PATH", tmp_path / "bundesapi_settings.json")
    from services import bundesapi_client, bundesapi_transport
    budget = bundesapi_transport.RequestBudget()
    monkeypatch.setattr(bundesapi_client, "REQUEST_BUDGET", budget)
    monkeypatch.setattr(bundesapi_transport, "REQUEST_BUDGET", budget)
    monkeypatch.setattr(bundesapi_transport, "DETAIL_CACHE_PATH", tmp_path / "details.sqlite3")


@pytest.fixture(autouse=True)
def _isolated_export_folders(tmp_path, monkeypatch):
    """Tests must never write into (or move rows between) the real export files."""
    import sys
    from services import search_exports
    monkeypatch.setattr(search_exports, "SEARCH_EXPORT_DIR", tmp_path / "search_exports")
    exports = tmp_path / "auto_extraction_exports"
    exports.mkdir()
    for name in ("app", "routes.search", "config"):
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "AUTO_EXTRACTION_EXPORT_DIR"):
            monkeypatch.setattr(module, "AUTO_EXTRACTION_EXPORT_DIR", exports)
    host = sys.modules.get("app")
    if host is not None:
        if hasattr(host, "EXPORT_BACKUP_DIR"):
            monkeypatch.setattr(host, "EXPORT_BACKUP_DIR", tmp_path / "export_backups")
        if hasattr(host, "_invalidate_export_files_cache"):
            host._invalidate_export_files_cache()
