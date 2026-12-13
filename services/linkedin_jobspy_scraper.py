"""
JobScout — LinkedIn-Only Discovery Engine (powered by speedyapply/JobSpy)
=========================================================================
Dedicated LinkedIn vacancy discovery engine complementing Google Maps Scraper:
- Strictly enforces LinkedIn as the sole JobSpy platform (Indeed, Glassdoor,
  ZipRecruiter, Google, etc. are explicitly disabled and rejected).
- Covers all 48 target Ausbildung categories with curated German search queries.
- Extracts job titles, company names, locations, descriptions, publication dates,
  company websites, and application URLs.
- Discovers public recruitment emails on employer websites via FastWebCrawler and
  preserves JobScout's email classification, verification, deduplication, and
  canonical Excel export systems.
- Provides SQLite-backed durable checkpointing for progress tracking, logging,
  cancellation, and resume.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import inspect
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlparse

from services.ausbildung_catalog import AUSBILDUNG_CATALOG, match_catalog_entry

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "data" / "linkedin_jobspy.sqlite3"

ALLOWED_SITES: Tuple[str, ...] = ("linkedin",)
DISABLED_SITES: Tuple[str, ...] = (
    "indeed",
    "glassdoor",
    "zip_recruiter",
    "google",
    "bayt",
    "naukri",
    "bdjobs",
)

MIN_RESULTS_WANTED = 1
MAX_RESULTS_WANTED: Optional[int] = None  # No artificial local limit; bounded only by LinkedIn's own pagination ceiling
DEFAULT_RESULTS_WANTED: Optional[int] = None  # Default: All Available Results (No Local Limit)
LINKEDIN_JOBS_PER_PAGE = 10  # LinkedIn guest search returns 10 cards per request
# Rows requested per JobSpy call: a multiple of 10 so no LinkedIn card is fetched
# twice; JobSpy waits 3-7 s between the LinkedIn pages inside one call.
LINKEDIN_PAGE_CHUNK_SIZE = 3 * LINKEDIN_JOBS_PER_PAGE
LINKEDIN_SOURCE_CEILING_HINT = 1000
DEFAULT_INACTIVITY_TIMEOUT_S = 120
DEFAULT_DISTANCE_KM = 50
MIN_REQUEST_DELAY_S = 1.0
MAX_REQUEST_DELAY_S = 15.0
DEFAULT_REQUEST_DELAY_S = 2.5
# LinkedIn's guest API answers HTTP 429 after a few pages from one IP. Wait and
# retry from the same offset instead of treating the short page as the end.
# Each wait stays below the search tracker's 120 s inactivity timeout.
RATE_LIMIT_BACKOFF_S: Tuple[float, ...] = (20.0, 45.0, 60.0)
RATE_LIMIT_TOKENS = ("429", "too many requests", "rate limit", "blocked")
MAX_RETRY_AFTER_S = 90.0
SUSPEND_COOLDOWN_S = 300.0
VACANCY_CACHE_TTL_S = 7 * 86400
DOMAIN_CACHE_TTL_S = 14 * 86400


# Ranking used to report the worst outcome across several queries.
STOP_REASON_SEVERITY: Dict[str, int] = {
    "exhausted": 0,
    "custom_limit": 1,
    "source_limit": 2,
    "inactivity_timeout": 3,
    "source_error": 4,
    "rate_limited": 5,
    "cancelled": 6,
}


def _is_rate_limit_error(message: Any) -> bool:
    text = str(message or "").lower()
    return any(tok in text for tok in RATE_LIMIT_TOKENS)


def parse_retry_after_seconds(value: Any) -> Optional[float]:
    """Parse HTTP Retry-After header/dict/error text into a bounded delay in seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        secs = float(value)
        return max(0.0, min(MAX_RETRY_AFTER_S, secs)) if secs > 0 else None
    if isinstance(value, dict):
        for key, val in value.items():
            if str(key).lower() == "retry-after":
                parsed = parse_retry_after_seconds(val)
                if parsed is not None:
                    return parsed
        return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        secs = float(text)
        return max(0.0, min(MAX_RETRY_AFTER_S, secs)) if secs > 0 else None
    m = re.search(r"retry[-_\s]?after\s*[:=]\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        secs = float(m.group(1))
        return max(0.0, min(MAX_RETRY_AFTER_S, secs)) if secs > 0 else None
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, min(MAX_RETRY_AFTER_S, delta)) if delta > 0 else None
    except Exception:
        return None

EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
URL_REGEX = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)

IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "linkedin.com",
    "licdn.com",
    "sentry.io",
    "wix.com",
    "wixpress.com",
    "squarespace.com",
    "wordpress.com",
    "googleapis.com",
    "google.com",
    "gstatic.com",
    "w3.org",
    "schema.org",
}
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff", ".woff2")
IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "no_reply@", "donotreply@", "mailer-daemon@", "postmaster@")
PRIORITY_EMAIL_TOKENS = (
    "ausbildung",
    "bewerbung",
    "karriere",
    "career",
    "jobs",
    "personal",
    "recruiting",
    "hr@",
    "talent",
)
SOCIAL_OR_BOARD_HOSTS = (
    "linkedin.com",
    "licdn.com",
    "indeed.",
    "glassdoor.",
    "ziprecruiter.",
    "stepstone.",
    "xing.com",
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
)


# ---------------------------------------------------------------------------
# Optimized German LinkedIn Search Queries for ALL 48 Ausbildungen
# ---------------------------------------------------------------------------

LINKEDIN_AUSBILDUNG_QUERIES: Dict[str, List[str]] = {
    "ausbildung_als_pflegefachmann": [
        "Ausbildung Pflegefachmann",
        "Ausbildung Pflegefachfrau Pflegefachkraft",
    ],
    "ausbildung_als_pflegefachassistent": [
        "Ausbildung Pflegefachassistent",
        "Ausbildung Pflegehelfer Altenpflegehelfer",
    ],
    "ausbildung_als_fachinformatiker_fuer_anwendungsentwicklung": [
        "Ausbildung Fachinformatiker Anwendungsentwicklung",
        "Ausbildung Softwareentwicklung Fachinformatiker",
    ],
    "ausbildung_als_fachinformatiker_fuer_systemintegration": [
        "Ausbildung Fachinformatiker Systemintegration",
        "Ausbildung IT Systemintegration",
    ],
    "ausbildung_als_fachinformatiker_fuer_daten_und_prozessanalyse": [
        "Ausbildung Fachinformatiker Daten Prozessanalyse",
        "Ausbildung Datenanalyse Prozessanalyse IT",
    ],
    "ausbildung_als_fachinformatiker_fuer_digitale_vernetzung": [
        "Ausbildung Fachinformatiker Digitale Vernetzung",
        "Ausbildung Netzwerktechnik IT Vernetzung",
    ],
    "ausbildung_als_it_system_elektroniker": [
        "Ausbildung IT System Elektroniker",
        "Ausbildung IT-Systemelektroniker",
    ],
    "ausbildung_als_kaufmann_fuer_digitalisierungsmanagement": [
        "Ausbildung Kaufmann Digitalisierungsmanagement",
        "Ausbildung Digitalisierungsmanagement",
    ],
    "ausbildung_als_koch": [
        "Ausbildung Koch Köchin",
        "Ausbildung Küche Koch Gastronomie",
    ],
    "ausbildung_als_fachkraft_kueche": [
        "Ausbildung Fachkraft Küche",
        "Ausbildung Küchenfachkraft Koch",
    ],
    "ausbildung_als_fachkraft_fuer_gastronomie": [
        "Ausbildung Fachkraft für Gastronomie",
        "Ausbildung Gastronomie Restaurantfach",
    ],
    "ausbildung_als_fachmann_fuer_systemgastronomie": [
        "Ausbildung Fachmann Systemgastronomie",
        "Ausbildung Systemgastronomie",
    ],
    "ausbildung_als_fachmann_fuer_restaurants_und_veranstaltungsgastronomie": [
        "Ausbildung Restaurants Veranstaltungsgastronomie",
        "Ausbildung Restaurantfachmann",
    ],
    "ausbildung_als_hotelfachmann": [
        "Ausbildung Hotelfachmann Hotelfachfrau",
        "Ausbildung Hotellerie Hotelfach",
    ],
    "ausbildung_als_fachkraft_fuer_lagerlogistik": [
        "Ausbildung Fachkraft für Lagerlogistik",
        "Ausbildung Lagerlogistik",
    ],
    "ausbildung_als_fachlagerist": [
        "Ausbildung Fachlagerist",
        "Ausbildung Lager Fachlagerist",
    ],
    "ausbildung_als_kaufmann_fuer_spedition_und_logistikdienstleistung": [
        "Ausbildung Kaufmann Spedition Logistikdienstleistung",
        "Ausbildung Speditionskaufmann Logistik",
    ],
    "ausbildung_als_berufskraftfahrer": [
        "Ausbildung Berufskraftfahrer",
        "Ausbildung LKW Fahrer Logistik",
    ],
    "ausbildung_als_fachkraft_im_fahrbetrieb": [
        "Ausbildung Fachkraft im Fahrbetrieb",
        "Ausbildung Nahverkehr Busfahrer ÖPNV",
    ],
    "ausbildung_als_kraftfahrzeugmechatroniker": [
        "Ausbildung Kraftfahrzeugmechatroniker",
        "Ausbildung Kfz Mechatroniker",
    ],
    "ausbildung_als_land_und_baumaschinenmechatroniker": [
        "Ausbildung Land und Baumaschinenmechatroniker",
        "Ausbildung Landmaschinenmechatroniker",
    ],
    "ausbildung_als_mechatroniker": [
        "Ausbildung Mechatroniker",
        "Ausbildung Mechatronik Industrie",
    ],
    "ausbildung_als_mechatroniker_fuer_kaeltetechnik": [
        "Ausbildung Mechatroniker Kältetechnik",
        "Ausbildung Kältetechnik Klimatechnik",
    ],
    "ausbildung_als_elektroniker": [
        "Ausbildung Elektroniker",
        "Ausbildung Elektroniker Energie Gebäudetechnik",
    ],
    "ausbildung_als_elektroniker_fuer_automatisierungstechnik": [
        "Ausbildung Elektroniker Automatisierungstechnik",
        "Ausbildung Automatisierungstechnik",
    ],
    "ausbildung_als_elektroniker_fuer_geraete_und_systeme": [
        "Ausbildung Elektroniker Geräte und Systeme",
        "Ausbildung Elektronik Geräte Systeme",
    ],
    "ausbildung_als_industriemechaniker": [
        "Ausbildung Industriemechaniker",
        "Ausbildung Maschinenbau Industriemechanik",
    ],
    "ausbildung_als_zerspanungsmechaniker": [
        "Ausbildung Zerspanungsmechaniker",
        "Ausbildung CNC Zerspanung",
    ],
    "ausbildung_als_maschinen_und_anlagenfuehrer": [
        "Ausbildung Maschinen und Anlagenführer",
        "Ausbildung Anlagenführer Produktion",
    ],
    "ausbildung_als_verkaeufer": [
        "Ausbildung Verkäufer Verkäuferin",
        "Ausbildung Einzelhandel Verkauf",
    ],
    "ausbildung_als_kaufmann_im_einzelhandel": [
        "Ausbildung Kaufmann im Einzelhandel",
        "Ausbildung Einzelhandelskaufmann",
    ],
    "ausbildung_als_fachverkaeufer_im_lebensmittelhandwerk_fleischerei": [
        "Ausbildung Fachverkäufer Lebensmittelhandwerk Fleischerei",
        "Ausbildung Fleischerei Metzgerei Verkauf",
    ],
    "ausbildung_als_industriekaufmann": [
        "Ausbildung Industriekaufmann Industriekauffrau",
        "Ausbildung Industriekaufleute",
    ],
    "ausbildung_als_kaufmann_fuer_bueromanagement": [
        "Ausbildung Kaufmann für Büromanagement",
        "Ausbildung Büromanagement Kauffrau",
    ],
    "ausbildung_als_maurer": [
        "Ausbildung Maurer Hochbau",
        "Ausbildung Baugewerbe Maurer",
    ],
    "ausbildung_als_dachdecker": [
        "Ausbildung Dachdecker",
        "Ausbildung Dachdeckerhandwerk",
    ],
    "ausbildung_als_bautechnischer_konstrukteur": [
        "Ausbildung Bautechnischer Konstrukteur",
        "Ausbildung Bauzeichner Konstrukteur",
    ],
    "ausbildung_als_hochbaufacharbeiter": [
        "Ausbildung Hochbaufacharbeiter",
        "Ausbildung Hochbau Bau",
    ],
    "ausbildung_als_metallbauer_fuer_konstruktionstechnik": [
        "Ausbildung Metallbauer Konstruktionstechnik",
        "Ausbildung Metallbau Stahlbau",
    ],
    "ausbildung_als_baecker": [
        "Ausbildung Bäcker Bäckerin",
        "Ausbildung Bäckerei Handwerk",
    ],
    "ausbildung_als_konditor": [
        "Ausbildung Konditor Konditorin",
        "Ausbildung Konditorei Patisserie",
    ],
    "ausbildung_als_medizinischer_technologe_fuer_laboratoriumsanalytik": [
        "Ausbildung Medizinischer Technologe Laboratoriumsanalytik",
        "Ausbildung MTLA Medizinisches Labor",
    ],
    "ausbildung_als_chemielaborant": [
        "Ausbildung Chemielaborant",
        "Ausbildung Chemie Labor",
    ],
    "ausbildung_als_biologielaborant": [
        "Ausbildung Biologielaborant",
        "Ausbildung Biologie Biotechnologie Labor",
    ],
    "ausbildung_als_gaertner": [
        "Ausbildung Gärtner Gartenbau",
        "Ausbildung Garten und Landschaftsbau",
    ],
    "ausbildung_als_erzieher": [
        "Ausbildung Erzieher Erzieherin",
        "Ausbildung Kindertagesstätte Kita Erziehung",
    ],
    "ausbildung_als_medientechnologe_druck": [
        "Ausbildung Medientechnologe Druck",
        "Ausbildung Druckerei Medienproduktion",
    ],
    "ausbildung_als_anlagenmechaniker_fuer_sanitaer_heizungs_und_klimatechnik": [
        "Ausbildung Anlagenmechaniker Sanitär Heizung Klima",
        "Ausbildung SHK Anlagenmechaniker",
    ],
}


