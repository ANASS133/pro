"""Resolve user titles to the 48 Maps professions before broad taxonomy matching."""
import difflib
import re
import unicodedata

from services.ausbildung_catalog import AUSBILDUNG_CATALOG, _normalize_match_text


def normalize_profession_input(value):
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^(?:(?:berufs)?ausbildung|lehre|lehrstelle|umschulung|praktikum|stelle|job)\s+(?:(?:als|zum|zur|für|fuer)\s+)?", "", text, flags=re.I)
    text = re.sub(r"\((?:[mwdxf]\s*[/,]\s*)+[mwdxf]\)|\(all genders\)", "", text, flags=re.I)
    text = re.sub(r"(?:\*|:|/|-)(?:innen|in)\b", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


def profession_key(value):
    text = normalize_profession_input(value)
    text = re.sub(r"\b(Maurer|Dachdecker|Hochbaufacharbeiter|Metallbauer|Fachlagerist|"
                  r"Anlagenmechaniker|Maschinenführer|Anlagenführer)(?:innen|in)\b", r"\1", text, flags=re.I)
    text = re.sub(r"\bMedizinische\b", "Medizinischer", text, flags=re.I)
    text = re.sub(r"\bBautechnische\b", "Bautechnischer", text, flags=re.I)
    # Hyphens and 'für' are optional in widely used occupation spellings.
    return re.sub(r"\b(?:fuer|in)\b", " ", _normalize_match_text(text)).strip().replace("  ", " ")


# Each row belongs to the corresponding canonical catalog entry (1..48).
# Ambiguous bare titles such as 'Fachinformatiker' deliberately stay in the
# broader taxonomy; they must not resolve to an arbitrary specialization.
ALIASES_BY_ORDER = {
    1: ["Pflegefachkraft", "Altenpfleger", "Krankenpfleger", "Gesundheits- und Krankenpfleger", "Krankenschwester"],
    2: ["Pflegeassistent", "Pflegeassistenz", "Pflegefachassistenz", "Pflegehelfer", "Altenpflegehelfer", "Krankenpflegehelfer", "Gesundheits- und Krankenpflegeassistent"],
    3: ["Anwendungsentwickler", "Fachinformatiker Anwendungsentwicklung", "FIAE"],
    4: ["Fachinformatiker Systemintegration", "Systemintegrator", "FISI"],
    5: ["Fachinformatiker Daten und Prozessanalyse", "Fachinformatiker Datenanalyse"],
    6: ["Fachinformatiker Digitale Vernetzung"],
    7: ["IT Systemelektroniker"],
    8: ["Digitalisierungskaufmann", "Informatikkaufmann"],
    9: ["Köchin", "Kochh"],
    10: ["Küchenfachkraft"],
    11: ["Fachkraft Gastronomie"],
    12: ["Systemgastronom", "Fachfrau Systemgastronomie"],
    13: ["Restaurantfachmann", "Restaurantfachfrau", "ReFa"],
    14: ["Hotelfachfrau", "HoFa"],
    15: ["Lagerlogistiker", "Fachkraft Lagerlogistik"],
    16: ["Lagerist"],
    17: ["Speditionskaufmann", "Speditionskauffrau", "Kaufmann Spedition und Logistikdienstleistungen"],
    18: ["LKW Fahrer", "LKW Fahrerin"],
    19: ["Busfahrer", "Busfahrerin"],
    20: ["Kfz Mechatroniker", "Kfz Mechaniker", "Automechaniker", "KFZ Mechatronikerin"],
    21: ["Landmaschinenmechatroniker", "Landmaschinenmechaniker", "Baumaschinenmechatroniker"],
    22: ["Mechatronikerin"],
    23: ["Kältemechatroniker", "Kälteanlagenbauer"],
    24: ["Elektriker", "Elektroinstallateur", "Elektroniker Energie und Gebäudetechnik"],
    25: ["Automatisierungselektroniker"],
    26: ["Elektroniker Geräte und Systeme"],
    27: ["Industriemechanikerin"],
    28: ["Zerspanungsmechanikerin", "CNC Zerspanungsmechaniker"],
    29: ["Maschinenführer", "Anlagenführer", "Maschinen und Anlagenführerin"],
    30: ["Verkauf", "Verkaufskraft", "Verkaufer"],
    31: ["Einzelhandelskaufmann", "Einzelhandelskauffrau"],
    32: ["Fleischereifachverkäufer", "Fleischereifachverkäuferin", "Fachverkäufer Fleischerei"],
    33: ["Industriekauffrau"],
    34: ["Bürokaufmann", "Bürokauffrau", "Kaufmann Büromanagement"],
    35: ["Maurerin"], 36: ["Dachdeckerin"],
    37: ["Bauzeichner", "Bauzeichnerin"], 38: ["Hochbaufacharbeiterin"],
    39: ["Konstruktionsmechaniker Metallbau", "Metallbauer Konstruktionstechnik"],
    40: ["Bäckerin", "Baecker"], 41: ["Konditorin"],
    42: ["MTLA", "MTL", "Medizinisch technischer Laboratoriumsassistent", "Medizinisch technische Laboratoriumsassistentin"],
    43: ["Chemielaborantin"], 44: ["Biologielaborantin"],
    45: ["Gärtnerin", "Gaertner", "Garten Landschaftsbauer"],
    46: ["Erzieherin", "Kindergärtner", "Kindergärtnerin"],
    47: ["Drucker", "Druckerin", "Medientechnologin Druck"],
    48: ["SHK Anlagenmechaniker", "Anlagenmechaniker SHK", "Sanitärinstallateur", "Heizungsbauer", "Gas Wasser Installateur"],
}

_INDEX = {}
for entry in AUSBILDUNG_CATALOG:
    for title in [entry["title"], *ALIASES_BY_ORDER.get(entry["order"], [])]:
        _INDEX[profession_key(title)] = entry


def resolve_maps_profession(value):
    key = profession_key(value)
    if not key:
        return None
    if key in _INDEX:
        return dict(_INDEX[key])
    if len(key) < 6:
        return None
    matches = difflib.get_close_matches(key, _INDEX, n=2, cutoff=0.9)
    if not matches:
        return None
    # Avoid fuzzy guesses between two different specializations with equal fit.
    if len(matches) > 1 and _INDEX[matches[0]]["id"] != _INDEX[matches[1]]["id"]:
        scores = [difflib.SequenceMatcher(None, key, m).ratio() for m in matches]
        if scores[0] - scores[1] < 0.025:
            return None
    return dict(_INDEX[matches[0]])


def is_specific_employer_term(term, profession=""):
    key = profession_key(term)
    if not key or re.search(r"\b(?:fachabteilung|spezialbetrieb)\b", key):
        return False
    if key in {"unternehmen", "firma", "fachbetrieb", "meisterbetrieb", "dienstleister", "service zentrum"}:
        return False
    title = profession_key(profession)
    if title and key.startswith(title + " "):
        suffix = key[len(title):].strip()
        if re.search(r"\b(?:fachbetrieb|meisterbetrieb|firma|dienstleistung|spezialbetrieb)\b", suffix):
            return False
    return True
