r"""
Huey SQLite-backed task queue for long-running background jobs.

Run the standalone worker on Windows/Linux/macOS with:
    .\.venv\Scripts\python.exe -m huey.bin.huey_consumer services.task_queue.huey

When HUEY_ENABLED=false (default) or Huey is unavailable, dispatchers fall back
to daemon threading.Thread so `python app.py` works out of the box without a
separate worker process. Set HUEY_IMMEDIATE=true in tests for synchronous
in-process execution.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

import config

logger = logging.getLogger(__name__)

HUEY_DB_PATH = str(getattr(config, "HUEY_DB_PATH", getattr(config, "DATA_DIR", "data") / "huey_tasks.db"))

try:
    from huey import SqliteHuey

    huey = SqliteHuey(
        name="jobscout",
        filename=HUEY_DB_PATH,
        immediate=bool(getattr(config, "HUEY_IMMEDIATE", False)),
    )
except ImportError:  # pragma: no cover - optional fallback
    huey = None


def _ensure_dedup_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS task_dedup (task_key TEXT PRIMARY KEY, created_at REAL)"
    )


def try_claim_task_key(task_key: str) -> bool:
    """Atomically claim a task_key in SQLite to prevent duplicate concurrent/queued runs."""
    if not task_key:
        return True
    try:
        with sqlite3.connect(HUEY_DB_PATH, timeout=5.0) as conn:
            _ensure_dedup_table(conn)
            cur = conn.execute(
                "INSERT OR IGNORE INTO task_dedup (task_key, created_at) VALUES (?, ?)",
                (task_key, time.time()),
            )
            conn.commit()
            return cur.rowcount == 1
    except Exception as exc:
        logger.debug("Task dedup claim failed for %s: %s", task_key, exc)
        return True


def release_task_key(task_key: str) -> None:
    """Release a previously claimed task_key after task completion/cancellation."""
    if not task_key:
        return
    try:
        with sqlite3.connect(HUEY_DB_PATH, timeout=5.0) as conn:
            _ensure_dedup_table(conn)
            conn.execute("DELETE FROM task_dedup WHERE task_key = ?", (task_key,))
            conn.commit()
    except Exception:
        pass


def _task_decorator():
    if huey is not None:
        return huey.task()
    return lambda fn: fn


@_task_decorator()
def task_auto_extraction(job_id: str) -> None:
    try:
        from services.auto_extraction_worker import (
            _load_auto_extraction_jobs_from_disk,
            _run_auto_extraction_job,
            auto_extraction_jobs,
            auto_extraction_jobs_lock,
        )

        with auto_extraction_jobs_lock:
            if job_id not in auto_extraction_jobs:
                _load_auto_extraction_jobs_from_disk()
        _run_auto_extraction_job(job_id)
    finally:
        release_task_key(f"auto:{job_id}")


@_task_decorator()
def task_bulk_email_send(job_id: str, payload: Dict[str, Any]) -> None:
    try:
        from services.bulk_email_worker import _run_async_bulk_send_job

        _run_async_bulk_send_job(job_id, payload)
    finally:
        release_task_key(f"bulk:{job_id}")


@_task_decorator()
def task_ausbildungen_update(job_id: str) -> None:
    try:
        from services.ausbildungen_worker import _run_ausbildungen_update_job

        _run_ausbildungen_update_job(job_id)
    finally:
        release_task_key(f"ausb:{job_id}")


@_task_decorator()
def task_google_maps(kind: str, job_id: str) -> None:
    try:
        from services.google_maps_worker import (
            _run_google_maps_discovery,
            _run_google_maps_extraction,
            _run_google_maps_job,
        )

        if kind == "discovery":
            _run_google_maps_discovery(job_id)
        elif kind == "extraction":
            _run_google_maps_extraction(job_id)
        else:
            _run_google_maps_job(job_id)
    finally:
        release_task_key(f"gmaps:{kind}:{job_id}")


def dispatch_background_task(
    huey_task: Any,
    thread_target: Callable[..., Any],
    args: Tuple[Any, ...] = (),
    *,
    name: Optional[str] = None,
    thread_cls: Any = threading.Thread,
    dedup_key: Optional[str] = None,
) -> Any:
    """
    Enqueue on Huey when HUEY_ENABLED=true and Huey is available,
    otherwise fall back to a daemon thread.
    When dedup_key is provided in Huey mode, prevents duplicate queued/running tasks.
    """
    if bool(getattr(config, "HUEY_ENABLED", False)) and huey is not None and huey_task is not None:
        if dedup_key and not try_claim_task_key(dedup_key):
            logger.info("Duplicate Huey task suppressed for key %s", dedup_key)
            return None
        huey.immediate = bool(getattr(config, "HUEY_IMMEDIATE", False))
        return huey_task(*args)

    thread = thread_cls(target=thread_target, args=args, daemon=True, name=name)
    thread.start()
    return thread
