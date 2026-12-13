"""
Runtime coordination primitives for the optimized Auto-Extract Contacts pipeline:

1. SingleFlight:
   Prevents duplicate concurrent employer lookups across workers.
2. PageFetchCache:
   Bounded in-memory HTML/response cache so fetched pages are reused across
   website discovery, contact extraction, and application form discovery.
3. EmployerRequestBudget:
   Unified per-employer request count, wall-clock timeout, retry budget,
   TLS certificate verification, and rate-limit / access-restriction enforcement.
4. BrowserPoolLimiter:
   Hard cap on simultaneous Selenium/Chrome browser instances, decoupled from
   lightweight HTTP worker concurrency.
5. ExtractionTelemetry:
   Thread-safe runtime metrics for observability and benchmarking.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

T = TypeVar("T")

_RESTRICTED_MARKERS = (
    "access denied",
    "cf-chl-bypass",
    "cloudflare ray id",
    "please enable cookies",
    "bot protection",
    "sicherheitsabfrage",
    "security check",
)


@dataclass
class CachedPage:
    url: str
    final_url: str
    status_code: int
    html: str
    redirect_chain: List[str] = field(default_factory=list)
    fetched_at: float = field(default_factory=time.time)
    restricted: bool = False
    error: str = ""


class ExtractionTelemetry:
    """Thread-safe counters for HTTP requests, HTML reuse, single-flight, and browsers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.http_requests = 0
            self.http_retries = 0
            self.http_errors = 0
            self.tls_errors = 0
            self.html_cache_hits = 0
            self.singleflight_dedupes = 0
            self.budget_exhausted = 0
            self.rate_limited_or_restricted = 0
            self.browser_acquisitions = 0
            self.active_browsers = 0
            self.peak_concurrent_browsers = 0
            self.browser_instances_created = 0

    def inc(self, field_name: str, amount: int = 1) -> None:
        with self._lock:
            setattr(self, field_name, getattr(self, field_name, 0) + amount)

    def browser_enter(self) -> None:
        with self._lock:
            self.browser_acquisitions += 1
            self.active_browsers += 1
            if self.active_browsers > self.peak_concurrent_browsers:
                self.peak_concurrent_browsers = self.active_browsers

    def browser_exit(self) -> None:
        with self._lock:
            self.active_browsers = max(0, self.active_browsers - 1)

    def snapshot(self) -> Dict[str, int]:
        with self._lock:
            return {
                "http_requests": self.http_requests,
                "http_retries": self.http_retries,
                "http_errors": self.http_errors,
                "tls_errors": self.tls_errors,
                "html_cache_hits": self.html_cache_hits,
                "singleflight_dedupes": self.singleflight_dedupes,
                "budget_exhausted": self.budget_exhausted,
                "rate_limited_or_restricted": self.rate_limited_or_restricted,
                "browser_acquisitions": self.browser_acquisitions,
                "active_browsers": self.active_browsers,
                "peak_concurrent_browsers": self.peak_concurrent_browsers,
                "browser_instances_created": self.browser_instances_created,
            }


_GLOBAL_TELEMETRY = ExtractionTelemetry()


def get_extraction_telemetry() -> ExtractionTelemetry:
    return _GLOBAL_TELEMETRY


