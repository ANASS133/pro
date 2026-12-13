"""Source capabilities and validated settings; readiness is distinct from reachability."""
import copy
import math
import threading
import time
from email.utils import parsedate_to_datetime

import requests

SOURCES = {
    "google_maps": {
        "label": "Google Maps",
        "kind": "Potential employers",
        "url": "https://www.google.com/maps",
        "limit": None,
        "concurrency": 6,
        "interval": None,
        "publication": False,
        "source_limit_note": "Google Maps caps scroll depth per query (~120 places/query); coverage depends on query and region granularity.",
    },
    "linkedin": {
        "label": "LinkedIn (JobSpy)",
        "kind": "Published vacancies",
        "url": "https://www.linkedin.com/jobs/",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 15, 2.5],
        "publication": True,
        "source_limit_note": "LinkedIn guest job search enforces pagination ceilings (~1,000 results/query) and rate limits; results may be partial.",
    },
    "arbeitsagentur": {
        "label": "Arbeitsagentur (BundesAPI)",
        "kind": "Published vacancies",
        "url": "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "Arbeitsagentur API enforces a server-side pagination ceiling (typically up to 100 pages x 100 results).",
    },
    "arbeitsagentur_scraper": {
        "label": "Arbeitsagentur (Original Scraper)",
        "kind": "Published vacancies",
        "url": "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "Existing EnhancedJobScraper implementation. Shares the Arbeitsagentur upstream and its authorization and pagination limits; results are deduplicated across sources.",
    },
    "ausbildung_de": {
        "label": "Ausbildung.de",
        "kind": "Published vacancies",
        "url": "https://www.ausbildung.de/suche/",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "Ausbildung.de pagination stops when the portal returns no further pages or enforces rate limits.",
    },
    "azubiyo": {
        "label": "Azubiyo",
        "kind": "Published vacancies",
        "url": "https://www.azubiyo.de/ausbildungsplaetze/",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "Azubiyo pagination stops when no new vacancies appear on subsequent pages or rate limits apply.",
    },
    "aubi_plus": {
        "label": "AUBI-plus",
        "kind": "Published vacancies",
        "url": "https://www.aubi-plus.de/suchmaschine/",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "AUBI-plus pagination stops when no further pages or new vacancies are returned by the portal.",
    },
    "ihk": {
        "label": "IHK Lehrstellenbörse",
        "kind": "Published vacancies",
        "url": "https://www.lehrstellen-boerse.de/",
        "limit": None,
        "concurrency": 1,
        "interval": [1, 60, 1],
        "publication": True,
        "source_limit_note": "IHK Lehrstellenbörse pagination stops when no further pages or new listings are returned.",
    },
}
PRESETS = {
    "all": list(SOURCES),
    "job_portals": [k for k in SOURCES if k != "google_maps"],
    "google_maps": ["google_maps"],
    "linkedin": ["linkedin"],
    "none": [],
}
_HEALTH = {}
_LOCK = threading.RLock()

DEFAULT_REQUEST_TIMEOUT_S = 30
DEFAULT_INACTIVITY_TIMEOUT_S = 120


def parse_sources(value):
    if not isinstance(value, list) or any(not isinstance(k, str) or k not in SOURCES for k in value):
        raise ValueError("sources must be an array of known source IDs")
    return list(dict.fromkeys(value))


def validate_settings(selected, settings=None):
    parse_sources(selected)
    settings = {} if settings is None else settings
    if not isinstance(settings, dict) or set(settings) - set(SOURCES):
        raise ValueError("Unknown source settings")
    allowed_fields = {
        "limit",
        "concurrency",
        "publication_days",
        "interval",
        "timeout",
        "request_timeout",
        "inactivity_timeout",
    }
    output = {}
    for key in selected:
        definition = SOURCES[key]
        supplied = settings.get(key, {})
        if not isinstance(supplied, dict) or set(supplied) - allowed_fields:
            raise ValueError(f"Invalid settings for {key}")
        defaults = {
            "limit": None,  # Default: All Available Results (No Local Limit)
            "request_timeout": DEFAULT_REQUEST_TIMEOUT_S,
            "inactivity_timeout": DEFAULT_INACTIVITY_TIMEOUT_S,
            "timeout": DEFAULT_INACTIVITY_TIMEOUT_S,
            "concurrency": 2 if key == "google_maps" else 1,
        }
        if definition["publication"]:
            defaults["publication_days"] = None
        if definition["interval"]:
            defaults["interval"] = definition["interval"][2]
        result = {**defaults, **supplied}

        # Backwards-compatible mapping: if caller supplied `timeout` without `inactivity_timeout`
        if "timeout" in supplied and "inactivity_timeout" not in supplied:
            result["inactivity_timeout"] = supplied["timeout"]
        elif "inactivity_timeout" in supplied and "timeout" not in supplied:
            result["timeout"] = supplied["inactivity_timeout"]

        # Validate optional custom limit: None / "" / "all" => No Local Limit; otherwise positive int
        raw_limit = result.get("limit")
        if raw_limit in (None, "", "all", "unlimited"):
            result["limit"] = None
        else:
            if type(raw_limit) is not int or raw_limit < 1:
                raise ValueError(f"{key}.limit must be null (all available) or a positive integer >= 1")

        # Validate concurrency
        if type(result["concurrency"]) is not int or not 1 <= result["concurrency"] <= definition["concurrency"]:
            raise ValueError(f"{key}.concurrency must be an integer in 1..{definition['concurrency']}")

        # Validate request_timeout and inactivity_timeout
        if type(result["request_timeout"]) is not int or not 5 <= result["request_timeout"] <= 180:
            raise ValueError(f"{key}.request_timeout must be an integer in 5..180")
        if type(result["inactivity_timeout"]) is not int or not 15 <= result["inactivity_timeout"] <= 1800:
            raise ValueError(f"{key}.inactivity_timeout must be an integer in 15..1800")
        result["timeout"] = result["inactivity_timeout"]

        if "publication_days" in result:
            value = result["publication_days"]
            if not definition["publication"] or (
                value is not None
                and (type(value) is not int or not 0 <= value <= (100 if key in {"arbeitsagentur", "arbeitsagentur_scraper"} else 365))
            ):
                raise ValueError(f"Unsupported publication period for {key}")
        if "interval" in result:
            bounds = definition["interval"]
            value = result["interval"]
            if not bounds or type(value) not in (float, int) or not math.isfinite(value) or not bounds[0] <= value <= bounds[1]:
                raise ValueError(f"Unsupported request interval for {key}")
        if key in {"arbeitsagentur", "arbeitsagentur_scraper"}:
            from services.bundesapi_settings import get_technical
            technical = get_technical()
            result["interval"] = max(result["interval"], technical["min_interval_seconds"])
            api_ceiling = technical["page_size"] * technical["max_pages"]
            if result["limit"] is not None:
                result["limit"] = min(result["limit"], api_ceiling)
        output[key] = result
    return output


