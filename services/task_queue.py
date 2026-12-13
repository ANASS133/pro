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
import threading
from typing import Any, Callable, Dict, Optional, Tuple

import config

logger = logging.getLogger(__name__)

HUEY_DB_PATH = str(getattr(config, "DATA_DIR", "data") / "huey_tasks.db")

try:
    from huey import SqliteHuey

    huey = SqliteHuey(
        name="jobscout",
        filename=HUEY_DB_PATH,
        immediate=bool(getattr(config, "HUEY_IMMEDIATE", False)),
    )
except ImportError:  # pragma: no cover - optional fallback
    huey = None


def _task_decorator():
    if huey is not None:
        return huey.task()
    return lambda fn: fn


@_task_decorator()
def task_auto_extraction(job_id: str) -> None:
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


@_task_decorator()
def task_bulk_email_send(job_id: str, payload: Dict[str, Any]) -> None:
    from services.bulk_email_worker import _run_async_bulk_send_job

    _run_async_bulk_send_job(job_id, payload)


@_task_decorator()
def task_ausbildungen_update(job_id: str) -> None:
    from services.ausbildungen_worker import _run_ausbildungen_update_job

    _run_ausbildungen_update_job(job_id)


@_task_decorator()
def task_google_maps(kind: str, job_id: str) -> None:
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


def dispatch_background_task(
    huey_task: Any,
    thread_target: Callable[..., Any],
    args: Tuple[Any, ...] = (),
    *,
    name: Optional[str] = None,
    thread_cls: Any = threading.Thread,
) -> Any:
    """
    Enqueue on Huey when HUEY_ENABLED=true and Huey is available,
    otherwise fall back to a daemon thread.
    """
    if bool(getattr(config, "HUEY_ENABLED", False)) and huey is not None and huey_task is not None:
        huey.immediate = bool(getattr(config, "HUEY_IMMEDIATE", False))
        return huey_task(*args)

    thread = thread_cls(target=thread_target, args=args, daemon=True, name=name)
    thread.start()
    return thread