class SingleFlight:
    """Deduplicates concurrent executions for the same key across threads."""

    def __init__(self, telemetry: Optional[ExtractionTelemetry] = None):
        self._lock = threading.Lock()
        self._inflight: Dict[str, Dict[str, Any]] = {}
        self._telemetry = telemetry or _GLOBAL_TELEMETRY

    def do(
        self,
        key: str,
        fn: Callable[[], T],
        *,
        wait_timeout: float = 15.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[T, bool]:
        """
        Executes ``fn()`` once for ``key`` across concurrent callers.
        Returns ``(result, was_deduped)``.
        """
        if not key:
            return fn(), False

        with self._lock:
            flight = self._inflight.get(key)
            if flight is None:
                flight = {
                    "event": threading.Event(),
                    "result": None,
                    "error": None,
                }
                self._inflight[key] = flight
                is_leader = True
            else:
                is_leader = False

        if not is_leader:
            self._telemetry.inc("singleflight_dedupes")
            deadline = time.monotonic() + max(0.5, float(wait_timeout))
            while not flight["event"].is_set():
                if cancel_event is not None and cancel_event.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                flight["event"].wait(timeout=min(0.25, remaining))
            if flight["event"].is_set():
                if flight["error"] is not None:
                    raise flight["error"]
                res = flight["result"]
                return (dict(res) if isinstance(res, dict) else res), True
            # Timed out or cancelled waiting for leader
            return fn(), False

        try:
            result = fn()
            flight["result"] = result
            return (dict(result) if isinstance(result, dict) else result), False
        except Exception as exc:
            flight["error"] = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                flight["event"].set()


class PageFetchCache:
    """Bounded LRU cache of fetched HTML pages for cross-stage reuse."""

    def __init__(self, max_entries: int = 1024, ttl_seconds: float = 300.0):
        self.max_entries = max(32, int(max_entries))
        self.ttl_seconds = max(10.0, float(ttl_seconds))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, CachedPage] = OrderedDict()

    @staticmethod
    def _norm_key(url: str) -> str:
        raw = str(url or "").strip()
        if not raw:
            return ""
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return raw.lower()
        path = (parsed.path or "/").rstrip("/") or "/"
        query = f"?{parsed.query}" if parsed.query else ""
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}{query}"

    def get(self, url: str) -> Optional[CachedPage]:
        key = self._norm_key(url)
        if not key:
            return None
        now = time.time()
        with self._lock:
            page = self._entries.get(key)
            if page is None:
                return None
            if (now - page.fetched_at) > self.ttl_seconds:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return page

    def put(self, page: CachedPage) -> None:
        if not page or not page.url:
            return
        keys = {self._norm_key(page.url)}
        if page.final_url:
            keys.add(self._norm_key(page.final_url))
        with self._lock:
            for k in keys:
                if not k:
                    continue
                self._entries[k] = page
                self._entries.move_to_end(k)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_GLOBAL_SINGLEFLIGHT = SingleFlight()
_GLOBAL_PAGE_CACHE = PageFetchCache()


def get_employer_singleflight() -> SingleFlight:
    return _GLOBAL_SINGLEFLIGHT


def get_page_fetch_cache() -> PageFetchCache:
    return _GLOBAL_PAGE_CACHE