# ---------------------------------------------------------------------------
# Parameter & Location Helpers
# ---------------------------------------------------------------------------

def validate_linkedin_only_sites(site_name: Any = None) -> List[str]:
    """
    Strictly enforce LinkedIn-only usage for JobSpy.
    Raises ValueError if Indeed, Glassdoor, ZipRecruiter, Google, or any
    non-LinkedIn platform is requested.
    """
    if site_name is None:
        return ["linkedin"]
    if isinstance(site_name, str):
        requested = [s.strip().lower() for s in site_name.split(",") if s.strip()]
    elif isinstance(site_name, (list, tuple, set)):
        requested = [str(s or "").strip().lower() for s in site_name if str(s or "").strip()]
    else:
        requested = [str(site_name).strip().lower()]

    if not requested:
        return ["linkedin"]

    disallowed = [s for s in requested if s not in ALLOWED_SITES]
    if disallowed:
        raise ValueError(
            f"JobSpy is configured exclusively for LinkedIn. Unsupported/disabled platforms: {', '.join(disallowed)}"
        )
    return ["linkedin"]


def clamp_results_wanted(value: Any, default: Optional[int] = DEFAULT_RESULTS_WANTED) -> Optional[int]:
    """Parse optional custom result limit; returns None for 'All Available Results (No Local Limit)'."""
    if value is None:
        return default
    raw = str(value).strip().lower()
    if raw in {"", "all", "unlimited", "none", "null", "0"}:
        return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return None
    return max(MIN_RESULTS_WANTED, parsed)


def clamp_hours_old(value: Any) -> Optional[int]:
    if value in (None, "", 0, "0"):
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if parsed <= 0:
        return None
    return max(1, min(2160, parsed))


def clamp_distance(value: Any, default: int = DEFAULT_DISTANCE_KM) -> int:
    if value in (None, ""):
        return default
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        parsed = default
    return max(5, min(200, parsed))


def clamp_request_delay(value: Any, default: float = DEFAULT_REQUEST_DELAY_S) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(MIN_REQUEST_DELAY_S, min(MAX_REQUEST_DELAY_S, parsed))


def normalize_german_location(location: Optional[str]) -> str:
    """Format location cleanly for LinkedIn Germany searches."""
    raw = str(location or "").strip()
    if not raw or raw.lower() in {"deutschland", "bundesweit", "germany", "de", "alle", "all"}:
        return "Germany"
    if "germany" in raw.lower() or "deutschland" in raw.lower():
        return raw
    return f"{raw}, Germany"


def _clean_scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "none", "<na>", "nat"}:
        return ""
    return text


def _clean_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = _clean_scalar(value).lower()
    return text in {"true", "1", "yes"}


