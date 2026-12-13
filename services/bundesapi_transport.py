"""Shared BundesAPI request budget and bounded, durable raw-detail cache."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

DETAIL_CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "bundesapi_details.sqlite3"


class RequestBudget:
    """One active HTTP request; spacing is measured between request starts."""
    def __init__(self):
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.last_start = None
        self.last_interval = 0
        self.blocked_until = 0

    def defer(self, seconds):
        with self.state_lock:
            self.blocked_until = max(self.blocked_until, time.monotonic() + max(0, seconds))

    @contextmanager
    def request(self, client):
        while not self.lock.acquire(timeout=.1):
            client.check_cancel()
        try:
            client.check_cancel()
            with self.state_lock:
                deadline = self.blocked_until
                if self.last_start is not None:
                    deadline = max(deadline, self.last_start + max(self.last_interval, client.delay))
            started = time.perf_counter()
            client._wait(max(0, deadline - time.monotonic()))
            client.metrics["rate_wait_seconds"] += time.perf_counter() - started
            client.check_cancel()
            with self.state_lock:
                self.last_start, self.last_interval = time.monotonic(), client.delay
            yield
        finally:
            self.lock.release()


REQUEST_BUDGET = RequestBudget()


def source_session(cancel, interval, timeout):
    """Coordinate the Original Scraper too when both BA sources are selected.

    Its protocol/filtering stay unchanged; only requests to the same JSON API
    participate in the shared upstream budget.
    """
    import requests
    from requests.adapters import HTTPAdapter
    from services.search_sources import ControlledSession, SourceCancelled
    from services.bundesapi_settings import get_technical

    class SharedSession(ControlledSession):
        def __init__(self):
            super().__init__(cancel, interval, timeout)
            self.delay = max(interval, get_technical()["min_interval_seconds"])
            self.metrics = {"rate_wait_seconds": 0.0}
            self.mount("https://rest.arbeitsagentur.de/", HTTPAdapter(pool_connections=1, pool_maxsize=1, pool_block=True, max_retries=0))

        def check_cancel(self):
            if self.cancel.is_set():
                raise SourceCancelled("Source cancelled")

        def _wait(self, seconds):
            if self.cancel.wait(seconds):
                self.check_cancel()

        def request(self, method, url, **kwargs):
            if not url.startswith("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/"):
                return super().request(method, url, **kwargs)
            with REQUEST_BUDGET.request(self):
                try:
                    result = super().request(method, url, **kwargs)
                except requests.HTTPError:
                    until = getattr(self.cancel, "retry_until", 0)
                    if until > time.time():
                        REQUEST_BUDGET.defer(until - time.time())
                    raise
                if result.headers.get("Retry-After"):
                    from services.bundesapi_client import BundesAPIClient
                    REQUEST_BUDGET.defer(BundesAPIClient._retry_delay(result, 0))
                return result
    return SharedSession()


class DetailCache:
    def __init__(self, path=None, ttl=3600):
        self.path = Path(path or DETAIL_CACHE_PATH)
        self.ttl = ttl
        self.connection = None

    def _db(self):
        if self.connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, timeout=30)
            self.connection.execute("PRAGMA busy_timeout=30000")
            self.connection.execute("CREATE TABLE IF NOT EXISTS details (reference TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL, version TEXT NOT NULL)")
            self.connection.execute("CREATE INDEX IF NOT EXISTS detail_expiry ON details(expires)")
        return self.connection

    @staticmethod
    def version(raw):
        return str((raw or {}).get("modifikationsTimestamp") or (raw or {}).get("aenderungsdatum") or "")

    def get(self, reference, listing=None):
        row = self._db().execute("SELECT data, expires, version FROM details WHERE reference=?", (reference,)).fetchone()
        if row and row[1] > time.time() and (not self.version(listing) or row[2] == self.version(listing)):
            try:
                return True, json.loads(row[0])
            except ValueError:
                self.delete(reference)
        return False, None

    def delete(self, reference):
        with self._db() as db:
            db.execute("DELETE FROM details WHERE reference=?", (reference,))

    def put(self, reference, data, listing=None):
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO details VALUES (?, ?, ?, ?)",
                       (reference, json.dumps(data, ensure_ascii=False), time.time() + (60 if data is None else self.ttl),
                        self.version(listing) or self.version(data)))
            # Expired entries are pruned incrementally without evicting fresh details.
            db.execute("DELETE FROM details WHERE reference IN (SELECT reference FROM details WHERE expires < ? LIMIT 100)", (time.time(),))

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
