"""
JobScout — gosom/google-maps-scraper Integration Adapter
=========================================================
Sole company discovery engine replacing OpenStreetMap / Overpass.
Invokes the official pre-built Windows executable (`tools/gmaps-scraper/google-maps-scraper.exe`)
with:
- Optimized German Google Maps search queries for all 48 Ausbildung professions
- Real-time JSONL/CSV result streaming, stdout log parsing, and progress callbacks
- Clean subprocess termination (Windows process tree cancellation) & disk resume
- Email sanitization/prioritization, phone/website/coordinate extraction
- Configurable concurrency & depth respecting service limits
"""

from __future__ import annotations

import csv
import json
import logging
import os
import platform
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.profession_query_matching import resolve_maps_profession, is_specific_employer_term

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BINARY_PATH = BASE_DIR / "tools" / "gmaps-scraper" / "google-maps-scraper.exe"
DEFAULT_RUNS_DIR = BASE_DIR / "data" / "gmaps_runs"
DEFAULT_EXPORT_DIR = BASE_DIR / "data" / "google_maps_exports"

MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 6
MIN_DEPTH = 1
MAX_DEPTH = 5

EMAIL_REGEX = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "wix.com",
    "wixpress.com",
    "squarespace.com",
    "wordpress.com",
    "sentry.io",
    "sentry-next.wixpress.com",
    "googleapis.com",
    "google.com",
    "googlemail.com",
    "gstatic.com",
    "w3.org",
    "schema.org",
    "domain.com",
    "yourdomain.com",
    "email.com",
}
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff", ".woff2")
IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "no_reply@", "donotreply@", "mailer-daemon@", "postmaster@")
PRIORITY_EMAIL_TOKENS = ("ausbildung", "bewerbung", "karriere", "career", "jobs", "personal", "recruiting", "hr@", "talent")

_BINARY_HELP_CACHE: Dict[str, Any] = {}
_BINARY_HELP_LOCK = threading.Lock()


