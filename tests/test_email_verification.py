"""Tests for Phase 3: Reacher HTTP email verification client and pre-flight route."""
from __future__ import annotations

from unittest.mock import patch

import requests
import responses

import app as application
import config
from services.email_verification import (
    clear_verification_cache,
    verify_email,
    verify_emails_batch,
)


def test_disabled_by_default_returns_unknown_without_http():
    clear_verification_cache()
    with patch.object(config, "EMAIL_VERIFICATION_ENABLED", False):
        res = verify_email("hr@example.test")
    assert res["status"] == "unknown"
    assert res["reason"] == "disabled"


def test_reacher_statuses_and_caching_with_responses():
    clear_verification_cache()
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        json={"is_reachable": "safe"},
        status=200,
    )
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        json={"is_reachable": "invalid"},
        status=200,
    )
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        json={"is_reachable": "risky"},
        status=200,
    )

    with patch.object(config, "EMAIL_VERIFICATION_ENABLED", True), patch.object(
        config, "REACHER_URL", "http://reacher.local:8080"
    ):
        batch = verify_emails_batch(["safe@a.test", "bad@b.test", "risky@c.test", "SAFE@A.TEST"])
        assert batch["enabled"] is True
        assert batch["total"] == 3
        assert batch["summary"] == {"safe": 1, "risky": 1, "invalid": 1, "unknown": 0}
        assert len(responses.calls) == 3

        # Cached hit must not trigger another HTTP request
        cached = verify_email("safe@a.test")
        assert cached["status"] == "safe"
        assert cached["cached"] is True
        assert len(responses.calls) == 3


def test_reacher_service_down_or_timeout_marks_unknown_and_never_raises():
    clear_verification_cache()
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        body=requests.Timeout("timed out"),
    )
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        status=503,
    )
    with patch.object(config, "EMAIL_VERIFICATION_ENABLED", True), patch.object(
        config, "REACHER_URL", "http://reacher.local:8080"
    ):
        r1 = verify_email("timeout@a.test")
        r2 = verify_email("down@b.test")
    assert r1["status"] == "unknown"
    assert r1["reason"] == "timeout"
    assert r2["status"] == "unknown"
    assert r2["reason"] == "http_503"


def test_verify_emails_route_and_exclusion_in_bulk_send():
    clear_verification_cache()
    responses.add(
        responses.POST,
        "http://reacher.local:8080/v0/check_email",
        json={"is_reachable": "invalid"},
        status=200,
    )
    client = application.create_app({"TESTING": True}).test_client()
    with patch.object(config, "EMAIL_VERIFICATION_ENABLED", True), patch.object(
        config, "REACHER_URL", "http://reacher.local:8080"
    ):
        resp = client.post("/api/send-bulk/verify-emails", json={"emails": ["bad@example.test"]})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert data["results"]["bad@example.test"]["status"] == "invalid"


def test_excluded_emails_filtered_in_execute_bulk_send():
    from services.bulk_email_worker import _execute_bulk_send

    payload = {
        "uploaded_rows": [
            {"email": "bad@example.test", "company": "BadCo"},
        ],
        "excluded_emails": ["bad@example.test"],
        "recipient_column": "email",
        "subject_template": "Hi",
        "body_template": "Hello",
    }
    res, code = _execute_bulk_send(payload)
    assert code == 400
    assert "ausgeschlossen" in res["message"]
