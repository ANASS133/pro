"""Explicit source orchestration with independent cancellation/retry and retained results."""
import copy
import threading
import time
import uuid
from contextlib import nullcontext
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

from services.search_sources import SOURCES, parse_sources, validate_settings, readiness, record_health
from services.vacancy_identity import merge_vacancies, opportunity_kind


def merge_source_results(records):
    """Keep employer prospects separate from vacancy identities and retain provenance."""
    vacancies, prospects = [], []
    for key, rows in records.items():
        for value in rows:
            row = copy.deepcopy(value)
            potential = opportunity_kind({**row, "source": "Google Maps" if key == "google_maps" else row.get("source", "")}) == "POTENTIAL_EMPLOYER"
            row["opportunity_type"] = "POTENTIAL_EMPLOYER" if potential else "PUBLISHED_VACANCY"
            row["source_ids"] = [key]
            row["sources"] = [row.get("source") or SOURCES[key]["label"]]
            row["source"] = row["sources"][0]
            (prospects if potential else vacancies).append(row)
    merged = merge_vacancies(vacancies) + merge_vacancies(prospects)
    for row in merged:
        row["source"] = "; ".join(row.get("sources") or [row["source"]])
    return merged


class SourceRun:
    TERMINAL = {"completed", "failed", "cancelled", "timeout", "blocked"}

    def __init__(self, selected, settings, mode, kwargs, runner, progress=None, parent_cancel=None, run_id=None):
        self.selected = parse_sources(selected)
        self.settings = validate_settings(self.selected, settings)
        if mode not in {"parallel", "sequential"}:
            raise ValueError("execution_mode must be parallel or sequential")
        self.mode, self.kwargs, self.runner = mode, kwargs, runner
        self.id = run_id or uuid.uuid4().hex
        self.callback, self.parent_cancel = progress, parent_cancel or threading.Event()
        self.lock = threading.RLock()
        self.serial_lock = threading.Lock()
        self.persist_lock = threading.Lock()
        self.created_at = datetime.now().isoformat()
        self.records = {k: [] for k in self.selected}
        self.streamed_sources = set()
        self.last_stream_persist = None
        self.events = {k: threading.Event() for k in self.selected}
        self.inflight = set()
        self.maps_metrics = {}
        self.portals = {k: {"key": k, "name": SOURCES[k]["label"], "state": "pending", "status": "pending",
                             "scanned": 0, "accepted": 0, "duplicates": 0, "rejected": 0, "errors": 0,
                             "attempt": 0, "current_task": "Queued",
                             "limit": self.settings[k]["limit"],
                             "request_timeout_s": self.settings[k]["request_timeout"],
                             "inactivity_timeout_s": self.settings[k]["inactivity_timeout"],
                             "timeout_s": self.settings[k]["inactivity_timeout"],
                             "coverage_note": SOURCES[k].get("source_limit_note", ""),
                             "stop_reason": ""}
                        for k in self.selected}
        self.started = time.monotonic()
        self.logs = []

    def snapshot(self, results=False):
        with self.lock:
            merged = merge_source_results(self.records)
            for row in merged:
                row["search_run_id"] = self.id
                row.setdefault("search_mode", self.kwargs.get("mode", "ausbildung"))
            portals = copy.deepcopy(self.portals)
            for key, portal in portals.items():
                portal["in_flight"] = key in self.inflight
                from services.search_exports import contact_extraction_pending
                portal["email_rows"] = sum(bool(row.get("email")) for row in self.records[key])
                portal["contact_extraction_pending"] = sum(contact_extraction_pending(row) for row in self.records[key])
            states = [p["state"] for p in portals.values()]
            running = [k for k in self.selected if k in self.inflight and portals[k]["state"] != "pending"]
            finished = sum(s in self.TERMINAL for s in states)
            coverage_warnings = []
            for key, p in portals.items():
                note = p.get("coverage_note") or ""
                if p.get("state") in {"timeout", "blocked", "cancelled", "failed"}:
                    coverage_warnings.append(f"{p['name']}: incomplete coverage ({p['state']}) — {p.get('current_task') or note}")
                elif p.get("stop_reason") in {"source_limit", "rate_limited", "custom_limit"} and note:
                    coverage_warnings.append(f"{p['name']}: {note}")
                elif p.get("limit") is not None and p.get("accepted", 0) >= p["limit"]:
                    coverage_warnings.append(f"{p['name']}: stopped at custom limit ({p['limit']}).")

            raw_accepted_total = sum(len(r) for r in self.records.values())
            unique_count = len(merged)
            payload = {"search_run_id": self.id, "selected_sources": self.selected,
                       "execution_mode": self.mode, "settings": self.settings,
                       "status": "running" if running or "pending" in states else "complete",
                       "portals": portals, "workers": {"total": len(states), "finished": finished,
                       "running": len(running), "active": len(running), "queued": states.count("pending"),
                       "active_names": [SOURCES[k]["label"] for k in running],
                       "completed": states.count("completed"), "failed": sum(s in {"failed", "timeout", "blocked"} for s in states)},
                       "percent": int(100 * finished / len(states)) if states else 100,
                       "found": unique_count,
                       "coverage_warnings": coverage_warnings,
                       "live_metrics": {
                           "scanned": sum(p["scanned"] for p in portals.values()),
                           "raw_scanned": sum(p["scanned"] for p in portals.values()),
                           "accepted": max(raw_accepted_total, unique_count),
                           "unique": unique_count,
                           "rejected": sum(p["rejected"] for p in portals.values()),
                           "duplicates": max(0, raw_accepted_total - unique_count),
                           "errors": sum(p["errors"] for p in portals.values()),
                           "execution_time_seconds": round(time.monotonic() - self.started, 1),
                       },
                       "new_logs": [], "recent_items": []}
            if "google_maps" in self.selected:
                payload["google_maps_metrics"] = copy.deepcopy(self.maps_metrics)
            if results:
                payload["jobs"] = merged
            return payload

    def publish(self, nested=None):
        payload = self.snapshot()
        if nested:
            payload["new_logs"] = nested.get("new_logs", [])
            payload["recent_items"] = nested.get("recent_items", [])
            payload["stage"] = nested.get("stage", "")
            if nested.get("source_results"):
                # Details/descriptions stay in the durable server dataset; stream
                # only fields needed to display a live row.
                fields = {"reference", "refnr", "title", "company", "city", "location", "start_date", "email",
                          "source", "job_listing_url", "detail_status", "extraction_status"}
                payload["source_results"] = {key: {**change, "upserts": [
                    {k: v for k, v in row.items() if k in fields} for row in change.get("upserts", [])]}
                    for key, change in nested["source_results"].items()}
        if self.callback:
            self.callback(payload)

    def cancel(self, key):
        with self.lock:
            if key not in self.selected:
                raise ValueError("Source was not selected")
            if self.portals[key]["state"] in self.TERMINAL:
                return False
            self.events[key].set()
            if key not in self.inflight:
                self.portals[key].update(state="cancelled", status="cancelled", current_task="Cancelled before start")
            else:
                self.portals[key].update(state="cancelling", status="cancelling", current_task="Waiting for in-flight request to finish")
        self.publish()
        if key == "arbeitsagentur" and key in self.streamed_sources:
            self.sync_results()
        return True

    def retry(self, key):
        with self.lock:
            if key not in self.selected:
                raise ValueError("Source was not selected")
            if key in self.inflight or self.portals[key]["state"] not in {"failed", "cancelled", "timeout", "blocked"}:
                raise ValueError("Wait for this source to stop before retrying")
            if getattr(self.events[key], "retry_until", 0) > time.time():
                raise ValueError("Source rate limited; respect Retry-After before retrying")
            self.events[key] = threading.Event()
            self.portals[key].update(state="pending", status="pending", current_task="Retry queued")
            # Reserve the source before starting the thread to prevent double retries.
            self.inflight.add(key)
        threading.Thread(target=self._attempt, args=(key, True), daemon=True, name=f"source-retry-{key}").start()

    def _attempt(self, key, reserved=False):
        with self.serial_lock if self.mode == "sequential" else nullcontext():
            self._attempt_source(key, reserved)

    def _attempt_source(self, key, reserved=False):
        with self.lock:
            if self.events[key].is_set() or (not reserved and self.parent_cancel.is_set()):
                self.portals[key].update(state="cancelled", status="cancelled")
                self.inflight.discard(key)
                return
            if key in self.inflight and not reserved:
                return
            self.inflight.add(key)
            self.portals[key].update(state="running", status="running", attempt=self.portals[key]["attempt"] + 1)
        started = time.monotonic()
        self.publish()
        final_stream_update = None
        try:
            ready, reason = readiness(key)
            if not ready:
                with self.lock:
                    self.portals[key].update(state="blocked", status="blocked", current_task=reason, errors=1)
                return
            if self.events[key].is_set():
                with self.lock:
                    self.portals[key].update(state="cancelled", status="cancelled")
                return

            def progress(info):
                with self.lock:
                    change = info.get("source_results", {}).get(key)
                    if key == "arbeitsagentur" and change is not None:
                        self.streamed_sources.add(key)
                        removed = set(change.get("removed_references", []))
                        current = {row.get("reference") or row.get("refnr"): row for row in self.records[key]
                                   if (row.get("reference") or row.get("refnr")) not in removed}
                        for row in change.get("upserts", []):
                            current[row.get("reference") or row.get("refnr")] = copy.deepcopy(row)
                        self.records[key] = list(current.values())
                    observed = info.get("portals", {}).get(key, {})
                    if observed.get("state") in {"timeout", "failed"}:
                        self.portals[key].update(state=observed["state"], status=observed["state"])
                    for field in ("scanned", "accepted", "rejected", "duplicates", "errors", "current_task", "elapsed_ms", "slow", "discovered_items"):
                        if field in observed:
                            self.portals[key][field] = copy.deepcopy(observed[field])
                    if key == "google_maps":
                        self.maps_metrics = copy.deepcopy(info.get("google_maps_metrics", {}))
                self.publish(info)
                if key == "arbeitsagentur" and change is not None:
                    now = time.monotonic()
                    persist = self.last_stream_persist is None or now - self.last_stream_persist >= .5 or self.events[key].is_set()
                    self.sync_results(persist=persist)
                    if persist:
                        self.last_stream_persist = now

            rows, audit = self.runner(key, self.settings[key], self.events[key], progress, self.kwargs)
            detail = audit.get("dashboard", {}).get("portals", {}).get(key, {})
            state = detail.get("state", "completed")
            if state not in self.TERMINAL:
                state = "completed"
            if self.events[key].is_set() and state != "timeout":
                state = "cancelled"
            if getattr(self.events[key], "source_error", None):
                _, reason = self.events[key].source_error
                state = "blocked"
                detail = {**detail, "current_task": reason + "; source stopped; respect service limits", "errors": 1}
            with self.lock:
                # A successful retry replaces that source's snapshot, never another source.
                if key in self.streamed_sources:
                    previous_refs = {row.get("reference") or row.get("refnr") for row in self.records[key]}
                    if state in {"failed", "blocked", "timeout"}:
                        # A later transport failure cannot erase rows already
                        # displayed and committed during BundesAPI discovery.
                        self.records[key] = merge_vacancies(self.records[key] + rows)
                    else:
                        self.records[key] = merge_vacancies(rows)
                    final_stream_update = {"source_results": {key: {"upserts": self.records[key],
                        "removed_references": sorted(previous_refs - {row.get("reference") or row.get("refnr") for row in self.records[key]})}}}
                elif rows:
                    self.records[key] = merge_vacancies(self.records[key] + rows)
                self.portals[key].update({k: v for k, v in detail.items() if k not in {"name", "key", "state", "status"}})
                self.portals[key].update(state=state, status=state, accepted=len(self.records[key]))
            if state != "cancelled":
                health = "search_succeeded" if state == "completed" else state
                if detail.get("stop_reason") == "rate_limited":
                    health = "limited"
                elif state == "completed" and detail.get("coverage_note"):
                    health = "search_partial"
                record_health(key, health, detail.get("coverage_note") or detail.get("current_task", ""))
        except Exception as exc:
            state = "cancelled" if self.events[key].is_set() else "failed"
            with self.lock:
                self.portals[key].update(state=state, status=state, errors=1, current_task=str(exc))
            if state != "cancelled":
                record_health(key, state, str(exc))
        finally:
            with self.lock:
                self.portals[key]["duration_ms"] = int(1000 * (time.monotonic() - started))
                self.inflight.discard(key)
            self.publish(final_stream_update)
            self.sync_results()

    def sync_results(self, persist=True):
        from services.search_state import search_runs, search_runs_lock, _save_search_runs_to_disk
        with self.persist_lock:
            state = self.snapshot(results=True)
            with search_runs_lock:
                previous = search_runs.get(self.id, {})
                search_runs[self.id] = {**previous, "search_run_id": self.id, "keyword": self.kwargs["keyword"],
                                       "location": self.kwargs["location"], "jobs": state["jobs"],
                                       "created_at": previous.get("created_at", self.created_at),
                                       "selected_sources": self.selected, "total": len(state["jobs"]),
                                       "audit": {"dashboard": {k: v for k, v in state.items() if k != "jobs"}}}
                if persist:
                    _save_search_runs_to_disk()

    def execute(self):
        self.publish()
        pool = ThreadPoolExecutor(max_workers=len(self.selected) if self.mode == "parallel" and self.selected else 1)
        try:
            if self.mode == "parallel":
                futures = [pool.submit(self._attempt, key) for key in self.selected]
                heartbeat = time.monotonic()
                while any(not f.done() for f in futures):
                    if self.parent_cancel.wait(.1):
                        for key in self.selected:
                            if not self.events[key].is_set():
                                self.cancel(key)
                        time.sleep(.05)  # A set Event.wait() returns immediately; don't flood progress while HTTP drains.
                    if time.monotonic() - heartbeat >= 2:
                        self.publish()
                        heartbeat = time.monotonic()
            else:
                for key in self.selected:
                    if self.parent_cancel.is_set():
                        self.cancel(key)
                    future = pool.submit(self._attempt, key)
                    while not future.done():
                        if self.parent_cancel.wait(.1):
                            if not self.events[key].is_set():
                                self.cancel(key)
                            time.sleep(.05)
        finally:
            pool.shutdown(wait=True)
        self.sync_results()
        state = self.snapshot(results=True)
        self.callback = None  # Completed SSE consumers must not retain retry events.
        return state


RUNS = {}
RUNS_LOCK = threading.RLock()


def execute_sources(selected, settings, mode, kwargs, runner, progress=None, cancel=None, run_id=None):
    run = SourceRun(selected, settings, mode, kwargs, runner, progress, cancel, run_id)
    with RUNS_LOCK:
        if run.id in RUNS:
            raise ValueError("Search run ID already exists; use the source retry controls")
        RUNS[run.id] = run
        for stale in list(RUNS)[:-50]:
            if not RUNS[stale].inflight:
                RUNS.pop(stale, None)
    state = run.execute()
    return state["jobs"], {"dashboard": {k: v for k, v in state.items() if k != "jobs"}, "selected_sources": selected}
