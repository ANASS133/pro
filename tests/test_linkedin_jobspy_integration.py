"""
Integration tests for python-jobspy LinkedIn-only discovery engine.
"""

import subprocess
import time
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from app import app, _fetch_combined_jobs
from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.linkedin_jobspy_scraper import (
    DISABLED_SITES,
    LINKEDIN_AUSBILDUNG_QUERIES,
    LinkedInJobSpyManager,
    LinkedInJobSpyScraper,
    build_catalog_query_plan,
    enrich_linkedin_record_with_crawler,
    get_linkedin_queries_for_profession,
    normalize_german_location,
    normalize_linkedin_row,
    validate_linkedin_only_sites,
)


def test_jobspy_installed_and_linkedin_only_enforced():
    status = LinkedInJobSpyScraper.get_engine_status()
    assert status["available"] is True
    assert status["engine"] == "python-jobspy"
    assert status["allowed_sites"] == ["linkedin"]
    assert set(DISABLED_SITES).issuperset({"indeed", "glassdoor", "zip_recruiter", "google"})
    assert "site_name" in status["supported_params"]
    assert "fetch_description" in status["supported_params"]
    assert status["catalog_professions_count"] == 48

    assert validate_linkedin_only_sites("linkedin") == ["linkedin"]
    assert validate_linkedin_only_sites(["linkedin"]) == ["linkedin"]
    assert validate_linkedin_only_sites(None) == ["linkedin"]

    for forbidden in ("indeed", "glassdoor", "zip_recruiter", "google", ["linkedin", "indeed"]):
        with pytest.raises(ValueError, match="exclusively for LinkedIn"):
            validate_linkedin_only_sites(forbidden)


def test_all_48_ausbildung_categories_and_german_locations():
    assert len(AUSBILDUNG_CATALOG) == 48
    for entry in AUSBILDUNG_CATALOG:
        assert entry["id"] in LINKEDIN_AUSBILDUNG_QUERIES
        qs = get_linkedin_queries_for_profession(entry["title"], mode="ausbildung", max_queries=2)
        assert len(qs) >= 1
        assert all("Ausbildung" in q for q in qs)

    full_plan = build_catalog_query_plan(location="", max_queries_per_category=1)
    assert len(full_plan) == 48
    assert all(item["location"] == "Germany" for item in full_plan)

    assert normalize_german_location("") == "Germany"
    assert normalize_german_location("Deutschland") == "Germany"
    assert normalize_german_location("Berlin") == "Berlin, Germany"
    assert normalize_german_location("München, Germany") == "München, Germany"


