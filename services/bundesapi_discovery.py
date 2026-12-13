"""Durable, bounded Ausbildung discovery, independent of the Maps employer engine."""
from __future__ import annotations

import json
import hashlib
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.bundesapi_client import (
    BundesAPIClient, BundesAPIError, CollectionCancelled, normalize_job,
    parse_date, require_authorization,
)
from services.bundesapi_settings import get_technical

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]
_ACTIVE_WORKERS = {}
_WORKER_LOCK = threading.RLock()
_TERMINAL_STATUSES = {"completed", "limited", "failed", "cancelled", "interrupted"}
_STALE_HEARTBEAT_SECONDS = 300.0


class BundesAPILockError(ValueError):
    """Raised when a genuinely active BundesAPI job already holds the execution lock."""

    def __init__(self, message: str, blocking_job: dict | None = None):
        super().__init__(message)
        self.blocking_job = blocking_job or {}


def catalog_queries(category_ids=None):
    selected = set(category_ids or [e["id"] for e in AUSBILDUNG_CATALOG])
    if not selected or selected - {e["id"] for e in AUSBILDUNG_CATALOG}:
        raise ValueError("Unknown Ausbildung category ID")
    return [{"id": e["id"], "title": e["title"],
             "keyword": e["title"].removeprefix("Ausbildung als ")}
            for e in AUSBILDUNG_CATALOG if e["id"] in selected]


def validate_filters(filters):
    defaults = {"location": "", "radius": None, "published_since": None,
                "start_from": "2027-01-01", "include_unknown_start": False,
                "page_size": 100, "max_pages": 100, "max_results": None,
                "employer": "", "temporary_agencies": False, "private_agencies": False,
                "fetch_details": True, "crawl_websites": False}
    unknown = set(filters) - set(defaults) - {"category_ids"}
    if unknown:
        raise ValueError("Unknown filters: " + ", ".join(sorted(unknown)))
    result = {**defaults, **filters}
    catalog_queries(result.get("category_ids"))
    if not parse_date(result["start_from"]):
        raise ValueError("start_from must be an ISO date")
    for key, high in (("page_size", 100), ("max_pages", 100)):
        if type(result[key]) is not int or not 1 <= result[key] <= high:
            raise ValueError(f"{key} must be an integer in 1..{high}")
    # Limits saved in Settings are a ceiling even when an API caller requests more.
    technical = get_technical()
    if "max_results" not in filters:
        result["max_results"] = technical["default_max_results"]
    for key in ("page_size", "max_pages"):
        result[key] = min(result[key], technical[key])
    for key in ("include_unknown_start", "temporary_agencies", "private_agencies", "fetch_details", "crawl_websites"):
        if type(result[key]) is not bool:
            raise ValueError(f"{key} must be a boolean")
    for key, high in (("published_since", 100), ("radius", 200), ("max_results", 1000000)):
        if result[key] is not None and (type(result[key]) is not int or not 0 <= result[key] <= high):
            raise ValueError(f"{key} is outside its allowed integer range")
    if result["max_results"] == 0:
        raise ValueError("max_results must be positive or null")
    if not isinstance(result["location"], str) or not isinstance(result["employer"], str):
        raise ValueError("location and employer must be strings")
    return result


