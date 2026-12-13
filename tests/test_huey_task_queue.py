"""Tests for Phase 5: Huey SQLite task queue and immediate/thread fallback."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import config
from services import task_queue


def test_default_disabled_falls_back_to_daemon_thread():
    called = []

    def target(arg):
        called.append(arg)

    with patch.object(config, "HUEY_ENABLED", False):
        handle = task_queue.dispatch_background_task(
            task_queue.task_auto_extraction,
            target,
            args=("job-123",),
        )
        handle.join(timeout=2)

    assert called == ["job-123"]


def test_huey_immediate_executes_tasks_synchronously():
    with patch.object(config, "HUEY_ENABLED", True), patch.object(
        config, "HUEY_IMMEDIATE", True
    ), patch(
        "services.auto_extraction_worker._run_auto_extraction_job"
    ) as mock_auto, patch(
        "services.bulk_email_worker._run_async_bulk_send_job"
    ) as mock_bulk, patch(
        "services.ausbildungen_worker._run_ausbildungen_update_job"
    ) as mock_ausb, patch(
        "services.google_maps_worker._run_google_maps_discovery"
    ) as mock_gm_disc:
        task_queue.dispatch_background_task(
            task_queue.task_auto_extraction, lambda *_: None, args=("auto-1",)
        )
        task_queue.dispatch_background_task(
            task_queue.task_bulk_email_send, lambda *_: None, args=("bulk-1", {"k": "v"})
        )
        task_queue.dispatch_background_task(
            task_queue.task_ausbildungen_update, lambda *_: None, args=("ausb-1",)
        )
        task_queue.dispatch_background_task(
            task_queue.task_google_maps, lambda *_: None, args=("discovery", "gm-1")
        )

    mock_auto.assert_called_once_with("auto-1")
    mock_bulk.assert_called_once_with("bulk-1", {"k": "v"})
    mock_ausb.assert_called_once_with("ausb-1")
    mock_gm_disc.assert_called_once_with("gm-1")


def test_huey_sqlite_persists_tasks_across_restart(tmp_path):
    from huey import SqliteHuey

    db_file = str(tmp_path / "test_huey.db")
    q1 = SqliteHuey(name="test-jobscout", filename=db_file, immediate=False)

    @q1.task()
    def sample_job(job_id: str):
        return job_id

    sample_job("persist-1")
    assert q1.pending_count() == 1

    # Simulate app restart with a fresh SqliteHuey instance pointing at the same SQLite DB
    q2 = SqliteHuey(name="test-jobscout", filename=db_file, immediate=False)
    assert q2.pending_count() == 1