def get_binary_path() -> Path:
    """Resolve path to the pre-built google-maps-scraper Windows executable."""
    override = str(os.environ.get("GMAPS_SCRAPER_BIN") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_BINARY_PATH


def clamp_concurrency(value: Any, default: int = 2) -> int:
    """Clamp Google Maps scraper concurrency safely into [MIN_CONCURRENCY, MAX_CONCURRENCY]."""
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        parsed = default
    return max(MIN_CONCURRENCY, min(MAX_CONCURRENCY, parsed))


def clamp_depth(value: Any, default: int = 1) -> int:
    """Clamp Google Maps search scroll depth safely into [MIN_DEPTH, MAX_DEPTH]."""
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        parsed = default
    return max(MIN_DEPTH, min(MAX_DEPTH, parsed))


def get_default_concurrency() -> int:
    """Return configured default Google Maps concurrency bounded safely."""
    return clamp_concurrency(os.environ.get("GMAPS_CONCURRENCY", "2"), default=2)


# ---------------------------------------------------------------------------
# Optimized German Google Maps Search Queries for ALL 48 Ausbildungen
# ---------------------------------------------------------------------------

PROFESSION_GMAPS_QUERIES: Dict[str, List[str]] = {'ausbildung_als_pflegefachmann': ['Krankenhaus',
                                   'Klinikum',
                                   'Pflegeheim',
                                   'Ambulanter Pflegedienst',
                                   'Rehabilitationsklinik'],
 'ausbildung_als_pflegefachassistent': ['Pflegeheim',
                                        'Altenheim',
                                        'Krankenhaus',
                                        'Ambulante Pflegedienste',
                                        'Pflegezentrum',
                                        'Sozialstation',
                                        'Seniorenresidenz',
                                        'Rehabilitationsklinik',
                                        'Pflegeschule'],
 'ausbildung_als_fachinformatiker_fuer_anwendungsentwicklung': ['Softwareunternehmen',
                                                                'Softwareentwicklungsunternehmen',
                                                                'Webagentur',
                                                                'IT-Systemhaus'],
 'ausbildung_als_fachinformatiker_fuer_systemintegration': ['IT-Systemhaus',
                                                            'IT-Dienstleister',
                                                            'Rechenzentrum',
                                                            'Netzwerktechnik',
                                                            'Softwareunternehmen'],
 'ausbildung_als_fachinformatiker_fuer_daten_und_prozessanalyse': ['IT-Beratung',
                                                                   'Softwareunternehmen',
                                                                   'Datenanalyseunternehmen',
                                                                   'Business-Intelligence-Beratung'],
 'ausbildung_als_fachinformatiker_fuer_digitale_vernetzung': ['Automatisierungsunternehmen',
                                                              'IT-Systemhaus',
                                                              'Telekommunikationsunternehmen',
                                                              'Rechenzentrum'],
 'ausbildung_als_it_system_elektroniker': ['IT-Systemhaus',
                                           'Telekommunikationsunternehmen',
                                           'Sicherheitstechnik',
                                           'Bürotechnik'],
 'ausbildung_als_kaufmann_fuer_digitalisierungsmanagement': ['IT-Dienstleister',
                                                             'IT-Systemhaus',
                                                             'Softwareunternehmen',
                                                             'Digitalisierungsberatung'],
 'ausbildung_als_koch': ['Restaurant', 'Hotel', 'Cateringunternehmen', 'Kantine', 'Betriebsrestaurant'],
 'ausbildung_als_fachkraft_kueche': ['Restaurant',
                                     'Hotel',
                                     'Großküche',
                                     'Cateringunternehmen',
                                     'Kantine'],
 'ausbildung_als_fachkraft_fuer_gastronomie': ['Restaurant', 'Café', 'Bistro', 'Systemgastronomie'],
 'ausbildung_als_fachmann_fuer_systemgastronomie': ['Systemgastronomie',
                                                    'Schnellrestaurant',
                                                    'Restaurantkette',
                                                    'Autobahnraststätte'],
 'ausbildung_als_fachmann_fuer_restaurants_und_veranstaltungsgastronomie': ['Restaurant',
                                                                            'Tagungshotel',
                                                                            'Veranstaltungshaus',
                                                                            'Cateringunternehmen'],
 'ausbildung_als_hotelfachmann': ['Hotel', 'Tagungshotel', 'Wellnesshotel', 'Resort'],
 'ausbildung_als_fachkraft_fuer_lagerlogistik': ['Logistikzentrum',
                                                 'Spedition',
                                                 'Großhandel',
                                                 'Fulfillment-Dienstleister'],
 'ausbildung_als_fachlagerist': ['Logistikzentrum', 'Spedition', 'Großhandel', 'Versandhandel'],
 'ausbildung_als_kaufmann_fuer_spedition_und_logistikdienstleistung': ['Spedition',
                                                                       'Transportunternehmen',
                                                                       'Logistikdienstleister',
                                                                       'Paketdienst'],
 'ausbildung_als_berufskraftfahrer': ['Spedition',
                                      'Gütertransportunternehmen',
                                      'Busunternehmen',
                                      'Entsorgungsunternehmen'],
 'ausbildung_als_fachkraft_im_fahrbetrieb': ['Verkehrsbetriebe',
                                             'Busunternehmen',
                                             'Nahverkehrsunternehmen',
                                             'Stadtwerke'],
 'ausbildung_als_kraftfahrzeugmechatroniker': ['Autohaus',
                                               'Kfz-Werkstatt',
                                               'Nutzfahrzeugwerkstatt',
                                               'Autowerkstatt'],
 'ausbildung_als_land_und_baumaschinenmechatroniker': ['Landmaschinenhändler',
                                                       'Landmaschinenwerkstatt',
                                                       'Baumaschinenhändler',
                                                       'Baumaschinenwerkstatt'],
 'ausbildung_als_mechatroniker': ['Maschinenbauunternehmen',
                                  'Automatisierungsunternehmen',
                                  'Anlagenbauunternehmen',
                                  'Industrieunternehmen'],
 'ausbildung_als_mechatroniker_fuer_kaeltetechnik': ['Kälteanlagenbauer',
                                                     'Klimatechnikbetrieb',
                                                     'Kältetechnikbetrieb',
                                                     'Wärmepumpeninstallateur'],
 'ausbildung_als_elektroniker': ['Elektroinstallationsbetrieb',
                                 'Elektrotechnikbetrieb',
                                 'Elektroanlagenbauer',
                                 'Schaltanlagenbauer'],
 'ausbildung_als_elektroniker_fuer_automatisierungstechnik': ['Automatisierungsunternehmen',
                                                              'Steuerungstechnik',
                                                              'Schaltanlagenbauer',
                                                              'Robotikunternehmen'],
 'ausbildung_als_elektroniker_fuer_geraete_und_systeme': ['Elektronikhersteller',
                                                          'Elektronikfertigung',
                                                          'Medizintechnikhersteller',
                                                          'Messtechnikhersteller'],
 'ausbildung_als_industriemechaniker': ['Maschinenbauunternehmen',
                                        'Anlagenbauunternehmen',
                                        'Metallverarbeitungsbetrieb',
                                        'Werkzeugbau'],
 'ausbildung_als_zerspanungsmechaniker': ['CNC-Dreherei',
                                          'CNC-Fräserei',
                                          'Zerspanungsbetrieb',
                                          'Werkzeugbau'],
 'ausbildung_als_maschinen_und_anlagenfuehrer': ['Produktionsunternehmen',
                                                 'Kunststoffverarbeitungsbetrieb',
                                                 'Verpackungshersteller',
                                                 'Lebensmittelhersteller'],
 'ausbildung_als_verkaeufer': ['Supermarkt',
                               'Einzelhandel',
                               'Bekleidungsgeschäft',
                               'Baumarkt',
                               'Elektronikfachmarkt'],
 'ausbildung_als_kaufmann_im_einzelhandel': ['Kaufhaus',
                                             'Supermarkt',
                                             'Baumarkt',
                                             'Sportgeschäft',
                                             'Möbelhaus'],
 'ausbildung_als_fachverkaeufer_im_lebensmittelhandwerk_fleischerei': ['Fleischerei',
                                                                       'Metzgerei',
                                                                       'Landschlachterei',
                                                                       'Feinkostgeschäft'],
 'ausbildung_als_industriekaufmann': ['Industrieunternehmen',
                                      'Maschinenbauunternehmen',
                                      'Metallverarbeitungsbetrieb',
                                      'Produktionsunternehmen'],
 'ausbildung_als_kaufmann_fuer_bueromanagement': ['Steuerberatungskanzlei',
                                                  'Rechtsanwaltskanzlei',
                                                  'Hausverwaltung',
                                                  'Handwerksbetrieb'],
 'ausbildung_als_maurer': ['Bauunternehmen', 'Maurerbetrieb', 'Hochbauunternehmen', 'Baugeschäft'],
 'ausbildung_als_dachdecker': ['Dachdeckerei',
                               'Dachdeckerbetrieb',
                               'Bedachungsunternehmen',
                               'Dachbauunternehmen'],
 'ausbildung_als_bautechnischer_konstrukteur': ['Architekturbüro',
                                                'Ingenieurbüro für Bauwesen',
                                                'Tragwerksplanung',
                                                'Bauunternehmen'],
 'ausbildung_als_hochbaufacharbeiter': ['Hochbauunternehmen',
                                        'Bauunternehmen',
                                        'Betonbauunternehmen',
                                        'Maurerbetrieb'],
 'ausbildung_als_metallbauer_fuer_konstruktionstechnik': ['Metallbauunternehmen',
                                                          'Stahlbauunternehmen',
                                                          'Schlosserei',
                                                          'Metallbaubetrieb'],
 'ausbildung_als_baecker': ['Bäckerei', 'Handwerksbäckerei', 'Großbäckerei', 'Backwarenhersteller'],
 'ausbildung_als_konditor': ['Konditorei', 'Confiserie', 'Patisserie', 'Konditorei-Café'],
 'ausbildung_als_medizinischer_technologe_fuer_laboratoriumsanalytik': ['Medizinisches Labor',
                                                                        'Krankenhauslabor',
                                                                        'Laboratoriumsmedizin',
                                                                        'Universitätsklinikum'],
 'ausbildung_als_chemielaborant': ['Chemielabor',
                                   'Chemieunternehmen',
                                   'Pharmaunternehmen',
                                   'Analytiklabor'],
 'ausbildung_als_biologielaborant': ['Biotechnologieunternehmen',
                                     'Forschungslabor',
                                     'Pharmaunternehmen',
                                     'Biologisches Labor'],
 'ausbildung_als_gaertner': ['Gärtnerei',
                             'Garten- und Landschaftsbaubetrieb',
                             'Baumschule',
                             'Staudengärtnerei'],
 'ausbildung_als_erzieher': ['Kindertagesstätte',
                             'Kindergarten',
                             'Kinderhort',
                             'Jugendhilfeeinrichtung'],
 'ausbildung_als_medientechnologe_druck': ['Druckerei',
                                           'Offsetdruckerei',
                                           'Digitaldruckerei',
                                           'Verpackungsdruckerei'],
 'ausbildung_als_anlagenmechaniker_fuer_sanitaer_heizungs_und_klimatechnik': ['Sanitärbetrieb',
                                                                              'Heizungsbauunternehmen',
                                                                              'SHK-Betrieb',
                                                                              'Klimatechnikbetrieb']}


def get_profession_search_terms(
    profession: str,
    custom_categories: Optional[Union[List[str], str]] = None,
) -> List[str]:
    """
    Resolve optimized German Google Maps search terms for a profession or any
    of the 48 canonical Ausbildungen, honoring explicit custom categories first.
    """
    terms: List[str] = []
    if custom_categories is not None and custom_categories != "":
        if isinstance(custom_categories, str):
            if custom_categories.strip().startswith("["):
                parsed = json.loads(custom_categories)
                if not isinstance(parsed, list) or any(not isinstance(c, str) for c in parsed):
                    raise ValueError("Custom categories must be a list of strings")
                raw_items = [c.strip() for c in parsed if c.strip()]
            else:
                raw_items = [c.strip() for c in custom_categories.split(",") if c.strip()]
        else:
            raw_items = [str(c).strip() for c in custom_categories if str(c).strip()]
        for item in raw_items:
            item = re.sub(r"\s+", " ", item).strip()
            if item and item.casefold() not in {term.casefold() for term in terms}:
                terms.append(item)
        return terms

    catalog_entry = resolve_maps_profession(profession)
    if catalog_entry:
        mapped = PROFESSION_GMAPS_QUERIES.get(catalog_entry["id"], [])
        if mapped:
            return list(mapped)

    # Fallback to ProfessionIntelligence classification search_terms
    try:
        from services.profession_intelligence import profession_intelligence

        info = profession_intelligence.classify_profession(profession)
        for cat in info.get("employer_categories", []) or []:
            sterm = str(cat.get("search_term") or cat.get("category") or "").strip()
            if is_specific_employer_term(sterm, profession) and sterm not in terms:
                terms.append(sterm)
        if terms:
            return terms
    except Exception as exc:
        logger.debug("Profession intelligence fallback failed for %r: %s", profession, exc)

    return []


def build_german_queries(
    profession: str,
    location: str = "",
    *,
    custom_categories: Optional[Union[List[str], str]] = None,
    cities: Optional[List[str]] = None,
    max_terms: Optional[int] = None,
    max_cities: int = 6,
) -> List[Dict[str, str]]:
    """
    Generate deduplicated German Google Maps search queries pairing optimized
    employer search terms with German cities / regions.
    """
    terms = get_profession_search_terms(profession, custom_categories=custom_categories)
    selected_terms = terms if max_terms is None else terms[:max(1, int(max_terms))]

    target_cities: List[str] = []
    if cities:
        for c in cities:
            clean_c = str(c or "").strip()
            if clean_c and clean_c not in target_cities:
                target_cities.append(clean_c)
    else:
        loc_clean = str(location or "").strip()
        try:
            from services.geographic_batching import geographic_batching

            if loc_clean and not geographic_batching.is_nationwide_query(loc_clean):
                geo = geographic_batching.resolve_targets(loc_clean, max_hubs=max_cities)
                for hub in geo.get("target_hubs") or []:
                    if hub and hub not in target_cities:
                        target_cities.append(hub)
                if not target_cities:
                    target_cities.append(loc_clean)
            else:
                plan = geographic_batching.get_nationwide_coverage_plan(location="")
                for reg in plan.get("regions", []) or []:
                    for hub in (reg.get("major_cities") or reg.get("target_cities") or [])[:1]:
                        if hub and hub not in target_cities:
                            target_cities.append(hub)
        except Exception as exc:
            logger.debug("Geographic city resolution fallback: %s", exc)
            target_cities = [loc_clean] if loc_clean else ["Berlin", "Hamburg", "München", "Köln"]

    selected_cities = (target_cities or ["Berlin"])[:max(1, int(max_cities or 1))]

    queries: List[Dict[str, str]] = []
    seen_q: Set[str] = set()
    for city in selected_cities:
        for term in selected_terms:
            q_str = f"{term} {city}".strip()
            q_key = q_str.lower()
            if q_key in seen_q:
                continue
            seen_q.add(q_key)
            queries.append(
                {
                    "query": q_str,
                    "term": term,
                    "city": city,
                    "profession": str(profession or "").strip(),
                }
            )
    return queries


def build_discovery_queries(profession, location="", custom_categories=None):
    """The full preview uses the same city/region expansion as scraper execution."""
    from services.geographic_batching import geographic_batching
    geo = geographic_batching.get_nationwide_coverage_plan(location=location)
    terms = get_profession_search_terms(profession, custom_categories=custom_categories)
    if not geographic_batching.is_nationwide_query(location):
        return build_german_queries(profession, location, custom_categories=terms, cities=[location], max_cities=1)
    queries = []
    for region in geo.get("regions", []):
        cities = region.get("target_cities") or region.get("major_cities") or [region["name"]]
        queries.extend(build_german_queries(profession, region["name"], custom_categories=terms,
                                            cities=list(cities)[:3], max_cities=3))
    return queries


# ---------------------------------------------------------------------------
# Email Sanitization & Record Normalization
# ---------------------------------------------------------------------------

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


def sanitize_and_prioritize_emails(raw_emails: Any) -> List[str]:
    """Normalize, validate, deduplicate, and rank recruitment emails first."""
    candidates: List[str] = []
    if isinstance(raw_emails, list):
        candidates.extend(str(e or "") for e in raw_emails)
    elif isinstance(raw_emails, str):
        raw_str = raw_emails.strip()
        if raw_str.startswith("[") and raw_str.endswith("]"):
            try:
                loaded = json.loads(raw_str)
                if isinstance(loaded, list):
                    candidates.extend(str(e or "") for e in loaded)
            except Exception:
                candidates.extend(EMAIL_REGEX.findall(raw_str))
        else:
            candidates.extend(EMAIL_REGEX.findall(raw_str))

    valid: List[str] = []
    seen: Set[str] = set()
    for cand in candidates:
        clean = str(cand or "").strip().strip(".,;:\"'<>()[]").lower()
        if clean and clean not in seen and _is_valid_business_email(clean):
            seen.add(clean)
            valid.append(clean)

    def _priority(email: str) -> Tuple[int, int, str]:
        local = email.split("@", 1)[0]
        for idx, token in enumerate(PRIORITY_EMAIL_TOKENS):
            if token.rstrip("@") in local:
                return (0, idx, email)
        if local.startswith(("info", "kontakt", "contact", "office")):
            return (1, 0, email)
        return (2, 0, email)

    valid.sort(key=_priority)
    return valid


def _parse_address_parts(raw: Dict[str, Any], default_city: str = "") -> Tuple[str, str, str, str]:
    """Extract (full_address, street, postal_code, city) from gosom JSON or CSV fields."""
    full_addr = str(raw.get("address") or raw.get("location") or "").strip()
    street = str(raw.get("street") or "").strip()
    postal_code = str(raw.get("postal_code") or raw.get("postcode") or "").strip()
    city = str(raw.get("city") or "").strip()

    comp = raw.get("complete_address")
    if isinstance(comp, str) and comp.strip().startswith("{"):
        try:
            comp = json.loads(comp)
        except Exception:
            comp = None
    if isinstance(comp, dict):
        street = street or str(comp.get("street") or "").strip()
        postal_code = postal_code or str(comp.get("postal_code") or "").strip()
        city = city or str(comp.get("city") or "").strip()
        if not full_addr:
            parts = [p for p in [street, f"{postal_code} {city}".strip()] if p]
            full_addr = ", ".join(parts)

    if not city and full_addr:
        m = re.search(r"\b(\d{5})\s+([A-Za-zÄÖÜäöüß\-\s/]+?)(?:,|Deutschland|$)", full_addr)
        if m:
            postal_code = postal_code or m.group(1)
            city = m.group(2).split("-Bezirk")[0].strip()

    if not city:
        city = str(default_city or "").strip()

    return full_addr or city or "Deutschland", street, postal_code, city


def parse_gosom_record(
    raw: Dict[str, Any],
    default_city: str = "",
    search_query: str = "",
    profession_context: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Normalize a raw JSON or CSV record emitted by `gosom/google-maps-scraper`
    into JobScout's standard employer dictionary schema.
    """
    if not isinstance(raw, dict):
        return None

    name = str(raw.get("title") or raw.get("name") or raw.get("company") or "").strip()
    if not name:
        return None

    website = str(raw.get("web_site") or raw.get("website") or raw.get("url") or "").strip()
    if website and not website.startswith(("http://", "https://")):
        website = f"https://{website}"

    phone = str(raw.get("phone") or "").strip()
    emails = sanitize_and_prioritize_emails(raw.get("emails") or raw.get("email"))
    primary_email = emails[0] if emails else ""

    address, street, postal_code, city = _parse_address_parts(raw, default_city=default_city)

    categories_raw = raw.get("categories")
    if isinstance(categories_raw, str):
        try:
            categories_raw = json.loads(categories_raw) if categories_raw.strip().startswith("[") else [categories_raw]
        except Exception:
            categories_raw = [c.strip() for c in categories_raw.split(",") if c.strip()]
    elif not isinstance(categories_raw, list):
        categories_raw = []

    primary_cat = str(raw.get("category") or (categories_raw[0] if categories_raw else "") or "Google Maps Betrieb").strip()
    maps_url = str(raw.get("link") or raw.get("maps_url") or "").strip()
    place_id = str(raw.get("place_id") or "").strip()
    cid = str(raw.get("cid") or "").strip()

    lat = raw.get("latitude") if raw.get("latitude") not in (None, "") else raw.get("lat")
    lon = (
        raw.get("longitude")
        if raw.get("longitude") not in (None, "")
        else raw.get("longtitude")
        if raw.get("longtitude") not in (None, "")
        else raw.get("lon")
    )

    rating = raw.get("review_rating") if raw.get("review_rating") not in (None, "") else raw.get("rating", "")
    reviews_count = raw.get("review_count") if raw.get("review_count") not in (None, "") else raw.get("reviews_count", 0)

    display_title = f"Potenzieller Ausbildungsbetrieb: {name}"
    if profession_context:
        display_title = f"Potenzieller Ausbildungsbetrieb ({profession_context}): {name}"

    return {
        "name": name,
        "company": name,
        "title": display_title,
        "category": primary_cat,
        "categories": categories_raw or ([primary_cat] if primary_cat else []),
        "employer_category": primary_cat,
        "address": address,
        "location": address,
        "street": street,
        "postal_code": postal_code,
        "city": city,
        "phone": phone,
        "website": website,
        "employer_website": website,
        "apply_url": website or maps_url,
        "job_listing_url": maps_url,
        "maps_url": maps_url,
        "email": primary_email,
        "emails": emails,
        "email_extracted": bool(primary_email),
        "application_method": "Email" if primary_email else "None",
        "bewerbung_art": "E-Mail" if primary_email else ("Website" if website else "Telefon"),
        "rating": rating,
        "reviews_count": reviews_count,
        "lat": lat,
        "lon": lon,
        "place_id": place_id,
        "cid": cid,
        "source": "Google Maps",
        "discovery_engine": "gosom/google-maps-scraper",
        "search_query": search_query or str(raw.get("input_id") or ""),
        "opportunity_type": "POTENTIAL_EMPLOYER",
        "is_verified_vacancy": False,
        "is_potential_employer": True,
        "scraped_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def parse_results_file(
    file_path: Path,
    *,
    default_city: str = "",
    profession_context: str = "",
    output_format: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse JSONL, JSON array, or CSV result file written by gosom/google-maps-scraper."""
    path = Path(file_path)
    if not path.exists() or path.stat().st_size == 0:
        return []

    fmt = (output_format or ("json" if path.suffix.lower() == ".json" else "csv")).lower().strip()
    records: List[Dict[str, Any]] = []

    if fmt == "json":
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                loaded = json.loads(text)
                if isinstance(loaded, list):
                    for item in loaded:
                        rec = parse_gosom_record(item, default_city=default_city, profession_context=profession_context)
                        if rec:
                            records.append(rec)
                    return records
            except json.JSONDecodeError:
                pass
        for line in text.splitlines():
            line_clean = line.strip()
            if not line_clean:
                continue
            try:
                item = json.loads(line_clean)
            except json.JSONDecodeError:
                continue
            rec = parse_gosom_record(item, default_city=default_city, profession_context=profession_context)
            if rec:
                records.append(rec)
        return records

    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rec = parse_gosom_record(dict(row), default_city=default_city, profession_context=profession_context)
            if rec:
                records.append(rec)
    return records


def _dedup_key(biz: Dict[str, Any]) -> Tuple[str, str]:
    pid = str(biz.get("place_id") or biz.get("cid") or "").strip()
    if pid:
        return ("id", pid.lower())
    name = str(biz.get("name") or "").strip().lower()
    loc = str(biz.get("website") or biz.get("address") or biz.get("city") or "").strip().lower()
    return ("name_loc", f"{name}|{loc}")


# ---------------------------------------------------------------------------
# Subprocess Wrapper Class
# ---------------------------------------------------------------------------

class GosomMapsScraper:
    """
    Process manager & query adapter for `gosom/google-maps-scraper`.
    Supports real-time logs, incremental result streaming, cancellation,
    checkpoint resume, CSV/JSON export, and configurable concurrency.
    """

    def __init__(
        self,
        binary_path: Optional[Union[str, Path]] = None,
        concurrency: Optional[int] = None,
        depth: int = 1,
        runs_dir: Optional[Path] = None,
    ):
        self.binary_path = Path(binary_path).expanduser().resolve() if binary_path else get_binary_path()
        self.concurrency = clamp_concurrency(concurrency if concurrency is not None else get_default_concurrency())
        self.depth = clamp_depth(depth)
        self.runs_dir = Path(runs_dir) if runs_dir else DEFAULT_RUNS_DIR
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._proc_lock = threading.Lock()
        self._active_proc: Optional[subprocess.Popen] = None
        self._cancelled = False
        self.stats: Dict[str, int] = {
            "queries_total": 0,
            "queries_completed": 0,
            "businesses_found": 0,
            "emails_found": 0,
            "errors": 0,
        }

    @classmethod
    def get_binary_status(cls, force_refresh: bool = False) -> Dict[str, Any]:
        """Verify binary presence and supported CLI flags."""
        bin_path = get_binary_path()
        exists = bin_path.exists() and bin_path.is_file()
        size_bytes = bin_path.stat().st_size if exists else 0

        with _BINARY_HELP_LOCK:
            if not force_refresh and _BINARY_HELP_CACHE.get("binary_path") == str(bin_path):
                cached = dict(_BINARY_HELP_CACHE)
                cached["available"] = exists and size_bytes > 0
                cached["size_mb"] = round(size_bytes / (1024 * 1024), 2) if exists else 0.0
                return cached

        supported_flags: List[str] = []
        version_text = ""
        if exists and size_bytes > 0:
            try:
                help_proc = subprocess.run(
                    [str(bin_path), "-h"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    encoding="utf-8",
                    errors="replace",
                )
                combined = f"{help_proc.stdout}\n{help_proc.stderr}"
                supported_flags = sorted(set(re.findall(r"^\s*(-[a-zA-Z0-9\-]+)\b", combined, flags=re.M)))
            except Exception as exc:
                logger.debug("Could not inspect binary -h output: %s", exc)
            try:
                ver_proc = subprocess.run(
                    [str(bin_path), "-version"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    encoding="utf-8",
                    errors="replace",
                )
                version_text = (ver_proc.stdout or ver_proc.stderr or "").strip().splitlines()[-1] if (ver_proc.stdout or ver_proc.stderr) else ""
            except Exception:
                version_text = ""

        payload = {
            "available": exists and size_bytes > 0,
            "engine": "gosom/google-maps-scraper",
            "binary_path": str(bin_path),
            "size_mb": round(size_bytes / (1024 * 1024), 2) if exists else 0.0,
            "version": version_text,
            "supported_flags": supported_flags,
            "default_concurrency": get_default_concurrency(),
            "min_concurrency": MIN_CONCURRENCY,
            "max_concurrency": MAX_CONCURRENCY,
            "catalog_professions_count": len(AUSBILDUNG_CATALOG),
        }
        with _BINARY_HELP_LOCK:
            _BINARY_HELP_CACHE.clear()
            _BINARY_HELP_CACHE.update(payload)
        return dict(payload)

    @staticmethod
    def build_cli_args(
        *,
        binary_path: Union[str, Path],
        input_path: Path,
        results_path: Path,
        concurrency: int = 2,
        depth: int = 1,
        extract_emails: bool = True,
        output_format: str = "json",
        lang: str = "de",
        exit_on_inactivity: str = "2m",
        proxies: Optional[Union[str, List[str]]] = None,
        resume: bool = False,
        fast_mode: bool = False,
    ) -> List[str]:
        """Construct deterministic CLI arguments for google-maps-scraper.exe."""
        args = [
            str(binary_path),
            "-input",
            str(input_path),
            "-results",
            str(results_path),
            "-c",
            str(clamp_concurrency(concurrency)),
            "-depth",
            str(clamp_depth(depth)),
            "-lang",
            str(lang or "de").strip() or "de",
        ]
        if str(output_format or "json").strip().lower() == "json":
            args.append("-json")
        if extract_emails:
            args.append("-email")
        if exit_on_inactivity:
            args.extend(["-exit-on-inactivity", str(exit_on_inactivity)])
        if resume:
            args.append("-resume")
        if fast_mode:
            args.append("-fast-mode")
        if proxies:
            proxy_str = ",".join(str(p).strip() for p in proxies if str(p).strip()) if isinstance(proxies, list) else str(proxies).strip()
            if proxy_str:
                args.extend(["-proxies", proxy_str])
        return args

    @staticmethod
    def terminate_process(proc: Optional[subprocess.Popen]) -> None:
        """Cleanly terminate the spawned scraper subprocess tree without affecting unrelated browsers."""
        if not proc:
            return
        try:
            if proc.poll() is not None:
                return
            if platform.system().lower() == "windows":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=10,
                )
            else:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        except Exception as exc:
            logger.debug("Subprocess termination warning (pid=%s): %s", getattr(proc, "pid", None), exc)

    def cancel(self) -> None:
        """Signal cancellation and immediately terminate any running scraper process."""
        self._cancelled = True
        with self._proc_lock:
            proc = self._active_proc
        if proc is not None:
            self.terminate_process(proc)

    def run_queries(
        self,
        queries: List[Union[str, Dict[str, Any]]],
        *,
        concurrency: Optional[int] = None,
        depth: Optional[int] = None,
        extract_emails: bool = True,
        output_format: str = "json",
        lang: str = "de",
        proxies: Optional[Union[str, List[str]]] = None,
        exit_on_inactivity: str = "2m",
        max_results: Optional[int] = None,
        timeout_seconds: Optional[int] = None,
        inactivity_timeout_seconds: Optional[int] = None,
        stop_check: Optional[Callable[[], bool]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_business: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        work_dir: Optional[Path] = None,
        completed_queries: Optional[Iterable[str]] = None,
        resume: bool = False,
        default_city: str = "",
        profession_context: str = "",
    ) -> Dict[str, Any]:
        """
        Execute one or more German Google Maps search queries via `google-maps-scraper.exe`,
        streaming discovered companies and emails in real time.
        """
        self._cancelled = False
        if not self.binary_path.exists():
            raise FileNotFoundError(
                f"Google Maps Scraper executable not found at {self.binary_path}. "
                "Please place google-maps-scraper.exe in tools/gmaps-scraper/."
            )

        completed_set = {str(q).strip() for q in (completed_queries or []) if str(q).strip()}
        normalized_queries: List[Dict[str, str]] = []
        for item in queries or []:
            if isinstance(item, dict):
                q_str = str(item.get("query") or "").strip()
                c_str = str(item.get("city") or default_city or "").strip()
            else:
                q_str = str(item or "").strip()
                c_str = str(default_city or "").strip()
            if q_str and q_str not in completed_set:
                normalized_queries.append({"query": q_str, "city": c_str})

        fmt = "json" if str(output_format or "json").lower().strip() == "json" else "csv"
        run_dir = Path(work_dir) if work_dir else (self.runs_dir / f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}")
        run_dir.mkdir(parents=True, exist_ok=True)
        input_path = run_dir / "queries.txt"
        results_path = run_dir / ("results.json" if fmt == "json" else "results.csv")

        # Load any pre-existing records on resume before launching subprocess
        businesses: List[Dict[str, Any]] = []
        seen_keys: Set[Tuple[str, str]] = set()
        if resume and results_path.exists():
            for existing in parse_results_file(
                results_path,
                default_city=default_city,
                profession_context=profession_context,
                output_format=fmt,
            ):
                k = _dedup_key(existing)
                if k not in seen_keys:
                    seen_keys.add(k)
                    businesses.append(existing)

        if not normalized_queries:
            return {
                "businesses": businesses,
                "completed_queries": sorted(completed_set),
                "cancelled": False,
                "error": "",
                "raw_output_path": str(results_path),
                "run_dir": str(run_dir),
                "stats": {
                    "queries_submitted": 0,
                    "businesses_found": len(businesses),
                    "emails_found": sum(1 for b in businesses if b.get("email")),
                },
            }

        input_path.write_text("\n".join(q["query"] for q in normalized_queries) + "\n", encoding="utf-8")

        effective_concurrency = clamp_concurrency(concurrency if concurrency is not None else self.concurrency)
        effective_depth = clamp_depth(depth if depth is not None else self.depth)

        cmd = self.build_cli_args(
            binary_path=self.binary_path,
            input_path=input_path,
            results_path=results_path,
            concurrency=effective_concurrency,
            depth=effective_depth,
            extract_emails=extract_emails,
            output_format=fmt,
            lang=lang,
            exit_on_inactivity=exit_on_inactivity,
            proxies=proxies,
            resume=resume and results_path.exists(),
        )

        self.stats["queries_total"] += len(normalized_queries)
        if on_log:
            try:
                on_log(
                    "info",
                    f"Google Maps Scraper: starting {len(normalized_queries)} queries (concurrency={effective_concurrency}, depth={effective_depth})",
                )
            except Exception:
                pass

        # Create subprocess cleanly (no interactive window on Windows)
        creationflags = 0
        if platform.system().lower() == "windows":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(run_dir),
            creationflags=creationflags,
        )
        with self._proc_lock:
            self._active_proc = proc

        def emit_scraper_progress(stage, businesses_found=0, emails_found=0):
            if on_progress:
                try:
                    on_progress({"stage": stage, "queries": [q["query"] for q in normalized_queries],
                                 "queries_total": len(normalized_queries),
                                 "businesses_found": businesses_found, "emails_found": emails_found})
                except Exception:
                    logger.debug("Maps progress callback failed", exc_info=True)

        emit_scraper_progress("submitted")

        log_errors: List[str] = []
        last_activity_ts = [time.time()]

        def _touch_activity() -> None:
            last_activity_ts[0] = time.time()

        def _drain_logs() -> None:
            if not proc.stdout:
                return
            for raw_line in iter(proc.stdout.readline, ""):
                _touch_activity()
                line = raw_line.strip()
                if not line:
                    continue
                lvl = "info"
                msg = line
                if line.startswith("{") and line.endswith("}"):
                    try:
                        parsed_log = json.loads(line)
                        lvl = str(parsed_log.get("level") or "info").lower()
                        msg_core = str(parsed_log.get("message") or "").strip()
                        url_part = parsed_log.get("url") or ""
                        if "places found" in msg_core:
                            msg = f"Google Maps: {msg_core}"
                        elif msg_core == "Processing email job" and url_part:
                            msg = f"Extracting emails from {url_part}"
                        elif msg_core == "job finished" and "error" in lvl:
                            msg = f"Scrape warning: {parsed_log.get('error') or line}"
                        elif msg_core:
                            msg = f"Google Maps: {msg_core}"
                        else:
                            msg = ""
                    except Exception:
                        msg = line
                elif "Downloading browsers" in line or "Downloaded browsers" in line:
                    msg = line
                elif line.startswith(("╔", "║", "╚")):
                    msg = ""

                if lvl in ("error", "fatal", "panic"):
                    log_errors.append(msg or line)
                    self.stats["errors"] += 1

                if msg and on_log:
                    try:
                        on_log(lvl, msg)
                    except Exception:
                        pass

        log_thread = threading.Thread(target=_drain_logs, daemon=True, name="gosom-log-reader")
        log_thread.start()

        start_ts = time.time()
        cancelled = False
        error_msg = ""
        last_parse_size = -1

        def _ingest_incremental() -> None:
            nonlocal last_parse_size
            if not results_path.exists():
                return
            try:
                cur_size = results_path.stat().st_size
            except OSError:
                return
            if cur_size == 0 or cur_size == last_parse_size:
                return
            last_parse_size = cur_size
            _touch_activity()
            parsed_rows = parse_results_file(
                results_path,
                default_city=default_city or (normalized_queries[0]["city"] if len(normalized_queries) == 1 else ""),
                profession_context=profession_context,
                output_format=fmt,
            )
            newly_added = []
            for biz in parsed_rows:
                k = _dedup_key(biz)
                if k not in seen_keys:
                    seen_keys.add(k)
                    businesses.append(biz)
                    newly_added.append(biz)
            if newly_added:
                self.stats["businesses_found"] += len(newly_added)
                self.stats["emails_found"] += sum(1 for b in newly_added if b.get("email"))
                if on_business:
                    for b in newly_added:
                        try:
                            on_business(b)
                        except Exception:
                            pass
                emit_scraper_progress("scraping", len(businesses), sum(1 for b in businesses if b.get("email")))

        try:
            while proc.poll() is None:
                _ingest_incremental()

                if self._cancelled or (stop_check and stop_check()):
                    cancelled = True
                    self.terminate_process(proc)
                    break

                if max_results and len(businesses) >= max_results:
                    if on_log:
                        try:
                            on_log("info", f"Google Maps target limit ({max_results}) reached; stopping scraper.")
                        except Exception:
                            pass
                    self.terminate_process(proc)
                    break

                # Use inactivity timeout rather than a fixed total wall-clock timeout
                eff_inactivity = inactivity_timeout_seconds if inactivity_timeout_seconds is not None else timeout_seconds
                if eff_inactivity is None:
                    eff_inactivity = 180
                if eff_inactivity and (time.time() - last_activity_ts[0]) > eff_inactivity:
                    error_msg = f"Google Maps Scraper inactive for {eff_inactivity}s; stopped safely"
                    self.terminate_process(proc)
                    break

                time.sleep(1.0)
        finally:
            with self._proc_lock:
                self._active_proc = None
            log_thread.join(timeout=2.0)
            _ingest_incremental()

        if max_results and len(businesses) > max_results:
            businesses = businesses[:max_results]

        if proc.returncode not in (0, None) and not cancelled and not error_msg and not businesses:
            error_msg = "; ".join(log_errors[:3]) or f"google-maps-scraper exited with code {proc.returncode}"

        new_completed = sorted(completed_set | ({q["query"] for q in normalized_queries} if not cancelled and not error_msg else set()))
        self.stats["queries_completed"] += len(normalized_queries) if not cancelled else 0
        emit_scraper_progress("cancelled" if cancelled else ("failed" if error_msg else "batch_finished"),
                              len(businesses), sum(1 for b in businesses if b.get("email")))

        return {
            "businesses": businesses,
            "completed_queries": new_completed,
            "cancelled": cancelled,
            "error": error_msg,
            "raw_output_path": str(results_path),
            "run_dir": str(run_dir),
            "stats": {
                "queries_submitted": len(normalized_queries),
                "businesses_found": len(businesses),
                "emails_found": sum(1 for b in businesses if b.get("email")),
                "elapsed_seconds": round(time.time() - start_ts, 2),
            },
        }

    def search_businesses(
        self,
        city: str,
        category: str = "",
        *,
        categories: Optional[List[str]] = None,
        limit: Optional[int] = None,
        concurrency: Optional[int] = None,
        depth: Optional[int] = None,
        extract_emails: bool = True,
        stop_check: Optional[Callable[[], bool]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_business: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        profession_context: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        inactivity_timeout_seconds: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Discover businesses for a German city/location and profession/category list."""
        queries = build_german_queries(
            profession=str(profession_context or category or "Ausbildungsbetrieb"),
            location=city,
            custom_categories=categories if categories is not None else ([category] if category else None),
            cities=[city] if city else None,
            max_terms=None,
            max_cities=1,
        )
        res = self.run_queries(
            queries,
            concurrency=concurrency,
            depth=depth,
            extract_emails=extract_emails,
            max_results=limit,
            stop_check=stop_check,
            on_log=on_log,
            on_business=on_business,
            on_progress=on_progress,
            default_city=city,
            profession_context=str(profession_context or category or ""),
            timeout_seconds=timeout_seconds,
            inactivity_timeout_seconds=inactivity_timeout_seconds,
        )
        return res.get("businesses", [])

    def search_region(
        self,
        region: Dict[str, Any],
        *,
        profession: str,
        categories: Optional[List[str]] = None,
        limit: Optional[int] = None,
        concurrency: Optional[int] = None,
        depth: Optional[int] = None,
        extract_emails: bool = True,
        stop_check: Optional[Callable[[], bool]] = None,
        on_log: Optional[Callable[[str, str], None]] = None,
        on_business: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        completed_queries: Optional[Iterable[str]] = None,
        timeout_seconds: Optional[int] = None,
        inactivity_timeout_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Discover businesses inside a German Bundesland/region plan entry."""
        r_name = str(region.get("name") or region.get("region_id") or "Deutschland").strip()
        target_cities = region.get("target_cities") or region.get("major_cities") or [r_name]
        queries = build_german_queries(
            profession=profession,
            location=r_name,
            custom_categories=categories,
            cities=list(target_cities)[:3],
            max_terms=None,
            max_cities=3,
        )
        return self.run_queries(
            queries,
            concurrency=concurrency,
            depth=depth,
            extract_emails=extract_emails,
            max_results=limit,
            stop_check=stop_check,
            on_log=on_log,
            on_business=on_business,
            on_progress=on_progress,
            completed_queries=completed_queries,
            timeout_seconds=timeout_seconds,
            inactivity_timeout_seconds=inactivity_timeout_seconds,
            default_city=str(target_cities[0] if target_cities else r_name),
            profession_context=profession,
        )

    @staticmethod
    def export_businesses(
        businesses: List[Dict[str, Any]],
        fmt: str = "json",
        output_path: Optional[Union[str, Path]] = None,
    ) -> Path:
        """Export normalized Google Maps employer records to CSV or JSON."""
        fmt_clean = "csv" if str(fmt or "json").lower().strip() == "csv" else "json"
        if output_path:
            out_path = Path(output_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
        else:
            DEFAULT_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = DEFAULT_EXPORT_DIR / f"gmaps_discovery_{ts}.{fmt_clean}"

        if fmt_clean == "json":
            out_path.write_text(json.dumps(businesses or [], ensure_ascii=False, indent=2), encoding="utf-8")
            return out_path

        fieldnames = [
            "name",
            "category",
            "address",
            "postal_code",
            "city",
            "phone",
            "website",
            "email",
            "emails",
            "opportunity_type",
            "is_verified_vacancy",
            "maps_url",
            "rating",
            "reviews_count",
            "lat",
            "lon",
            "source",
        ]
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in businesses or []:
                flat = dict(row)
                if isinstance(flat.get("emails"), list):
                    flat["emails"] = ", ".join(flat["emails"])
                writer.writerow(flat)
        return out_path
