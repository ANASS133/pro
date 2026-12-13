"""
Persistent, bounded, expiry-aware SQLite WAL cache for Auto-Extract Contacts.

Provides:
- Fast L1 in-memory LRU cache backed by persistent SQLite WAL storage (data/extraction_cache.db).
- Strict namespace isolation:
    - "job_result"       (Tier 1: keyed by canonical vacancy URL / job ID)
    - "employer_contact" (Tier 2: keyed by verified employer domain or company identity)
    - "employer_website" (Tier 2: discovered employer website + contacts)
- Configurable TTLs (separate positive vs negative TTLs) and bounded max_entries with LRU eviction.
- Thread-safe across concurrent HTTP and browser workers.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_CACHE_DB_PATH = Path("data") / "extraction_cache.db"

# Default TTLs in seconds
TTL_JOB_POSITIVE = 72 * 3600       # 3 days
TTL_JOB_NEGATIVE = 6 * 3600        # 6 hours
TTL_EMPLOYER_POSITIVE = 7 * 86400  # 7 days
TTL_EMPLOYER_NEGATIVE = 24 * 3600  # 24 hours


class PersistentExtractionCache:
    """Thread-safe, bounded, expiry-aware SQLite WAL cache with L1 LRU."""

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        max_entries: int = 10_000,
        l1_max_entries: int = 2_000,
    ):
        env_path = os.getenv("EXTRACTION_CACHE_DB_PATH", "").strip()
        resolved = Path(db_path) if db_path is not None else (Path(env_path) if env_path else DEFAULT_CACHE_DB_PATH)
        self.db_path = resolved
        self.max_entries = max(100, int(max_entries))
        self.l1_max_entries = max(50, int(l1_max_entries))

        self._lock = threading.RLock()
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self._l1: OrderedDict[Tuple[str, str], Tuple[Dict[str, Any], float]] = OrderedDict()
        self._writes_since_prune = 0
        self._closed = False

        # Telemetry counters
        self.hits = 0
        self.misses = 0
        self.l1_hits = 0
        self.sqlite_hits = 0
        self.writes = 0
        self.evictions = 0
        self.expired_evictions = 0

        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        self._local.conn = conn
        self._all_conns.append(conn)
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cache_entries (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL,
                    is_positive INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (namespace, cache_key)
                );
                CREATE INDEX IF NOT EXISTS idx_cache_expires
                    ON cache_entries(expires_at);
                CREATE INDEX IF NOT EXISTS idx_cache_lru
                    ON cache_entries(last_accessed_at);
                """
            )
            conn.commit()

    def get(self, namespace: str, cache_key: str) -> Optional[Dict[str, Any]]:
        if not namespace or not cache_key:
            return None
        now = time.time()
        l1_key = (namespace, cache_key)

        with self._lock:
            cached = self._l1.get(l1_key)
            if cached is not None:
                payload, expires_at = cached
                if expires_at > now:
                    self._l1.move_to_end(l1_key)
                    self.hits += 1
                    self.l1_hits += 1
                    return dict(payload)
                # Expired in L1
                self._l1.pop(l1_key, None)
                self.expired_evictions += 1

            try:
                conn = self._get_conn()
                row = conn.execute(
                    "SELECT payload_json, expires_at FROM cache_entries WHERE namespace = ? AND cache_key = ?",
                    (namespace, cache_key),
                ).fetchone()
                if row is None:
                    self.misses += 1
                    return None
                payload_json, expires_at = row
                if float(expires_at) <= now:
                    conn.execute(
                        "DELETE FROM cache_entries WHERE namespace = ? AND cache_key = ?",
                        (namespace, cache_key),
                    )
                    conn.commit()
                    self.expired_evictions += 1
                    self.misses += 1
                    return None
                payload = json.loads(payload_json)
                if not isinstance(payload, dict):
                    self.misses += 1
                    return None
                # Touch last_accessed_at best-effort for LRU accuracy
                conn.execute(
                    "UPDATE cache_entries SET last_accessed_at = ? WHERE namespace = ? AND cache_key = ?",
                    (now, namespace, cache_key),
                )
                conn.commit()
                self._l1_put(l1_key, payload, float(expires_at))
                self.hits += 1
                self.sqlite_hits += 1
                return dict(payload)
            except Exception as exc:
                logger.debug("SQLite cache get error (%s:%s): %s", namespace, cache_key, exc)
                self.misses += 1
                return None

    def put(
        self,
        namespace: str,
        cache_key: str,
        payload: Dict[str, Any],
        *,
        ttl_seconds: Optional[float] = None,
        is_positive: bool = True,
    ) -> None:
        if not namespace or not cache_key or not isinstance(payload, dict):
            return
        if ttl_seconds is None:
            if namespace == "job_result":
                ttl_seconds = TTL_JOB_POSITIVE if is_positive else TTL_JOB_NEGATIVE
            else:
                ttl_seconds = TTL_EMPLOYER_POSITIVE if is_positive else TTL_EMPLOYER_NEGATIVE

        now = time.time()
        expires_at = now + max(0.01, float(ttl_seconds))
        l1_key = (namespace, cache_key)
        clean_payload = dict(payload)

        with self._lock:
            self._l1_put(l1_key, clean_payload, expires_at)
            try:
                serialized = json.dumps(clean_payload, ensure_ascii=False, default=str)
                conn = self._get_conn()
                conn.execute(
                    """
                    INSERT INTO cache_entries
                        (namespace, cache_key, payload_json, created_at, expires_at, last_accessed_at, is_positive)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, cache_key) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        created_at = excluded.created_at,
                        expires_at = excluded.expires_at,
                        last_accessed_at = excluded.last_accessed_at,
                        is_positive = excluded.is_positive
                    """,
                    (namespace, cache_key, serialized, now, expires_at, now, 1 if is_positive else 0),
                )
                self.writes += 1
                self._writes_since_prune += 1
                if self._writes_since_prune >= 50:
                    self._prune_locked(conn, now)
                    self._writes_since_prune = 0
                conn.commit()
            except Exception as exc:
                logger.debug("SQLite cache put error (%s:%s): %s", namespace, cache_key, exc)

    def _l1_put(self, l1_key: Tuple[str, str], payload: Dict[str, Any], expires_at: float) -> None:
        self._l1[l1_key] = (payload, expires_at)
        self._l1.move_to_end(l1_key)
        while len(self._l1) > self.l1_max_entries:
            self._l1.popitem(last=False)

    def _prune_locked(self, conn: sqlite3.Connection, now: float) -> None:
        cur = conn.execute("DELETE FROM cache_entries WHERE expires_at <= ?", (now,))
        if cur.rowcount and cur.rowcount > 0:
            self.expired_evictions += cur.rowcount
        row = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()
        total = int(row[0]) if row else 0
        excess = total - self.max_entries
        if excess > 0:
            cur2 = conn.execute(
                """
                DELETE FROM cache_entries
                WHERE rowid IN (
                    SELECT rowid FROM cache_entries
                    ORDER BY last_accessed_at ASC
                    LIMIT ?
                )
                """,
                (excess,),
            )
            if cur2.rowcount and cur2.rowcount > 0:
                self.evictions += cur2.rowcount

    def prune_now(self) -> int:
        now = time.time()
        with self._lock:
            before = self.evictions + self.expired_evictions
            conn = self._get_conn()
            self._prune_locked(conn, now)
            conn.commit()
            return (self.evictions + self.expired_evictions) - before

    def clear(self, namespace: Optional[str] = None) -> None:
        with self._lock:
            if namespace is None:
                self._l1.clear()
                self.hits = 0
                self.misses = 0
                self.l1_hits = 0
                self.sqlite_hits = 0
                self.writes = 0
                self.evictions = 0
                self.expired_evictions = 0
            else:
                for k in [k for k in self._l1 if k[0] == namespace]:
                    self._l1.pop(k, None)
            try:
                conn = self._get_conn()
                if namespace is None:
                    conn.execute("DELETE FROM cache_entries")
                else:
                    conn.execute("DELETE FROM cache_entries WHERE namespace = ?", (namespace,))
                conn.commit()
            except Exception as exc:
                logger.debug("SQLite cache clear error: %s", exc)

    def count(self, namespace: Optional[str] = None) -> int:
        with self._lock:
            try:
                conn = self._get_conn()
                if namespace is None:
                    row = conn.execute("SELECT COUNT(*) FROM cache_entries").fetchone()
                else:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM cache_entries WHERE namespace = ?",
                        (namespace,),
                    ).fetchone()
                return int(row[0]) if row else 0
            except Exception:
                return len(self._l1)

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "db_path": str(self.db_path),
                "entries": self.count(),
                "l1_entries": len(self._l1),
                "max_entries": self.max_entries,
                "hits": self.hits,
                "misses": self.misses,
                "l1_hits": self.l1_hits,
                "sqlite_hits": self.sqlite_hits,
                "writes": self.writes,
                "evictions": self.evictions,
                "expired_evictions": self.expired_evictions,
            }

    def close(self) -> None:
        with self._lock:
            for conn in list(self._all_conns):
                try:
                    conn.close()
                except Exception:
                    pass
            self._all_conns.clear()
            self._local.conn = None


_PERSISTENT_CACHE_LOCK = threading.Lock()
_PERSISTENT_CACHE_INSTANCE: Optional[PersistentExtractionCache] = None


def get_persistent_extraction_cache(
    db_path: Optional[Path | str] = None,
    max_entries: int = 10_000,
) -> PersistentExtractionCache:
    """Returns the process-wide persistent SQLite extraction cache."""
    global _PERSISTENT_CACHE_INSTANCE
    if db_path is not None:
        return PersistentExtractionCache(db_path=db_path, max_entries=max_entries)
    with _PERSISTENT_CACHE_LOCK:
        if _PERSISTENT_CACHE_INSTANCE is None:
            _PERSISTENT_CACHE_INSTANCE = PersistentExtractionCache(max_entries=max_entries)
        return _PERSISTENT_CACHE_INSTANCE


def set_persistent_extraction_cache(cache: Optional[PersistentExtractionCache]) -> None:
    """Override the global persistent cache (used by tests and isolated benchmarks)."""
    global _PERSISTENT_CACHE_INSTANCE
    with _PERSISTENT_CACHE_LOCK:
        _PERSISTENT_CACHE_INSTANCE = cache
