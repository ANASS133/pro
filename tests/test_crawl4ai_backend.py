"""Tests & 20-site benchmark for Phase 6: optional crawl4ai crawler backend."""
from __future__ import annotations

import sys
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import responses

import config
from scraper.crawl4ai_adapter import (
    fetch_page_with_crawl4ai,
    resolve_crawler_backend,
)
from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier


def test_resolve_crawler_backend_defaults_and_fallback():
    with patch("scraper.crawl4ai_adapter.is_crawl4ai_available", return_value=False):
        assert resolve_crawler_backend("current") == "current"
        assert resolve_crawler_backend("crawl4ai") == "current"

    with patch("scraper.crawl4ai_adapter.is_crawl4ai_available", return_value=True):
        assert resolve_crawler_backend("current") == "current"
        assert resolve_crawler_backend("crawl4ai") == "crawl4ai"


def test_crawl4ai_runtime_failure_falls_back_cleanly():
    verifier = GoogleMapsAusbildungVerifier()
    responses.add(
        responses.GET,
        "https://firma-fallback.test",
        body="<html><body><a href='/impressum'>Impressum</a></body></html>",
        status=200,
    )
    with patch("scraper.crawl4ai_adapter.resolve_crawler_backend", return_value="crawl4ai"), patch(
        "scraper.crawl4ai_adapter.fetch_page_with_crawl4ai", return_value=None
    ):
        html = verifier._fetch_page("https://firma-fallback.test")
    assert html is not None
    assert "Impressum" in html


def test_benchmark_current_vs_crawl4ai_on_20_company_sites():
    """
    Compare `current` (requests) vs `crawl4ai` (Playwright-rendered HTML) on 20
    mocked German company websites (15 static + 5 JS-hydrated).
    """
    sites = []
    hydrated_html_map = {}

    for i in range(1, 21):
        domain = f"firma-{i:02d}.test"
        base_url = f"https://{domain}"
        ausbildung_url = f"{base_url}/ausbildung"
        impressum_url = f"{base_url}/impressum"
        email = f"karriere@{domain}"
        company_name = f"Hotel Betrieb {i:02d} GmbH"

        home_full = (
            f"<html><body><h1>{company_name}</h1>"
            f"<a href='/ausbildung'>Ausbildung Koch</a>"
            f"<a href='/impressum'>Impressum</a></body></html>"
        )
        ausb_full = (
            f"<html><body><h1>Ausbildung zum Koch (m/w/d)</h1>"
            f"<p>Wir suchen Auszubildende zum Koch bei {company_name}.</p>"
            f"<p>Bewerbung an <a href='mailto:{email}'>{email}</a></p></body></html>"
        )
        impr_full = f"<html><body><h2>Impressum</h2><p>Kontakt: {email}</p></body></html>"

        hydrated_html_map[base_url] = home_full
        hydrated_html_map[ausbildung_url] = ausb_full
        hydrated_html_map[impressum_url] = impr_full

        is_js_spa = i > 15
        static_home = "<html><body><div id='app'>Loading...</div></body></html>" if is_js_spa else home_full
        responses.add(responses.GET, base_url, body=static_home, status=200)
        if not is_js_spa:
            responses.add(responses.GET, ausbildung_url, body=ausb_full, status=200)
            responses.add(responses.GET, impressum_url, body=impr_full, status=200)

        sites.append({"name": company_name, "website": base_url})

    # 1. Benchmark `current`
    verifier_cur = GoogleMapsAusbildungVerifier(max_pages=4)
    t0 = time.perf_counter()
    with patch.object(config, "CRAWLER_BACKEND", "current"):
        cur_results = [verifier_cur.verify_business(dict(s), "Koch") for s in sites]
    cur_ms = (time.perf_counter() - t0) * 1000.0
    cur_emails = sum(1 for r in cur_results if r.get("email"))
    cur_ausb = sum(1 for r in cur_results if r.get("is_verified_vacancy"))

    # 2. Benchmark `crawl4ai` with mocked AsyncWebCrawler returning hydrated DOM
    class _MockAsyncWebCrawler:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def arun(self, url: str):
            html = hydrated_html_map.get(url.rstrip("/"), "")
            return SimpleNamespace(success=bool(html), html=html, cleaned_html=html)

    fake_crawl4ai = ModuleType("crawl4ai")
    fake_crawl4ai.AsyncWebCrawler = _MockAsyncWebCrawler

    verifier_c4 = GoogleMapsAusbildungVerifier(max_pages=4)
    t1 = time.perf_counter()
    with patch.dict(sys.modules, {"crawl4ai": fake_crawl4ai}), patch.object(
        config, "CRAWLER_BACKEND", "crawl4ai"
    ):
        c4_results = [verifier_c4.verify_business(dict(s), "Koch") for s in sites]
    c4_ms = (time.perf_counter() - t1) * 1000.0
    c4_emails = sum(1 for r in c4_results if r.get("email"))
    c4_ausb = sum(1 for r in c4_results if r.get("is_verified_vacancy"))

    print(
        f"\n[20-Site Benchmark] current: emails={cur_emails}/20, ausbildung={cur_ausb}/20, time={cur_ms:.1f}ms | "
        f"crawl4ai: emails={c4_emails}/20, ausbildung={c4_ausb}/20, time={c4_ms:.1f}ms"
    )
    assert cur_emails == 15
    assert cur_ausb == 15
    assert c4_emails == 20
    assert c4_ausb == 20


