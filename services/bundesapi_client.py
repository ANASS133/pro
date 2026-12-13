"""Direct Jobsuche HTTP client; bundesAPI is documentation, not an API provider.

Wire contract checked with small live requests on 2026-12-12. No CAPTCHA or
protected contact endpoint is accessed. Production use requires BA permission.
"""
from __future__ import annotations

import base64
import logging
import math
import re
import threading
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlparse
from requests.adapters import HTTPAdapter
from services.bundesapi_transport import DetailCache, REQUEST_BUDGET

import requests

log = logging.getLogger(__name__)
BASE_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
TERMS_URL = "https://www.arbeitsagentur.de/nutzungsbedingungen"


class BundesAPIError(RuntimeError):
    pass


class CollectionCancelled(BundesAPIError):
    pass


def authorization_status():
    from services.bundesapi_settings import CONCURRENCY, get_authorization, get_technical
    authorization = get_authorization()
    return {"enabled": authorization["confirmed"], "authorization": authorization,
            "settings": {**get_technical(), "concurrency": CONCURRENCY},
            "terms_url": TERMS_URL, "live_verified_on": "2026-12-12",
            "message": ("BA authorization confirmed in Settings. Collection available." if authorization["confirmed"]
                        else "BundesAPI disabled: BA authorization is required for collection in a third-party "
                             "application. Confirm it under Settings → BundesAPI once you hold it.")}


def require_authorization():
    if not authorization_status()["enabled"]:
        raise BundesAPIError("BundesAPI collection disabled: obtain BA authorization, then confirm it "
                             "under Settings → BundesAPI.")


def parse_date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def public_url(value):
    """Only accept HTTP URLs. The crawler must never target BA contact protection."""
    value = str(value or "").strip()
    p = urlparse(value)
    return value if p.scheme in {"http", "https"} and p.hostname and not p.username else ""


def normalize_job(raw):
    ref = str(raw.get("referenznummer") or raw.get("refnr") or "")
    locations = raw.get("stellenlokationen") or []
    if not locations and raw.get("arbeitsort"):
        locations = [{"adresse": raw["arbeitsort"]}]
    address = (locations[0].get("adresse") or {}) if locations else {}
    city, postal = address.get("ort", ""), address.get("plz", "")
    description = raw.get("stellenangebotsBeschreibung") or raw.get("beschreibung") or ""
    period = raw.get("eintrittszeitraum") or {}
    publication = raw.get("veroeffentlichungszeitraum") or {}
    contact = raw.get("kontakt") or raw.get("kontaktdaten") or {}
    if not isinstance(contact, dict):
        contact = {}
    website = public_url(raw.get("arbeitgeberWebsite") or contact.get("webseite") or contact.get("website"))
    external = public_url(raw.get("externeURL") or raw.get("externeUrl"))
    soup = None
    description_emails, phone_link = [], None
    if description:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(description, "html.parser")
        from services.application_url_validator import extract_all_emails_including_obfuscated
        description_emails = sorted(extract_all_emails_including_obfuscated(str(soup)))
        phone_link = soup.find("a", href=re.compile(r"^tel:", re.I))
    if not website and soup is not None:
        from services.employer_cache import is_non_employer_domain, extract_registrable_domain
        for link in soup.find_all("a", href=True):
            candidate = public_url(link["href"])
            domain = extract_registrable_domain(candidate) if candidate else ""
            if domain and not is_non_employer_domain(domain):
                website = candidate
                break
    listing = f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{quote(ref, safe='')}" if ref else ""
    api_email = contact.get("email") or contact.get("emailAdresse") or (description_emails or [""])[0]
    api_contact_person = (
        contact.get("name")
        or contact.get("ansprechpartner")
        or " ".join(
            part for part in (str(contact.get("vorname") or "").strip(), str(contact.get("nachname") or "").strip()) if part
        )
    )
    return {
        "title": raw.get("stellenangebotsTitel") or raw.get("titel") or "",
        "company": raw.get("firma") or raw.get("arbeitgeber") or "",
        "reference": ref, "refnr": ref, "source": "Arbeitsagentur",
        "discovery_engine": "BundesAPI", "description": description,
        "city": city, "postal_code": postal, "location": f"{postal} {city}".strip(),
        "locations": locations, "hauptberuf": raw.get("hauptberuf") or raw.get("beruf") or "",
        "start_date": period.get("von") or raw.get("eintrittsdatum") or "",
        "start_date_evidence": "api" if period.get("von") or raw.get("eintrittsdatum") else "unknown",
        "published_date": publication.get("von") or raw.get("datumErsteVeroeffentlichung") or "",
        "valid_until": publication.get("bis") or "",
        "url": listing, "job_listing_url": listing, "external_listing_url": external,
        # External listings are not verified application forms.
        "apply_url": external, "direct_application_url": public_url(raw.get("bewerbungsUrl")),
        "employer_website": website, "website": website,
        "email": api_email,
        "emails": description_emails,
        "email_extracted": bool(api_email),
        "email_source_url": listing if api_email else "",
        "email_source_section": "bundesapi_listing" if api_email else "",
        "contact_person": str(api_contact_person or "").strip(),
        "phone": contact.get("telefon") or contact.get("telefonnummer") or (phone_link["href"][4:] if phone_link else ""),
        "has_form": False, "email_verified": False,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "extraction_status": "email_found" if api_email else "discovered",
    }


