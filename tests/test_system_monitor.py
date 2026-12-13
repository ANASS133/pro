"""Tests for real-time System Monitor service, /api/system/resources endpoint, and sidebar markup."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import app as flask_app
from services.system_monitor import SystemResourceMonitor


def test_api_system_resources_returns_real_metrics():
    client = flask_app.app.test_client()
    resp = client.get("/api/system/resources")
    assert resp.status_code == 200
    assert "no-store" in resp.headers.get("Cache-Control", "")

    data = resp.get_json()
    assert isinstance(data, dict)
    assert data["ram"]["total_gb"] > 0
    assert data["ram"]["used_gb"] > 0
    assert 0.0 <= data["ram"]["percent"] <= 100.0
    assert 0.0 <= data["cpu"]["percent"] <= 100.0
    assert data["jobscout"]["pid"] > 0
    assert data["jobscout"]["ram_mb"] > 0
    assert data["scrapers"]["ram_mb"] >= 0
    assert data["scrapers"]["process_count"] >= 0
    assert data["scrapers"]["active_workers"] >= 0


def test_subprocess_ram_avoids_double_counting_and_ignores_regular_browser():
    monitor = SystemResourceMonitor(cache_ttl_seconds=0.0)

    def _make_proc(pid, name, rss_bytes, cmdline):
        p = MagicMock()
        p.pid = pid
        p.info = {"pid": pid, "name": name}
        p.name.return_value = name
        p.memory_info.return_value = SimpleNamespace(rss=rss_bytes)
        p.cmdline.return_value = cmdline
        return p

    # Child 1: google-maps-scraper (100 MB) - appears in BOTH children() and process_iter()
    child_gmaps = _make_proc(90001, "google-maps-scraper.exe", 100 * 1024 * 1024, ["google-maps-scraper.exe"])
    # Child 2: Playwright headless chrome (200 MB) - appears in BOTH children() and process_iter()
    child_chrome = _make_proc(90002, "chrome.exe", 200 * 1024 * 1024, ["chrome.exe", "--headless", "ms-playwright"])
    # Detached chromedriver (50 MB) - appears ONLY in process_iter()
    detached_driver = _make_proc(90003, "chromedriver.exe", 50 * 1024 * 1024, ["chromedriver.exe"])
    # User's regular desktop Chrome (500 MB) - NO automation flags -> MUST NOT be counted!
    user_chrome = _make_proc(90004, "chrome.exe", 500 * 1024 * 1024, ["chrome.exe", "--profile-directory=Default"])

    with patch.object(monitor._main_proc, "children", return_value=[child_gmaps, child_chrome]):
        with patch("services.system_monitor.psutil.process_iter", return_value=[child_gmaps, child_chrome, detached_driver, user_chrome]):
            rss, count, drivers = monitor._collect_subprocess_and_browser_ram()

    # Expected: 100 + 200 + 50 = 350 MB (no double-counting of 90001/90002, no counting of 90004)
    assert rss == 350 * 1024 * 1024
    assert count == 3
    assert drivers == 2


def test_sidebar_contains_system_monitor_below_ai_settings():
    client = flask_app.app.test_client()
    for route in ("/", "/ausbildungen"):
        resp = client.get(route)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        ai_idx = html.find('data-section-link="ai-settings"')
        mon_idx = html.find('id="sidebar-system-monitor"')
        assert ai_idx != -1
        assert mon_idx != -1
        assert mon_idx > ai_idx
        for elem_id in (
            "sys-mon-ram-text",
            "sys-mon-ram-bar",
            "sys-mon-cpu-text",
            "sys-mon-cpu-bar",
            "sys-mon-app-ram",
            "sys-mon-scraper-ram",
            "sys-mon-workers-count",
        ):
            assert elem_id in html