class EmployerRequestBudget:
    """
    Unified per-employer request count, timeout, retry, TLS, and rate-limit budget.
    Also integrates with PageFetchCache so identical URLs are never re-fetched.
    """

    def __init__(
        self,
        *,
        max_requests: Optional[int] = None,
        max_seconds: Optional[float] = None,
        connect_timeout: float = 2.5,
        read_timeout: float = 4.0,
        max_retries: int = 1,
        cancel_event: Optional[threading.Event] = None,
        page_cache: Optional[PageFetchCache] = None,
        telemetry: Optional[ExtractionTelemetry] = None,
    ):
        self.max_requests = int(max_requests if max_requests is not None else os.getenv("EMPLOYER_MAX_REQUESTS", "6"))
        self.max_seconds = float(max_seconds if max_seconds is not None else os.getenv("EMPLOYER_MAX_SECONDS", "10.0"))
        self.connect_timeout = float(connect_timeout)
        self.read_timeout = float(read_timeout)
        self.max_retries = max(0, int(max_retries))
        self.cancel_event = cancel_event
        self.page_cache = page_cache if page_cache is not None else _GLOBAL_PAGE_CACHE
        self.telemetry = telemetry or _GLOBAL_TELEMETRY

        self.started_at = time.monotonic()
        self.requests_used = 0
        self.restricted_domains: set[str] = set()
        self.fetched_pages: Dict[str, CachedPage] = {}

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.max_seconds - (time.monotonic() - self.started_at))

    @property
    def remaining_requests(self) -> int:
        return max(0, self.max_requests - self.requests_used)

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def can_request(self, url: str = "") -> bool:
        if self.is_cancelled():
            return False
        if self.requests_used >= self.max_requests or self.remaining_seconds <= 0.15:
            return False
        if url:
            dom = (urlparse(url).hostname or "").lower().removeprefix("www.")
            if dom and dom in self.restricted_domains:
                return False
        return True

    def fetch(
        self,
        session: requests.Session,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        allow_redirects: bool = True,
        use_cache: bool = True,
    ) -> Optional[CachedPage]:
        """
        Fetches a URL respecting:
        - PageFetchCache (HTML reuse across stages)
        - Per-employer request & wall-clock timeout budget
        - Global domain circuit breaker & rate limiter
        - TLS certificate verification (verify=True)
        - Access restrictions (403/429/WAF stops further probes to that domain)
        """
        if not url or not url.startswith(("http://", "https://")):
            return None
        if self.is_cancelled():
            return None

        cache_url = url
        if params:
            # Don't cache parameterized search queries under bare URL
            use_cache = False

        if use_cache:
            cached = self.page_cache.get(cache_url)
            if cached is not None:
                self.telemetry.inc("html_cache_hits")
                self.fetched_pages[cached.final_url or cache_url] = cached
                return cached

        if not self.can_request(url):
            self.telemetry.inc("budget_exhausted")
            return None

        from scraper.rate_limiter import GLOBAL_CIRCUIT_BREAKER, extract_domain

        domain = extract_domain(url)
        if domain:
            cooling, _ = GLOBAL_CIRCUIT_BREAKER.is_cooling_down(domain)
            if cooling:
                self.restricted_domains.add(domain)
                self.telemetry.inc("rate_limited_or_restricted")
                return None

        attempts = 1 + self.max_retries
        last_err = ""
        for attempt in range(attempts):
            if self.is_cancelled():
                return None
            rem = self.remaining_seconds
            if rem <= 0.15 or self.requests_used >= self.max_requests:
                self.telemetry.inc("budget_exhausted")
                return None

            req_read_timeout = min(float(timeout) if timeout is not None else self.read_timeout, rem)
            req_timeout = (min(self.connect_timeout, req_read_timeout), req_read_timeout)

            self.requests_used += 1
            self.telemetry.inc("http_requests")
            if attempt > 0:
                self.telemetry.inc("http_retries")

            try:
                resp = session.get(
                    url,
                    params=params,
                    timeout=req_timeout,
                    allow_redirects=allow_redirects,
                    verify=True,
                )
                status = int(getattr(resp, "status_code", 0) or 0)
                final_url = str(getattr(resp, "url", None) or url)
                body = getattr(resp, "text", "") or ""
                chain = [url]
                for hr in getattr(resp, "history", []) or []:
                    hu = getattr(hr, "url", None)
                    if hu and hu not in chain:
                        chain.append(hu)
                if final_url not in chain:
                    chain.append(final_url)

                if status == 429:
                    retry_after = 60.0
                    try:
                        hdr = (getattr(resp, "headers", None) or {}).get("Retry-After")
                        if hdr and str(hdr).isdigit():
                            retry_after = min(120.0, max(5.0, float(hdr)))
                    except Exception:
                        pass
                    if domain:
                        GLOBAL_CIRCUIT_BREAKER.record_429(domain, cooldown_seconds=retry_after)
                        self.restricted_domains.add(domain)
                    self.telemetry.inc("rate_limited_or_restricted")
                    page = CachedPage(
                        url=url, final_url=final_url, status_code=status,
                        html="", redirect_chain=chain, restricted=True,
                    )
                    if use_cache:
                        self.page_cache.put(page)
                    return page

                if status in (401, 403):
                    if domain:
                        self.restricted_domains.add(domain)
                    self.telemetry.inc("rate_limited_or_restricted")
                    page = CachedPage(
                        url=url, final_url=final_url, status_code=status,
                        html="", redirect_chain=chain, restricted=True,
                    )
                    if use_cache:
                        self.page_cache.put(page)
                    return page

                if status >= 500 and attempt < attempts - 1:
                    time.sleep(0.25 * (attempt + 1))
                    continue

                body_low = body[:4000].lower() if body else ""
                is_restricted = any(m in body_low for m in _RESTRICTED_MARKERS) and len(body) < 15000
                if is_restricted and domain:
                    self.restricted_domains.add(domain)
                    self.telemetry.inc("rate_limited_or_restricted")

                page = CachedPage(
                    url=url,
                    final_url=final_url,
                    status_code=status,
                    html=body if not is_restricted else "",
                    redirect_chain=chain,
                    restricted=is_restricted,
                )
                if use_cache and status in (200, 404, 410):
                    self.page_cache.put(page)
                self.fetched_pages[final_url] = page
                return page

            except requests.exceptions.SSLError as ssl_err:
                # Never bypass TLS verification on certificate error
                self.telemetry.inc("tls_errors")
                self.telemetry.inc("http_errors")
                last_err = f"TLS verification failed: {ssl_err}"
                logger.debug("TLS verification error for %s: %s", url, ssl_err)
                break
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as net_err:
                self.telemetry.inc("http_errors")
                last_err = str(net_err)
                if attempt < attempts - 1 and self.can_request(url):
                    time.sleep(0.2)
                    continue
                break
            except Exception as exc:
                self.telemetry.inc("http_errors")
                last_err = str(exc)
                break

        return CachedPage(url=url, final_url=url, status_code=0, html="", error=last_err)