def test_row_normalization_and_crawler_email_classification():
    raw_row = {
        "id": "li-99887766",
        "site": "linkedin",
        "job_url": "https://www.linkedin.com/jobs/view/99887766",
        "job_url_direct": "https://karriere.techhaus-berlin.de/jobs/ausbildung-fi",
        "title": "Ausbildung zum Fachinformatiker Anwendungsentwicklung (m/w/d)",
        "company": "TechHaus Berlin GmbH",
        "location": "Berlin, Germany",
        "date_posted": "2026-12-10",
        "job_type": "fulltime",
        "is_remote": float("nan"),
        "emails": float("nan"),
        "description": "Wir suchen Auszubildende in Berlin!",
        "company_url": "https://de.linkedin.com/company/techhaus-berlin",
        "company_url_direct": "https://techhaus-berlin.de",
        "company_description": float("nan"),
    }

    rec = normalize_linkedin_row(
        raw_row,
        search_keyword="Ausbildung als Fachinformatiker für Anwendungsentwicklung",
        category_id="ausbildung_als_fachinformatiker_fuer_anwendungsentwicklung",
        mode="ausbildung",
    )
    assert rec is not None
    assert rec["source"] == "LinkedIn"
    assert rec["title"] == "Ausbildung zum Fachinformatiker Anwendungsentwicklung (m/w/d)"
    assert rec["company"] == "TechHaus Berlin GmbH"
    assert rec["city"] == "Berlin"
    assert rec["published_date"] == "2026-12-10"
    assert rec["employer_website"] == "https://techhaus-berlin.de"
    assert rec["direct_application_url"] == "https://karriere.techhaus-berlin.de/jobs/ausbildung-fi"
    assert rec["opportunity_type"] == "VERIFIED_AUSBILDUNG"
    assert rec["is_verified_vacancy"] is True
    assert rec["is_remote"] is False

    # Never mark linkedin.com as employer_website
    li_only_row = dict(raw_row, company_url_direct="", job_url_direct="https://www.linkedin.com/jobs/apply/1")
    rec_no_site = normalize_linkedin_row(li_only_row)
    assert rec_no_site["employer_website"] == ""

    # Test existing FastWebCrawler enrichment & email classification
    fake_crawler = MagicMock()
    fake_crawler.crawl_website.return_value = {
        "emails": ["info@techhaus-berlin.de", "ausbildung@techhaus-berlin.de"],
        "primary_email": "ausbildung@techhaus-berlin.de",
        "phone": "+49 30 555666",
        "geschaeftsfuehrer": "Max Mustermann",
        "salutation": "Sehr geehrter Herr Mustermann,",
    }
    domain_cache = {}
    enrich_linkedin_record_with_crawler(rec, crawler=fake_crawler, domain_cache=domain_cache)
    assert rec["email"] == "ausbildung@techhaus-berlin.de"
    assert rec["email_type"] == "recruitment"
    assert rec["phone"] == "+49 30 555666"
    assert rec["contact_person"] == "Max Mustermann"
    assert rec["anrede"] == "Sehr geehrter Herr Mustermann,"
    # Verify second call for same domain uses cache without extra crawl
    rec2 = dict(rec, email="", emails=[])
    enrich_linkedin_record_with_crawler(rec2, crawler=fake_crawler, domain_cache=domain_cache)
    assert fake_crawler.crawl_website.call_count == 1
    assert rec2["email"] == "ausbildung@techhaus-berlin.de"


def test_scraper_calls_jobspy_with_linkedin_only_and_crawler():
    sample_df = pd.DataFrame(
        [
            {
                "id": "li-12345",
                "site": "linkedin",
                "job_url": "https://www.linkedin.com/jobs/view/12345",
                "job_url_direct": "",
                "title": "Ausbildung zum Koch (m/w/d)",
                "company": "Alpenhof GmbH",
                "location": "München, Bavaria, Germany",
                "date_posted": "2026-12-11",
                "job_type": "fulltime",
                "is_remote": False,
                "emails": None,
                "description": "Ausbildung zum Koch ab September",
                "company_url": "https://de.linkedin.com/company/alpenhof",
                "company_url_direct": "https://alpenhof-muenchen.de",
                "company_description": None,
            }
        ]
    )
    fake_crawler = MagicMock()
    fake_crawler.crawl_website.return_value = {
        "emails": ["karriere@alpenhof-muenchen.de"],
        "primary_email": "karriere@alpenhof-muenchen.de",
        "phone": "+49 89 111222",
    }

    with patch("jobspy.scrape_jobs", return_value=sample_df) as mock_scrape:
        scraper = LinkedInJobSpyScraper(results_wanted=5, crawler=fake_crawler, request_delay_seconds=1.0)
        jobs = scraper.fetch_jobs("Ausbildung als Koch", location="München", max_jobs=5, crawl_emails=True)

    assert mock_scrape.called
    for call in mock_scrape.call_args_list:
        assert call.kwargs["site_name"] == ["linkedin"]
        assert "indeed" not in call.kwargs["site_name"]
    assert len(jobs) == 1
    assert jobs[0]["source"] == "LinkedIn"
    assert jobs[0]["email"] == "karriere@alpenhof-muenchen.de"
    assert jobs[0]["email_type"] == "recruitment"