def readiness(key):
    if key == "google_maps":
        from services.gosom_maps_scraper import get_binary_path
        ready = get_binary_path().is_file()
        return ready, "Executable installed; browser runtime checked when started" if ready else "Google Maps executable missing"
    if key == "linkedin":
        from services.linkedin_jobspy_scraper import LinkedInJobSpyScraper
        ready = LinkedInJobSpyScraper.get_engine_status()["available"]
        return ready, "JobSpy import verified" if ready else "python-jobspy is unavailable"
    if key in {"arbeitsagentur", "arbeitsagentur_scraper"}:
        from services.bundesapi_client import authorization_status
        ready = authorization_status()["enabled"]
        return ready, "BA authorization configured" if ready else "BA authorization required; collection disabled"
    return True, "HTTP adapter installed; upstream search not yet verified"


def record_health(key, state, message=""):
    if state == "cancelled":
        return
    with _LOCK:
        _HEALTH[key] = {"state": state, "message": str(message)[:300], "checked_at": time.time()}


def source_catalog():
    result = {}
    for key, definition in SOURCES.items():
        ready, reason = readiness(key)
        with _LOCK:
            health = copy.deepcopy(_HEALTH.get(key, {"state": "unchecked", "message": "No upstream check yet", "checked_at": None}))
            if health.get("state") == "cancelled":
                health = {"state": "unchecked", "message": "No upstream check yet", "checked_at": None}
        result[key] = {**definition, "ready": ready, "readiness": reason, "health": health}
    return result


def check_reachability(keys):
    for key in parse_sources(keys):
        ready, reason = readiness(key)
        if not ready:
            record_health(key, "blocked", reason)
            continue
        try:
            response = requests.head(SOURCES[key]["url"], timeout=5, allow_redirects=True)
            state = "reachable" if response.status_code < 400 else "limited" if response.status_code == 429 else "denied" if response.status_code in {401, 403} else "unverified"
            record_health(key, state, f"HTTP {response.status_code}; endpoint reachability only, not a search guarantee")
        except requests.RequestException as exc:
            record_health(key, "unreachable", type(exc).__name__)


class SourceCancelled(requests.RequestException):
    pass


class ControlledSession(requests.Session):
    """Apply per-source pacing, cancellation and bounded HTTP request timeouts to existing adapters."""
    def __init__(self, cancel, interval=1, timeout=DEFAULT_REQUEST_TIMEOUT_S):
        super().__init__()
        self.cancel = cancel
        self.interval = interval
        self.request_timeout = max(5, int(timeout or DEFAULT_REQUEST_TIMEOUT_S))
        self._last = 0

    def request(self, method, url, **kwargs):
        if self.cancel.wait(max(0, self.interval - (time.monotonic() - self._last))):
            raise SourceCancelled("Source cancelled")
        self._last = time.monotonic()
        original = kwargs.get("timeout", self.request_timeout)
        if isinstance(original, tuple):
            kwargs["timeout"] = tuple(min(v, self.request_timeout) for v in original)
        else:
            kwargs["timeout"] = min(original or self.request_timeout, self.request_timeout)
        response = super().request(method, url, **kwargs)
        if response.status_code in {401, 403, 429}:
            self.cancel.source_error = ("rate_limited" if response.status_code == 429 else "blocked", f"HTTP {response.status_code}")
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "60")
                try:
                    self.cancel.retry_until = time.time() + max(1, float(retry_after))
                except ValueError:
                    try:
                        self.cancel.retry_until = parsedate_to_datetime(retry_after).timestamp()
                    except (ValueError, TypeError):
                        self.cancel.retry_until = time.time() + 60
            self.cancel.set()  # Stop this source rather than issuing more requests.
            response.raise_for_status()
        return response