def _format_published_date(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    text = _clean_scalar(value)
    if not text:
        return ""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else text


def _extract_city(location: str, fallback: str = "") -> str:
    loc = _clean_scalar(location)
    if not loc:
        return _clean_scalar(fallback)
    head = loc.split(",")[0].strip()
    if head.lower() in {"germany", "deutschland"}:
        return _clean_scalar(fallback)
    return head


_MONTH_MAP: Dict[str, str] = {
    "januar": "01", "january": "01", "jan": "01",
    "februar": "02", "february": "02", "feb": "02",
    "märz": "03", "maerz": "03", "march": "03", "mrz": "03", "mar": "03",
    "april": "04", "apr": "04",
    "mai": "05", "may": "05",
    "juni": "06", "june": "06", "jun": "06",
    "juli": "07", "july": "07", "jul": "07",
    "august": "08", "aug": "08",
    "september": "09", "sep": "09", "sept": "09",
    "oktober": "10", "october": "10", "okt": "10", "oct": "10",
    "november": "11", "nov": "11",
    "dezember": "12", "december": "12", "dez": "12", "dec": "12",
}


def extract_linkedin_job_id(job_url: str = "", raw_id: str = "") -> str:
    """Extract canonical numeric LinkedIn job ID from URL or raw ID."""
    url_text = _clean_scalar(job_url)
    if url_text:
        m = re.search(r"/jobs/view/(?:[^/?#]*-)?(\d{5,})", url_text)
        if m:
            return m.group(1)
        try:
            qs = parse_qs(urlparse(url_text).query)
            for key in ("currentJobId", "jobId"):
                vals = qs.get(key) or []
                for v in vals:
                    if re.fullmatch(r"\d{5,}", str(v).strip()):
                        return str(v).strip()
        except Exception:
            pass
    id_text = _clean_scalar(raw_id)
    if id_text:
        m_id = re.fullmatch(r"(?:li-|in-)?(\d{5,})", id_text, re.IGNORECASE)
        if m_id:
            return m_id.group(1)
    return ""


def extract_apprenticeship_start_date(title: str = "", description: str = "") -> str:
    """Extract explicit apprenticeship start date from title/description without guessing."""
    for text in (_clean_scalar(title), _clean_scalar(description)):
        if not text:
            continue
        # 1. Explicit DD.MM.YYYY near start/beginn keywords
        m_dmy = re.search(
            r"(?:ab|zum|start|beginn|ausbildungsbeginn|ausbildungsstart|eintrittsdatum|starting|from)\s*[:\-]?\s*(\d{1,2})\.(\d{1,2})\.(20\d{2})\b",
            text,
            re.IGNORECASE,
        )
        if m_dmy:
            day, month, year = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
            if 1 <= day <= 31 and 1 <= month <= 12:
                return f"{year:04d}-{month:02d}-{day:02d}"

        # 2. Explicit MM.YYYY / MM/YYYY near start keywords
        m_my = re.search(
            r"(?:ab|zum|start|beginn|ausbildungsbeginn|ausbildungsstart|eintrittsdatum)\s*[:\-]?\s*(\d{1,2})[./](20\d{2})\b",
            text,
            re.IGNORECASE,
        )
        if m_my:
            month, year = int(m_my.group(1)), int(m_my.group(2))
            if 1 <= month <= 12:
                return f"{year:04d}-{month:02d}"

        # 3. Explicit month name + year (e.g. "ab August 2026", "Ausbildungsbeginn September 2026")
        month_names = "|".join(_MONTH_MAP.keys())
        m_named = re.search(
            rf"(?:ab|zum|start|beginn|ausbildungsbeginn|ausbildungsstart|starting|in)?\s*[:\-]?\s*\b({month_names})\s+(20\d{{2}})\b",
            text,
            re.IGNORECASE,
        )
        if m_named:
            mm = _MONTH_MAP.get(m_named.group(1).lower())
            if mm:
                return f"{m_named.group(2)}-{mm}"

        # 4. Explicit Ausbildungsstart / Ausbildungsbeginn / Ausbildung YYYY
        m_yr = re.search(
            r"(?:ausbildungsbeginn|ausbildungsstart|lehrbeginn|start|beginn)\s*[:\-]?\s*(20\d{2})\b",
            text,
            re.IGNORECASE,
        )
        if m_yr:
            return m_yr.group(1)

        # 5. Explicit "ab sofort"
        if re.search(r"\bab\s+sofort\b", text, re.IGNORECASE):
            return "ab sofort"
    return ""


def parse_linkedin_job_import(
    job_urls: Optional[Any] = None,
    alert_text: str = "",
    *,
    mode: str = "ausbildung",
    fallback_location: str = "Deutschland",
) -> List[Dict[str, Any]]:
    """
    Parse user-provided LinkedIn job URLs and/or pasted LinkedIn job-alert text
    into deduplicated normalized vacancy records eligible for Auto-Extract Contacts.
    """
    raw_urls: List[str] = []
    if isinstance(job_urls, str):
        raw_urls.extend([u.strip() for u in re.split(r"[\s,;]+", job_urls) if u.strip()])
    elif isinstance(job_urls, (list, tuple, set)):
        for item in job_urls:
            s = str(item or "").strip()
            if s:
                raw_urls.append(s)

    alert_str = str(alert_text or "")
    entries_by_id: Dict[str, Dict[str, Any]] = {}

    def _register(url: str, title_hint: str = "", company_hint: str = "", location_hint: str = "", desc_hint: str = "") -> None:
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower()
        if "linkedin.com" not in host:
            return
        job_id = extract_linkedin_job_id(url)
        if not job_id:
            return
        canonical_url = f"https://www.linkedin.com/jobs/view/{job_id}"
        existing = entries_by_id.get(job_id)
        if existing:
            if title_hint and existing["title"].startswith("LinkedIn Stelle"):
                existing["title"] = title_hint
            if company_hint and existing["company"] == "Unbekannter Arbeitgeber":
                existing["company"] = company_hint
            if location_hint and existing["location"] == fallback_location:
                existing["location"] = location_hint
            if desc_hint and not existing["description"]:
                existing["description"] = desc_hint
            return
        entries_by_id[job_id] = {
            "id": f"li-{job_id}",
            "job_url": canonical_url,
            "title": title_hint or f"LinkedIn Stelle {job_id}",
            "company": company_hint or "Unbekannter Arbeitgeber",
            "location": location_hint or fallback_location or "Deutschland",
            "description": desc_hint,
            "date_posted": "",
        }

    # Parse alert text line-by-line so nearby Title / Company / Location lines attach to the URL
    lines = [ln.strip() for ln in alert_str.splitlines()]
    for idx, line in enumerate(lines):
        for found_url in URL_REGEX.findall(line):
            if "linkedin.com" not in found_url.lower():
                continue
            prev_lines = [ln for ln in lines[max(0, idx - 3):idx] if ln and "http" not in ln.lower()]
            title_h = prev_lines[-3] if len(prev_lines) >= 3 else (prev_lines[0] if prev_lines else "")
            comp_h = prev_lines[-2] if len(prev_lines) >= 3 else (prev_lines[1] if len(prev_lines) >= 2 else "")
            loc_h = prev_lines[-1] if len(prev_lines) >= 3 else ""
            _register(found_url, title_hint=title_h, company_hint=comp_h, location_hint=loc_h, desc_hint=line)

    for u in raw_urls:
        _register(u)

    normalized: List[Dict[str, Any]] = []
    for raw_row in entries_by_id.values():
        rec = normalize_linkedin_row(
            raw_row,
            mode=mode,
            fallback_location=fallback_location,
        )
        if rec:
            rec["discovery_engine"] = "linkedin-import"
            normalized.append(rec)
    return normalized


class LinkedInSQLiteCache:
    """Persistent bounded SQLite cache for LinkedIn vacancies and crawled employer domains."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        vacancy_ttl_s: float = VACANCY_CACHE_TTL_S,
        domain_ttl_s: float = DOMAIN_CACHE_TTL_S,
        enabled: bool = True,
    ):
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        self.vacancy_ttl_s = float(vacancy_ttl_s)
        self.domain_ttl_s = float(domain_ttl_s)
        self.enabled = bool(enabled)
        self._lock = threading.Lock()

    @contextmanager
    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS li_vacancy_cache ("
            "linkedin_job_id TEXT PRIMARY KEY, "
            "data TEXT NOT NULL, "
            "has_description INTEGER NOT NULL DEFAULT 0, "
            "updated_at REAL NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS li_domain_cache ("
            "domain TEXT PRIMARY KEY, "
            "data TEXT NOT NULL, "
            "updated_at REAL NOT NULL)"
        )
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def get_vacancy(self, job_key: str) -> Optional[Dict[str, Any]]:
        if not self.enabled or not job_key:
            return None
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT data, updated_at FROM li_vacancy_cache WHERE linkedin_job_id=?",
                (job_key,),
            ).fetchone()
            if not row:
                return None
            if (now - float(row[1])) > self.vacancy_ttl_s:
                conn.execute("DELETE FROM li_vacancy_cache WHERE linkedin_job_id=?", (job_key,))
                return None
            try:
                return json.loads(row[0])
            except Exception:
                return None

    def put_vacancies(self, records: List[Dict[str, Any]]) -> None:
        if not self.enabled or not records:
            return
        now = time.time()
        rows_to_write: List[Tuple[str, str, int, float]] = []
        for rec in records:
            key = str(rec.get("linkedin_job_id") or rec.get("reference") or "").strip()
            if not key:
                continue
            has_desc = 1 if _clean_scalar(rec.get("description")) else 0
            rows_to_write.append((key, json.dumps(rec, ensure_ascii=False), has_desc, now))
        if not rows_to_write:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO li_vacancy_cache (linkedin_job_id, data, has_description, updated_at) VALUES (?, ?, ?, ?)",
                rows_to_write,
            )

    def get_domain(self, domain_key: str) -> Optional[Dict[str, Any]]:
        if not self.enabled or not domain_key:
            return None
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT data, updated_at FROM li_domain_cache WHERE domain=?",
                (domain_key,),
            ).fetchone()
            if not row:
                return None
            if (now - float(row[1])) > self.domain_ttl_s:
                conn.execute("DELETE FROM li_domain_cache WHERE domain=?", (domain_key,))
                return None
            try:
                return json.loads(row[0])
            except Exception:
                return None

    def put_domain(self, domain_key: str, data: Dict[str, Any]) -> None:
        if not self.enabled or not domain_key:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO li_domain_cache (domain, data, updated_at) VALUES (?, ?, ?)",
                (domain_key, json.dumps(data or {}, ensure_ascii=False), time.time()),
            )


def _is_valid_business_email(addr: str) -> bool:
    clean = str(addr or "").strip().strip(".,;:\"'<>()[]").lower()
    if not clean or "@" not in clean or " " in clean:
        return False
    if clean.endswith(IGNORED_EMAIL_EXTENSIONS):
        return False
    if any(clean.startswith(pref) for pref in IGNORED_EMAIL_PREFIXES):
        return False
    local, domain = clean.split("@", 1)
    if not local or not domain or "." not in domain:
        return False
    if domain in IGNORED_EMAIL_DOMAINS:
        return False
    if len(clean) > 254 or len(local) > 64:
        return False
    return True


def sanitize_and_rank_emails(raw_emails: Any) -> List[str]:
    """Clean, deduplicate, and prioritize recruitment emails ahead of general emails."""
    candidates: List[str] = []
    if isinstance(raw_emails, (list, tuple, set)):
        candidates.extend(str(e or "") for e in raw_emails)
    elif isinstance(raw_emails, str):
        s = raw_emails.strip()
        if s and s.lower() not in {"nan", "none", "<na>"}:
            if s.startswith("[") and s.endswith("]"):
                try:
                    loaded = json.loads(s)
                    if isinstance(loaded, list):
                        candidates.extend(str(e or "") for e in loaded)
                except Exception:
                    candidates.extend(EMAIL_REGEX.findall(s))
            else:
                candidates.extend(EMAIL_REGEX.findall(s))

    valid: List[str] = []
    seen: Set[str] = set()
    for raw in candidates:
        clean = str(raw or "").strip().strip(".,;:\"'<>()[]").lower()
        if clean and clean not in seen and _is_valid_business_email(clean):
            seen.add(clean)
            valid.append(clean)

    def _score(addr: str) -> Tuple[int, int, str]:
        local = addr.split("@", 1)[0]
        for idx, token in enumerate(PRIORITY_EMAIL_TOKENS):
            if token.rstrip("@") in local:
                return (0, idx, addr)
        if local.startswith(("info", "kontakt", "contact", "office")):
            return (1, 0, addr)
        return (2, 0, addr)

    valid.sort(key=_score)
    return valid


def _is_non_linkedin_company_site(url: str) -> bool:
    u = _clean_scalar(url)
    if not u.startswith(("http://", "https://")):
        return False
    host = (urlparse(u).netloc or "").lower()
    if not host or "." not in host:
        return False
    return not any(bad in host for bad in SOCIAL_OR_BOARD_HOSTS)


def _extract_website_from_text(text: str) -> str:
    if not text:
        return ""
    for match in URL_REGEX.findall(text):
        cleaned = match.rstrip(".,;:)")
        if _is_non_linkedin_company_site(cleaned):
            parsed = urlparse(cleaned)
            return f"{parsed.scheme}://{parsed.netloc}"
    return ""


# ---------------------------------------------------------------------------
# 48-Ausbildung German LinkedIn Query Builder
# ---------------------------------------------------------------------------

def get_linkedin_queries_for_profession(
    profession: str,
    mode: str = "ausbildung",
    max_queries: int = 2,
) -> List[str]:
    """Generate clean German LinkedIn search terms for any of the 48 Ausbildungen or custom query."""
    mode_clean = str(mode or "ausbildung").strip().lower()
    raw = str(profession or "").strip()
    if mode_clean == "ausbildung":
        entry = match_catalog_entry(raw)
        if entry:
            queries = list(LINKEDIN_AUSBILDUNG_QUERIES.get(entry["id"], []))
            if queries:
                return queries[:max(1, int(max_queries or 1))]
        clean = re.sub(r"^(?:ausbildung\s+(?:als|zum|zur|für|fuer)\s+)", "", raw, flags=re.I).strip()
        base = clean or raw or "Ausbildung"
        if "ausbildung" not in base.lower():
            return [f"Ausbildung {base}"][:max(1, int(max_queries or 1))]
        return [base][:max(1, int(max_queries or 1))]

    # Arbeit mode
    clean = re.sub(r"^(?:ausbildung\s+(?:als|zum|zur|für|fuer)\s+)", "", raw, flags=re.I).strip()
    return [clean or raw][:max(1, int(max_queries or 1))]


def build_catalog_query_plan(
    category_ids: Optional[List[str]] = None,
    location: str = "",
    *,
    mode: str = "ausbildung",
    max_queries_per_category: int = 1,
) -> List[Dict[str, Any]]:
    """
    Build a deterministic LinkedIn search query plan across 1, selected, or all 48
    canonical Ausbildung categories.
    """
    catalog_ids = {e["id"] for e in AUSBILDUNG_CATALOG}
    if category_ids:
        selected = [str(cid).strip() for cid in category_ids if str(cid).strip()]
        unknown = [cid for cid in selected if cid not in catalog_ids]
        if unknown:
            raise ValueError(f"Unknown Ausbildung category ID(s): {', '.join(unknown)}")
        selected_set = set(selected)
        entries = [e for e in AUSBILDUNG_CATALOG if e["id"] in selected_set]
    else:
        entries = list(AUSBILDUNG_CATALOG)

    norm_loc = normalize_german_location(location)
    plan: List[Dict[str, Any]] = []
    for entry in entries:
        q_list = get_linkedin_queries_for_profession(
            entry["title"],
            mode=mode,
            max_queries=max_queries_per_category,
        )
        for q_str in q_list:
            plan.append({
                "category_id": entry["id"],
                "category_title": entry["title"],
                "filename": entry["filename"],
                "search_term": q_str,
                "location": norm_loc,
            })
    return plan


# ---------------------------------------------------------------------------
# Row Normalization & Website Email Discovery
# ---------------------------------------------------------------------------

def normalize_linkedin_row(
    row: Dict[str, Any],
    *,
    search_keyword: str = "",
    category_id: str = "",
    mode: str = "ausbildung",
    fallback_location: str = "",
) -> Optional[Dict[str, Any]]:
    """Normalize a single JobSpy LinkedIn row dict into JobScout's standard vacancy schema."""
    if not isinstance(row, dict):
        return None

    title = _clean_scalar(row.get("title"))
    company = _clean_scalar(row.get("company"))
    if not title or not company:
        return None

    job_url = _clean_scalar(row.get("job_url"))
    job_url_direct = _clean_scalar(row.get("job_url_direct"))
    company_url = _clean_scalar(row.get("company_url"))
    company_url_direct = _clean_scalar(row.get("company_url_direct"))
    description = _clean_scalar(row.get("description"))
    company_description = _clean_scalar(row.get("company_description"))
    location = _clean_scalar(row.get("location")) or _clean_scalar(fallback_location) or "Deutschland"
    city = _extract_city(location, fallback=fallback_location)
    published_date = _format_published_date(row.get("date_posted"))

    # Determine official employer website (never use linkedin.com)
    employer_website = ""
    if _is_non_linkedin_company_site(company_url_direct):
        employer_website = company_url_direct
    elif _is_non_linkedin_company_site(job_url_direct):
        parsed_d = urlparse(job_url_direct)
        employer_website = f"{parsed_d.scheme}://{parsed_d.netloc}"
    else:
        employer_website = _extract_website_from_text(company_description) or _extract_website_from_text(description)

    direct_app_url = job_url_direct if _is_non_linkedin_company_site(job_url_direct) else ""
    apply_url = direct_app_url or job_url or employer_website

    raw_id = _clean_scalar(row.get("id"))
    linkedin_job_id = extract_linkedin_job_id(job_url, raw_id)
    if linkedin_job_id:
        reference = f"li-{linkedin_job_id}"
        if not job_url:
            job_url = f"https://www.linkedin.com/jobs/view/{linkedin_job_id}"
    elif raw_id:
        reference = raw_id
    elif job_url:
        reference = "li-" + hashlib.sha256(job_url.encode("utf-8")).hexdigest()[:12]
    else:
        sig = f"{title.lower()}|{company.lower()}|{city.lower()}"
        reference = "li-" + hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]

    arbeitsgeber = _clean_scalar(row.get("arbeitsgeber") or row.get("employer_name")) or company
    start_date = _clean_scalar(row.get("start_date")) or extract_apprenticeship_start_date(title, description)

    # Collect inline emails from JobSpy + description text
    inline_emails = sanitize_and_rank_emails(row.get("emails"))
    if description:
        desc_emails = sanitize_and_rank_emails(EMAIL_REGEX.findall(description))
        inline_emails = sanitize_and_rank_emails(inline_emails + desc_emails)

    primary_email = inline_emails[0] if inline_emails else ""
    email_type = ""
    if primary_email:
        try:
            from scraper.arbeitsagentur_extractor import _classify_email_type
            email_type = _classify_email_type(primary_email, source_hint="listing")
        except Exception:
            email_type = "recruitment"

    has_form = False
    form_link = ""
    application_method = "Email" if primary_email else ("External Portal" if direct_app_url else "LinkedIn")
    bewerbung_art = "E-Mail" if primary_email else ("Externes Portal" if direct_app_url else "LinkedIn")
    try:
        from scraper.application_form_discovery import classify_application_method
        from scraper.arbeitsagentur_extractor import detect_ats_or_url_type

        if direct_app_url:
            _url_type, ats_is_form = detect_ats_or_url_type(direct_app_url)
            if ats_is_form:
                has_form = True
                form_link = direct_app_url
        method_cls, art_cls = classify_application_method(primary_email, has_form)
        if method_cls != "None":
            application_method = method_cls
            bewerbung_art = art_cls
    except Exception:
        pass

    is_ausbildung = str(mode or "ausbildung").strip().lower() == "ausbildung"
    return {
        "reference": reference,
        "linkedin_job_id": linkedin_job_id,
        "title": title,
        "company": company,
        "arbeitsgeber": arbeitsgeber,
        "location": location,
        "city": city,
        "description": description,
        "published_date": published_date,
        "start_date": start_date,
        "hauptberuf": search_keyword or title,
        "category_id": category_id,
        "email": primary_email,
        "emails": inline_emails,
        "email_type": email_type,
        "email_extracted": bool(primary_email),
        "phone": "",
        "contact_person": "",
        "anrede": "Sehr geehrte Damen und Herren,",
        "website": employer_website,
        "employer_website": employer_website,
        "linkedin_company_url": company_url,
        "job_listing_url": job_url,
        "url": job_url,
        "apply_url": apply_url,
        "direct_application_url": direct_app_url or apply_url,
        "form_link": form_link,
        "has_form": has_form,
        "application_method": application_method,
        "bewerbung_art": bewerbung_art,
        "job_type": _clean_scalar(row.get("job_type")) or ("Ausbildung" if is_ausbildung else "Arbeit"),
        "is_remote": _clean_bool(row.get("is_remote")),
        "source": "LinkedIn",
        "discovery_engine": "python-jobspy (linkedin)",
        "opportunity_type": "VERIFIED_AUSBILDUNG" if is_ausbildung else "PUBLISHED_VACANCY",
        "is_verified_vacancy": True,
        "extraction_status": "email_found" if primary_email else ("form_found" if has_form else "discovered"),
        "scraped_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def enrich_linkedin_record_with_crawler(
    record: Dict[str, Any],
    *,
    crawler: Any = None,
    domain_cache: Optional[Dict[str, Dict[str, Any]]] = None,
    cache_lock: Optional[threading.Lock] = None,
    persistent_cache: Optional[LinkedInSQLiteCache] = None,
) -> Dict[str, Any]:
    """
    Use JobScout's existing FastWebCrawler on `employer_website` to discover public
    recruitment / Impressum emails, phone numbers, and contact person / Anrede,
    preserving existing email classification logic.
    """
    website = _clean_scalar(record.get("employer_website") or record.get("website"))
    if not _is_non_linkedin_company_site(website):
        return record

    domain_key = (urlparse(website).netloc or "").lower().removeprefix("www.")
    if not domain_key:
        return record

    crawl_res: Optional[Dict[str, Any]] = None
    if domain_cache is not None:
        if cache_lock:
            with cache_lock:
                crawl_res = domain_cache.get(domain_key)
        else:
            crawl_res = domain_cache.get(domain_key)

    if crawl_res is None and persistent_cache is not None:
        crawl_res = persistent_cache.get_domain(domain_key)
        if crawl_res is not None and domain_cache is not None:
            if cache_lock:
                with cache_lock:
                    domain_cache[domain_key] = crawl_res
            else:
                domain_cache[domain_key] = crawl_res

    if crawl_res is None:
        if crawler is None:
            from scraper.fast_web_crawler import FastWebCrawler
            crawler = FastWebCrawler(max_pages=4, timeout=8, max_threads=3)
        try:
            crawl_res = crawler.crawl_website(website) or {}
        except Exception as exc:
            logger.debug("FastWebCrawler failed for %s: %s", website, exc)
            crawl_res = {}
        if domain_cache is not None:
            if cache_lock:
                with cache_lock:
                    domain_cache[domain_key] = crawl_res
            else:
                domain_cache[domain_key] = crawl_res
        if persistent_cache is not None and crawl_res:
            persistent_cache.put_domain(domain_key, crawl_res)

    crawled_emails = sanitize_and_rank_emails(
        [crawl_res.get("primary_email")] + list(crawl_res.get("emails") or [])
    )
    merged_emails = sanitize_and_rank_emails(list(record.get("emails") or []) + crawled_emails)

    if merged_emails:
        best_email = merged_emails[0]
        record["emails"] = merged_emails
        record["email"] = best_email
        record["email_extracted"] = True
        record["extraction_status"] = "email_found"
        try:
            from scraper.arbeitsagentur_extractor import _classify_email_type
            hint = "impressum" if best_email in crawled_emails and not any(
                t in best_email.split("@", 1)[0] for t in ("bewerbung", "karriere", "ausbildung", "jobs", "recruiting", "personal", "hr")
            ) else "recruitment"
            record["email_type"] = _classify_email_type(best_email, source_hint=hint)
        except Exception:
            record["email_type"] = "recruitment"
        try:
            from scraper.application_form_discovery import classify_application_method
            m_cls, a_cls = classify_application_method(best_email, bool(record.get("has_form")))
            record["application_method"] = m_cls
            record["bewerbung_art"] = a_cls
        except Exception:
            record["application_method"] = "Email"
            record["bewerbung_art"] = "E-Mail"

    if crawl_res.get("phone") and not record.get("phone"):
        record["phone"] = str(crawl_res["phone"]).strip()
    if crawl_res.get("geschaeftsfuehrer") and not record.get("contact_person"):
        record["contact_person"] = str(crawl_res["geschaeftsfuehrer"]).strip()
    if crawl_res.get("salutation"):
        record["anrede"] = str(crawl_res["salutation"]).strip()

    return record