def test_source_separation_linkedin_vs_google_maps():
    # 1. source="linkedin" must ONLY run LinkedIn (NOT Google Maps, NOT Arbeitsagentur)
    with patch("services.linkedin_jobspy_scraper.LinkedInJobSpyScraper.fetch_jobs") as mock_li, patch(
        "services.gosom_maps_scraper.GosomMapsScraper.search_businesses"
    ) as mock_gmaps, patch("scraper.enhanced_api_scraper.EnhancedJobScraper.fetch_all_jobs") as mock_aa:
        mock_li.return_value = [
            {
                "reference": "li-sep-1",
                "title": "Ausbildung Koch",
                "company": "Bistro Berlin",
                "city": "Berlin",
                "location": "Berlin, Germany",
                "source": "LinkedIn",
                "job_listing_url": "https://www.linkedin.com/jobs/view/1",
                "url": "https://www.linkedin.com/jobs/view/1",
                "email": "jobs@bistro-berlin.de",
            }
        ]
        jobs = _fetch_combined_jobs(
            keyword="Koch",
            location="Berlin",
            source="linkedin",
            mode="ausbildung",
            max_jobs=10,
        )
    assert mock_li.called
    assert not mock_gmaps.called
    assert not mock_aa.called
    assert len(jobs) == 1
    assert jobs[0]["source"] == "LinkedIn"

    # 2. source="google_maps" must ONLY run Google Maps (NOT LinkedIn)
    with patch("services.linkedin_jobspy_scraper.LinkedInJobSpyScraper.fetch_jobs") as mock_li2, patch(
        "services.gosom_maps_scraper.GosomMapsScraper.search_businesses"
    ) as mock_gmaps2, patch(
        "scraper.google_maps_ausbildung_verifier.GoogleMapsAusbildungVerifier.verify_business"
    ) as mock_verify:
        mock_gmaps2.return_value = [{"name": "Bäckerei Berlin", "city": "Berlin", "website": "https://b-berlin.de"}]
        mock_verify.return_value = {
            "name": "Bäckerei Berlin",
            "company": "Bäckerei Berlin",
            "title": "Potenzieller Ausbildungsbetrieb: Bäckerei Berlin",
            "city": "Berlin",
            "source": "Google Maps",
            "opportunity_type": "POTENTIAL_EMPLOYER",
            "is_verified_vacancy": False,
            "website": "https://b-berlin.de",
            "apply_url": "https://b-berlin.de",
        }
        gjobs = _fetch_combined_jobs(
            keyword="Bäcker",
            location="Berlin",
            source="google_maps",
            mode="ausbildung",
            max_jobs=5,
        )
    assert mock_gmaps2.called
    assert not mock_li2.called
    assert len(gjobs) == 1


def test_durable_manager_and_flask_routes(tmp_path):
    db_file = tmp_path / "li_test.sqlite3"
    sample_df = pd.DataFrame(
        [
            {
                "id": "li-777",
                "site": "linkedin",
                "job_url": "https://www.linkedin.com/jobs/view/777",
                "job_url_direct": "https://firma-b.de/karriere",
                "title": "Ausbildung Bäcker",
                "company": "Bäckerei Test GmbH",
                "location": "Berlin, Germany",
                "date_posted": "2026-12-10",
                "is_remote": False,
                "emails": ["bewerbung@firma-b.de"],
                "description": "Ausbildung",
                "company_url": "https://www.linkedin.com/company/baeckerei-test",
                "company_url_direct": "https://firma-b.de",
                "company_description": None,
            }
        ]
    )

    test_mgr = LinkedInJobSpyManager(db_path=db_file)
    with patch("jobspy.scrape_jobs", return_value=sample_df), patch(
        "routes.linkedin_jobs.linkedin_jobspy_manager", test_mgr
    ):
        app.config["TESTING"] = True
        client = app.test_client()

        st_resp = client.get("/api/linkedin/status")
        assert st_resp.status_code == 200
        st_json = st_resp.get_json()
        assert st_json["available"] is True
        assert st_json["allowed_sites"] == ["linkedin"]
        assert len(st_json["categories"]) == 48

        bad_resp = client.post("/api/linkedin/jobs", json={"site_name": ["indeed"]})
        assert bad_resp.status_code == 400

        create_resp = client.post(
            "/api/linkedin/jobs",
            json={
                "category_ids": ["ausbildung_als_baecker"],
                "location": "Berlin",
                "results_wanted": 5,
                "crawl_emails": False,
                "save_to_ausbildung_cards": False,
            },
        )
        assert create_resp.status_code == 202
        job_id = create_resp.get_json()["job"]["id"]

        for _ in range(30):
            poll_resp = client.get(f"/api/linkedin/jobs/{job_id}")
            assert poll_resp.status_code == 200
            job_data = poll_resp.get_json()["job"]
            if job_data["status"] != "running":
                break
            time.sleep(0.1)

        assert job_data["status"] == "completed"
        assert job_data["result_count"] == 1
        assert job_data["emails_found"] == 1

        # Verify JSON, CSV, and XLSX exports
        res_json = client.get(f"/api/linkedin/jobs/{job_id}/results?format=json")
        assert res_json.status_code == 200
        assert res_json.get_json()["total"] == 1

        res_csv = client.get(f"/api/linkedin/jobs/{job_id}/results?format=csv")
        assert res_csv.status_code == 200
        assert "Bäckerei Test GmbH" in res_csv.data.decode("utf-8-sig")

        res_xlsx = client.get(f"/api/linkedin/jobs/{job_id}/results?format=xlsx")
        assert res_xlsx.status_code == 200
        assert "spreadsheetml.sheet" in res_xlsx.content_type


