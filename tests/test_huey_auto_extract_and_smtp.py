"""Tests for Huey actual Auto-Extract workflow (interruption, recovery, dedup) & fake SMTP bulk send."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import app as application
import config
from services import task_queue
from services.auto_extraction_worker import (
    _create_auto_extraction_job,
    _recover_auto_job_from_progress,
    auto_extraction_jobs,
    auto_extraction_jobs_lock,
)
from services.bulk_email_worker import _execute_bulk_send


def test_huey_actual_auto_extract_dedup_interruption_and_restart_recovery(tmp_path):
    db_file = str(tmp_path / "huey_auto.db")
    with patch.object(task_queue, "HUEY_DB_PATH", db_file), patch.object(
        config, "HUEY_ENABLED", True
    ), patch.object(config, "HUEY_IMMEDIATE", True):
        jobs = [
            {
                "title": "Ausbildung Koch",
                "company": "Test Hotel GmbH",
                "location": "10115 Berlin",
                "city": "Berlin",
                "url": "https://example.test/job/1",
                "source": "arbeitsagentur",
            },
            {
                "title": "Ausbildung Hotelfachmann",
                "company": "Test Resort AG",
                "location": "10117 Berlin",
                "city": "Berlin",
                "url": "https://example.test/job/2",
                "source": "arbeitsagentur",
            },
        ]
        job_id = _create_auto_extraction_job(jobs, "Koch", "Berlin", "all")

        calls = {"n": 0}

        def _fake_run(jid: str):
            calls["n"] += 1
            # Simulate interruption after processing 1/2 jobs and persisting progress to disk
            prog_file = Path(application.PROGRESS_DIR) / f"auto_extraction_progress_{jid}.json"
            prog_file.parent.mkdir(parents=True, exist_ok=True)
            prog_payload = {
                "job_id": jid,
                "keyword": "Koch",
                "location": "Berlin",
                "last_index": 0,
                "total": 2,
                "paused": True,
                "stats": {"emails_found": 1},
                "jobs": [
                    {**jobs[0], "email": "hr@testhotel.test", "extraction_status": "verified_email"},
                    jobs[1],
                ],
            }
            prog_file.write_text(json.dumps(prog_payload), encoding="utf-8")

        # Duplicate-task prevention while key is claimed
        assert task_queue.try_claim_task_key(f"auto:{job_id}") is True
        suppressed = task_queue.dispatch_background_task(
            task_queue.task_auto_extraction,
            _fake_run,
            args=(job_id,),
            dedup_key=f"auto:{job_id}",
        )
        assert suppressed is None
        assert calls["n"] == 0

        # Release key and run via Huey immediate task
        task_queue.release_task_key(f"auto:{job_id}")
        with patch("services.auto_extraction_worker._run_auto_extraction_job", side_effect=_fake_run):
            task_queue.dispatch_background_task(
                task_queue.task_auto_extraction,
                _fake_run,
                args=(job_id,),
                dedup_key=f"auto:{job_id}",
            )
        assert calls["n"] == 1

        # Simulate app restart: clear in-memory jobs and recover from disk progress
        with auto_extraction_jobs_lock:
            auto_extraction_jobs.clear()
        recovered = _recover_auto_job_from_progress(job_id)
        assert recovered is not None
        assert recovered["job_id"] == job_id
        assert recovered["emails_found"] >= 1
        assert recovered["paused"] is True


def test_bulk_email_campaign_with_fake_smtp_transport(tmp_path):
    """Verify bulk email sending end-to-end using a fake SMTP transport (no real network)."""
    sent_messages = []

    class _FakeEmailSender:
        def __init__(self, sender_email="bot@example.test", password="secret"):
            self.sender_email = sender_email
            self.password = password

        def send(self, recipient, subject, body, attachments=None, **kwargs):
            sent_messages.append(
                {"to": recipient, "subject": subject, "body": body, "attachments": attachments or []}
            )
            return True, "OK"

    payload = {
        "full_name_input": "Test Candidate",
        "sender_email_input": "candidate@example.test",
        "app_password_input": "fake-app-password",
        "recipient_column": "email",
        "subject_template": "Bewerbung bei {{company}}",
        "body_template": "Sehr geehrte Damen und Herren bei {{company}}, hiermit bewerbe ich mich.",
        "delay_raw": "0",
        "uploaded_rows": [
            {"email": "hr@hotel-eins.test", "company": "Hotel Eins GmbH"},
            {"email": "jobs@hotel-zwei.test", "company": "Hotel Zwei AG"},
        ],
    }
    from services import bulk_email_worker
    with patch.object(
        bulk_email_worker, "EMAIL_CAMPAIGN_STORE_FILE", tmp_path / "email_campaigns.json"
    ), patch.object(
        bulk_email_worker, "EMAIL_CAMPAIGN_ASSET_DIR", tmp_path / "assets"
    ), patch("services.bulk_email_worker._get_email_sender_instance", return_value=_FakeEmailSender()):
        res, status = _execute_bulk_send(payload)

    assert status == 200
    assert res["success"] is True
    assert res["sent_success"] == 2
    assert len(sent_messages) == 2
    assert sent_messages[0]["to"] == "hr@hotel-eins.test"
    assert "Hotel Eins GmbH" in sent_messages[0]["subject"]