class BundesAPIClient:
    PAGE_SIZE = 100
    MAX_PAGES = 100  # Conservative window; never silently claim exhaustive coverage.

    def __init__(self, session=None, cancel_event=None, delay=None, retries=None, timeout=30, cache_path=None, cache=True, budget=None):
        from services.bundesapi_settings import get_technical
        technical = get_technical()
        self.session = session or requests.Session()
        self._owns_session = session is None
        if self._owns_session:
            self.session.mount("https://", HTTPAdapter(pool_connections=2, pool_maxsize=1, pool_block=True, max_retries=0))
        self.budget = budget or REQUEST_BUDGET
        self.detail_cache = DetailCache(cache_path) if cache else None
        self.metrics = {"requests": 0, "search_requests": 0, "detail_requests": 0, "cache_hits": 0,
                        "retries": 0, "rate_wait_seconds": 0.0, "http_seconds": 0.0}
        self.session.headers.update({"X-API-Key": "jobboerse-jobsuche", "Accept": "application/json",
                                     "User-Agent": "JobScout/1.0"})
        self.cancel = cancel_event or threading.Event()
        self.timeout = min(30, max(1, float(timeout)))
        self.delay = max(float(technical["min_interval_seconds"]), float(delay if delay is not None else technical["min_interval_seconds"]))
        self.retries = max(0, min(5, int(retries if retries is not None else technical["retries"])))

    def check_cancel(self):
        if self.cancel.is_set():
            raise CollectionCancelled("Collection cancelled; checkpoint retained")

    def _wait(self, seconds):
        if self.cancel.wait(seconds):
            self.check_cancel()

    @staticmethod
    def _retry_delay(response, attempt):
        wait = float(2 ** attempt)
        value = response.headers.get("Retry-After")
        if value:
            try:
                seconds = float(value)
            except ValueError:
                try:
                    until = parsedate_to_datetime(value)
                    if until.tzinfo is None:
                        until = until.replace(tzinfo=timezone.utc)
                    seconds = (until - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    seconds = 0
            if math.isfinite(seconds):
                wait = max(wait, seconds)
        return wait

    def _get(self, path, params=None):
        require_authorization()
        for attempt in range(self.retries + 1):
            self.check_cancel()
            try:
                with self.budget.request(self):
                    require_authorization()  # Recheck if authorization was revoked while waiting.
                    started = time.perf_counter()
                    self.metrics["requests"] += 1
                    self.metrics["detail_requests" if "/jobdetails/" in path else "search_requests"] += 1
                    try:
                        response = self.session.get(BASE_URL + path, params=params, timeout=(min(10, self.timeout), self.timeout), allow_redirects=False)
                        retry_wait = self._retry_delay(response, attempt) if response.headers.get("Retry-After") or response.status_code == 429 or response.status_code >= 500 else 0
                        if retry_wait:
                            # Publish the shared cooldown before another client can acquire the request slot.
                            self.budget.defer(retry_wait)
                    finally:
                        self.metrics["http_seconds"] += time.perf_counter() - started
                if response.status_code in {401, 403}:
                    raise BundesAPIError(f"BA denied access ({response.status_code}); no fallback or bypass attempted")
                if 300 <= response.status_code < 400:
                    raise BundesAPIError("BA returned an unexpected redirect; no alternate endpoint was requested")
                if response.status_code == 429 or response.status_code >= 500:
                    wait = retry_wait
                    if attempt == self.retries:
                        raise BundesAPIError(f"BA temporary failure ({response.status_code}); retry budget exhausted")
                    self.metrics["retries"] += 1
                    log.warning("BA retry %d, status %d, waiting %.1fs", attempt + 1, response.status_code, wait)
                    self._wait(wait)
                    continue
                if response.status_code in {404, 410} and "/jobdetails/" in path:
                    return None
                response.raise_for_status()
                try:
                    data = response.json()
                except ValueError as exc:
                    raise BundesAPIError("BA returned invalid JSON") from exc
                if not isinstance(data, dict):
                    raise BundesAPIError("BA returned an unexpected JSON structure")
                return data
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt == self.retries:
                    raise BundesAPIError("BA connection retry budget exhausted") from exc
                self._wait(2 ** attempt)
            except requests.RequestException as exc:
                raise BundesAPIError(f"BA HTTP failure: {type(exc).__name__}") from exc

    def search(self, keyword, page=1, size=100, location="", radius=None, published_since=None,
               employer="", temporary_agencies=False, private_agencies=False):
        if not 1 <= page <= self.MAX_PAGES or not 1 <= size <= self.PAGE_SIZE:
            raise ValueError("Page must be 1..100 and size 1..100")
        params = {"angebotsart": 4, "was": keyword, "page": page, "size": size,
                  "pav": str(private_agencies).lower(), "zeitarbeit": str(temporary_agencies).lower()}
        if location and location.lower() not in {"deutschland", "germany", "bundesweit"}:
            params["wo"] = location
            if radius is not None:
                if not 0 <= int(radius) <= 200:
                    raise ValueError("Radius must be 0..200 km")
                params["umkreis"] = int(radius)
        if published_since is not None:
            if not 0 <= int(published_since) <= 100:
                raise ValueError("Publication filter must be 0..100 days")
            params["veroeffentlichtseit"] = int(published_since)
        if employer:
            params["arbeitgeber"] = employer
        data = self._get("/pc/v6/jobs", params)
        if not isinstance(data.get("ergebnisliste"), list) or "maxErgebnisse" not in data:
            raise BundesAPIError("BA search schema changed: expected ergebnisliste and maxErgebnisse")
        if any(not isinstance(row, dict) or not row.get("referenznummer") for row in data["ergebnisliste"]):
            raise BundesAPIError("BA search schema changed: missing referenznummer")
        return data

    def details(self, reference, listing=None):
        require_authorization()
        self.check_cancel()
        if self.detail_cache:
            hit, data = self.detail_cache.get(reference, listing)
            if hit:
                if data is None or (isinstance(data, dict) and data.get("referenznummer") == reference):
                    self.metrics["cache_hits"] += 1
                    return data
                self.detail_cache.delete(reference)
        code = base64.b64encode(reference.encode("utf-8")).decode("ascii")
        data = self._get("/pc/v4/jobdetails/" + quote(code, safe=""))
        if data is not None and data.get("referenznummer") != reference:
            raise BundesAPIError("BA detail schema/reference mismatch")
        if self.detail_cache:
            self.detail_cache.put(reference, data, listing)
        return data

    def close(self):
        if self.detail_cache:
            self.detail_cache.close()
        if self._owns_session:
            self.session.close()