def test_overpass_not_reintroduced():
    res = subprocess.run(
        [
            "git",
            "grep",
            "-n",
            "-i",
            "-E",
            "overpass|openstreetmap",
            "--",
            "app.py",
            "routes/",
            "services/",
            "scraper/",
            "templates/",
            "static/",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 1 and res.stdout.strip() == ""


def _linkedin_page_df(start_id, count, error=None):
    df = pd.DataFrame(
        [
            {
                "id": f"li-{start_id + i}",
                "site": "linkedin",
                "job_url": f"https://www.linkedin.com/jobs/view/{start_id + i}",
                "title": f"Softwareentwickler (m/w/d) {start_id + i}",
                "company": f"Firma {start_id + i} GmbH",
                "location": "Berlin, Berlin, Germany",
                "date_posted": "2026-12-11",
                "description": "Softwareentwickler gesucht",
            }
            for i in range(count)
        ]
    )
    df.attrs = {"errors": {"linkedin": error} if error else {}, "warnings": {}}
    return df


def test_linkedin_429_mid_query_backs_off_and_continues():
    """JobSpy returns partial rows + attrs error on 429; we must retry, not stop as 'exhausted'."""
    throttle = "response status code 429 (blocked: use a proxy)"
    pages = [_linkedin_page_df(1, 10, error=throttle), _linkedin_page_df(11, 7)]
    with patch("jobspy.scrape_jobs", side_effect=pages) as mock_scrape, patch(
        "services.linkedin_jobspy_scraper.RATE_LIMIT_BACKOFF_S", (0.01, 0.01)
    ):
        scraper = LinkedInJobSpyScraper(crawl_emails=False, request_delay_seconds=1.0)
        res = scraper.scrape_query_paginated(search_term="Softwareentwickler", crawl_emails=False, fetch_description=False)

    assert mock_scrape.call_count == 2
    assert mock_scrape.call_args_list[1].kwargs["offset"] == 10
    assert res["accepted"] == 17
    assert res["stop_reason"] == "exhausted"


def test_linkedin_persistent_429_reports_rate_limited():
    throttle = "response status code 429 (blocked: use a proxy)"
    empty_blocked = _linkedin_page_df(0, 0, error=throttle)
    pages = [_linkedin_page_df(1, 10, error=throttle), empty_blocked, empty_blocked, empty_blocked]
    with patch("jobspy.scrape_jobs", side_effect=pages), patch(
        "services.linkedin_jobspy_scraper.RATE_LIMIT_BACKOFF_S", (0.01, 0.01)
    ):
        scraper = LinkedInJobSpyScraper(crawl_emails=False, request_delay_seconds=1.0)
        res = scraper.scrape_query_paginated(search_term="Softwareentwickler", crawl_emails=False, fetch_description=False)

    assert res["accepted"] == 10
    assert res["stop_reason"] == "rate_limited"
    assert res["suspended"] is True
    assert res["partial_coverage"] is True
    assert "429" in res["coverage_note"]


def test_lightweight_discovery_default_and_optional_description():
    sample_df = _linkedin_page_df(500, 2)
    with patch("jobspy.scrape_jobs", return_value=sample_df) as mock_scrape:
        light_scraper = LinkedInJobSpyScraper(request_delay_seconds=1.0)
        assert light_scraper.fetch_description is False
        assert light_scraper.crawl_emails is False
        light_scraper.fetch_jobs("Koch", location="Berlin", max_jobs=2)
        assert mock_scrape.call_args_list[0].kwargs["fetch_description"] is False

        detail_scraper = LinkedInJobSpyScraper(fetch_description=True, request_delay_seconds=1.0)
        detail_scraper.fetch_jobs("Koch", location="Berlin", max_jobs=2)
        assert mock_scrape.call_args_list[-1].kwargs["fetch_description"] is True


def test_dedup_by_linkedin_job_id_preserves_same_employer_vacancies():
    df = pd.DataFrame([
        {
            "id": "11122233",
            "job_url": "https://www.linkedin.com/jobs/view/11122233?trk=public_jobs",
            "title": "Ausbildung Koch (m/w/d)",
            "company": "Alpenhof GmbH",
            "arbeitsgeber": "Alpenhof Gastronomie GmbH",
            "location": "München, Germany",
            "description": "Ausbildungsbeginn ab 01.09.2026",
        },
        {
            "id": "li-11122233",
            "job_url": "https://de.linkedin.com/jobs/view/ausbildung-koch-11122233",
            "title": "Ausbildung Koch (m/w/d)",
            "company": "Alpenhof GmbH",
            "location": "München, Germany",
            "description": "",
        },
        {
            "id": "44455566",
            "job_url": "https://www.linkedin.com/jobs/view/44455566",
            "title": "Ausbildung Hotelfachmann (m/w/d)",
            "company": "Alpenhof GmbH",
            "location": "München, Germany",
            "description": "Start September 2026",
        },
    ])
    with patch("jobspy.scrape_jobs", return_value=df):
        scraper = LinkedInJobSpyScraper(request_delay_seconds=1.0)
        res = scraper.scrape_query_paginated(search_term="Alpenhof")

    assert res["discovered"] == 3
    assert res["validated"] == 3
    assert res["duplicates"] == 1
    assert res["accepted"] == 2
    titles = [r["title"] for r in res["records"]]
    assert titles == ["Ausbildung Koch (m/w/d)", "Ausbildung Hotelfachmann (m/w/d)"]
    assert res["records"][0]["company"] == "Alpenhof GmbH"
    assert res["records"][0]["arbeitsgeber"] == "Alpenhof Gastronomie GmbH"
    assert res["records"][0]["start_date"] == "2026-09-01"
    assert res["records"][1]["start_date"] == "2026-09"


def test_sqlite_cache_reuse_and_missing_description_metrics(tmp_path):
    cache_db = tmp_path / "li_cache.sqlite3"
    full_df = pd.DataFrame([
        {
            "id": "li-888001",
            "job_url": "https://www.linkedin.com/jobs/view/888001",
            "title": "Ausbildung Mechatroniker (m/w/d)",
            "company": "Werk AG",
            "location": "Stuttgart, Germany",
            "description": "Ausbildung ab 01.08.2026. Bewerbung an jobs@werk-ag.de",
        },
        {
            "id": "li-888002",
            "job_url": "https://www.linkedin.com/jobs/view/888002",
            "title": "Ausbildung Elektroniker (m/w/d)",
            "company": "Werk AG",
            "location": "Stuttgart, Germany",
            "description": "",
        },
    ])
    light_df = pd.DataFrame([
        {
            "id": "li-888001",
            "job_url": "https://www.linkedin.com/jobs/view/888001",
            "title": "Ausbildung Mechatroniker (m/w/d)",
            "company": "Werk AG",
            "location": "Stuttgart, Germany",
            "description": "",
        }
    ])

    with patch("jobspy.scrape_jobs", return_value=full_df):
        s1 = LinkedInJobSpyScraper(cache_db_path=cache_db, use_persistent_cache=True, request_delay_seconds=1.0)
        res1 = s1.scrape_query_paginated(search_term="Mechatroniker")
    assert res1["missing_descriptions"] == 1
    assert res1["cache_hits"] == 0

    with patch("jobspy.scrape_jobs", return_value=light_df):
        s2 = LinkedInJobSpyScraper(cache_db_path=cache_db, use_persistent_cache=True, request_delay_seconds=1.0)
        res2 = s2.scrape_query_paginated(search_term="Mechatroniker")
    assert res2["cache_hits"] == 1
    assert res2["missing_descriptions"] == 0
    assert "01.08.2026" in res2["records"][0]["description"]
    assert res2["records"][0]["start_date"] == "2026-08-01"
    assert res2["records"][0]["email"] == "jobs@werk-ag.de"


def test_retry_after_header_and_persistent_429_checkpoint_resume(tmp_path):
    throttle_df = _linkedin_page_df(1, 10, error="response status code 429 (Retry-After: 0.02)")
    throttle_df.attrs["headers"] = {"Retry-After": "0.02"}
    empty_blocked = _linkedin_page_df(0, 0, error="response status code 429 (blocked)")

    db_file = tmp_path / "li_resume.sqlite3"
    test_mgr = LinkedInJobSpyManager(db_path=db_file)
    with patch("jobspy.scrape_jobs", side_effect=[throttle_df, empty_blocked, empty_blocked]), patch(
        "services.linkedin_jobspy_scraper.RATE_LIMIT_BACKOFF_S", (0.01,)
    ):
        job = test_mgr.create_job({
            "category_ids": ["ausbildung_als_baecker"],
            "location": "Berlin",
            "save_to_ausbildung_cards": False,
        })
        for _ in range(30):
            cur = test_mgr.get_job(job["id"])
            if cur["status"] != "running":
                break
            time.sleep(0.05)

    assert cur["status"] == "rate_limited"
    assert cur["suspended"] is True
    assert cur["partial_coverage"] is True
    assert cur["result_count"] == 10
    assert cur["query_offset"] == 10
    assert cur["retry_after_waits"] >= 1

    # Resume from checkpoint and finish remaining rows
    with patch("jobspy.scrape_jobs", return_value=_linkedin_page_df(11, 3)):
        resumed = test_mgr.resume_job(job["id"])
        assert resumed["status"] in {"running", "completed"}
        for _ in range(30):
            cur2 = test_mgr.get_job(job["id"])
            if cur2["status"] != "running":
                break
            time.sleep(0.05)

    assert cur2["status"] == "completed"
    assert cur2["suspended"] is False
    assert cur2["result_count"] == 13


def test_user_job_urls_and_alert_import_route(tmp_path):
    db_file = tmp_path / "li_import.sqlite3"
    test_mgr = LinkedInJobSpyManager(db_path=db_file)
    alert_text = (
        "Ausbildung Fachinformatiker (m/w/d) ab September 2026\n"
        "CodeWerk GmbH\n"
        "Hamburg, Deutschland\n"
        "https://www.linkedin.com/jobs/view/77788899?trk=email_job_alert\n"
    )
    with patch("routes.linkedin_jobs.linkedin_jobspy_manager", test_mgr):
        app.config["TESTING"] = True
        client = app.test_client()
        resp = client.post(
            "/api/linkedin/import",
            json={
                "job_urls": [
                    "https://de.linkedin.com/jobs/view/ausbildung-koch-66655544",
                    "https://www.linkedin.com/jobs/view/77788899",
                ],
                "alert_text": alert_text,
                "crawl_emails": False,
            },
        )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert data["imported"] == 2
    by_id = {r["linkedin_job_id"]: r for r in data["results"]}
    assert by_id["77788899"]["company"] == "CodeWerk GmbH"
    assert by_id["77788899"]["start_date"] == "2026-09"
    assert by_id["77788899"]["extraction_status"] == "discovered"
    assert "66655544" in by_id
