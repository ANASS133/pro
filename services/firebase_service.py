"""Legacy Firebase Firestore integration helpers."""
from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)
_firebase_db = None


def _get_firebase_db():
    """Initialize and return Firebase Firestore database."""
    global _firebase_db
    if _firebase_db is not None:
        return _firebase_db

    try:
        import firebase_admin
        from firebase_admin import credentials, firestore

        try:
            cred = credentials.Certificate("firebase-service-account.json") if Path("firebase-service-account.json").exists() else credentials.ApplicationDefault()
        except Exception:
            cred = credentials.Certificate("firebase-service-account.json") if Path("firebase-service-account.json").exists() else credentials.ApplicationDefault()

        if not firebase_admin._apps:
            firebase_admin.initialize_app(cred)
        _firebase_db = firestore.client()
        return _firebase_db
    except Exception as e:
        logger.warning(f"Firebase initialization failed: {e}")
        return None


def _coerce_firebase_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    to_datetime = getattr(value, "to_datetime", None)
    if callable(to_datetime):
        try:
            return to_datetime()
        except Exception:
            pass
    seconds = getattr(value, "seconds", None)
    nanoseconds = getattr(value, "nanoseconds", None)
    if isinstance(seconds, (int, float)):
        try:
            if isinstance(nanoseconds, (int, float)):
                return datetime.fromtimestamp(float(seconds) + (float(nanoseconds) / 1_000_000_000))
            return datetime.fromtimestamp(float(seconds))
        except Exception:
            pass
    if isinstance(value, dict):
        raw_seconds = value.get("_seconds", value.get("seconds"))
        raw_nanos = value.get("_nanoseconds", value.get("nanoseconds", 0))
        if isinstance(raw_seconds, (int, float)):
            try:
                return datetime.fromtimestamp(float(raw_seconds) + (float(raw_nanos) / 1_000_000_000))
            except Exception:
                pass
        raw_timestamp = value.get("timestamp")
        if isinstance(raw_timestamp, str):
            try:
                return datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            except ValueError:
                pass
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _format_firebase_datetime(value) -> str:
    timestamp = _coerce_firebase_datetime(value)
    if timestamp is None:
        return "k. A."
    return timestamp.strftime("%d.%m.%Y %H:%M")


def _firebase_sort_timestamp(value) -> float:
    timestamp = _coerce_firebase_datetime(value)
    if timestamp is None:
        return 0.0
    try:
        return float(timestamp.timestamp())
    except Exception:
        return 0.0


def _normalize_firebase_application(document_id: str, data: Optional[Dict]) -> Dict:
    payload = dict(data or {})
    documents = payload.get("documents")
    if not isinstance(documents, list):
        documents = []
    created_at = _coerce_firebase_datetime(payload.get("createdAt"))

    payload["id"] = document_id
    payload["_source"] = "firebase"
    payload["source_label"] = "Firebase"
    payload["documents"] = documents
    payload["document_count"] = len(documents)
    payload["created_at_iso"] = created_at.isoformat() if created_at else ""
    payload["created_at_display"] = _format_firebase_datetime(created_at)
    payload["_sort_timestamp"] = _firebase_sort_timestamp(created_at)
    payload.pop("createdAt", None)
    return payload


def _get_firebase_applications():
    """Fetch all applications from Firebase Firestore."""
    try:
        db = _get_firebase_db()
        if db is None:
            return []

        docs = db.collection("applications").stream()

        applications = []
        for doc in docs:
            applications.append(_normalize_firebase_application(doc.id, doc.to_dict()))

        applications.sort(
            key=lambda item: (item.get("_sort_timestamp", 0.0), str(item.get("id", ""))),
            reverse=True,
        )
        for item in applications:
            item.pop("_sort_timestamp", None)
        return applications
    except Exception as e:
        logger.warning(f"Error fetching Firebase applications: {e}")
        return []
