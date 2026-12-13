"""
Optional crawl4ai (Playwright-backed) website crawler adapter with a shared
reusable browser instance, HTTP-first fallback, and strict memory limits.
Default crawler remains 'current' (requests.Session + BeautifulSoup).
"""
from __future__ import annotations

import asyncio
import atexit
import logging
import threading
from typing import Callable, Dict, Optional

import psutil

import config

logger = logging.getLogger(__name__)

_JS_SHELL_MARKERS = (
    "enable javascript",
    "you need to enable javascript",
    'id="root"></div>',
    "id='root'></div>",
    'id="app"></div>',
    "id='app'></div>",
    'id="__next"></div>',
    "id='__next'></div>",
)


def is_crawl4ai_available() -> bool:
    """Return True if crawl4ai can be imported cleanly."""
    try:
        import crawl4ai  # noqa: F401
        return True
    except (ImportError, OSError, Exception) as exc:
        logger.debug("crawl4ai unavailable (%s: %s)", type(exc).__name__, exc)
        return False


def resolve_crawler_backend(mode: Optional[str] = None) -> str:
    """Resolve effective crawler backend ('current', 'http_first_fallback', or 'crawl4ai')."""
    selected = str(mode if mode is not None else getattr(config, "CRAWLER_BACKEND", "current")).strip().lower()
    if selected in {"crawl4ai", "http_first_fallback"}:
        if is_crawl4ai_available():
            return selected
        logger.warning("CRAWLER_BACKEND=%s requested, but crawl4ai is not installed; falling back to current.", selected)
        return "current"
    return "current"


def get_process_tree_rss_mb() -> float:
    """Return current Python + child process tree RSS memory in MB."""
    proc = psutil.Process()
    total = proc.memory_info().rss
    for child in proc.children(recursive=True):
        try:
            total += child.memory_info().rss
        except psutil.NoSuchProcess:
            pass
    return total / (1024 * 1024)


def looks_js_dependent_html(html: Optional[str]) -> bool:
    """Heuristic check for empty or client-side-rendered JS shell responses."""
    if not html:
        return True
    stripped = html.strip()
    if len(stripped) < 400:
        return True
    low = stripped.lower()
    return any(marker in low for marker in _JS_SHELL_MARKERS)


class SharedCrawl4AIManager:
    """
    Thread-safe singleton managing a single reusable AsyncWebCrawler browser
    on a dedicated background asyncio event loop, bounded by RAM & page limits.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._crawler = None
        self._pages_since_launch = 0
        self._stats: Dict[str, int] = {
            "browser_launches": 0,
            "pages_fetched": 0,
            "recycles": 0,
        }

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            return self._loop
        ready = threading.Event()

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=_runner, daemon=True, name="crawl4ai-loop")
        self._thread.start()
        ready.wait(timeout=5.0)
        assert self._loop is not None
        return self._loop

    async def _start_crawler(self) -> None:
        from crawl4ai import AsyncWebCrawler

        crawler = AsyncWebCrawler()
        await crawler.__aenter__()
        self._crawler = crawler
        self._pages_since_launch = 0
        self._stats["browser_launches"] += 1

    async def _close_crawler_async(self) -> None:
        if self._crawler is not None:
            try:
                await self._crawler.__aexit__(None, None, None)
            except Exception:
                pass
            self._crawler = None
            self._pages_since_launch = 0

    async def _fetch_async(self, url: str, timeout: float) -> Optional[str]:
        max_ram_mb = int(getattr(config, "CRAWLER_MAX_RAM_MB", 1024))
        recycle_after = int(getattr(config, "CRAWLER_RECYCLE_AFTER_PAGES", 25))

        if self._crawler is not None and self._pages_since_launch >= recycle_after:
            await self._close_crawler_async()
            self._stats["recycles"] += 1

        rss_mb = get_process_tree_rss_mb()
        if rss_mb > max_ram_mb:
            if self._crawler is not None:
                logger.warning("Crawl4AI tree RSS %.1f MB > %d MB limit; recycling browser.", rss_mb, max_ram_mb)
                await self._close_crawler_async()
                self._stats["recycles"] += 1
                rss_mb = get_process_tree_rss_mb()
            if rss_mb > max_ram_mb:
                logger.warning("Process RSS %.1f MB still exceeds %d MB limit; skipping browser launch.", rss_mb, max_ram_mb)
                return None

        if self._crawler is None:
            await self._start_crawler()

        result = await asyncio.wait_for(self._crawler.arun(url=url), timeout=timeout)
        self._pages_since_launch += 1
        self._stats["pages_fetched"] += 1
        if result and getattr(result, "success", True):
            return getattr(result, "html", None) or getattr(result, "cleaned_html", None)
        return None

    def fetch(self, url: str, timeout: float = 10.0) -> Optional[str]:
        with self._lock:
            try:
                loop = self._ensure_loop()
                fut = asyncio.run_coroutine_threadsafe(self._fetch_async(url, timeout), loop)
                return fut.result(timeout=timeout + 8.0)
            except Exception as exc:
                logger.warning("crawl4ai fetch failed for %s (%s); falling back to current.", url, exc)
                return None

    def close(self) -> None:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                try:
                    fut = asyncio.run_coroutine_threadsafe(self._close_crawler_async(), self._loop)
                    fut.result(timeout=5.0)
                except Exception:
                    pass

    def stats(self) -> Dict[str, int]:
        with self._lock:
            return {
                **self._stats,
                "browser_active": int(self._crawler is not None),
                "pages_since_launch": self._pages_since_launch,
            }


_SHARED_MANAGER = SharedCrawl4AIManager()
atexit.register(_SHARED_MANAGER.close)


def fetch_page_with_crawl4ai(url: str, timeout: float = 10.0) -> Optional[str]:
    """Fetch rendered HTML for a company/career/impressum URL via the shared browser."""
    return _SHARED_MANAGER.fetch(url, timeout=timeout)


def close_shared_crawler() -> None:
    """Close the shared Crawl4AI browser instance if running."""
    _SHARED_MANAGER.close()


def get_shared_crawler_stats() -> Dict[str, int]:
    """Return reuse and lifecycle counters for the shared Crawl4AI browser."""
    return _SHARED_MANAGER.stats()


def fetch_page_http_first(
    url: str,
    http_fetch: Callable[[str], Optional[str]],
    timeout: float = 10.0,
) -> Optional[str]:
    """
    Try lightweight HTTP first; only invoke the shared Crawl4AI browser when
    HTTP returns empty, blocked, or JS-dependent shell HTML.
    """
    http_html = http_fetch(url)
    if http_html and not looks_js_dependent_html(http_html):
        return http_html
    rendered = fetch_page_with_crawl4ai(url, timeout=timeout)
    return rendered or http_html
