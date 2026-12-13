"""BundesAPI settings stored by JobScout, edited from the Settings section.

Two independent parts:

* ``technical``: request spacing, retries, pagination ceilings and the default
  result limit. These only shape *how* an allowed collection runs.
* ``authorization``: the operator's own confirmation that they hold Bundesagentur
  für Arbeit permission for automated collection in this application. No
  reference, document or credential is stored or invented here; collection stays
  disabled until the operator confirms in the interface.

Nothing in this file is read from or written to ``.env``.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / "data" / "bundesapi_settings.json"
_LOCK = threading.RLock()

# Requests are strictly serial and only one discovery job may run at a time.
# This is reported in the interface but deliberately not configurable.
CONCURRENCY = 1

TECHNICAL_DEFAULTS = {
    "min_interval_seconds": 1.0,
    "retries": 3,
    "page_size": 100,
    "max_pages": 100,
    "default_max_results": None,
}
# key -> (type, minimum, maximum); default_max_results may also be None (= all accessible).
TECHNICAL_LIMITS = {
    "min_interval_seconds": (float, 0.5, 60.0),
    "retries": (int, 0, 5),
    "page_size": (int, 1, 100),
    "max_pages": (int, 1, 100),
    "default_max_results": (int, 1, 1_000_000),
}
AUTHORIZATION_DEFAULTS = {"confirmed": False, "confirmed_at": None}


def _read():
    try:
        data = json.loads(Path(SETTINGS_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data):
    path = Path(SETTINGS_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _coerce(key, value):
    kind, low, high = TECHNICAL_LIMITS[key]
    if key == "default_max_results" and value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{key} must be a number")
    try:
        number = kind(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None
    if kind is int and float(value) != number:
        raise ValueError(f"{key} must be a whole number")
    if not low <= number <= high:
        raise ValueError(f"{key} must be between {low} and {high}")
    return number


def get_technical():
    stored = _read().get("technical") or {}
    result = dict(TECHNICAL_DEFAULTS)
    for key in TECHNICAL_DEFAULTS:
        if key in stored:
            try:
                result[key] = _coerce(key, stored[key])
            except ValueError:
                pass  # A damaged value falls back to its conservative default.
    return result


def save_technical(updates):
    if not isinstance(updates, dict):
        raise ValueError("Expected a JSON object")
    unknown = set(updates) - set(TECHNICAL_DEFAULTS)
    if unknown:
        raise ValueError("Unknown settings: " + ", ".join(sorted(unknown)))
    clean = {key: _coerce(key, value) for key, value in updates.items()}
    with _LOCK:
        data = _read()
        data["technical"] = {**get_technical(), **clean}
        _write(data)
    return get_technical()


def get_authorization():
    stored = _read().get("authorization") or {}
    confirmed = stored.get("confirmed") is True
    return {"confirmed": confirmed, "confirmed_at": stored.get("confirmed_at") if confirmed else None}


def set_authorization(confirmed):
    if type(confirmed) is not bool:
        raise ValueError("confirmed must be a boolean")
    with _LOCK:
        data = _read()
        data["authorization"] = {
            "confirmed": confirmed,
            "confirmed_at": datetime.now(timezone.utc).isoformat() if confirmed else None,
        }
        _write(data)
    return get_authorization()
