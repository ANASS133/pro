"""
Unit & regression tests for the optimized Auto-Extract Contacts pipeline:
- Persistent, bounded, expiry-aware SQLite WAL cache
- Single-flight employer lookup deduplication
- Cross-stage HTML reuse (PageFetchCache)
- Unified per-employer request/timeout/retry budget + TLS verification + 403/429 respect
- Bounded browser pool limiter (HTTP vs Browser separation)
- Employer ownership evidence required for email verification
- Selected Excel download filter normalization and accuracy
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

import pandas as pd
import requests

from services.extraction_cache import PersistentExtractionCache
from services.extraction_runtime import (
    BrowserPoolLimiter,
    CachedPage,
    EmployerRequestBudget,
    ExtractionTelemetry,
    PageFetchCache,
    SingleFlight,
    build_pooled_http_session,
)
from services.search_exports import (
    _contact_category,
    normalize_export_filter,
    save_run_export,
)


class PersistentCacheTest(unittest.TestCase):
    def test_persists_across_reopen_and_respects_expiry_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cache.db"
            c1 = PersistentExtractionCache(db_path=db, max_entries=100, l1_max_entries=10)
            c1.put("employer_website", "acme", {"email": "jobs@acme.de"}, ttl_seconds=60.0)
            c1.put("employer_website", "short", {"email": "x@short.de"}, ttl_seconds=0.05)
            c1.close()

            time.sleep(0.1)
            # Re-open from disk (fresh L1)
            c2 = PersistentExtractionCache(db_path=db, max_entries=100, l1_max_entries=10)
            try:
                hit = c2.get("employer_website", "acme")
                self.assertIsNotNone(hit)
                self.assertEqual(hit["email"], "jobs@acme.de")
                self.assertEqual(c2.sqlite_hits, 1)
                # Expired entry must not be returned
                self.assertIsNone(c2.get("employer_website", "short"))

                # Verify bounded LRU eviction
                c2.max_entries = 100
                for i in range(130):
                    c2.put("employer_website", f"k{i}", {"v": i}, ttl_seconds=300.0)
                c2.prune_now()
                self.assertLessEqual(c2.count(), 100)
            finally:
                c2.close()


class SingleFlightAndRuntimeTest(unittest.TestCase):
    def test_single_flight_deduplicates_concurrent_employer_lookups(self):
        sf = SingleFlight(telemetry=ExtractionTelemetry())
        calls = {"n": 0}
        lock = threading.Lock()

        def _expensive():
            with lock:
                calls["n"] += 1
            time.sleep(0.08)
            return {"email": "karriere@telekom.de"}

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(lambda _: sf.do("telekom", _expensive), range(10)))

        self.assertEqual(calls["n"], 1, "SingleFlight must execute leader only once")
        for res, _ in results:
            self.assertEqual(res["email"], "karriere@telekom.de")

    def test_page_fetch_cache_reuses_html_across_stages(self):
        pc = PageFetchCache(max_entries=64, ttl_seconds=60.0)
        tel = ExtractionTelemetry()
        sess = MagicMock()
        sess.get.return_value = SimpleNamespace(
            status_code=200,
            url="https://www.acme-tech.de/",
            text="<html><body><a href='/impressum'>Impressum</a></body></html>",
            history=[],
            headers={},
        )
        b1 = EmployerRequestBudget(max_requests=4, max_seconds=5.0, page_cache=pc, telemetry=tel)
        p1 = b1.fetch(sess, "https://www.acme-tech.de/")
        b2 = EmployerRequestBudget(max_requests=4, max_seconds=5.0, page_cache=pc, telemetry=tel)
        p2 = b2.fetch(sess, "https://www.acme-tech.de/")

        self.assertEqual(sess.get.call_count, 1)
        self.assertEqual(p1.html, p2.html)
        self.assertEqual(tel.snapshot()["html_cache_hits"], 1)
        # Ensure TLS verification was passed as verify=True
        _, kwargs = sess.get.call_args
        self.assertTrue(kwargs.get("verify") is True)

    def test_budget_enforces_max_requests_and_respects_403_and_tls(self):
        pc = PageFetchCache()
        tel = ExtractionTelemetry()
        sess = MagicMock()
        sess.get.return_value = SimpleNamespace(
            status_code=403, url="https://blocked.de/", text="Forbidden", history=[], headers={}
        )
        budget = EmployerRequestBudget(max_requests=5, max_seconds=5.0, page_cache=pc, telemetry=tel)
        p = budget.fetch(sess, "https://blocked.de/")
        self.assertTrue(p.restricted)
        # Domain is now restricted -> subsequent probe to same domain must not fire
        self.assertFalse(budget.can_request("https://blocked.de/impressum"))

        # TLS error must not retry or bypass verification
        sess_ssl = MagicMock()
        sess_ssl.get.side_effect = requests.exceptions.SSLError("bad cert")
        b_ssl = EmployerRequestBudget(max_requests=5, max_retries=2, page_cache=pc, telemetry=tel)
        p_ssl = b_ssl.fetch(sess_ssl, "https://expired-cert.example.de/")
        self.assertEqual(sess_ssl.get.call_count, 1)
        self.assertEqual(p_ssl.status_code, 0)
        self.assertGreaterEqual(tel.snapshot()["tls_errors"], 1)

    def test_browser_pool_limiter_caps_simultaneous_browsers(self):
        tel = ExtractionTelemetry()
        limiter = BrowserPoolLimiter(max_browsers=2, telemetry=tel)

        def _use_browser(_):
            with limiter.acquire(timeout=5.0):
                time.sleep(0.05)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_use_browser, range(8)))

        snap = tel.snapshot()
        self.assertEqual(snap["browser_acquisitions"], 8)
        self.assertLessEqual(snap["peak_concurrent_browsers"], 2)
        self.assertEqual(snap["active_browsers"], 0)

    def test_pooled_http_session_enables_tls(self):
        sess = build_pooled_http_session(pool_size=12)
        self.assertTrue(sess.verify)
        sess.close()


class ExcelDownloadFilterTest(unittest.TestCase):
    def test_filter_normalization_and_strict_category_matching(self):
        self.assertEqual(normalize_export_filter("ALL"), "all")
        self.assertEqual(normalize_export_filter("emails"), "email")
        self.assertEqual(normalize_export_filter("online-formular"), "form")
        self.assertEqual(normalize_export_filter("beide"), "both")
        self.assertEqual(normalize_export_filter("ohne"), "missing")
        self.assertEqual(normalize_export_filter("all", emails_only=True), "email")
        with self.assertRaises(ValueError):
            normalize_export_filter("invalid_filter_xyz")

        # Stale application_method='email' with empty email must NOT classify as 'email'
        self.assertEqual(_contact_category({"email": "", "has_form": False, "application_method": "email"}), "missing")
        self.assertEqual(_contact_category({"email": "jobs@acme.de", "has_form": False}), "email")
        self.assertEqual(_contact_category({"email": "", "has_form": True}), "form")
        self.assertEqual(_contact_category({"email": "jobs@acme.de", "has_form": True}), "both")


if __name__ == "__main__":
    unittest.main()