class BundesAPIDiscovery:
    """Discovery -> details -> optional HTTP enrichment, with incremental durable rows."""
    def __init__(self, db_path=None, client_factory=BundesAPIClient, crawler=None,
                 progress_callback=None, should_stop=None, cancel_event=None):
        self.db_path = Path(db_path or ROOT / "data" / "bundesapi.sqlite3")
        self.client_factory, self.crawler = client_factory, crawler
        self.progress_callback, self.should_stop = progress_callback, should_stop
        self.external_cancel = cancel_event
        self.lock, self.workers = _WORKER_LOCK, _ACTIVE_WORKERS
        self.local = threading.local()
        self.schema_ready = False
        self._orphans_recovered = False
        self.enrichment_cache = {}

    @staticmethod
    def _entry_event(entry):
        return entry.get("event") if isinstance(entry, dict) else entry

    @staticmethod
    def _entry_thread(entry):
        return entry.get("thread") if isinstance(entry, dict) else None

    @staticmethod
    def _profession_label(state: dict) -> str:
        queries = state.get("queries") or []
        if len(queries) == 1:
            return str(queries[0].get("title") or queries[0].get("keyword") or "")
        if len(queries) > 1:
            first = str(queries[0].get("title") or queries[0].get("keyword") or "")
            return f"{first} (+{len(queries) - 1} more)"
        return ""

    def _is_worker_alive(self, job_id: str, entry) -> bool:
        if entry is None:
            return False
        if isinstance(entry, dict):
            thread = entry.get("thread")
            if thread is not None and not thread.is_alive():
                return False
            hb = entry.get("heartbeat_at")
            if thread is None and hb is not None and (time.monotonic() - float(hb)) > 30.0:
                return False
            if hb is not None and (time.monotonic() - float(hb)) > _STALE_HEARTBEAT_SECONDS:
                if thread is None or not thread.is_alive():
                    return False
        else:
            # Legacy bare threading.Event injected by tests
            if entry.is_set():
                return False
        try:
            with self._connect() as conn:
                row = conn.execute("SELECT state FROM discovery_jobs WHERE id=?", (job_id,)).fetchone()
                if row:
                    db_state = json.loads(row[0])
                    if db_state.get("status") in _TERMINAL_STATUSES:
                        return False
        except Exception:
            pass
        return True

    def _reap_stale_workers(self) -> int:
        """Remove dead/terminal worker entries while never touching genuinely live workers."""
        reaped = 0
        with self.lock:
            for jid, entry in list(self.workers.items()):
                if not self._is_worker_alive(jid, entry):
                    self.workers.pop(jid, None)
                    reaped += 1
                    try:
                        with self._connect() as conn, conn:
                            row = conn.execute("SELECT state FROM discovery_jobs WHERE id=?", (jid,)).fetchone()
                            if row:
                                db_state = json.loads(row[0])
                                if db_state.get("status") in {"running", "pending"}:
                                    db_state["status"] = "interrupted"
                                    db_state["last_error"] = db_state.get("last_error") or "Recovered stale BundesAPI lock after worker exit"
                                    db_state["updated_at"] = datetime.now(timezone.utc).isoformat()
                                    conn.execute("INSERT OR REPLACE INTO discovery_jobs VALUES (?, ?)", (jid, json.dumps(db_state, ensure_ascii=False)))
                    except Exception:
                        log.debug("Failed updating reaped BundesAPI job %s", jid, exc_info=True)
        return reaped

    def recover_orphaned_jobs(self) -> int:
        """Mark any DB jobs left in 'running' state without a live worker as 'interrupted'."""
        recovered = 0
        with self.lock:
            self._reap_stale_workers()
            if not self.db_path.exists():
                self._orphans_recovered = True
                return 0
            try:
                with self._connect() as conn, conn:
                    rows = conn.execute("SELECT id, state FROM discovery_jobs").fetchall()
                    for jid, raw_state in rows:
                        if jid in self.workers:
                            continue
                        try:
                            st = json.loads(raw_state)
                        except Exception:
                            continue
                        if st.get("status") == "running":
                            st["status"] = "interrupted"
                            st["last_error"] = st.get("last_error") or "Interrupted by application restart; resume or start a new search"
                            st["updated_at"] = datetime.now(timezone.utc).isoformat()
                            conn.execute("INSERT OR REPLACE INTO discovery_jobs VALUES (?, ?)", (jid, json.dumps(st, ensure_ascii=False)))
                            recovered += 1
            except Exception:
                log.warning("BundesAPI orphan recovery failed", exc_info=True)
            self._orphans_recovered = True
        return recovered

    def active_job(self) -> dict | None:
        """Return metadata for the currently active live BundesAPI job, if any."""
        with self.lock:
            self._reap_stale_workers()
            for jid, entry in list(self.workers.items()):
                if not self._is_worker_alive(jid, entry):
                    continue
                st = self.status(jid) or {}
                return {
                    "id": jid,
                    "profession": (entry.get("profession") if isinstance(entry, dict) else "") or self._profession_label(st),
                    "status": st.get("status") or "running",
                    "started_at": (entry.get("started_at") if isinstance(entry, dict) else "") or st.get("created_at") or "",
                    "phase": st.get("phase") or "discovery",
                    "result_count": int(st.get("result_count") or 0),
                }
        return None

    @contextmanager
    def _connect(self):
        existing = getattr(self.local, "connection", None)
        if existing is not None:
            yield existing
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        with self.lock:
            if not self.schema_ready:
                conn.executescript("""
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS discovery_jobs (id TEXT PRIMARY KEY, state TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS discovery_results (job_id TEXT, position INTEGER, data TEXT, PRIMARY KEY(job_id, position));
                    CREATE TABLE IF NOT EXISTS discovery_seen (job_id TEXT, reference TEXT, PRIMARY KEY(job_id, reference));
                    CREATE TABLE IF NOT EXISTS discovery_candidates (job_id TEXT, position INTEGER, data TEXT, done INTEGER DEFAULT 0, PRIMARY KEY(job_id, position));
                    CREATE INDEX IF NOT EXISTS pending_candidates ON discovery_candidates(job_id, done, position);
                    CREATE TABLE IF NOT EXISTS discovery_pages (job_id TEXT, query_index INTEGER, page INTEGER, data TEXT, PRIMARY KEY(job_id, query_index, page));
                """)
                self.schema_ready = True
        try:
            yield conn
        finally:
            conn.close()

    def _check(self, event):
        if self.should_stop and self.should_stop():
            event.set()
        if event.is_set():
            raise CollectionCancelled("Collection cancelled; partial rows saved")

    @staticmethod
    def _put(state, position, row):
        while len(state["results"]) <= position:
            state["results"].append(None)
        old = state["results"][position]
        state["result_count"] += bool(row) - bool(old)
        state["results"][position] = row
        state.setdefault("_dirty", {})[position] = row

    def _save(self, state):
        import time
        import psutil
        started = time.perf_counter()
        metrics = state.setdefault("metrics", {})
        metrics["peak_rss_mb"] = max(metrics.get("peak_rss_mb", 0), psutil.Process().memory_info().rss / 1048576)
        if "_started" in state:
            metrics["total_seconds"] = state.get("_elapsed_base", 0) + time.perf_counter() - state["_started"]
            metrics["vacancies_per_second"] = state["result_count"] / max(metrics["total_seconds"], .000001)
        if "_client" in state:
            current = dict(getattr(state["_client"], "metrics", {}))
            metrics["http"] = {key: state.get("_http_base", {}).get(key, 0) + value for key, value in current.items()}
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        with self.lock:
            cur_entry = self.workers.get(state["id"])
            if isinstance(cur_entry, dict):
                cur_entry["heartbeat_at"] = time.monotonic()
        dirty = state.get("_dirty", {})
        with self.lock, self._connect() as conn, conn:
            for position, row in dirty.items():
                if row is None:
                    conn.execute("DELETE FROM discovery_results WHERE job_id=? AND position=?", (state["id"], position))
                else:
                    conn.execute("INSERT OR REPLACE INTO discovery_results VALUES (?, ?, ?)",
                                 (state["id"], position, json.dumps(row, ensure_ascii=False)))
            for position, data in state.get("_new_candidates", {}).items():
                conn.execute("INSERT OR REPLACE INTO discovery_candidates VALUES (?, ?, ?, 0)",
                             (state["id"], position, json.dumps(data, ensure_ascii=False)))
            conn.executemany("UPDATE discovery_candidates SET done=1 WHERE job_id=? AND position=?",
                             [(state["id"], p) for p in state.get("_done", [])])
            conn.executemany("INSERT OR IGNORE INTO discovery_seen VALUES (?, ?)",
                             [(state["id"], ref) for ref in state["seen_refs"][state.get("persisted_refs", 0):]])
            if state.get("_new_page"):
                qi, page, data = state["_new_page"]
                conn.execute("INSERT OR REPLACE INTO discovery_pages VALUES (?, ?, ?, ?)",
                             (state["id"], qi, page, json.dumps(data, ensure_ascii=False)))
            state["persisted_refs"] = len(state["seen_refs"])
            checkpoint = {k: v for k, v in state.items() if not k.startswith("_") and k not in {"results", "seen_refs", "pending_page"}}
            metrics["database_seconds"] = metrics.get("database_seconds", 0) + time.perf_counter() - started
            conn.execute("INSERT OR REPLACE INTO discovery_jobs VALUES (?, ?)",
                         (state["id"], json.dumps(checkpoint, ensure_ascii=False)))
        updates = [row for row in dirty.values() if row is not None]
        removed = state.pop("_removed", [])
        state["_dirty"], state["_new_candidates"], state["_done"] = {}, {}, []
        state.pop("_new_page", None)
        if updates and "first_result_seconds" not in metrics and "_started" in state:
            metrics["first_result_seconds"] = time.perf_counter() - state["_started"]
        if self.progress_callback:
            try:
                http_metrics = metrics.get("http", {})
                self.progress_callback({
                    "page": state["page"],
                    "total_fetched": state["result_count"],
                    "scanned": state["scanned"],
                    "checkpoint_id": state["id"],
                    "status": state["status"],
                    "phase": state.get("phase", "discovery"),
                    "details_completed": state.get("details_completed", 0),
                    "detail_total": state.get("candidate_count", 0),
                    "detail_requests": http_metrics.get("detail_requests", 0),
                    "metrics": dict(metrics),
                    "jobs_delta": updates,
                    "removed_references": removed,
                })
            except Exception:
                log.warning("BA progress callback failed", exc_info=True)

    def status(self, job_id, include_results=False):
        with self.lock, self._connect() as conn:
            row = conn.execute("SELECT state FROM discovery_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            state = json.loads(row[0])
            entry = self.workers.get(job_id)
            if entry is not None and not self._is_worker_alive(job_id, entry):
                self.workers.pop(job_id, None)
                entry = None
            if state["status"] == "running" and entry is None:
                state["status"] = "interrupted"
            ev = self._entry_event(entry)
            if ev is not None and ev.is_set():
                state["cancellation_requested"] = True
            if include_results:
                state["results"] = [json.loads(r[0]) for r in conn.execute(
                    "SELECT data FROM discovery_results WHERE job_id=? ORDER BY position", (job_id,))]
                state["seen_refs"] = [r[0] for r in conn.execute("SELECT reference FROM discovery_seen WHERE job_id=?", (job_id,))]
            state.pop("pending_page", None) if not include_results else None
            return state

    def create(self, filters, background=True):
        filters = validate_filters(filters)
        require_authorization()
        state = {"id": uuid.uuid4().hex, "status": "pending", "filters": filters,
            "queries": catalog_queries(filters.get("category_ids")), "query_index": 0, "page": 1,
            "item_index": 0, "results": [], "seen_refs": [], "result_count": 0, "pipeline_version": 2,
            "phase": "discovery", "candidate_count": 0, "details_completed": 0, "finalized_count": 0,
            "discovery_complete": False, "scanned": 0, "rejected": 0, "duplicates": 0, "pages_fetched": 0,
            "detail_missing": 0, "enrichment_errors": 0, "coverage": [], "last_error": "",
            "page_signatures": [], "metrics": {}, "created_at": datetime.now(timezone.utc).isoformat()}
        with self.lock:
            if not self._orphans_recovered:
                self.recover_orphaned_jobs()
            else:
                self._reap_stale_workers()
            if self.workers:
                blocker = self.active_job()
                raise BundesAPILockError(
                    "Another BundesAPI job is running; cancel or finish it first",
                    blocking_job=blocker,
                )
            self._save(state)
        self.resume(state["id"], background=background)
        return self.status(state["id"])

    def results_page(self, job_id, offset=0, limit=100):
        with self.lock, self._connect() as conn:
            return [json.loads(row[0]) for row in conn.execute(
                "SELECT data FROM discovery_results WHERE job_id=? ORDER BY position LIMIT ? OFFSET ?",
                (job_id, limit, offset))]

    def resume(self, job_id, background=True, enrichment_only=False):
        require_authorization()
        with self.lock:
            self._reap_stale_workers()
            if self.workers:
                blocker = self.active_job()
                raise BundesAPILockError(
                    "Job is still running; wait for cancellation to finish",
                    blocking_job=blocker,
                )
            state = self.status(job_id, include_results=True)
            if not state:
                raise KeyError(job_id)
            if state["status"] in {"completed", "limited"} and not enrichment_only:
                raise ValueError("Job has finished; create another search to change filters")
            if enrichment_only:
                if state.get("phase") not in {"complete", "enrichment"}:
                    raise ValueError("Finish vacancy discovery/details before extracting employer contacts")
                state["filters"]["crawl_websites"] = True
                state["phase"] = "enrichment"
            with self._connect() as conn:
                stored = [(p, json.loads(data)) for p, data in conn.execute("SELECT position, data FROM discovery_results WHERE job_id=? ORDER BY position", (job_id,))]
            size = max(state.get("candidate_count", 0), max((p + 1 for p, row in stored), default=0))
            state["results"] = [None] * size
            for position, row in stored:
                state["results"][position] = row
            state["result_count"] = len(stored)
            if state.get("pipeline_version") != 2:
                # Old checkpoints keep their finalized rows and resume their saved page/cursor.
                state.update(pipeline_version=2, phase="discovery", candidate_count=size,
                             details_completed=0, finalized_count=len(stored), discovery_complete=False, metrics={})
                if state.get("pending_page"):
                    state["_new_page"] = (state["query_index"], state["page"], state["pending_page"])
            event = self.external_cancel or threading.Event()
            owner_token = uuid.uuid4().hex
            self.workers[job_id] = {
                "event": event,
                "thread": None if background else threading.current_thread(),
                "owner_token": owner_token,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "heartbeat_at": time.monotonic(),
                "profession": self._profession_label(state),
            }
            state["status"], state["last_error"] = "running", ""
            self._save(state)
        if background:
            t = threading.Thread(target=self._run, args=(state, event, owner_token), daemon=True, name=f"bundesapi-{job_id[:8]}")
            with self.lock:
                entry = self.workers.get(job_id)
                if isinstance(entry, dict):
                    entry["thread"] = t
            try:
                t.start()
            except Exception:
                with self.lock:
                    cur = self.workers.get(job_id)
                    if isinstance(cur, dict) and cur.get("owner_token") == owner_token:
                        self.workers.pop(job_id, None)
                raise
        else:
            self._run(state, event, owner_token)

    def cancel(self, job_id):
        with self.lock:
            entry = self.workers.get(job_id)
            if entry is not None:
                ev = self._entry_event(entry)
                if ev is not None:
                    ev.set()  # Previously committed listing/detail rows are already downloadable.
                thread = self._entry_thread(entry)
                if thread is not None and not thread.is_alive():
                    self.workers.pop(job_id, None)
                else:
                    return True
            # Also allow cancelling orphaned/stale DB jobs not backed by a live thread
            with self._connect() as conn, conn:
                row = conn.execute("SELECT state FROM discovery_jobs WHERE id=?", (job_id,)).fetchone()
                if row:
                    st = json.loads(row[0])
                    if st.get("status") in {"running", "pending", "interrupted"}:
                        st["status"] = "cancelled"
                        st["updated_at"] = datetime.now(timezone.utc).isoformat()
                        conn.execute("INSERT OR REPLACE INTO discovery_jobs VALUES (?, ?)", (job_id, json.dumps(st, ensure_ascii=False)))
                        return True
        return False

    def enrich(self, job_id, background=True):
        """Enrich the saved dataset without repeating listing or detail requests."""
        self.resume(job_id, background=background, enrichment_only=True)

    @staticmethod
    def _allowed(raw, row, filters, allow_unknown=False):
        start, until = parse_date(row["start_date"]), parse_date(row["valid_until"])
        if until and until < date.today():
            return False
        if start and start < parse_date(filters["start_from"]):
            return False
        if not start and not (allow_unknown or filters["include_unknown_start"]):
            return False
        if raw.get("stellenangebotsart") not in {None, "AUSBILDUNG"}:
            return False
        countries = {str(loc.get("adresse", {}).get("land") or "").upper() for loc in row.get("locations", [])} - {""}
        return not countries or bool(countries & {"DEUTSCHLAND", "DE", "GERMANY"})

    def _discover(self, state, event, client):
        f, seen = state["filters"], set(state["seen_refs"])
        while state["query_index"] < len(state["queries"]):
            self._check(event)
            query = state["queries"][state["query_index"]]
            with self._connect() as conn:
                saved = conn.execute("SELECT data FROM discovery_pages WHERE job_id=? AND query_index=? AND page=?",
                                     (state["id"], state["query_index"], state["page"])).fetchone()
            if saved:
                data = json.loads(saved[0])
            else:
                data = client.search(query["keyword"], page=state["page"], size=f["page_size"], location=f["location"],
                    radius=f["radius"], published_since=f["published_since"], employer=f["employer"],
                    temporary_agencies=f["temporary_agencies"], private_agencies=f["private_agencies"])
                refs = [r["referenznummer"] for r in data["ergebnisliste"]]
                signature = hashlib.sha256(json.dumps(refs).encode()).hexdigest()
                if refs and signature in state["page_signatures"]:
                    raise BundesAPIError("BA repeated an earlier page; coverage cannot be verified")
                state["page_signatures"].append(signature)
                state["pages_fetched"] += 1
                state["_new_page"] = (state["query_index"], state["page"], data)
                self._save(state)
            rows = data["ergebnisliste"]
            for index in range(state["item_index"], len(rows)):
                self._check(event)
                raw, position = rows[index], state["candidate_count"]
                ref = raw["referenznummer"]
                if ref in seen:
                    state["duplicates"] += 1
                else:
                    row = normalize_job(raw)
                    if self._allowed(raw, row, f, allow_unknown=f["fetch_details"]):
                        state["candidate_count"] += 1
                        state.setdefault("_new_candidates", {})[position] = {"raw": raw, "category_id": query["id"]}
                        if self._allowed(raw, row, f):
                            row.update(ausbildung_category_id=query["id"], detail_status="pending" if f["fetch_details"] else "not_required",
                                       extraction_status="details_pending" if f["fetch_details"] else "discovered")
                            self._put(state, position, row)
                            if not f["fetch_details"]:
                                state["finalized_count"] += 1
                                state.setdefault("_done", []).append(position)
                    else:
                        state["rejected"] += 1
                    seen.add(ref)
                    state["seen_refs"].append(ref)
                state["scanned"] += 1
                state["item_index"] = index + 1
                if f["max_results"] and state["result_count"] >= f["max_results"]:
                    self._save(state)
                    return
            exhausted = not rows or len(rows) < f["page_size"] or state["page"] * f["page_size"] >= int(data["maxErgebnisse"])
            if exhausted or state["page"] >= f["max_pages"]:
                state["coverage"].append({"category_id": query["id"], "reported_total": data["maxErgebnisse"],
                    "pages": state["page"], "complete": exhausted, "reason": "exhausted" if exhausted else "page_window_limit"})
                state["query_index"] += 1
                state["page"], state["page_signatures"] = 1, []
            else:
                state["page"] += 1
            state["item_index"] = 0
            self._save(state)
        state["discovery_complete"] = True

    def _details(self, state, event, client):
        f = state["filters"]
        while True:
            with self._connect() as conn:
                batch = conn.execute("SELECT position, data FROM discovery_candidates WHERE job_id=? AND done=0 ORDER BY position LIMIT 32", (state["id"],)).fetchall()
            if not batch:
                return
            for position, data in batch:
                self._check(event)
                candidate = json.loads(data)
                raw, ref = candidate["raw"], candidate["raw"]["referenznummer"]
                details = (client.details(ref, listing=raw) if isinstance(client, BundesAPIClient) else client.details(ref)) if f["fetch_details"] else raw
                if details is None:
                    state["detail_missing"] += 1
                    row = None
                else:
                    combined = {**raw, **details}
                    row = normalize_job(combined)
                    if not self._allowed(combined, row, f):
                        state["rejected"] += 1
                        row = None
                if row:
                    row.update(ausbildung_category_id=candidate["category_id"], detail_status="complete" if f["fetch_details"] else "not_required")
                    if f["max_results"] and (position >= len(state["results"]) or state["results"][position] is None) and state["result_count"] >= f["max_results"]:
                        # An unknown start can become eligible after details. Make
                        # room by hiding a later unresolved preview, never by
                        # exceeding the configured result cap or dropping a final row.
                        pending = next((p for p in range(len(state["results"]) - 1, -1, -1)
                                        if state["results"][p] and state["results"][p].get("detail_status") == "pending"), None)
                        if pending is not None:
                            state.setdefault("_removed", []).append(state["results"][pending]["reference"])
                            self._put(state, pending, None)
                    state["finalized_count"] += 1
                else:
                    state.setdefault("_removed", []).append(ref)
                self._put(state, position, row)
                state.setdefault("_done", []).append(position)
                state["details_completed"] += 1
                self._save(state)
                if f["max_results"] and state["finalized_count"] >= f["max_results"]:
                    return

    def _enrich(self, row):
        from services.contact_quality import email_local_kind, website_identity
        website = row.get("employer_website")
        if row.get("email"):
            row["email_verified"] = False
            row["enrichment_status"] = "contact_already_available"
            return row
        if not website or not website_identity(website, row.get("company", ""), row)[0]:
            row["enrichment_status"] = "needs_employer_discovery"
            return row
        key = (website, row.get("company"), row.get("city"))
        if key not in self.enrichment_cache:
            if self.crawler is None:
                from scraper.fast_web_crawler import FastWebCrawler
                self.crawler = FastWebCrawler(max_pages=5, timeout=10)
                self.crawler.session.verify = True
            self.enrichment_cache[key] = self.crawler.crawl_website(website)
        found = self.enrichment_cache[key]
        emails = sorted(set(found.get("emails") or []), key=lambda value: (email_local_kind(value) != "recruitment", value))
        row.update(emails=emails, email=(emails or [found.get("primary_email") or ""])[0], email_verified=False,
                   email_source_url=website, email_source_section="employer_website", enrichment_status="completed")
        row["phone"] = row.get("phone") or found.get("phone", "")
        row["email_source_pages"] = found.get("source_pages", [])
        return row

    def _run(self, state, event, owner_token=None):
        import time
        state["_started"] = time.perf_counter()
        state["_elapsed_base"] = state.get("metrics", {}).get("total_seconds", 0)
        state["_http_base"] = dict(state.get("metrics", {}).get("http", {}))
        if getattr(self, "_enrichment_job", None) != state["id"]:
            self.enrichment_cache.clear()
            self._enrichment_job = state["id"]
        client = None
        try:
            with self._connect() as conn:
                self.local.connection = conn
                client = self.client_factory(cancel_event=event)
                state["_client"] = client
                while state.get("phase") != "enrichment":
                    for phase, work in (("discovery", self._discover), ("details", self._details)):
                        if phase == "discovery" and state.get("phase") == "details":
                            continue
                        state["phase"] = phase
                        started = time.perf_counter()
                        try:
                            work(state, event, client)
                        finally:
                            key = phase + "_seconds"
                            state["metrics"][key] = state["metrics"].get(key, 0) + time.perf_counter() - started
                    limit = state["filters"]["max_results"]
                    if state["discovery_complete"] or (limit and state["finalized_count"] >= limit):
                        break
                    state["phase"] = "discovery"
                # Remove unresolved previews when an explicit result cap has been reached.
                if state["filters"]["max_results"]:
                    for position, row in enumerate(state["results"]):
                        if row and row.get("detail_status") == "pending":
                            state.setdefault("_removed", []).append(row["reference"])
                            self._put(state, position, None)
                state["phase"] = "enrichment"
                if state["filters"]["crawl_websites"]:
                    state["enrichment_deferred"] = False
                    started = time.perf_counter()
                    try:
                        for position in range(state.get("enrichment_position", 0), len(state["results"])):
                            self._check(event)
                            row = state["results"][position]
                            if row:
                                try:
                                    self._enrich(row)
                                except CollectionCancelled:
                                    raise
                                except Exception as exc:
                                    state["enrichment_errors"] += 1
                                    row["enrichment_error"] = type(exc).__name__
                                self._put(state, position, row)
                            state["enrichment_position"] = position + 1
                            self._save(state)
                    finally:
                        state["metrics"]["enrichment_seconds"] = state["metrics"].get("enrichment_seconds", 0) + time.perf_counter() - started
                    state["metrics"]["enrichment_needs_employer_discovery"] = sum(
                        row is not None and row.get("enrichment_status") == "needs_employer_discovery" for row in state["results"])
                else:
                    state["metrics"]["enrichment_seconds"] = 0
                    state["enrichment_deferred"] = True
                state["status"] = "completed" if state["discovery_complete"] and all(c["complete"] for c in state["coverage"]) else "limited"
                if state["status"] == "limited":
                    state["last_error"] = "Configured result/page limit reached; coverage is partial"
                state["phase"] = "complete"
        except CollectionCancelled:
            state["status"] = "cancelled"
        except Exception as exc:
            state["status"], state["last_error"] = ("cancelled" if event.is_set() else "failed"), str(exc)
            if state["status"] == "failed":
                log.exception("BA discovery %s failed; cursor retained", state["id"])
        finally:
            try:
                self.local.connection = None
                self._save(state)
            except Exception:
                log.exception("Failed saving final BundesAPI state for %s", state.get("id"))
            finally:
                try:
                    if client and hasattr(client, "close"):
                        client.close()
                except Exception:
                    log.exception("Failed closing BundesAPI client for %s", state.get("id"))
                with self.lock:
                    cur = self.workers.get(state["id"])
                    if cur is not None and (
                        owner_token is None
                        or not isinstance(cur, dict)
                        or cur.get("owner_token") == owner_token
                    ):
                        self.workers.pop(state["id"], None)


bundesapi_discovery = BundesAPIDiscovery()


class BundesAPIAusbildungScraper:
    """Adapter into the existing multi-source relevance/enrichment/export pipeline."""
    def __init__(self, request_interval=None, request_timeout=None):
        self.request_interval = request_interval
        self.request_timeout = request_timeout

    def fetch_all_jobs(self, keyword, location="", max_jobs=8000, published_since_days=None,
                       angebotsart=4, umkreis=None, progress_callback=None, should_stop=None, cancel_event=None):
        from services.ausbildung_catalog import match_catalog_entry
        entry = match_catalog_entry(keyword)
        if not entry:
            raise ValueError("Select one of the 48 supported Ausbildung professions for BundesAPI")
        if angebotsart != 4:
            raise ValueError("BundesAPI discovery is dedicated to Ausbildung")
        factory = lambda **kwargs: BundesAPIClient(**kwargs, delay=self.request_interval, timeout=self.request_timeout or 30)
        engine = BundesAPIDiscovery(client_factory=factory, progress_callback=progress_callback, should_stop=should_stop, cancel_event=cancel_event)
        summary = engine.create({
            "category_ids": [entry["id"]],
            "location": location,
            "max_results": max_jobs,
            "radius": umkreis,
            "published_since": published_since_days,
            "fetch_details": False,
        }, background=False)
        state = engine.status(summary["id"], include_results=True)
        if state["status"] == "failed":
            raise BundesAPIError(f"{state['last_error']} (resume checkpoint {state['id']})")
        return state["results"]
