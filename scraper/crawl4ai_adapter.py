"""
Optional crawl4ai (Playwright-backed) website crawler adapter.
Default crawler remains 'current' (requests.Session + BeautifulSoup).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

import config

logger = logging.getLogger(__name__)


def is_crawl4ai_available() -> bool:
    """Return True if crawl4ai can be imported cleanly."""
    try:
        import crawl4ai  # noqa: F401
        return True
    except (ImportError, OSError, Exception) as exc:
        logger.debug("crawl4ai unavailable (%s: %s)", type(exc).__name__, exc)
        return False


def resolve_crawler_backend(mode: Optional[str] = None) -> str:
    """Resolve effective crawler backend ('current' or 'crawl4ai')."""
    selected = str(mode if mode is not None else getattr(config, "CRAWLER_BACKEND", "current")).strip().lower()
    if selected == "crawl4ai":
        if is_crawl4ai_available():
            return "crawl4ai"
        logger.warning("CRAWLER_BACKEND=crawl4ai requested, but crawl4ai is not installed; falling back to current.")
        return "current"
    return "current"


async def _arun_crawl4ai(url: str, timeout: float = 10.0) -> Optional[str]:
    from crawl4ai import AsyncWebCrawler

    async with AsyncWebCrawler() as crawler:
        result = await asyncio.wait_for(crawler.arun(url=url), timeout=timeout)
        if result and getattr(result, "success", True):
            return getattr(result, "html", None) or getattr(result, "cleaned_html", None)
    return None


def fetch_page_with_crawl4ai(url: str, timeout: float = 10.0) -> Optional[str]:
    """Fetch rendered HTML for a company/career/impressum URL via crawl4ai."""
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop and loop.is_running():
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, _arun_crawl4ai(url, timeout=timeout)).result(timeout=timeout + 2)
        return asyncio.run(_arun_crawl4ai(url, timeout=timeout))
    except Exception as exc:
        logger.warning("crawl4ai fetch failed for %s (%s); falling back to current.", url, exc)
        return None