def test_shared_browser_reuse_and_ram_limit_and_http_first():
    from scraper.crawl4ai_adapter import (
        SharedCrawl4AIManager,
        fetch_page_http_first,
        looks_js_dependent_html,
    )

    # 1. JS shell detection
    assert looks_js_dependent_html("<html><body><div id='root'></div></body></html>") is True
    assert looks_js_dependent_html("<html><body>" + ("<p>Content</p>" * 40) + "</body></html>") is False

    # 2. HTTP-first skips Crawl4AI when HTTP returns full HTML
    with patch("scraper.crawl4ai_adapter.fetch_page_with_crawl4ai") as mock_c4:
        full_html = "<html><body>" + ("<p>Hotel Info</p>" * 40) + "</body></html>"
        out = fetch_page_http_first("https://static.test", lambda _u: full_html)
    assert out == full_html
    mock_c4.assert_not_called()

    # 3. Shared browser reuse & RAM limit enforcement
    mgr = SharedCrawl4AIManager()
    launches = {"n": 0}

    class _ReuseCrawler:
        async def __aenter__(self):
            launches["n"] += 1
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def arun(self, url: str):
            return SimpleNamespace(success=True, html=f"<html><body>{url}</body></html>")

    fake_mod = ModuleType("crawl4ai")
    fake_mod.AsyncWebCrawler = _ReuseCrawler

    try:
        with patch.dict(sys.modules, {"crawl4ai": fake_mod}), patch(
            "scraper.crawl4ai_adapter.get_process_tree_rss_mb", return_value=200.0
        ), patch.object(config, "CRAWLER_MAX_RAM_MB", 1024), patch.object(
            config, "CRAWLER_RECYCLE_AFTER_PAGES", 5
        ):
            r1 = mgr.fetch("https://a.test")
            r2 = mgr.fetch("https://b.test")
            assert "a.test" in r1 and "b.test" in r2
            assert launches["n"] == 1  # Browser reused across requests!
            assert mgr.stats()["pages_fetched"] == 2

        # Exceeding RAM limit refuses launch and returns None
        with patch.dict(sys.modules, {"crawl4ai": fake_mod}), patch(
            "scraper.crawl4ai_adapter.get_process_tree_rss_mb", return_value=2048.0
        ), patch.object(config, "CRAWLER_MAX_RAM_MB", 1024):
            r3 = mgr.fetch("https://c.test")
            assert r3 is None
            assert mgr.stats()["recycles"] >= 1
    finally:
        mgr.close()
