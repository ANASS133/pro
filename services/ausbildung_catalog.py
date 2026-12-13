"""
Canonical Master Catalog of Target Ausbildungen (48 Final Professions).

Provides a single source of truth for the Ausbildungen section:
- Strictly defines the 48 target Ausbildungen cards.
- Maps raw search keywords and export filenames cleanly to a single canonical file per profession.
- Builds enriched card payloads combining disk export metadata with Scraped / Not Scraped Yet status.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple


CATEGORY_LABELS: Dict[str, str] = {
    "pflege": "Pflege & Gesundheit",
    "it": "IT & Digital",
    "gastronomie": "Gastronomie & Hotel",
    "logistik": "Logistik & Transport",
    "technik": "Technik & Industrie",
    "handel_buero": "Handel & Büro",
    "bau_handwerk": "Bau & Handwerk",
    "lebensmittel": "Lebensmittel",
    "labor_natur_medien": "Labor, Natur & Medien",
}

_RAW_CATALOG: List[Tuple[str, str]] = [
    ("Ausbildung als Pflegefachmann", "pflege"),
    ("Ausbildung als Pflegefachassistent", "pflege"),
    ("Ausbildung als Fachinformatiker für Anwendungsentwicklung", "it"),
    ("Ausbildung als Fachinformatiker für Systemintegration", "it"),
    ("Ausbildung als Fachinformatiker für Daten- und Prozessanalyse", "it"),
    ("Ausbildung als Fachinformatiker für Digitale Vernetzung", "it"),
    ("Ausbildung als IT-System-Elektroniker", "it"),
    ("Ausbildung als Kaufmann für Digitalisierungsmanagement", "it"),
    ("Ausbildung als Koch", "gastronomie"),
    ("Ausbildung als Fachkraft Küche", "gastronomie"),
    ("Ausbildung als Fachkraft für Gastronomie", "gastronomie"),
    ("Ausbildung als Fachmann für Systemgastronomie", "gastronomie"),
    ("Ausbildung als Fachmann für Restaurants und Veranstaltungsgastronomie", "gastronomie"),
    ("Ausbildung als Hotelfachmann", "gastronomie"),
    ("Ausbildung als Fachkraft für Lagerlogistik", "logistik"),
    ("Ausbildung als Fachlagerist", "logistik"),
    ("Ausbildung als Kaufmann für Spedition und Logistikdienstleistung", "logistik"),
    ("Ausbildung als Berufskraftfahrer", "logistik"),
    ("Ausbildung als Fachkraft im Fahrbetrieb", "logistik"),
    ("Ausbildung als Kraftfahrzeugmechatroniker", "technik"),
    ("Ausbildung als Land- und Baumaschinenmechatroniker", "technik"),
    ("Ausbildung als Mechatroniker", "technik"),
    ("Ausbildung als Mechatroniker für Kältetechnik", "technik"),
    ("Ausbildung als Elektroniker", "technik"),
    ("Ausbildung als Elektroniker für Automatisierungstechnik", "technik"),
    ("Ausbildung als Elektroniker für Geräte und Systeme", "technik"),
    ("Ausbildung als Industriemechaniker", "technik"),
    ("Ausbildung als Zerspanungsmechaniker", "technik"),
    ("Ausbildung als Maschinen- und Anlagenführer", "technik"),
    ("Ausbildung als Verkäufer", "handel_buero"),
    ("Ausbildung als Kaufmann im Einzelhandel", "handel_buero"),
    ("Ausbildung als Fachverkäufer im Lebensmittelhandwerk – Fleischerei", "lebensmittel"),
    ("Ausbildung als Industriekaufmann", "handel_buero"),
    ("Ausbildung als Kaufmann für Büromanagement", "handel_buero"),
    ("Ausbildung als Maurer", "bau_handwerk"),
    ("Ausbildung als Dachdecker", "bau_handwerk"),
    ("Ausbildung als Bautechnischer Konstrukteur", "bau_handwerk"),
    ("Ausbildung als Hochbaufacharbeiter", "bau_handwerk"),
    ("Ausbildung als Metallbauer für Konstruktionstechnik", "bau_handwerk"),
    ("Ausbildung als Bäcker", "lebensmittel"),
    ("Ausbildung als Konditor", "lebensmittel"),
    ("Ausbildung als Medizinischer Technologe für Laboratoriumsanalytik", "labor_natur_medien"),
    ("Ausbildung als Chemielaborant", "labor_natur_medien"),
    ("Ausbildung als Biologielaborant", "labor_natur_medien"),
    ("Ausbildung als Gärtner", "labor_natur_medien"),
    ("Ausbildung als Erzieher", "labor_natur_medien"),
    ("Ausbildung als Medientechnologe Druck", "labor_natur_medien"),
    ("Ausbildung als Anlagenmechaniker für Sanitär-, Heizungs- und Klimatechnik", "technik"),
]


def _slugify_ascii(text: str) -> str:
    s = str(text or "").strip().lower()
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(src, dst)
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return s or "ausbildung"


def _normalize_match_text(text: str) -> str:
    """Normalizes German titles/filenames for reliable catalog matching."""
    s = str(text or "").strip().lower()
    s = re.sub(r"\.[a-z0-9]+$", "", s)
    s = re.sub(r"^(?:merged_)?\d{8}_\d{6}(?:_\d+)?_", "", s)
    s = re.sub(r"_[a-f0-9]{6,10}$", "", s)
    for src, dst in (
        ("ä", "ae"),
        ("ö", "oe"),
        ("ü", "ue"),
        ("ß", "ss"),
        ("–", " "),
        ("—", " "),
        ("-", " "),
        (",", " "),
        ("_", " "),
        ("/", " "),
    ):
        s = s.replace(src, dst)

    # Gender & inflection normalizations (order matters: longest suffixes first)
    gender_replacements = (
        ("pflegefachfrauen", "pflegefachmann"),
        ("pflegefachfrau", "pflegefachmann"),
        ("kauffrauen", "kaufmann"),
        ("kauffrau", "kaufmann"),
        ("kaufleute", "kaufmann"),
        ("fachfrauen", "fachmann"),
        ("fachfrau", "fachmann"),
        ("verkaeuferinnen", "verkaeufer"),
        ("verkaeuferin", "verkaeufer"),
        ("fachverkaeuferin", "fachverkaeufer"),
        ("koechinnen", "koch"),
        ("koechin", "koch"),
        ("baeckerinnen", "baecker"),
        ("baeckerin", "baecker"),
        ("konditorinnen", "konditor"),
        ("konditorin", "konditor"),
        ("erzieherinnen", "erzieher"),
        ("erzieherin", "erzieher"),
        ("gaertnerinnen", "gaertner"),
        ("gaertnerin", "gaertner"),
        ("laborantinnen", "laborant"),
        ("laborantin", "laborant"),
        ("assistentinnen", "assistent"),
        ("assistentin", "assistent"),
        ("elektronikerin", "elektroniker"),
        ("mechatronikerin", "mechatroniker"),
        ("mechanikerin", "mechaniker"),
        ("fachinformatikerin", "fachinformatiker"),
        ("berufskraftfahrerin", "berufskraftfahrer"),
        ("konstrukteurin", "konstrukteur"),
        ("technologin", "technologe"),
        ("f r ", " fuer "),
        ("fuer ", "fuer "),
    )
    for src, dst in gender_replacements:
        s = s.replace(src, dst)

    s = re.sub(
        r"^(?:ausbildung|stellenangebote?|suchergebnisse)\s+(?:als\s+|zu[mr]?\s+)?",
        "",
        s,
    )
    s = re.sub(r"^(?:ausbildung\s+)+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


AUSBILDUNG_CATALOG: List[Dict[str, Any]] = []
_CATALOG_BY_FILENAME: Dict[str, Dict[str, Any]] = {}
_CATALOG_BY_ID: Dict[str, Dict[str, Any]] = {}
_MATCH_CANDIDATES: List[Tuple[str, Dict[str, Any]]] = []

for idx, (title, cat_key) in enumerate(_RAW_CATALOG, start=1):
    slug = _slugify_ascii(title)
    filename = f"{slug}.xlsx"
    entry: Dict[str, Any] = {
        "order": idx,
        "id": slug,
        "title": title,
        "filename": filename,
        "search_keyword": title,
        "category": cat_key,
        "category_label": CATEGORY_LABELS.get(cat_key, cat_key),
    }
    AUSBILDUNG_CATALOG.append(entry)
    _CATALOG_BY_FILENAME[filename.lower()] = entry
    _CATALOG_BY_ID[slug] = entry
    _MATCH_CANDIDATES.append((_normalize_match_text(title), entry))

# Match longest/most-specific professions first (e.g. Mechatroniker für Kältetechnik before Mechatroniker)
_MATCH_CANDIDATES.sort(key=lambda pair: len(pair[0]), reverse=True)


def get_catalog_entry_by_filename(filename: str) -> Optional[Dict[str, Any]]:
    """Return a copy of the catalog entry matching the canonical filename, if any."""
    clean = str(filename or "").strip().lower()
    entry = _CATALOG_BY_FILENAME.get(clean)
    return dict(entry) if entry else None


def match_catalog_entry(text: str) -> Optional[Dict[str, Any]]:
    """Resolve a profession keyword, domain_name, or export filename to a catalog entry."""
    raw = str(text or "").strip()
    if not raw:
        return None
    by_name = get_catalog_entry_by_filename(raw)
    if by_name:
        return by_name

    norm = _normalize_match_text(raw)
    if not norm:
        return None

    for core_norm, entry in _MATCH_CANDIDATES:
        if norm == core_norm:
            return dict(entry)

    # Secondary substring / token match (longest normalized core first)
    for core_norm, entry in _MATCH_CANDIDATES:
        if len(core_norm) >= 4 and (core_norm in norm or (len(norm) >= 4 and norm in core_norm)):
            norm_tokens = set(norm.split())
            core_tokens = set(core_norm.split())
            # Require exact phrase inside norm, or all tokens of shorter in longer
            if f" {core_norm} " in f" {norm} " or core_tokens == norm_tokens:
                return dict(entry)

    return None


_HEX_SUFFIX_RE = re.compile(r"[0-9a-f]{8}")


def export_profession_key(filename: str) -> Optional[str]:
    """
    Catalog id of the Ausbildung profession an export file belongs to, using an
    exact normalized match only (no substring/fuzzy matching). Used to decide
    which files may be merged together.

    Returns None for direct-employment ("stellen") exports, generic exports such
    as "suchergebnisse", and anything that does not normalize to exactly one
    catalog profession.
    """
    name = str(filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    if not name:
        return None
    entry = _CATALOG_BY_FILENAME.get(name)
    if entry:
        return entry["id"]

    stem = name.rsplit(".", 1)[0] if "." in name else name
    parts = [p for p in re.split(r"[_\s]+", stem) if p]
    if "stellen" in parts:
        return None  # direct-employment exports never belong to an Ausbildung profession
    if parts and parts[0] == "merged":
        parts.pop(0)
    while parts and parts[0].isdigit():  # leading date/time/sequence stamps
        parts.pop(0)
    while parts and (parts[-1].isdigit() or _HEX_SUFFIX_RE.fullmatch(parts[-1])):  # trailing stamps / ids
        parts.pop()
    if not parts:
        return None

    norm = _normalize_match_text(" ".join(parts))
    if not norm:
        return None
    for core_norm, candidate in _MATCH_CANDIDATES:
        if norm == core_norm:
            return candidate["id"]
    return None


def build_catalog_cards(
    existing_exports: List[Dict[str, Any]],
    active_job_lookup: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> List[Dict[str, Any]]:
    """
    Build the strictly fixed list of 48 Ausbildung cards.
    Associates matching exported spreadsheets on disk with each card and sets
    clear `scraped` / `status` metadata.
    """
    exports_by_id: Dict[str, Dict[str, Any]] = {}
    # Files that belong to exactly the same normalized profession; only these
    # may be merged with each other.
    merge_groups: Dict[str, List[str]] = {}
    for item in existing_exports or []:
        if not isinstance(item, dict):
            continue
        pkey = export_profession_key(item.get("filename") or "")
        if pkey and item.get("filename"):
            merge_groups.setdefault(pkey, []).append(str(item["filename"]))
        fname = str(item.get("filename") or "").lower()
        if fname.startswith("stellen_") or "_stellen_" in fname:
            continue  # direct-employment exports never back an Ausbildung card
        matched = (
            get_catalog_entry_by_filename(item.get("filename") or "")
            or match_catalog_entry(item.get("filename") or "")
            or match_catalog_entry(item.get("domain_name") or "")
        )
        if not matched:
            continue
        cid = matched["id"]
        prev = exports_by_id.get(cid)
        # Prefer exact canonical filename over legacy timestamped exports, or larger row count
        is_exact_canonical = str(item.get("filename") or "").lower() == matched["filename"].lower()
        if prev is None:
            exports_by_id[cid] = item
        elif is_exact_canonical and str(prev.get("filename") or "").lower() != matched["filename"].lower():
            exports_by_id[cid] = item
        elif (int(item.get("row_count") or 0)) > (int(prev.get("row_count") or 0)):
            exports_by_id[cid] = item

    cards: List[Dict[str, Any]] = []
    for entry in AUSBILDUNG_CATALOG:
        matched_export = exports_by_id.get(entry["id"])
        active_job = None
        if callable(active_job_lookup):
            active_job = active_job_lookup(entry["filename"])
            if active_job is None and matched_export and matched_export.get("filename"):
                active_job = active_job_lookup(str(matched_export.get("filename")))

        merge_group = sorted(merge_groups.get(entry["id"], []))
        merge_fields = {
            "merge_group": merge_group,
            "merge_available": len(merge_group) >= 2,
        }

        if matched_export:
            row_count = int(matched_export.get("row_count") or 0)
            scraped = row_count > 0
            cards.append({
                "catalog_id": entry["id"],
                "order": entry["order"],
                "filename": matched_export.get("filename") or entry["filename"],
                "domain_name": entry["title"],
                "search_keyword": entry["search_keyword"],
                "category": entry["category"],
                "category_label": entry["category_label"],
                "scraped": scraped,
                "status": "scraped" if scraped else "not_scraped",
                "row_count": row_count,
                "row_count_display": row_count if scraped else "0",
                "size_kb": (matched_export.get("size_kb") or 0.0) if scraped else 0.0,
                "modified_at": (matched_export.get("modified_at") or "") if scraped else "",
                "active_job": active_job,
                **merge_fields,
            })
        else:
            cards.append({
                "catalog_id": entry["id"],
                "order": entry["order"],
                "filename": entry["filename"],
                "domain_name": entry["title"],
                "search_keyword": entry["search_keyword"],
                "category": entry["category"],
                "category_label": entry["category_label"],
                "scraped": False,
                "status": "not_scraped",
                "row_count": 0,
                "row_count_display": "0",
                "size_kb": 0.0,
                "modified_at": "",
                "active_job": active_job,
                "merge_group": [],
                "merge_available": False,
            })

    return cards
