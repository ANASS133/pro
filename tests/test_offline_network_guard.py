"""Tests for Phase 1: `responses` offline network guard."""
from __future__ import annotations

import requests
import responses


def test_unmocked_external_http_is_blocked_offline():
    """Any unmocked outbound HTTP request must fail immediately offline."""
    try:
        requests.get("https://example.com/should-not-hit-network", timeout=1)
        assert False, "Expected responses.ConnectionError for unmocked external HTTP"
    except requests.exceptions.ConnectionError as exc:
        assert "Responses" in str(exc) or "Connection refused" in str(exc)


def test_mocked_http_with_responses_succeeds():
    """Tests can register mocks directly via `responses.add(...)`."""
    responses.add(
        responses.GET,
        "https://api.example.test/v1/jobs",
        json={"jobs": [{"title": "Koch Ausbildung"}]},
        status=200,
    )
    resp = requests.get("https://api.example.test/v1/jobs", timeout=2)
    assert resp.status_code == 200
    assert resp.json()["jobs"][0]["title"] == "Koch Ausbildung"