class BrowserPoolLimiter:
    """Enforces a strict upper bound on simultaneous Selenium browser instances."""

    def __init__(self, max_browsers: Optional[int] = None, telemetry: Optional[ExtractionTelemetry] = None):
        limit = int(max_browsers if max_browsers is not None else os.getenv("AUTO_EXTRACTION_MAX_BROWSERS", "2"))
        self.max_browsers = max(1, limit)
        self._sem = threading.BoundedSemaphore(self.max_browsers)
        self._telemetry = telemetry or _GLOBAL_TELEMETRY

    @contextmanager
    def acquire(self, timeout: float = 30.0, cancel_event: Optional[threading.Event] = None):
        acquired = False
        deadline = time.monotonic() + max(0.5, float(timeout))
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Browser acquisition cancelled")
            if self._sem.acquire(timeout=min(0.25, max(0.05, deadline - time.monotonic()))):
                acquired = True
                break
        if not acquired:
            raise TimeoutError(f"Timed out waiting for browser slot (limit={self.max_browsers})")
        self._telemetry.browser_enter()
        try:
            yield
        finally:
            self._telemetry.browser_exit()
            self._sem.release()


_BROWSER_LIMITER_LOCK = threading.Lock()
_BROWSER_LIMITER: Optional[BrowserPoolLimiter] = None


def get_browser_pool_limiter(max_browsers: Optional[int] = None) -> BrowserPoolLimiter:
    global _BROWSER_LIMITER
    with _BROWSER_LIMITER_LOCK:
        if _BROWSER_LIMITER is None or (max_browsers is not None and _BROWSER_LIMITER.max_browsers != max(1, int(max_browsers))):
            _BROWSER_LIMITER = BrowserPoolLimiter(max_browsers=max_browsers)
        return _BROWSER_LIMITER


def build_pooled_http_session(pool_size: int = 16) -> requests.Session:
    """Creates a connection-pooled requests.Session with TLS verification strictly enabled."""
    session = requests.Session()
    session.verify = True
    adapter = HTTPAdapter(
        pool_connections=max(4, int(pool_size)),
        pool_maxsize=max(4, int(pool_size)),
        max_retries=0,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session