# ---------------------------------------------------------------------------
# Core LinkedIn-Only JobSpy Client
# ---------------------------------------------------------------------------

class LinkedInJobSpyScraper:
    """
    JobSpy wrapper locked exclusively to LinkedIn.
    """

    def __init__(
        self,
        *,
        results_wanted: Optional[int] = DEFAULT_RESULTS_WANTED,
        distance: int = DEFAULT_DISTANCE_KM,
        fetch_description: bool = False,
        crawl_emails: bool = False,
        request_delay_seconds: float = DEFAULT_REQUEST_DELAY_S,
        inactivity_timeout_seconds: int = DEFAULT_INACTIVITY_TIMEOUT_S,
        proxies: Optional[Any] = None,
        crawler: Any = None,
        cache_db_path: Optional[Path] = None,
        use_persistent_cache: Optional[bool] = None,
    ):
        self.results_wanted = clamp_results_wanted(results_wanted, default=DEFAULT_RESULTS_WANTED)
        self.distance = clamp_distance(distance)
        self.fetch_description = bool(fetch_description)
        self.crawl_emails = bool(crawl_emails)
        self.request_delay_seconds = clamp_request_delay(request_delay_seconds)
        self.inactivity_timeout_seconds = max(15, int(inactivity_timeout_seconds or DEFAULT_INACTIVITY_TIMEOUT_S))
        self.proxies = proxies
        self.crawler = crawler
        self._domain_cache: Dict[str, Dict[str, Any]] = {}
        self._cache_lock = threading.Lock()
        if use_persistent_cache is None:
            # Never touch production SQLite during pytest unless an explicit cache_db_path is passed
            in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
            cache_enabled = (cache_db_path is not None) or (not in_pytest)
        else:
            cache_enabled = bool(use_persistent_cache)
        self.sqlite_cache = LinkedInSQLiteCache(db_path=cache_db_path, enabled=cache_enabled)
        self.coverage_info: Dict[str, Any] = {}
        self.last_source_error = ""
        self.last_source_warnings: List[str] = []
        self.last_raw_count = 0
        self.last_rejected_count = 0
        self.last_cache_hits = 0
        self.last_retry_after_seconds: Optional[float] = None

    @classmethod
    def get_engine_status(cls) -> Dict[str, Any]:
        """Inspect installed python-jobspy package, version, and supported CLI/API kwargs."""
        try:
            import jobspy
            available = True
            sig_params = list(inspect.signature(jobspy.scrape_jobs).parameters.keys())
        except Exception:
            available = False
            sig_params = []

        try:
            version = importlib.metadata.version("python-jobspy")
        except Exception:
            version = "unknown"

        return {
            "available": available,
            "engine": "python-jobspy",
            "version": version,
            "allowed_sites": list(ALLOWED_SITES),
            "disabled_sites": list(DISABLED_SITES),
            "supported_params": sig_params,
            "catalog_professions_count": len(AUSBILDUNG_CATALOG),
            "defaults": {
                "site_name": ["linkedin"],
                "location": "Germany",
                "results_wanted": None,
                "max_results_wanted": None,
                "page_chunk_size": LINKEDIN_PAGE_CHUNK_SIZE,
                "distance": DEFAULT_DISTANCE_KM,
                "fetch_description": False,
                "crawl_emails": False,
                "request_delay_seconds": DEFAULT_REQUEST_DELAY_S,
                "inactivity_timeout_seconds": DEFAULT_INACTIVITY_TIMEOUT_S,
                "source_limit_note": "LinkedIn guest job search enforces pagination ceilings (~1,000 results/query) and rate limits; results may be partial.",
            },
        }

    @staticmethod
    def _build_scrape_kwargs(
        *,
        search_term: str,
        location: str,
        results_wanted: int,
        distance: Optional[int] = None,
        hours_old: Optional[int] = None,
        is_remote: Optional[bool] = None,
        fetch_description: bool = True,
        proxies: Optional[Any] = None,
        offset: int = 0,
        site_name: Any = None,
        scrape_fn: Optional[Callable[..., Any]] = None,
    ) -> Dict[str, Any]:
        sites = validate_linkedin_only_sites(site_name)
        eff_chunk = clamp_results_wanted(results_wanted, default=LINKEDIN_PAGE_CHUNK_SIZE) or LINKEDIN_PAGE_CHUNK_SIZE
        kwargs: Dict[str, Any] = {
            "site_name": sites,
            "search_term": str(search_term or "").strip(),
            "location": normalize_german_location(location),
            "results_wanted": eff_chunk,
            "distance": clamp_distance(distance),
            "description_format": "markdown",
            "offset": max(0, int(offset or 0)),
            "verbose": 0,
        }
        if hours_old is not None:
            clamped_h = clamp_hours_old(hours_old)
            if clamped_h is not None:
                kwargs["hours_old"] = clamped_h
        if is_remote is not None:
            kwargs["is_remote"] = bool(is_remote)
        if proxies:
            kwargs["proxies"] = proxies

        # python-jobspy 1.5.0 renamed `linkedin_fetch_description` -> `fetch_description`
        if scrape_fn is not None:
            try:
                sig_params = inspect.signature(scrape_fn).parameters
            except (TypeError, ValueError):
                sig_params = {}
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
            if "fetch_description" in sig_params or not sig_params or (
                has_var_kw and "linkedin_fetch_description" not in sig_params
            ):
                kwargs["fetch_description"] = bool(fetch_description)
            elif "linkedin_fetch_description" in sig_params:
                kwargs["linkedin_fetch_description"] = bool(fetch_description)
        else:
            kwargs["fetch_description"] = bool(fetch_description)

        return kwargs

    def _merge_cached_vacancy(self, rec: Dict[str, Any]) -> bool:
        """Merge cached description/contact/date fields into a lightweight vacancy record. Returns True on cache hit."""
        cache_key = str(rec.get("linkedin_job_id") or rec.get("reference") or "").strip()
        if not cache_key or not self.sqlite_cache.enabled:
            return False
        cached = self.sqlite_cache.get_vacancy(cache_key)
        if not cached:
            return False
        for fld in (
            "description",
            "employer_website",
            "website",
            "direct_application_url",
            "form_link",
            "email",
            "email_type",
            "phone",
            "contact_person",
            "anrede",
        ):
            if not _clean_scalar(rec.get(fld)) and _clean_scalar(cached.get(fld)):
                rec[fld] = cached[fld]
        if not rec.get("emails") and cached.get("emails"):
            rec["emails"] = list(cached["emails"])
        if cached.get("email_extracted") and not rec.get("email_extracted"):
            rec["email_extracted"] = True
        if cached.get("has_form") and not rec.get("has_form"):
            rec["has_form"] = True
        if not _clean_scalar(rec.get("start_date")):
            rec["start_date"] = (
                _clean_scalar(cached.get("start_date"))
                or extract_apprenticeship_start_date(rec.get("title", ""), rec.get("description", ""))
            )
        if rec.get("email"):
            rec["extraction_status"] = "email_found"
        elif rec.get("has_form"):
            rec["extraction_status"] = "form_found"
        return True

    def enrich_vacancies(
        self,
        records: List[Dict[str, Any]],
        *,
        crawl_emails: bool = True,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Separate enrichment stage: enrich discovered LinkedIn vacancies via
        JobScout's Auto-Extract Contacts / FastWebCrawler + ApplicationFormDiscovery
        on permitted employer websites (never bypassing LinkedIn auth/CAPTCHA).
        """
        if not records:
            return []
        enriched: List[Dict[str, Any]] = []
        for idx, rec in enumerate(records):
            if cancel_event is not None and cancel_event.is_set():
                break
            self._merge_cached_vacancy(rec)
            if crawl_emails and rec.get("employer_website") and not rec.get("email"):
                enrich_linkedin_record_with_crawler(
                    rec,
                    crawler=self.crawler,
                    domain_cache=self._domain_cache,
                    cache_lock=self._cache_lock,
                    persistent_cache=self.sqlite_cache,
                )
            enriched.append(rec)
            if on_progress and (idx + 1) % 5 == 0:
                try:
                    on_progress({"enriched": idx + 1, "total": len(records)})
                except Exception:
                    pass
        if self.sqlite_cache.enabled and enriched:
            self.sqlite_cache.put_vacancies(enriched)
        if on_log:
            emails_cnt = sum(1 for r in enriched if r.get("email"))
            on_log("info", f"LinkedIn enrichment complete: {len(enriched)} vacancies, {emails_cnt} emails.")
        return enriched

    def import_job_urls(
        self,
        job_urls: Optional[Any] = None,
        alert_text: str = "",
        *,
        mode: str = "ausbildung",
        fallback_location: str = "Deutschland",
        crawl_emails: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """Import user-provided LinkedIn job URLs / job alerts, reuse SQLite cache, and persist."""
        records = parse_linkedin_job_import(
            job_urls=job_urls,
            alert_text=alert_text,
            mode=mode,
            fallback_location=fallback_location,
        )
        eff_crawl = self.crawl_emails if crawl_emails is None else bool(crawl_emails)
        for rec in records:
            self._merge_cached_vacancy(rec)
            if eff_crawl and rec.get("employer_website") and not rec.get("email"):
                enrich_linkedin_record_with_crawler(
                    rec,
                    crawler=self.crawler,
                    domain_cache=self._domain_cache,
                    cache_lock=self._cache_lock,
                    persistent_cache=self.sqlite_cache,
                )
        if self.sqlite_cache.enabled and records:
            self.sqlite_cache.put_vacancies(records)
        return records

    def scrape_single_query(
        self,
        *,
        search_term: str,
        location: str = "",
        category_id: str = "",
        mode: str = "ausbildung",
        results_wanted: Optional[int] = None,
        distance: Optional[int] = None,
        hours_old: Optional[int] = None,
        is_remote: Optional[bool] = None,
        fetch_description: Optional[bool] = None,
        crawl_emails: Optional[bool] = None,
        proxies: Optional[Any] = None,
        offset: int = 0,
        site_name: Any = None,
    ) -> List[Dict[str, Any]]:
        """Run one LinkedIn-only JobSpy query and normalize + cache/enrich rows."""
        import jobspy

        eff_results = clamp_results_wanted(
            results_wanted if results_wanted is not None else self.results_wanted,
            default=LINKEDIN_PAGE_CHUNK_SIZE,
        ) or LINKEDIN_PAGE_CHUNK_SIZE
        eff_distance = clamp_distance(distance if distance is not None else self.distance)
        eff_fetch_desc = self.fetch_description if fetch_description is None else bool(fetch_description)
        eff_crawl_emails = self.crawl_emails if crawl_emails is None else bool(crawl_emails)

        kwargs = self._build_scrape_kwargs(
            search_term=search_term,
            location=location,
            results_wanted=eff_results,
            distance=eff_distance,
            hours_old=hours_old,
            is_remote=is_remote,
            fetch_description=eff_fetch_desc,
            proxies=proxies or self.proxies,
            offset=offset,
            site_name=site_name,
            scrape_fn=jobspy.scrape_jobs,
        )

        df = jobspy.scrape_jobs(**kwargs)
        # JobSpy never raises on HTTP errors: it returns whatever rows it got and
        # records the failure (e.g. LinkedIn 429 throttling) in df.attrs.
        attrs = getattr(df, "attrs", None) or {}
        self.last_source_error = str((attrs.get("errors") or {}).get("linkedin") or "")
        self.last_source_warnings = list((attrs.get("warnings") or {}).get("linkedin") or [])
        self.last_raw_count = 0 if df is None else len(df)
        self.last_rejected_count = 0
        self.last_cache_hits = 0
        self.last_retry_after_seconds = (
            parse_retry_after_seconds(attrs.get("retry_after"))
            or parse_retry_after_seconds(attrs.get("headers"))
            or parse_retry_after_seconds(self.last_source_error)
        )
        if df is None or getattr(df, "empty", True):
            if self.last_source_error:
                raise RuntimeError(self.last_source_error)
            return []

        rows = df.to_dict(orient="records")
        normalized: List[Dict[str, Any]] = []
        for raw_row in rows:
            rec = normalize_linkedin_row(
                raw_row,
                search_keyword=search_term,
                category_id=category_id,
                mode=mode,
                fallback_location=location,
            )
            if not rec:
                self.last_rejected_count += 1
                continue
            if self._merge_cached_vacancy(rec):
                self.last_cache_hits += 1
            if eff_crawl_emails and rec.get("employer_website") and not rec.get("email"):
                enrich_linkedin_record_with_crawler(
                    rec,
                    crawler=self.crawler,
                    domain_cache=self._domain_cache,
                    cache_lock=self._cache_lock,
                    persistent_cache=self.sqlite_cache,
                )
            normalized.append(rec)
        if self.sqlite_cache.enabled and normalized:
            self.sqlite_cache.put_vacancies(normalized)
        return normalized

    def _backoff(
        self,
        attempt: int,
        offset: int,
        cancel_event: Optional[threading.Event],
        on_log: Optional[Callable[[str, str], None]],
        retry_after_s: Optional[float] = None,
    ) -> bool:
        """Wait out a LinkedIn throttle, honoring Retry-After when present. Returns False if cancelled."""
        base_wait = RATE_LIMIT_BACKOFF_S[min(attempt, len(RATE_LIMIT_BACKOFF_S) - 1)]
        if retry_after_s is not None and retry_after_s > 0:
            wait_s = min(MAX_RETRY_AFTER_S, float(retry_after_s))
        else:
            wait_s = base_wait
        ra_note = f" (Retry-After={int(round(retry_after_s))}s)" if retry_after_s else ""
        msg = (
            f"LinkedIn rate limit (HTTP 429) at offset {offset}{ra_note}; waiting {int(round(wait_s))}s before retry "
            f"{attempt + 1}/{len(RATE_LIMIT_BACKOFF_S)}..."
        )
        logger.info(msg)
        if on_log:
            on_log("warning", msg)
        if cancel_event is not None:
            return not cancel_event.wait(timeout=wait_s)
        time.sleep(wait_s)
        return True

    def scrape_query_paginated(
        self,
        *,
        search_term: str,
        location: str = "",
        category_id: str = "",
        mode: str = "ausbildung",
        max_results: Optional[int] = None,
        start_offset: int = 0,
        page_size: int = LINKEDIN_PAGE_CHUNK_SIZE,
        distance: Optional[int] = None,
        hours_old: Optional[int] = None,
        is_remote: Optional[bool] = None,
        fetch_description: Optional[bool] = None,
        crawl_emails: Optional[bool] = None,
        proxies: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
        seen_refs: Optional[Set[str]] = None,
        on_page: Optional[Callable[[List[Dict[str, Any]], Dict[str, Any]], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Paginate through all available LinkedIn results for one query via offset
        until LinkedIn returns no more results, hits its own pagination/rate limit,
        reaches optional custom max_results, or is cancelled.
        """
        effective_limit = clamp_results_wanted(max_results, default=None)
        chunk = max(LINKEDIN_JOBS_PER_PAGE, min(50, int(page_size or LINKEDIN_PAGE_CHUNK_SIZE)))
        offset = max(0, int(start_offset or 0))
        local_seen = seen_refs if seen_refs is not None else set()
        collected: List[Dict[str, Any]] = []
        discovered_total = 0
        scanned_total = 0
        rejected_total = 0
        cache_hits_total = 0
        duplicates_total = 0
        pages_fetched = 0  # JobSpy calls
        linkedin_pages = 0  # LinkedIn result pages (10 cards each) those calls covered
        throttle_retries = 0
        throttle_events = 0
        retry_after_waits = 0
        details_throttled = 0
        stop_reason = "exhausted"
        coverage_note = ""
        last_activity = time.monotonic()

        def _log(level: str, message: str) -> None:
            (logger.warning if level == "warning" else logger.info)(message)
            if on_log:
                on_log(level, message)

        def _rate_limited_note() -> str:
            return (
                f"LinkedIn rate limit (HTTP 429) persisted at offset {offset} after {throttle_retries} retries; "
                f"results are incomplete ({len(collected)} vacancies collected). Retry later or configure a proxy."
            )

        def _page_label(start: int, rows: int) -> str:
            first = start // LINKEDIN_JOBS_PER_PAGE + 1
            last = max(first, (start + max(rows, 1) - 1) // LINKEDIN_JOBS_PER_PAGE + 1)
            return f"page {first}" if first == last else f"pages {first}-{last}"

        while effective_limit is None or len(collected) < effective_limit:
            if cancel_event is not None and cancel_event.is_set():
                stop_reason = "cancelled"
                coverage_note = f"LinkedIn query '{search_term}' cancelled at offset {offset}."
                break
            if (time.monotonic() - last_activity) >= self.inactivity_timeout_seconds:
                stop_reason = "inactivity_timeout"
                coverage_note = (
                    f"LinkedIn query '{search_term}' timed out after {self.inactivity_timeout_seconds}s "
                    f"without new results at offset {offset}; results are incomplete."
                )
                break

            req_count = chunk if effective_limit is None else min(chunk, max(1, effective_limit - len(collected)))
            # Reset per-call JobSpy diagnostics so a stale value never leaks into this page.
            self.last_source_error = ""
            self.last_source_warnings = []
            self.last_raw_count = 0
            self.last_rejected_count = 0
            self.last_cache_hits = 0
            self.last_retry_after_seconds = None
            page_start = offset
            try:
                batch = self.scrape_single_query(
                    search_term=search_term,
                    location=location,
                    category_id=category_id,
                    mode=mode,
                    results_wanted=req_count,
                    distance=distance,
                    hours_old=hours_old,
                    is_remote=is_remote,
                    fetch_description=fetch_description,
                    crawl_emails=crawl_emails,
                    proxies=proxies,
                    offset=offset,
                )
            except Exception as exc:
                err_txt = str(exc)
                is_rate = _is_rate_limit_error(err_txt)
                retry_after_s = self.last_retry_after_seconds or parse_retry_after_seconds(err_txt)
                if is_rate:
                    throttle_events += 1
                if is_rate and throttle_retries < len(RATE_LIMIT_BACKOFF_S):
                    if retry_after_s:
                        retry_after_waits += 1
                    if not self._backoff(throttle_retries, offset, cancel_event, on_log, retry_after_s=retry_after_s):
                        stop_reason = "cancelled"
                        coverage_note = f"LinkedIn query '{search_term}' cancelled at offset {offset}."
                        break
                    throttle_retries += 1
                    last_activity = time.monotonic()
                    continue
                stop_reason = "rate_limited" if is_rate else "source_error"
                coverage_note = (
                    _rate_limited_note()
                    if is_rate
                    else f"LinkedIn query '{search_term}' stopped at offset {offset}: {err_txt}; results are incomplete."
                )
                _log("warning", coverage_note)
                break

            pages_fetched += 1
            # Count rows JobSpy returned (before normalization drops any), so the
            # offset and the "short page = end of results" check stay accurate.
            raw_count = max(len(batch), int(self.last_raw_count or 0))
            discovered_total += raw_count
            rejected_total += int(self.last_rejected_count or 0)
            cache_hits_total += int(self.last_cache_hits or 0)
            page_error = str(self.last_source_error or "")
            throttled_mid_page = bool(page_error) and _is_rate_limit_error(page_error)
            page_details_throttled = sum(1 for w in self.last_source_warnings if _is_rate_limit_error(w))
            details_throttled += page_details_throttled
            scanned_total += len(batch)
            linkedin_pages += max(1, math.ceil(raw_count / LINKEDIN_JOBS_PER_PAGE)) + (1 if throttled_mid_page else 0)
            if throttled_mid_page:
                throttle_events += 1

            if raw_count == 0:
                if offset >= LINKEDIN_SOURCE_CEILING_HINT - chunk:
                    stop_reason = "source_limit"
                    coverage_note = (
                        f"LinkedIn guest pagination ceiling (~{offset} results) reached for '{search_term}'; "
                        f"additional vacancies may exist."
                    )
                else:
                    stop_reason = "exhausted"
                break

            new_page_records: List[Dict[str, Any]] = []
            page_dups = 0
            for rec in batch:
                li_id = str(rec.get("linkedin_job_id") or "").strip()
                ref = f"li-{li_id}" if li_id else str(rec.get("reference") or rec.get("job_listing_url") or "")
                if not ref:
                    rejected_total += 1
                    continue
                if ref in local_seen:
                    page_dups += 1
                    duplicates_total += 1
                    continue
                local_seen.add(ref)
                collected.append(rec)
                new_page_records.append(rec)
                if effective_limit is not None and len(collected) >= effective_limit:
                    stop_reason = "custom_limit"
                    coverage_note = f"Stopped at custom limit ({effective_limit} vacancies)."
                    break

            offset += raw_count
            if new_page_records:
                last_activity = time.monotonic()

            _log(
                "info",
                f"LinkedIn (JobSpy): '{search_term}' {_page_label(page_start, raw_count)} "
                f"(start={page_start}, results_wanted={req_count}) — {raw_count} returned, "
                f"{len(new_page_records)} new, {page_dups} duplicates, {len(collected)} total"
                + (f", {page_details_throttled} without description (HTTP 429)" if page_details_throttled else "")
                + (" — throttled (HTTP 429)" if throttled_mid_page else ""),
            )

            if on_page:
                try:
                    page_missing_desc = sum(1 for r in new_page_records if not _clean_scalar(r.get("description")))
                    on_page(
                        new_page_records,
                        {
                            "search_term": search_term,
                            "page": page_start // LINKEDIN_JOBS_PER_PAGE + 1,
                            "offset": offset,
                            "raw_count": raw_count,
                            "discovered_count": raw_count,
                            "validated_count": len(batch),
                            "rejected_count": int(self.last_rejected_count or 0),
                            "cache_hits": int(self.last_cache_hits or 0),
                            "missing_descriptions": page_missing_desc,
                            "accepted_count": len(new_page_records),
                            "duplicates_count": page_dups,
                            "total_accepted": len(collected),
                            "total_scanned": scanned_total,
                        },
                    )
                except Exception:
                    pass

            if effective_limit is not None and len(collected) >= effective_limit:
                break

            # LinkedIn throttled us partway through this request: the short page is
            # not the end of results. Back off and continue from the new offset.
            if throttled_mid_page:
                if throttle_retries >= len(RATE_LIMIT_BACKOFF_S):
                    stop_reason = "rate_limited"
                    coverage_note = _rate_limited_note()
                    _log("warning", coverage_note)
                    break
                retry_after_s = self.last_retry_after_seconds or parse_retry_after_seconds(page_error)
                if retry_after_s:
                    retry_after_waits += 1
                if not self._backoff(throttle_retries, offset, cancel_event, on_log, retry_after_s=retry_after_s):
                    stop_reason = "cancelled"
                    coverage_note = f"LinkedIn query '{search_term}' cancelled at offset {offset}."
                    break
                throttle_retries += 1
                last_activity = time.monotonic()
                continue
            throttle_retries = 0

            # Stop when source returns fewer rows than requested or no new unique listings
            if len(new_page_records) == 0:
                if offset >= LINKEDIN_SOURCE_CEILING_HINT - chunk:
                    stop_reason = "source_limit"
                    coverage_note = f"LinkedIn pagination ceiling reached for '{search_term}' (no new vacancies past offset {offset})."
                else:
                    stop_reason = "exhausted"
                break

            if raw_count < req_count:
                stop_reason = "exhausted"
                break

            delay = self.request_delay_seconds
            if cancel_event is not None and cancel_event.wait(timeout=delay):
                stop_reason = "cancelled"
                coverage_note = f"LinkedIn query '{search_term}' cancelled after offset {offset}."
                break
            if cancel_event is None:
                time.sleep(delay)

        if details_throttled and stop_reason not in {"rate_limited", "cancelled"}:
            extra = f"{details_throttled} vacancies have no description (LinkedIn HTTP 429 on detail pages)."
            coverage_note = f"{coverage_note} {extra}".strip()

        _log(
            "warning" if stop_reason in {"rate_limited", "source_error", "inactivity_timeout", "cancelled"} else "info",
            f"LinkedIn (JobSpy): '{search_term}' stopped — reason={stop_reason}, "
            f"JobSpy calls={pages_fetched}, LinkedIn pages requested~{linkedin_pages}, "
            f"last offset={offset} (page {offset // LINKEDIN_JOBS_PER_PAGE + 1}), "
            f"scanned={scanned_total}, accepted={len(collected)}, duplicates={duplicates_total}, "
            f"HTTP 429 events={throttle_events}",
        )

        missing_descriptions = sum(1 for r in collected if not _clean_scalar(r.get("description")))
        suspended = stop_reason == "rate_limited"
        return {
            "records": collected,
            "discovered": discovered_total,
            "validated": scanned_total,
            "rejected": rejected_total,
            "scanned": scanned_total,
            "accepted": len(collected),
            "duplicates": duplicates_total,
            "missing_descriptions": missing_descriptions,
            "cache_hits": cache_hits_total,
            "pages_fetched": pages_fetched,
            "linkedin_pages": linkedin_pages,
            "next_offset": offset,
            "stop_reason": stop_reason,
            "coverage_note": coverage_note,
            "throttle_events": throttle_events,
            "retry_after_waits": retry_after_waits,
            "details_throttled": details_throttled,
            "suspended": suspended,
            "partial_coverage": stop_reason != "exhausted" or bool(details_throttled),
        }

    def fetch_jobs(
        self,
        keyword: str,
        location: str = "",
        *,
        mode: str = "ausbildung",
        max_jobs: Optional[int] = None,
        published_since_days: Optional[int] = None,
        distance: Optional[int] = None,
        fetch_description: Optional[bool] = None,
        crawl_emails: Optional[bool] = None,
        is_remote: Optional[bool] = None,
        proxies: Optional[Any] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_batch: Optional[Callable[[List[Dict[str, Any]], Dict[str, Any]], None]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Portal-compatible LinkedIn discovery entrypoint used by search_engine.
        Supports unlimited automatic pagination by default (max_jobs=None) or optional custom limit.
        """
        entry = match_catalog_entry(keyword)
        cat_id = entry["id"] if entry else ""
        queries = get_linkedin_queries_for_profession(keyword, mode=mode, max_queries=2)
        hours_old = clamp_hours_old(int(published_since_days) * 24) if published_since_days else None
        effective_limit = clamp_results_wanted(max_jobs, default=None)

        collected: List[Dict[str, Any]] = []
        seen_refs: Set[str] = set()
        total_discovered = 0
        total_validated = 0
        total_rejected = 0
        total_duplicates = 0
        total_cache_hits = 0
        total_scanned = 0
        coverage_notes: List[str] = []
        last_stop_reason = "exhausted"
        throttle_events_total = 0
        retry_after_waits_total = 0
        details_throttled_total = 0

        for idx, q_term in enumerate(queries):
            if cancel_event is not None and cancel_event.is_set():
                last_stop_reason = "cancelled"
                if on_log:
                    on_log("warning", "LinkedIn discovery cancelled.")
                break
            if effective_limit is not None and len(collected) >= effective_limit:
                last_stop_reason = "custom_limit"
                break

            if on_log:
                limit_label = f"limit={effective_limit}" if effective_limit is not None else "all available pages"
                on_log("info", f"LinkedIn (JobSpy): querying '{q_term}' in '{normalize_german_location(location)}' ({limit_label})...")

            remaining = None if effective_limit is None else max(1, effective_limit - len(collected))

            def _page_progress(new_recs, meta):
                if on_batch and new_recs:
                    try:
                        on_batch(new_recs, meta)
                    except Exception:
                        pass
                if on_progress:
                    try:
                        on_progress({
                            "query_index": idx + 1,
                            "queries_total": len(queries),
                            "page": meta.get("page", 1),
                            "scanned": total_scanned + meta.get("total_scanned", 0),
                            "found": len(collected) + meta.get("total_accepted", 0),
                        })
                    except Exception:
                        pass

            res = self.scrape_query_paginated(
                search_term=q_term,
                location=location,
                category_id=cat_id,
                mode=mode,
                max_results=remaining,
                distance=distance,
                hours_old=hours_old,
                is_remote=is_remote,
                fetch_description=fetch_description,
                crawl_emails=crawl_emails,
                proxies=proxies,
                cancel_event=cancel_event,
                seen_refs=seen_refs,
                on_page=_page_progress,
                on_log=on_log,
            )
            collected.extend(res["records"])
            total_discovered += int(res.get("discovered") or res.get("scanned") or 0)
            total_validated += int(res.get("validated") or res.get("scanned") or 0)
            total_rejected += int(res.get("rejected") or 0)
            total_duplicates += int(res.get("duplicates") or 0)
            total_cache_hits += int(res.get("cache_hits") or 0)
            total_scanned += res["scanned"]
            # Keep the most severe stop reason across queries: one partial query
            # means the whole LinkedIn run is partial.
            if STOP_REASON_SEVERITY.get(res["stop_reason"], 0) >= STOP_REASON_SEVERITY.get(last_stop_reason, 0):
                last_stop_reason = res["stop_reason"]
            throttle_events_total += int(res.get("throttle_events") or 0)
            retry_after_waits_total += int(res.get("retry_after_waits") or 0)
            details_throttled_total += int(res.get("details_throttled") or 0)
            if res.get("coverage_note"):
                coverage_notes.append(res["coverage_note"])

            if on_progress:
                try:
                    on_progress({
                        "query_index": idx + 1,
                        "queries_total": len(queries),
                        "page": max(1, int(res.get("next_offset") or 0) // LINKEDIN_JOBS_PER_PAGE),
                        "scanned": total_scanned,
                        "found": len(collected),
                        "stop_reason": res["stop_reason"],
                    })
                except Exception:
                    pass

            if res["stop_reason"] in {"cancelled", "rate_limited", "inactivity_timeout"}:
                break

            if idx + 1 < len(queries) and (effective_limit is None or len(collected) < effective_limit):
                if cancel_event is not None and cancel_event.wait(timeout=self.request_delay_seconds):
                    last_stop_reason = "cancelled"
                    break
                if cancel_event is None:
                    time.sleep(self.request_delay_seconds)

        # Only attach a coverage note when coverage is actually incomplete; an
        # exhausted run is full coverage and must not be flagged as partial.
        missing_descriptions = sum(1 for r in collected if not _clean_scalar(r.get("description")))
        complete = last_stop_reason == "exhausted" and not details_throttled_total
        self.coverage_info = {
            "stop_reason": last_stop_reason,
            "note": "; ".join(coverage_notes),
            "discovered": total_discovered,
            "validated": total_validated,
            "rejected": total_rejected,
            "duplicates": total_duplicates,
            "missing_descriptions": missing_descriptions,
            "cache_hits": total_cache_hits,
            "total_scanned": total_scanned,
            "total_accepted": len(collected),
            "custom_limit": effective_limit,
            "throttle_events": throttle_events_total,
            "retry_after_waits": retry_after_waits_total,
            "details_throttled": details_throttled_total,
            "suspended": last_stop_reason == "rate_limited",
            "partial_coverage": not complete,
            "complete": complete,
        }
        if on_log:
            on_log(
                "info" if self.coverage_info["complete"] else "warning",
                f"LinkedIn (JobSpy) finished: {len(collected)} vacancies, termination={last_stop_reason}"
                + (
                    "" if self.coverage_info["complete"]
                    else " (stopped at custom limit)" if last_stop_reason == "custom_limit"
                    else " (partial coverage)"
                ),
            )
        return collected


# ---------------------------------------------------------------------------
# Durable Background LinkedIn Discovery Manager (Checkpoint / Cancel / Resume)
# ---------------------------------------------------------------------------

class LinkedInJobSpyManager:
    """
    SQLite-persisted durable job runner for LinkedIn discovery across single
    or all 48 Ausbildung categories, supporting progress tracking, structured logs,
    cancellation, resume, canonical Excel card saving, and CSV/JSON/XLSX export.
    """

    def __init__(
        self,
        db_path: Optional[Path] = None,
        crawler: Any = None,
        scraper_factory: Callable[..., LinkedInJobSpyScraper] = LinkedInJobSpyScraper,
    ):
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        self.crawler = crawler
        self.scraper_factory = scraper_factory
        self.lock = threading.RLock()
        self.cancel_events: Dict[str, threading.Event] = {}
        self.threads: Dict[str, threading.Thread] = {}

    @contextmanager
    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute("CREATE TABLE IF NOT EXISTS li_jobs (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS li_results (job_id TEXT, position INTEGER, data TEXT, PRIMARY KEY(job_id, position))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS li_seen (job_id TEXT, reference TEXT, PRIMARY KEY(job_id, reference))"
        )
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def validate_params(payload: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object")

        if "site_name" in payload or "sites" in payload:
            validate_linkedin_only_sites(payload.get("site_name") or payload.get("sites"))

        raw_cats = payload.get("category_ids")
        cat_ids: Optional[List[str]] = None
        if raw_cats:
            if isinstance(raw_cats, str):
                cat_ids = [c.strip() for c in raw_cats.split(",") if c.strip()]
            elif isinstance(raw_cats, list):
                cat_ids = [str(c).strip() for c in raw_cats if str(c).strip()]
            else:
                raise ValueError("category_ids must be a list or comma-separated string")

        mode = str(payload.get("mode") or "ausbildung").strip().lower()
        if mode not in {"ausbildung", "arbeit"}:
            mode = "ausbildung"

        location = str(payload.get("location") or "").strip()
        raw_rw = payload.get("results_wanted") if "results_wanted" in payload else payload.get("limit")
        results_wanted = clamp_results_wanted(raw_rw, default=DEFAULT_RESULTS_WANTED)
        hours_old = clamp_hours_old(payload.get("hours_old"))
        distance = clamp_distance(payload.get("distance"), DEFAULT_DISTANCE_KM)
        fetch_description = bool(payload.get("fetch_description", False))
        crawl_emails = bool(payload.get("crawl_emails", False))
        save_to_ausbildung_cards = bool(payload.get("save_to_ausbildung_cards", True))
        is_remote = payload.get("is_remote") if isinstance(payload.get("is_remote"), bool) else None
        request_delay = clamp_request_delay(payload.get("request_delay_seconds"), DEFAULT_REQUEST_DELAY_S)
        inactivity_timeout = max(15, min(1800, int(payload.get("inactivity_timeout_seconds") or DEFAULT_INACTIVITY_TIMEOUT_S)))
        max_queries_per_category = max(1, min(3, int(payload.get("max_queries_per_category") or 1)))
        max_total_results = payload.get("max_total_results")
        if max_total_results not in (None, "", "all", "unlimited", 0, "0"):
            max_total_results = max(1, int(max_total_results))
        else:
            max_total_results = None

        job_urls = payload.get("job_urls")
        alert_text = str(payload.get("alert_text") or payload.get("job_alert_text") or "").strip()
        has_import = bool(job_urls or alert_text)

        custom_keyword = str(payload.get("keyword") or "").strip()
        if has_import and not custom_keyword and not cat_ids:
            queries = []
        elif custom_keyword and not cat_ids:
            entry = match_catalog_entry(custom_keyword)
            if entry:
                cat_ids = [entry["id"]]
                queries = build_catalog_query_plan(
                    cat_ids,
                    location=location,
                    mode=mode,
                    max_queries_per_category=max_queries_per_category,
                )
            else:
                queries = [
                    {
                        "category_id": "",
                        "category_title": custom_keyword,
                        "filename": "",
                        "search_term": q_term,
                        "location": normalize_german_location(location),
                    }
                    for q_term in get_linkedin_queries_for_profession(custom_keyword, mode=mode, max_queries=2)
                ]
        else:
            queries = build_catalog_query_plan(
                cat_ids,
                location=location,
                mode=mode,
                max_queries_per_category=max_queries_per_category,
            )

        return {
            "category_ids": cat_ids or [e["id"] for e in AUSBILDUNG_CATALOG],
            "keyword": custom_keyword,
            "location": location,
            "normalized_location": normalize_german_location(location),
            "mode": mode,
            "results_wanted": results_wanted,
            "hours_old": hours_old,
            "distance": distance,
            "fetch_description": fetch_description,
            "crawl_emails": crawl_emails,
            "save_to_ausbildung_cards": save_to_ausbildung_cards,
            "is_remote": is_remote,
            "request_delay_seconds": request_delay,
            "inactivity_timeout_seconds": inactivity_timeout,
            "max_total_results": max_total_results,
            "job_urls": job_urls,
            "alert_text": alert_text,
            "queries": queries,
        }

    def _save_state(self, state: Dict[str, Any], new_records: Optional[List[Dict[str, Any]]] = None, new_refs: Optional[List[str]] = None) -> None:
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        with self.lock, self._connect() as conn:
            # Incremental persistence: append only new batch records and avoid holding unbounded lists in RAM
            p_res = int(state.get("_persisted_results") or 0)
            batch_rows = list(new_records or [])
            if not batch_rows:
                in_mem = state.get("results") or []
                if len(in_mem) > p_res:
                    batch_rows = in_mem[p_res:]
            for offset_i, rec in enumerate(batch_rows):
                conn.execute(
                    "INSERT OR REPLACE INTO li_results VALUES (?, ?, ?)",
                    (state["id"], p_res + offset_i, json.dumps(rec, ensure_ascii=False)),
                )
            p_res += len(batch_rows)
            state["_persisted_results"] = p_res
            state["result_count"] = p_res
            state["unique_count"] = p_res
            state["accepted"] = p_res

            refs_to_write = list(new_refs or [])
            if not refs_to_write:
                in_mem_refs = state.get("seen_refs") or []
                p_ref = int(state.get("_persisted_refs") or 0)
                if len(in_mem_refs) > p_ref:
                    refs_to_write = in_mem_refs[p_ref:]
            if refs_to_write:
                conn.executemany(
                    "INSERT OR IGNORE INTO li_seen VALUES (?, ?)",
                    [(state["id"], ref) for ref in refs_to_write],
                )
                state["_persisted_refs"] = int(state.get("_persisted_refs") or 0) + len(refs_to_write)

            checkpoint = {k: v for k, v in state.items() if k not in {"results", "seen_refs"}}
            checkpoint["result_count"] = p_res
            checkpoint["unique_count"] = p_res
            conn.execute(
                "INSERT OR REPLACE INTO li_jobs VALUES (?, ?)",
                (state["id"], json.dumps(checkpoint, ensure_ascii=False)),
            )

    def _append_log(self, state: Dict[str, Any], level: str, message: str) -> None:
        logs = state.setdefault("logs", [])
        logs.append({
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": str(message),
        })
        if len(logs) > 250:
            del logs[:-250]

    def _run_worker(self, state: Dict[str, Any], cancel_ev: threading.Event) -> None:
        filters = state["filters"]
        queries = state["queries"]
        scraper_kwargs: Dict[str, Any] = {
            "results_wanted": filters["results_wanted"],
            "distance": filters["distance"],
            "fetch_description": filters["fetch_description"],
            "crawl_emails": filters["crawl_emails"],
            "request_delay_seconds": filters["request_delay_seconds"],
            "inactivity_timeout_seconds": filters.get("inactivity_timeout_seconds", DEFAULT_INACTIVITY_TIMEOUT_S),
            "crawler": self.crawler,
        }
        try:
            fac_params = inspect.signature(self.scraper_factory).parameters
            if "cache_db_path" in fac_params:
                scraper_kwargs["cache_db_path"] = self.db_path
            if "use_persistent_cache" in fac_params:
                scraper_kwargs["use_persistent_cache"] = True
        except Exception:
            pass
        scraper = self.scraper_factory(**scraper_kwargs)
        seen_set = set(state.get("seen_refs") or [])
        completed_set = set(state.get("completed_queries") or [])
        max_total = filters.get("max_total_results")
        per_query_limit = filters.get("results_wanted")
        start_idx = int(state.get("query_index") or 0)
        resume_offset = int(state.get("query_offset") or 0)

        try:
            # Handle user-provided LinkedIn job URLs / job-alert imports immediately
            if (filters.get("job_urls") or filters.get("alert_text")) and not state.get("_import_done"):
                imported = scraper.import_job_urls(
                    job_urls=filters.get("job_urls"),
                    alert_text=filters.get("alert_text") or "",
                    mode=filters["mode"],
                    fallback_location=filters.get("location") or "Deutschland",
                    crawl_emails=filters["crawl_emails"],
                )
                fresh_imports: List[Dict[str, Any]] = []
                fresh_refs: List[str] = []
                for rec in imported:
                    li_id = str(rec.get("linkedin_job_id") or "").strip()
                    ref = f"li-{li_id}" if li_id else str(rec.get("reference") or rec.get("job_listing_url") or "")
                    if not ref or ref in seen_set:
                        state["duplicates"] = int(state.get("duplicates") or 0) + 1
                        continue
                    seen_set.add(ref)
                    fresh_refs.append(ref)
                    fresh_imports.append(rec)
                    if rec.get("email"):
                        state["emails_found"] = int(state.get("emails_found") or 0) + 1
                    if not _clean_scalar(rec.get("description")):
                        state["missing_descriptions"] = int(state.get("missing_descriptions") or 0) + 1
                state["discovered"] = int(state.get("discovered") or 0) + len(imported)
                state["validated"] = int(state.get("validated") or 0) + len(imported)
                state["scanned"] = int(state.get("scanned") or 0) + len(imported)
                state["_import_done"] = True
                if fresh_imports:
                    self._append_log(state, "info", f"Imported {len(fresh_imports)} LinkedIn job URL(s) from user input.")
                    self._save_state(state, new_records=fresh_imports, new_refs=fresh_refs)
                else:
                    self._save_state(state)
            for idx in range(start_idx, len(queries)):
                cur_total = int(state.get("_persisted_results") or 0)
                if cancel_ev.is_set() or (max_total and cur_total >= max_total):
                    state["status"] = "cancelled" if cancel_ev.is_set() else "completed"
                    self._save_state(state)
                    return

                q_item = queries[idx]
                q_key = f"{q_item.get('category_id', '')}|{q_item['search_term']}|{q_item['location']}"
                state["query_index"] = idx
                state["current_query"] = q_item["search_term"]
                state["current_category"] = q_item.get("category_title") or q_item["search_term"]

                if q_key in completed_set:
                    resume_offset = 0
                    continue

                limit_desc = f"limit={per_query_limit}" if per_query_limit is not None else "all available pages"
                self._append_log(
                    state,
                    "info",
                    f"[{idx + 1}/{len(queries)}] Searching LinkedIn: '{q_item['search_term']}' ({q_item['location']}, {limit_desc})",
                )
                self._save_state(state)

                remaining_total = (max_total - cur_total) if max_total else None
                if per_query_limit is not None and remaining_total is not None:
                    query_cap = min(per_query_limit, remaining_total)
                elif per_query_limit is not None:
                    query_cap = per_query_limit
                else:
                    query_cap = remaining_total

                new_for_category: List[Dict[str, Any]] = []

                def _on_page(page_records: List[Dict[str, Any]], meta: Dict[str, Any]) -> None:
                    state["discovered"] = int(state.get("discovered") or 0) + int(meta.get("discovered_count") or meta.get("raw_count") or 0)
                    state["validated"] = int(state.get("validated") or 0) + int(meta.get("validated_count") or len(page_records))
                    state["rejected"] = int(state.get("rejected") or 0) + int(meta.get("rejected_count") or 0)
                    state["cache_hits"] = int(state.get("cache_hits") or 0) + int(meta.get("cache_hits") or 0)
                    state["missing_descriptions"] = int(state.get("missing_descriptions") or 0) + int(meta.get("missing_descriptions") or 0)
                    state["scanned"] = int(state.get("scanned") or 0) + int(meta.get("raw_count") or 0)
                    state["duplicates"] = int(state.get("duplicates") or 0) + int(meta.get("duplicates_count") or 0)
                    state["query_offset"] = int(meta.get("offset") or 0)
                    new_refs_batch: List[str] = []
                    for rec in page_records:
                        li_id = str(rec.get("linkedin_job_id") or "").strip()
                        ref = f"li-{li_id}" if li_id else str(rec.get("reference") or rec.get("job_listing_url") or "")
                        if ref:
                            new_refs_batch.append(ref)
                        if rec.get("email"):
                            state["emails_found"] = int(state.get("emails_found") or 0) + 1
                        if rec.get("employer_website"):
                            state["websites_crawled"] = int(state.get("websites_crawled") or 0) + 1
                    new_for_category.extend(page_records)
                    self._save_state(state, new_records=page_records, new_refs=new_refs_batch)

                try:
                    page_res = scraper.scrape_query_paginated(
                        search_term=q_item["search_term"],
                        location=q_item["location"],
                        category_id=q_item.get("category_id") or "",
                        mode=filters["mode"],
                        max_results=query_cap,
                        start_offset=resume_offset if idx == start_idx else 0,
                        distance=filters["distance"],
                        hours_old=filters.get("hours_old"),
                        is_remote=filters.get("is_remote"),
                        fetch_description=filters["fetch_description"],
                        crawl_emails=filters["crawl_emails"],
                        cancel_event=cancel_ev,
                        seen_refs=seen_set,
                        on_page=_on_page,
                        on_log=lambda lvl, msg: self._append_log(state, lvl, msg),
                    )
                except Exception as exc:
                    state["errors"] = int(state.get("errors") or 0) + 1
                    state["last_error"] = str(exc)
                    self._append_log(state, "error", f"LinkedIn query '{q_item['search_term']}' error: {exc}")
                    self._save_state(state)
                    resume_offset = 0
                    continue

                if page_res.get("coverage_note"):
                    notes = state.setdefault("coverage_notes", [])
                    if page_res["coverage_note"] not in notes:
                        notes.append(page_res["coverage_note"])

                if new_for_category and filters.get("save_to_ausbildung_cards") and q_item.get("category_title"):
                    self._persist_to_ausbildung_card(new_for_category, q_item["category_title"])

                if page_res.get("stop_reason") == "cancelled" or cancel_ev.is_set():
                    state["status"] = "cancelled"
                    self._save_state(state)
                    return

                if page_res.get("stop_reason") == "rate_limited":
                    state["errors"] = int(state.get("errors") or 0) + 1
                    state["last_error"] = page_res.get("coverage_note") or "LinkedIn rate limit reached"
                    state["status"] = "rate_limited"
                    state["suspended"] = True
                    state["partial_coverage"] = True
                    state["retry_after_waits"] = int(state.get("retry_after_waits") or 0) + int(page_res.get("retry_after_waits") or 0)
                    state["suspended_until"] = (datetime.now(timezone.utc) + timedelta(seconds=SUSPEND_COOLDOWN_S)).isoformat()
                    self._append_log(state, "warning", state["last_error"])
                    self._save_state(state)
                    return

                completed_set.add(q_key)
                state["completed_queries"].append(q_key)
                state["query_index"] = idx + 1
                state["query_offset"] = 0
                resume_offset = 0
                self._append_log(
                    state,
                    "success",
                    f"[{idx + 1}/{len(queries)}] '{q_item['search_term']}': +{len(new_for_category)} new vacancies ({state['emails_found']} emails total).",
                )
                self._save_state(state)

                if idx + 1 < len(queries):
                    if cancel_ev.wait(timeout=filters["request_delay_seconds"]):
                        state["status"] = "cancelled"
                        self._save_state(state)
                        return

            state["status"] = "completed"
            self._append_log(
                state,
                "success",
                f"LinkedIn discovery completed: {state.get('_persisted_results', 0)} unique vacancies, {state['emails_found']} emails.",
            )
            self._save_state(state)
        except Exception as exc:
            logger.exception("LinkedIn worker crashed: %s", exc)
            state["status"] = "failed"
            state["last_error"] = str(exc)
            self._append_log(state, "error", f"Worker failed: {exc}")
            self._save_state(state)
        finally:
            with self.lock:
                self.threads.pop(state["id"], None)

    @staticmethod
    def _persist_to_ausbildung_card(records: List[Dict[str, Any]], keyword: str) -> None:
        """Merge newly discovered LinkedIn vacancies into the matching canonical Ausbildung .xlsx file."""
        try:
            import pandas as pd
            from services.ausbildung_catalog import match_catalog_entry
            from services.vacancy_identity import merge_vacancies

            entry = match_catalog_entry(keyword)
            if not entry:
                return
            export_dir = (ROOT / "data" / "auto_extraction_exports").resolve()
            export_dir.mkdir(parents=True, exist_ok=True)
            target_path = export_dir / entry["filename"]
            existing_rows: List[Dict[str, Any]] = []
            if target_path.exists():
                try:
                    df_old = pd.read_excel(target_path, sheet_name=0).fillna("")
                    existing_rows = df_old.to_dict(orient="records")
                except Exception:
                    existing_rows = []
            merged = merge_vacancies(existing_rows, records)
            try:
                from flask import current_app
                saver = current_app.extensions.get("save_search_export_records")
                if callable(saver):
                    saver(merged, entry["title"], fallback_slug=entry["id"])
                    return
            except Exception:
                pass
            from services.excel_export_service import _save_auto_extraction_export_records
            _save_auto_extraction_export_records(merged, entry["title"], fallback_slug=entry["id"])
        except Exception as exc:
            logger.debug("Could not merge LinkedIn results into card '%s': %s", keyword, exc)

    def create_job(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        filters = self.validate_params(payload)
        job_id = "li_" + uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        state: Dict[str, Any] = {
            "id": job_id,
            "engine": "python-jobspy (linkedin)",
            "status": "running",
            "created_at": now,
            "updated_at": now,
            "filters": filters,
            "queries": filters["queries"],
            "query_index": 0,
            "query_offset": 0,
            "completed_queries": [],
            "current_query": filters["queries"][0]["search_term"] if filters["queries"] else "",
            "current_category": filters["queries"][0]["category_title"] if filters["queries"] else "",
            "scanned": 0,
            "discovered": 0,
            "validated": 0,
            "accepted": 0,
            "rejected": 0,
            "unique_count": 0,
            "duplicates": 0,
            "missing_descriptions": 0,
            "cache_hits": 0,
            "retry_after_waits": 0,
            "partial_coverage": False,
            "suspended": False,
            "suspended_until": "",
            "emails_found": 0,
            "websites_crawled": 0,
            "errors": 0,
            "last_error": "",
            "coverage_notes": [],
            "logs": [],
            "results": [],
            "seen_refs": [],
            "_persisted_results": 0,
            "_persisted_refs": 0,
        }
        self._append_log(state, "info", f"Created LinkedIn discovery job ({len(state['queries'])} queries).")
        self._save_state(state)

        cancel_ev = threading.Event()
        with self.lock:
            self.cancel_events[job_id] = cancel_ev
            t = threading.Thread(target=self._run_worker, args=(state, cancel_ev), daemon=True, name=f"linkedin-{job_id}")
            self.threads[job_id] = t
            t.start()

        return self.get_job(job_id) or {k: v for k, v in state.items() if k not in {"results", "seen_refs"}}

    def get_job(self, job_id: str, include_results: bool = False) -> Optional[Dict[str, Any]]:
        with self.lock, self._connect() as conn:
            row = conn.execute("SELECT state FROM li_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            state = json.loads(row[0])
            active_thread = self.threads.get(job_id)
            if state.get("status") == "running" and (active_thread is None or not active_thread.is_alive()):
                state["status"] = "interrupted"
            if include_results:
                rows = conn.execute(
                    "SELECT data FROM li_results WHERE job_id=? ORDER BY position ASC",
                    (job_id,),
                ).fetchall()
                state["results"] = [json.loads(r[0]) for r in rows]
            return state

    def list_jobs(self, limit: int = 25) -> List[Dict[str, Any]]:
        with self.lock, self._connect() as conn:
            rows = conn.execute("SELECT state FROM li_jobs").fetchall()
        jobs = [json.loads(r[0]) for r in rows]
        for j in jobs:
            t = self.threads.get(j["id"])
            if j.get("status") == "running" and (t is None or not t.is_alive()):
                j["status"] = "interrupted"
        jobs.sort(key=lambda j: j.get("updated_at") or "", reverse=True)
        return jobs[:max(1, int(limit or 25))]

    def cancel_job(self, job_id: str) -> bool:
        with self.lock:
            ev = self.cancel_events.get(job_id)
            if ev is not None:
                ev.set()
            job = self.get_job(job_id)
            if not job:
                return False
            if job.get("status") == "running":
                job["status"] = "cancelled"
                with self._connect() as conn:
                    conn.execute("INSERT OR REPLACE INTO li_jobs VALUES (?, ?)", (job_id, json.dumps(job, ensure_ascii=False)))
            return True

    def resume_job(self, job_id: str) -> Dict[str, Any]:
        with self.lock, self._connect() as conn:
            row = conn.execute("SELECT state FROM li_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            state = json.loads(row[0])
            active_t = self.threads.get(job_id)
            if active_t is not None and active_t.is_alive():
                raise ValueError("Job is already running")
            if state.get("status") == "completed":
                raise ValueError("Job is already completed")

            res_count = conn.execute("SELECT COUNT(*) FROM li_results WHERE job_id=?", (job_id,)).fetchone()[0]
            seen_rows = conn.execute("SELECT reference FROM li_seen WHERE job_id=?", (job_id,)).fetchall()
            state["results"] = []
            state["seen_refs"] = [r[0] for r in seen_rows]
            state["_persisted_results"] = int(res_count or 0)
            state["_persisted_refs"] = len(state["seen_refs"])
            state["status"] = "running"
            state["suspended"] = False
            state["suspended_until"] = ""
            self._append_log(
                state,
                "info",
                f"Resuming LinkedIn job from query {int(state.get('query_index') or 0) + 1}/{len(state.get('queries') or [])} (offset {int(state.get('query_offset') or 0)}).",
            )
            self._save_state(state)

            cancel_ev = threading.Event()
            self.cancel_events[job_id] = cancel_ev
            t = threading.Thread(target=self._run_worker, args=(state, cancel_ev), daemon=True, name=f"linkedin-{job_id}")
            self.threads[job_id] = t
            t.start()

        return self.get_job(job_id) or {}


linkedin_jobspy_manager = LinkedInJobSpyManager()
