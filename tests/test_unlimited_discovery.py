"""Tests verifying removal of artificial 50-vacancy limits across all discovery engines."""

import threading
import time
from unittest.mock import MagicMock, patch

import app as flask_app
from services.linkedin_jobspy_scraper import (
    DEFAULT_RESULTS_WANTED,
    LinkedInJobSpyManager,
    LinkedInJobSpyScraper,
    clamp_results_wanted,
)
from services.search_sources import SOURCES, validate_settings


def test_all_sources_default_to_no_local_limit_and_allow_custom_limits():
    defaults = validate_settings(list(SOURCES.keys()))
    for key, cfg in defaults.items():
        assert cfg["limit"] is None, f"{key} should default to None (All Available Results)"
        assert cfg["request_timeout"] == 30
        assert cfg["inactivity_timeout"] == 120
        assert SOURCES[key].get("source_limit_note"), f"{key} must report source-imposed limit disclosure"

    custom = validate_settings(["linkedin", "ihk", "google_maps"], {
        "linkedin": {"limit": 250, "request_timeout": 20, "inactivity_timeout": 90},
        "ihk": {"limit": 500},
        "google_maps": {"limit": None, "concurrency": 3},
    })
    assert custom["linkedin"]["limit"] == 250
    assert custom["linkedin"]["request_timeout"] == 20
    assert custom["linkedin"]["inactivity_timeout"] == 90
    assert custom["ihk"]["limit"] == 500
    assert custom["google_maps"]["limit"] is None


def test_linkedin_clamp_results_wanted_supports_unlimited_and_large_custom():
    assert DEFAULT_RESULTS_WANTED is None
    assert clamp_results_wanted(None) is None
    assert clamp_results_wanted("") is None
    assert clamp_results_wanted("all") is None
    assert clamp_results_wanted("unlimited") is None
    assert clamp_results_wanted(0) is None
    assert clamp_results_wanted(250) == 250
    assert clamp_results_wanted("1200") == 1200


def test_linkedin_automatic_offset_pagination_until_exhaustion_and_custom_limit():
    scraper = LinkedInJobSpyScraper(results_wanted=None, request_delay_seconds=1.0, crawl_emails=False)

    # Simulate 60 unique vacancies = 6 LinkedIn pages of 10, fetched 30 per JobSpy call
    def fake_single_query(**kwargs):
        offset = kwargs.get("offset", 0)
        wanted = kwargs.get("results_wanted", 25)
        total_available = 60
        if offset >= total_available:
            return []
        count = min(wanted, total_available - offset)
        return [
            {
                "reference": f"li-{offset + i}",
                "title": f"Ausbildung Fachinformatiker #{offset + i}",
                "company": f"Firma {offset + i}",
                "location": "Berlin",
                "source": "LinkedIn",
            }
            for i in range(count)
        ]

    with patch.object(scraper, "scrape_single_query", side_effect=fake_single_query):
        with patch("services.linkedin_jobspy_scraper.time.sleep"):
            res_all = scraper.scrape_query_paginated(search_term="Ausbildung Fachinformatiker", location="Berlin", max_results=None)
            assert res_all["accepted"] == 60
            assert res_all["pages_fetched"] == 3  # 30 + 30 rows, then 1 empty call confirming exhaustion
            assert res_all["stop_reason"] == "exhausted"

            # Optional custom limit stops cleanly at user limit
            res_custom = scraper.scrape_query_paginated(search_term="Ausbildung Fachinformatiker", location="Berlin", max_results=30)
            assert res_custom["accepted"] == 30
            assert res_custom["stop_reason"] == "custom_limit"
            assert "custom limit" in res_custom["coverage_note"].lower()


def test_linkedin_stops_and_reports_rate_limit():
    scraper = LinkedInJobSpyScraper(results_wanted=None, request_delay_seconds=1.0, crawl_emails=False)

    call_count = {"n": 0}

    def fake_rate_limited(**kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return [{"reference": f"li-{i}", "title": "Koch", "company": "Hotel"} for i in range(30)]
        raise RuntimeError("HTTP 429 Too Many Requests")

    with patch.object(scraper, "scrape_single_query", side_effect=fake_rate_limited):
        with patch("services.linkedin_jobspy_scraper.time.sleep"):
            res = scraper.scrape_query_paginated(search_term="Ausbildung Koch", location="Berlin", max_results=None)
    assert res["accepted"] == 30
    assert res["stop_reason"] == "rate_limited"
    assert "429" in res["coverage_note"]


def test_linkedin_manager_incremental_sqlite_persistence_and_resume(tmp_path):
    db_file = tmp_path / "li_test.sqlite3"

    class FakeScraper(LinkedInJobSpyScraper):
        def scrape_single_query(self, **kwargs):
            offset = kwargs.get("offset", 0)
            if offset >= 30:
                return []
            size = min(kwargs.get("results_wanted", 25), 30 - offset)
            return [
                {
                    "reference": f"li-inc-{offset + i}",
                    "title": f"Ausbildung Pflegefachmann #{offset + i}",
                    "company": f"Klinik {offset + i}",
                    "location": "Hamburg",
                    "source": "LinkedIn",
                }
                for i in range(size)
            ]

    mgr = LinkedInJobSpyManager(db_path=db_file, scraper_factory=FakeScraper)
    job = mgr.create_job({
        "keyword": "Ausbildung als Pflegefachmann",
        "location": "Hamburg",
        "results_wanted": None,
        "request_delay_seconds": 1.0,
        "save_to_ausbildung_cards": False,
    })
    for _ in range(80):
        cur = mgr.get_job(job["id"])
        if cur["status"] != "running":
            break
        time.sleep(0.05)

    final = mgr.get_job(job["id"], include_results=True)
    assert final["status"] == "completed"
    assert final["result_count"] == 30
    assert final["unique_count"] == 30
    assert final["scanned"] == 30
    assert len(final["results"]) == 30


def test_ui_defaults_to_all_available_results_and_shows_unique_counter():
    client = flask_app.app.test_client()
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'id="source-selector"' in html
    assert 'id="mon_kpi_unique"' in html
    assert 'id="mon_coverage_notice"' in html

    js_res = client.get("/static/spa/source-selector.js")
    assert js_res.status_code == 200
    assert "All Available Results (No Local Limit)" in js_res.get_data(as_text=True)

    r2 = client.get("/ausbildungen")
    assert r2.status_code == 200
    html2 = r2.get_data(as_text=True)
    assert 'placeholder="All available (no local limit)"' in html2
