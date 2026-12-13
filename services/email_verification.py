"""
HTTP client for optional email verification via a standalone
reacherhq/check-if-email-exists Docker service.

Note: Reacher is AGPL-3.0 licensed; this module only communicates with an
external Reacher container over HTTP and vendors zero Reacher code.
Never sends email to verify, and never blocks campaign sending on failure.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

import config
from services.app_helpers import _normalize_email

logger = logging.getLogger(__name__)

VALID_STATUSES = {"safe", "risky", "invalid", "unknown"}
_CACHE_TTL_SECONDS = 86400  # 24 hours
_CACHE_MAX_ENTRIES = 5000

_cache_lock = threading.RLock()
_verification_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def clear_verification_cache() -> None:
    """Clears the in-memory verification cache (primarily for tests)."""
    with _cache_lock:
        _verification_cache.clear()


def _get_cached(email: str) -> Optional[Dict[str, Any]]:
    now = time.monotonic()
    with _cache_lock:
        entry = _verification_cache.get(email)
        if not entry:
            return None
        ts, payload = entry
        if (now - ts) > _CACHE_TTL_SECONDS:
            _verification_cache.pop(email, None)
            return None
        cached = dict(payload)
        cached["cached"] = True
        return cached


def _set_cached(email: str, payload: Dict[str, Any]) -> None:
    with _cache_lock:
        if len(_verification_cache) >= _CACHE_MAX_ENTRIES:
            oldest_key = min(_verification_cache.items(), key=lambda item: item[1][0])[0]
            _verification_cache.pop(oldest_key, None)
        _verification_cache[email] = (time.monotonic(), dict(payload))


def _unknown_result(email: str, reason: str) -> Dict[str, Any]:
    return {
        "email": email,
        "status": "unknown",
        "reason": reason,
        "cached": False,
    }


def _map_reacher_status(data: Any) -> str:
    if not isinstance(data, dict):
        return "unknown"
    raw = str(data.get("is_reachable") or "").strip().lower()
    if raw in VALID_STATUSES:
        return raw
    return "unknown"


def verify_email(email: str) -> Dict[str, Any]:
    """
    Verify a single recipient email via external Reacher HTTP API.
    Returns status in {'safe', 'risky', 'invalid', 'unknown'}.
    Never raises and never blocks sending when disabled or unreachable.
    """
    normalized = _normalize_email(email)
    if not normalized or "@" not in normalized:
        return _unknown_result(normalized or str(email or "").strip(), "invalid_syntax")

    if not getattr(config, "EMAIL_VERIFICATION_ENABLED", False):
        return _unknown_result(normalized, "disabled")

    reacher_url = str(getattr(config, "REACHER_URL", "") or "").strip().rstrip("/")
    if not reacher_url:
        return _unknown_result(normalized, "missing_reacher_url")

    cached = _get_cached(normalized)
    if cached is not None:
        return cached

    timeout = float(getattr(config, "REACHER_TIMEOUT_SECONDS", 5.0) or 5.0)
    endpoint = f"{reacher_url}/v0/check_email"
    try:
        resp = requests.post(
            endpoint,
            json={"to_email": normalized},
            timeout=timeout,
        )
        if resp.status_code != 200:
            logger.warning("Reacher returned HTTP %s for %s", resp.status_code, normalized)
            return _unknown_result(normalized, f"http_{resp.status_code}")

        data = resp.json()
        status = _map_reacher_status(data)
        result = {
            "email": normalized,
            "status": status,
            "reason": "reacher",
            "cached": False,
        }
        _set_cached(normalized, result)
        return result
    except requests.Timeout:
        logger.warning("Reacher verification timed out after %.1fs for %s", timeout, normalized)
        return _unknown_result(normalized, "timeout")
    except Exception as exc:
        logger.warning("Reacher verification unavailable for %s: %s", normalized, exc)
        return _unknown_result(normalized, "service_unavailable")


def verify_emails_batch(emails: Iterable[str]) -> Dict[str, Any]:
    """
    Verify a batch of unique recipient emails for campaign pre-flight.
    Returns per-email statuses and summary counts.
    """
    enabled = bool(getattr(config, "EMAIL_VERIFICATION_ENABLED", False))
    results: Dict[str, Dict[str, Any]] = {}
    summary: Dict[str, int] = {"safe": 0, "risky": 0, "invalid": 0, "unknown": 0}
    seen: List[str] = []

    for raw in emails:
        normalized = _normalize_email(raw)
        if not normalized or normalized in results:
            continue
        seen.append(normalized)
        res = verify_email(normalized)
        results[normalized] = res
        bucket = res["status"] if res["status"] in summary else "unknown"
        summary[bucket] += 1

    return {
        "enabled": enabled,
        "total": len(seen),
        "results": results,
        "summary": summary,
    }
