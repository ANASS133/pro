"""Shared CAPTCHA context tracking across extraction workers."""
from __future__ import annotations

import threading
from typing import Dict

captcha_context_lock = threading.Lock()
captcha_context: Dict[str, str] = {"scope": "", "job_id": ""}


def _set_captcha_context(scope: str, job_id: str = "") -> None:
    with captcha_context_lock:
        captcha_context["scope"] = str(scope or "").strip()
        captcha_context["job_id"] = str(job_id or "").strip()


def _get_captcha_context() -> Dict[str, str]:
    with captcha_context_lock:
        return {
            "scope": str(captcha_context.get("scope") or "").strip(),
            "job_id": str(captcha_context.get("job_id") or "").strip(),
        }


def _clear_captcha_context(scope: str = "", job_id: str = "") -> None:
    with captcha_context_lock:
        current_scope = str(captcha_context.get("scope") or "").strip()
        current_job_id = str(captcha_context.get("job_id") or "").strip()
        expected_scope = str(scope or "").strip()
        expected_job_id = str(job_id or "").strip()
        if expected_scope and current_scope != expected_scope:
            return
        if expected_job_id and current_job_id != expected_job_id:
            return
        captcha_context["scope"] = ""
        captcha_context["job_id"] = ""
