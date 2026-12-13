"""Contact quality assessment applied to every exported vacancy record.

One authoritative, idempotent pass that runs at the end of
``normalize_job_opportunity_row`` and therefore before every Excel export.
It never contacts the network; it only judges what extraction already found,
using the provenance fields the extractors record (``email_source_url``,
``email_source_section``, ``contact_person_source``).

Rules (see tests/test_contact_quality_regression.py):

* Emails: kept only when ownership is evidenced (domain matches the employer
  or its verified website, or the address is published in the vacancy itself
  or on a verified employer page). Generic role mailboxes (info@, kontakt@ ...)
  are never "recruitment" without contextual evidence. Every kept or rejected
  address gets ``email_status``, ``email_evidence`` and ``email_source_url``.
* Application links: LinkedIn/auth/signup/login URLs and job-board pages are
  never direct application links. Links are typed as listing, career page,
  external application or verified form.
* Contact persons: navigation menus, company names, legal text and malformed
  strings are rejected. A personal salutation is produced only for a reliable
  person whose gender is stated (Herr/Frau).
* ``arbeitsgeber`` keeps the original employer name; ``anrede`` is a complete
  greeting ("Sehr geehrte Frau Dukic" / "Sehr geehrte Damen und Herren").
* ``vacancy_type`` separates Ausbildung from direct employment.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

EMAIL_RE = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9.-]+\.[a-z]{2,}$")
EMBEDDED_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

RECRUITMENT_LOCAL_PARTS = (
    "bewerbung", "bewerber", "karriere", "career", "jobs", "job", "recruit", "personal",
    "hr", "humanresources", "ausbildung", "azubi", "talent", "stellen", "application",
    "apply", "nachwuchs", "pflegedirektion", "pdl",
)
GENERIC_LOCAL_PARTS = {
    "info", "kontakt", "contact", "office", "mail", "email", "hello", "hallo", "service",
    "post", "poststelle", "zentrale", "verwaltung", "empfang", "webmaster", "presse",
    "marketing", "buchhaltung", "rechnung", "support", "team", "anfrage", "anfragen",
    "kundenservice", "sekretariat", "general", "allgemein", "willkommen",
    "impressum", "imprint", "datenschutz", "privacy", "noreply", "no-reply", "hr-info",
}
FREE_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "web.de", "gmx.de", "gmx.net", "t-online.de", "outlook.com",
    "outlook.de", "hotmail.com", "hotmail.de", "yahoo.com", "yahoo.de", "icloud.com", "aol.com",
    "freenet.de", "posteo.de", "mailbox.org", "live.de", "live.com", "arcor.de",
}
# Job boards / aggregators that are never the employer and never an application form.
JOB_BOARD_DOMAINS = {
    "linkedin.com", "lnkd.in", "indeed.com", "indeed.de", "stepstone.de", "xing.com",
    "jobsintown.de", "glassdoor.de", "glassdoor.com", "kununu.com", "monster.de",
    "arbeitsagentur.de", "ausbildung.de", "azubiyo.de", "aubi-plus.de", "meinestadt.de",
    "stellenanzeigen.de", "jobware.de", "kimeta.de", "jooble.org", "adzuna.de",
    "careerjet.de", "joblift.de", "heyjobs.co", "yourfirm.de", "jobvector.de",
}
AUTH_PATH_RE = re.compile(
    r"(?:^|/)(?:signup|sign-up|signin|sign-in|login|log-in|logon|register|registration|"
    r"registrierung|registrieren|oauth2?|authwall|auth|sso|checkpoint|uas|cold-join|"
    r"session|password|passwort|account/create|konto-erstellen)(?:/|$|\?|-)",
    re.I,
)
AUTH_HOSTS = ("accounts.google.", "login.microsoftonline.", "login.live.", "auth0.com", "okta.com")
CAREER_PATH_RE = re.compile(r"(?:karriere|career|jobs?|stellen|stellenangebote|ausbildung|bewerb)", re.I)

# Words that make a company token non-distinctive for website/email identity.
GENERIC_COMPANY_TOKENS = {
    "hotel", "hotels", "resort", "resorts", "restaurant", "restaurants", "gasthof", "gasthaus", "hostel", "conference",
    "gmbh", "ggmbh", "mbh", "ag", "se", "kg", "co", "ev", "ug", "ohg", "gbr", "kgaa", "holding",
    "gruppe", "group", "katholisch", "katholische", "katholisches", "katholischen", "evangelisch",
    "evangelische", "evangelisches", "christlich", "christliche", "klinik", "kliniken", "klinikum",
    "krankenhaus", "krankenhauses", "pflege", "pflegedienst", "pflegedienste", "ambulant",
    "ambulante", "ambulanter", "senioren", "seniorenpflege", "seniorenresidenz",
    "seniorenresidenzen", "residenz", "residenzen", "haus", "heim", "zentrum", "service",
    "services", "dienste", "dienst", "gesundheit", "gesundheitsdienste", "hamburg", "berlin",
    "muenchen", "koeln", "deutschland", "germany", "stadt", "gut", "der", "die", "das", "und",
    "fuer", "am", "an", "im", "in", "von", "vom", "zu", "zur", "zum", "wir", "denken", "neu",
    "unsere", "unser", "international", "medical", "medizin", "praxis", "station", "stiftung",
    "verein", "verband", "the", "of", "and", "gemeinnuetzige", "gemeinnuetziger", "betreuung",
    "kranken", "und", "sh", "nord", "sued", "west", "ost", "park", "see", "care",
}

NAV_LEGAL_WORDS = {
    "geschichte", "innovationen", "innovation", "leitbild", "pressestelle", "presse",
    "qualitaet", "karriere", "uebersicht", "verwaltungsrat", "aerztin", "aerzte", "arzt",
    "impressum", "datenschutz", "datenschutzerklaerung", "haftungsausschluss", "haftung",
    "disclaimer", "rechtliche", "hinweise", "hinweis", "kontakt", "kontaktformular", "startseite",
    "home", "menue", "menu", "navigation", "aktuelles", "news", "standorte", "standort",
    "leistungen", "ueber", "uns", "jobs", "stellenangebote", "cookie", "cookies", "einstellungen",
    "agb", "barrierefreiheit", "sitemap", "suche", "login", "anmelden", "unternehmen",
    "angebote", "downloads", "helfen", "spenden", "veranstaltungen", "termine", "patienten",
    "besucher", "fachbereiche", "abteilungen", "verantwortlich", "inhalt", "inhalte",
    "urheberrecht", "registergericht", "handelsregister", "ustid", "steuernummer", "vertreten",
    "geschaeftsfuehrer", "geschaeftsfuehrung", "vorstand", "personalabteilung", "bewerbermanagement",
    "gmbh", "ggmbh", "mbh", "ag", "kg", "se", "ev", "co", "ug", "holding", "gruppe", "group",
    "stiftung", "verein", "klinik", "kliniken", "krankenhaus", "pflege", "gesundheitsdienste",
    "dienste", "team", "service", "info", "willkommen", "mehr", "weiterlesen", "zurueck",
}
HONORIFICS = {"herr": "Herr", "herrn": "Herr", "frau": "Frau"}
ACADEMIC_TITLES = {"dr": "Dr.", "dr.": "Dr.", "prof": "Prof.", "prof.": "Prof.", "med": "med.",
                   "med.": "med.", "dipl": "Dipl.", "dipl.": "Dipl.", "ing": "Ing.", "ing.": "Ing."}
NAME_PARTICLES = {"von", "van", "de", "der", "den", "zu", "zur", "vom", "di", "da", "le", "la", "ter"}
NAME_TOKEN_RE = re.compile(r"^[A-ZÄÖÜÀ-Ý][a-zäöüßà-ÿ'’]+(?:-[A-ZÄÖÜÀ-Ý][a-zäöüßà-ÿ'’]+)*$")

GENERIC_SALUTATION = "Sehr geehrte Damen und Herren"

VACANCY_SECTIONS = {"job_detail_page", "listing", "vacancy", "description", "job_posting",
                    "vacancy_text", "selenium_dom_extraction"}
# Section labels for pages the vacancy itself leads to (portal detail page, its redirect
# destination, its application form). Employer fallbacks/caches/crawls are excluded above.
VACANCY_SECTION_MARKERS = ("redirect_destination", "job_detail", "kontaktdaten", "full_page_contact",
                           "jetzt_bewerben", "bewerbungsoptionen", "schnellbewerbung", "same_page_form",
                           "same_tab_redirect", "new_tab", "form_discovery", "fast_http_scoped")
WEBSITE_SECTIONS = ("employer_website", "impressum", "homepage", "website", "crawler")

AUSBILDUNG_TITLE_RE = re.compile(
    r"(?<!abgeschlossene )(?<!abgeschlossener )(?<!abgeschlossenen )(?<!nach der )(?<!nach ihrer )"
    r"(?<!nach deiner )(?<!mit )(?<!ohne )"
    r"\b(?:ausbildung(?:splatz|splätze|splaetze|sstelle|sbetrieb)?\b|azubi|auszubildende|lehrstelle|"
    r"lehrling|duales?\s+studium|dualer?\s+student|berufsausbildung)",
    re.I,
)
AUSBILDUNG_SOURCES = ("azubiyo", "ausbildung.de", "aubi-plus", "ihk")

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _s(value: Any) -> str:
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in {"nan", "none", "null", "n/a", "k. a.", "k.a."} else text


def fold(text: Any) -> str:
    """Lower-case and transliterate German umlauts so 'Schön' matches 'schoen'."""
    t = _s(text).lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("é", "e"), ("è", "e")):
        t = t.replace(a, b)
    return t


def host_of(url: str) -> str:
    try:
        host = urlparse(_s(url)).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def base_domain(host_or_email_domain: str) -> str:
    """Registrable domain (eTLD+1) for the common German/European TLDs."""
    host = _s(host_or_email_domain).lower().strip(".")
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    host = host.removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3 and ".".join(parts[-2:]) in {"co.uk", "com.au", "co.at", "or.at", "gv.at"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _domain_in(host: str, domains: Iterable[str]) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def is_job_board_url(url: str) -> bool:
    return _domain_in(host_of(url), JOB_BOARD_DOMAINS)


def company_tokens(company: str) -> Tuple[List[str], List[str]]:
    """(strong tokens >= 4 chars, weak 3-char tokens), generic words removed."""
    words = re.findall(r"[a-z0-9]+", fold(company))
    strong = [w for w in words if len(w) >= 4 and w not in GENERIC_COMPANY_TOKENS]
    weak = [w for w in words if len(w) == 3 and w not in GENERIC_COMPANY_TOKENS]
    return strong, weak


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text))


LEGAL_FORM_TOKENS = {"gmbh", "ggmbh", "mbh", "ag", "se", "kg", "co", "ev", "ug", "ohg", "gbr", "kgaa"}


def company_full_compact(company: str) -> str:
    """Whole employer name without legal forms, e.g. 'Klinikum München GmbH' -> 'klinikummuenchen'.

    Used when every word is generic, so no single token identifies the employer; the
    complete name still does. Only returned for names long enough to be distinctive.
    """
    words = [w for w in re.findall(r"[a-z0-9]+", fold(company)) if w not in LEGAL_FORM_TOKENS]
    full = "".join(words)
    return full if len(words) >= 2 and len(full) >= 10 else ""


def is_aggregator_company(company: str) -> bool:
    c = fold(company)
    return any(base.split(".")[0] in c.replace(" ", "") for base in JOB_BOARD_DOMAINS
               if len(base.split(".")[0]) >= 6)


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------


def clean_website_url(value: Any) -> Tuple[str, str]:
    """Return (usable http(s) website or "", email recovered from a mailto-style value)."""
    raw = _s(value)
    if not raw:
        return "", ""
    recovered = ""
    if "mailto:" in raw.lower() or ("@" in raw and not raw.lower().startswith(("http://", "https://"))):
        match = EMBEDDED_EMAIL_RE.search(raw)
        recovered = match.group(0).lower() if match else ""
        return "", recovered
    try:
        parsed = urlparse(raw)
    except ValueError:
        return "", ""
    netloc = parsed.netloc
    host = (parsed.hostname or "").lower()
    if (parsed.scheme.lower() not in {"http", "https"} or not host or "." not in host
            or "@" in netloc or " " in raw or host.startswith(("mailto", "tel"))):
        match = EMBEDDED_EMAIL_RE.search(raw)
        return "", match.group(0).lower() if match else ""
    if is_job_board_url(raw):
        return "", ""
    return raw, ""


def auth_or_signup_reason(url: str, allow_employer_login: bool = False) -> str:
    """Non-empty reason when the URL is a login/registration/authentication page.

    Job-board (LinkedIn, Indeed, ...) and SSO authentication pages are always rejected.
    A login page on the employer's own career portal is only accepted when the caller
    says the vacancy genuinely requires a portal login (``allow_employer_login``).
    """
    raw = _s(url)
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return "unparseable URL"
    host = (parsed.hostname or "").lower()
    if any(h in host for h in AUTH_HOSTS):
        return f"authentication host {host}"
    query = parse_qs(parsed.query or "")
    on_job_board = _domain_in(host, JOB_BOARD_DOMAINS)
    if on_job_board and any(k in query for k in ("session_redirect", "authReturnUrl", "returnUrl", "redirect_uri")):
        return f"{base_domain(host)} session redirect (signup/login wall)"
    if AUTH_PATH_RE.search(parsed.path or ""):
        if on_job_board:
            return f"{base_domain(host)} authentication/registration page {parsed.path}"
        if not allow_employer_login:
            return f"login/registration page {parsed.path}"
    return ""


def website_identity(url: str, company: str, record=None) -> Tuple[bool, str]:
    """Does this website belong to the employer? (verified, evidence)."""
    website, _ = clean_website_url(url)
    if not website:
        return False, "no usable employer website"
    host = host_of(website)
    if _domain_in(host, JOB_BOARD_DOMAINS):
        return False, f"{host} is a job board"
    from services.employer_relationships import relationship_evidence
    relationship = relationship_evidence(website, company, record)
    if relationship:
        return True, relationship
    strong, weak = company_tokens(company)
    host_compact = _compact(base_domain(host).rsplit(".", 1)[0]) + _compact(host.split(".")[0])
    first_path = _compact((urlparse(website).path or "/").strip("/").split("/")[0])
    for token in strong:
        if token in host_compact:
            return True, f"domain {base_domain(host)} contains employer name '{token}'"
        if first_path and token in first_path:
            return True, f"site section /{first_path}/ matches employer name '{token}'"
    full = company_full_compact(company)
    if full and full in host_compact:
        return True, f"domain {base_domain(host)} contains the full employer name"
    labels = set(re.split(r"[.\-]", host))
    weak_hits = [t for t in weak if t in labels]
    if weak_hits and len(strong) == 0 and len(weak) == 1:
        return True, f"domain label '{weak_hits[0]}' equals the employer abbreviation"
    if weak_hits:
        return False, f"only the abbreviation '{weak_hits[0]}' matches; not enough to verify {host}"
    return False, f"{base_domain(host)} does not contain the employer name"


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------


def email_local_kind(email: str) -> str:
    local = fold(email.split("@", 1)[0])
    if any(p in local for p in RECRUITMENT_LOCAL_PARTS) and "widerruf" not in local:
        return "recruitment"
    if local in GENERIC_LOCAL_PARTS or re.fullmatch(r"(?:info|kontakt|office|mail)[\w.-]*", local):
        return "generic"
    return "personal"


def _application_context(email: str, description: str) -> str:
    text = _s(description)
    if not text or email not in text.lower():
        return ""
    idx = text.lower().index(email)
    window = text[max(0, idx - 220): idx].lower()
    if re.search(r"bewerb|unterlagen|apply|application|ansprechpartner|richten|senden|schicken|"
                 r"per e-?mail|melde dich|meld dich|kontaktiere|fragen", window):
        return "application instructions next to the address in the vacancy text"
    return ""


def assess_email(record: Dict[str, Any], website: str, website_ok: bool) -> Dict[str, Any]:
    email = fold(record.get("email")).strip(" .,;:<>")
    if not email or not EMAIL_RE.match(email):
        return {"email": "", "status": "", "type": "", "evidence": "", "source_url": "", "rejected": None}

    company = _s(record.get("company") or record.get("firma"))
    listing = _s(record.get("job_listing_url") or record.get("url"))
    section = fold(record.get("email_source_section"))
    source_url = _s(record.get("email_source_url"))
    domain = base_domain(email)
    site_domain = base_domain(host_of(website)) if website else ""
    strong, weak = company_tokens(company)
    domain_compact = _compact(domain.rsplit(".", 1)[0])

    derived = "cache" in section or any(w in section for w in WEBSITE_SECTIONS)
    reached_from_listing = (not derived and "fallback" not in section
                            and any(m in section for m in VACANCY_SECTION_MARKERS))
    from services.vacancy_identity import same_vacancy_url
    same_listing = same_vacancy_url(source_url, listing)
    foreign_listing = is_job_board_url(source_url) and not same_listing
    in_vacancy = not foreign_listing and (section in VACANCY_SECTIONS or reached_from_listing or
                                         (not derived and same_listing))
    on_website = (bool(site_domain) and base_domain(host_of(source_url)) == site_domain if source_url else
                  any(w in section for w in WEBSITE_SECTIONS))
    if not source_url:
        source_url = listing if in_vacancy else (website if on_website else "")

    full_name = company_full_compact(company)
    matches_company = any(t in domain_compact for t in strong) or (
        not strong and bool(weak) and domain_compact in weak) or (
        bool(full_name) and full_name in domain_compact)
    matches_site = bool(site_domain) and domain == site_domain
    free_mail = domain in FREE_MAIL_DOMAINS
    kind = email_local_kind(email)
    description = _s(record.get("description"))
    context = _application_context(email, description)

    ownership = ""
    if matches_site and website_ok:
        ownership = f"domain matches verified employer website {site_domain}"
    elif matches_company:
        ownership = f"domain {domain} contains the employer name"
    elif in_vacancy:
        ownership = "published by the employer in the vacancy"
    elif on_website and website_ok:
        ownership = f"published on the verified employer website {site_domain}"

    reject_reason = ""
    if not ownership:
        if website and not website_ok and (on_website or not section):
            reject_reason = f"found via unverified website {host_of(website)}; {domain} is unrelated to '{company}'"
        elif section and not in_vacancy and not free_mail:
            reject_reason = f"{domain} is unrelated to '{company}' and the source is not the employer's"
    if reject_reason:
        return {"email": "", "status": "rejected", "type": "", "evidence": reject_reason,
                "source_url": source_url,
                "rejected": {"field": "email", "value": email, "reason": reject_reason,
                             "source_url": source_url}}

    impressum_source = ("impressum" in section or "impressum" in source_url.lower()
                        or "imprint" in source_url.lower()
                        or fold(record.get("email_type")) == "impressum")
    if kind == "recruitment":
        etype = "recruitment"
        why = f"recruitment mailbox '{email.split('@')[0]}@'"
    elif in_vacancy and kind == "personal" and not impressum_source:
        etype = "recruitment"
        why = "named contact published in the vacancy"
    elif context:
        etype = "recruitment"
        why = context
    elif impressum_source or (kind == "generic" and not in_vacancy):
        etype = "impressum"
        why = "general mailbox from the employer's Impressum/website, no recruitment context"
    else:
        etype = "general"
        why = "address without recruitment context"

    if etype == "recruitment" and (matches_site or matches_company or (in_vacancy and (matches_company or context or kind == "recruitment"))):
        status = "verified_recruitment"
    elif ownership:
        status = "discovered"
    else:
        status = "unverified"
        ownership = "ownership not verifiable (no employer website or source recorded)"
    evidence = f"{why}; {ownership}"
    return {"email": email, "status": status, "type": etype, "evidence": evidence,
            "source_url": source_url, "rejected": None}


# ---------------------------------------------------------------------------
# Contact person and salutation
# ---------------------------------------------------------------------------


def assess_contact_person(raw: Any, company: str) -> Tuple[str, str, str]:
    """Return (clean name incl. honorific/titles, gender 'Herr'|'Frau'|'', reject reason)."""
    text = _s(raw)
    if not text:
        return "", "", ""
    text = re.sub(r"\s+", " ", text.replace(",", " ")).strip()
    if EMBEDDED_EMAIL_RE.search(text) or re.search(r"\d|https?:|www\.", text):
        return "", "", "contains contact data, digits or URLs"
    tokens = text.split(" ")
    honorific = ""
    if tokens and tokens[0].lower().rstrip(".") in HONORIFICS:
        honorific = HONORIFICS[tokens.pop(0).lower().rstrip(".")]
    titles: List[str] = []
    while tokens and tokens[0].lower() in ACADEMIC_TITLES:
        titles.append(ACADEMIC_TITLES[tokens.pop(0).lower()])
    if any(t.lower().rstrip(".") in {"dr", "prof", "herr", "frau"} for t in tokens):
        return "", "", "title or honorific inside the name (malformed)"
    folded = {fold(t).strip(".-") for t in tokens}
    bad = sorted(folded & NAV_LEGAL_WORDS)
    if bad:
        return "", "", f"navigation/legal/company words: {', '.join(bad)}"
    name_tokens = [t for t in tokens if t.lower() not in NAME_PARTICLES]
    if not name_tokens or len(tokens) > 4 or (len(name_tokens) < 2 and not honorific):
        return "", "", "not a person name (token count)"
    if not all(NAME_TOKEN_RE.match(t) for t in name_tokens):
        return "", "", "not a person name (capitalisation/characters)"
    name_compact = _compact(" ".join(tokens))
    company_compact = _compact(company)
    strong, _ = company_tokens(company)
    if name_compact and (name_compact == company_compact or name_compact in company_compact
                         or all(fold(t) in strong for t in name_tokens)):
        return "", "", "contact equals the employer name"
    parts = ([honorific] if honorific else []) + titles + tokens
    return " ".join(parts), honorific, ""


def contact_source_reliable(record: Dict[str, Any], website_ok: bool) -> Tuple[bool, str]:
    src = fold(record.get("contact_person_source"))
    listing = _s(record.get("job_listing_url"))
    if not src:
        return False, "no contact source recorded"
    if src in VACANCY_SECTIONS or src == fold(listing) or is_job_board_url(src) or "form_discovery" in src:
        return True, "named in the vacancy"
    if any(w in src for w in WEBSITE_SECTIONS) or src.startswith("http"):
        if website_ok:
            return True, "named on the verified employer website"
        return False, "named on a website not verified as the employer's"
    if "cache" in src:
        return website_ok, ("cached from the verified employer website" if website_ok
                            else "cached contact without a verified employer website")
    # Section labels such as 'generic_fast_http_scoped' name the fetch step, not the page:
    # fall back to the page the same step recorded for the email.
    if src == fold(record.get("email_source_section")):
        page = _s(record.get("email_source_url"))
        if page and (page == listing or is_job_board_url(page)):
            return True, "named on the vacancy page"
        if page and website_ok and base_domain(host_of(page)) == base_domain(host_of(_s(record.get("employer_website")))):
            return True, "named on the verified employer website"
    return False, f"unknown contact source '{src}'"


def build_salutation(name: str, honorific: str, reliable: bool) -> str:
    if not (name and honorific and reliable):
        return GENERIC_SALUTATION
    tokens = name.split(" ")
    titles = [t for t in tokens if t in ACADEMIC_TITLES.values() and t != "med."]
    surname_parts: List[str] = []
    for tok in reversed(tokens):
        surname_parts.insert(0, tok)
        prev_index = len(tokens) - len(surname_parts) - 1
        if prev_index < 0 or tokens[prev_index].lower() not in NAME_PARTICLES:
            break
    surname = " ".join(surname_parts)
    lead = "Sehr geehrte Frau" if honorific == "Frau" else "Sehr geehrter Herr"
    return " ".join([lead] + titles + [surname])


def is_complete_salutation(anrede: Any) -> bool:
    a = _s(anrede).rstrip(",").strip()
    return bool(re.fullmatch(r"Sehr geehrte Damen und Herren|Sehr geehrte Frau .+|Sehr geehrter Herr .+", a))


LEGACY_GREETING_RE = re.compile(r"\{\{\s*anrede\s*\}\}[ \t]+\{\{\s*arbeitsgeber\s*\}\}", re.I)


def collapse_legacy_greeting(template: str, row: Optional[Dict[str, Any]]) -> str:
    """Templates written as '{{anrede}} {{arbeitsgeber}},' expect anrede='Sehr geehrte' and
    arbeitsgeber='Frau X'. With a complete anrede the pair must render as '{{anrede}}' alone."""
    if not template or not isinstance(row, dict):
        return template or ""
    anrede = next((row[k] for k in row if str(k).strip().lower() == "anrede"), "")
    if is_complete_salutation(anrede):
        return LEGACY_GREETING_RE.sub("{{anrede}}", template)
    return template


# ---------------------------------------------------------------------------
# Vacancy type
# ---------------------------------------------------------------------------


def classify_vacancy_type(record: Dict[str, Any]) -> str:
    """'ausbildung' or 'employment' (direct employment / regular job)."""
    from services.vacancy_identity import opportunity_kind
    if opportunity_kind(record) == "POTENTIAL_EMPLOYER":
        return "potential_employer"
    explicit = fold(record.get("vacancy_type"))
    if explicit in {"ausbildung", "employment"}:
        return explicit
    title = _s(record.get("title"))
    if AUSBILDUNG_TITLE_RE.search(title):
        return "ausbildung"
    src = fold(record.get("source"))
    opp = fold(record.get("opportunity_type"))
    if any(s in src for s in AUSBILDUNG_SOURCES) or "maps" in src or "google" in src or record.get("maps_url"):
        return "ausbildung"  # Ausbildung-only portals and Ausbildung-verified Maps employers
    if fold(record.get("stellenangebotsart")) == "ausbildung" or str(record.get("angebotsart") or "") == "4":
        return "ausbildung"
    if fold(record.get("stellenangebotsart")) in {"arbeit", "arbeitsstelle"} or str(record.get("angebotsart") or "") == "1":
        return "employment"
    if fold(record.get("search_mode")) == "arbeit":
        return "employment"
    if fold(record.get("job_type")) in {"apprenticeship", "apprentice"}:
        return "ausbildung"
    if "arbeitsagentur" in src or "bundesapi" in src:
        return "ausbildung"  # BA searches default to angebotsart=4 (Ausbildung)
    # Job boards (LinkedIn, Indeed, ...) are not Ausbildung-filtered: the title decides.
    return "employment"


# ---------------------------------------------------------------------------
# Application links
# ---------------------------------------------------------------------------


PORTAL_FORM_PATH_RE = re.compile(r"(schnellbewerbung|bewerbungsformular|/bewerben|/apply|/application)", re.I)


def _is_portal_application_form(url: str, record: Dict[str, Any]) -> bool:
    """A job board's own application form (e.g. Azubiyo Schnellbewerbung) is a real way to apply."""
    if PORTAL_FORM_PATH_RE.search(urlparse(url).path or ""):
        return True
    return url == _s(record.get("form_link")) and (
        record.get("has_form") is True
        or fold(record.get("application_url_type")) in {"same_page_application_form", "direct_application_form"})


def classify_links(record: Dict[str, Any], website: str) -> Dict[str, Any]:
    rejected: List[Dict[str, str]] = []
    login_required = fold(record.get("application_method")) == "portal_login_required"
    listing = _s(record.get("job_listing_url"))
    direct = _s(record.get("direct_application_url"))
    form = _s(record.get("form_link"))
    out = {"direct_application_url": direct, "form_link": form, "career_page_url": "",
           "external_application_url": "", "verified_form_url": ""}

    for field in ("apply_url", "bewerbung_link"):
        url = _s(record.get(field))
        reason = auth_or_signup_reason(url, allow_employer_login=login_required) if url else ""
        if reason:
            if url != direct and url != form:
                rejected.append({"field": field, "value": url, "reason": reason, "source_url": listing})
            out[field] = listing  # never hand a login wall to later stages
    for field in ("direct_application_url", "form_link"):
        url = out[field]
        if not url:
            continue
        reason = auth_or_signup_reason(url, allow_employer_login=login_required)
        if not reason and is_job_board_url(url):
            if url == listing:
                reason = "listing URL is not a direct application link"
            elif not _is_portal_application_form(url, record):
                reason = f"job-board page {host_of(url)} is not an employer application link"
        if reason:
            rejected.append({"field": field, "value": url, "reason": reason, "source_url": listing})
            out[field] = ""

    form_verified = bool(out["form_link"]) and (
        record.get("has_form") is True or str(record.get("form_link_verified")).lower() == "true"
        or fold(record.get("application_url_type")) in {"direct_application_form", "direct_form",
                                                         "same_page_application_form"})
    if form_verified:
        out["verified_form_url"] = out["form_link"]
    target = out["direct_application_url"]
    if target and target != out["verified_form_url"]:
        path = urlparse(target).path.strip("/")
        if CAREER_PATH_RE.search(path) and path.count("/") == 0 and not re.search(r"\d{3,}", target):
            out["career_page_url"] = target
        else:
            out["external_application_url"] = target
    if out["verified_form_url"]:
        link_type = "verified_form"
    elif out["external_application_url"]:
        link_type = "external_application"
    elif out["career_page_url"]:
        link_type = "career_page"
    elif listing:
        link_type = "listing_only"
    else:
        link_type = "none"
    out["application_link_type"] = link_type
    out["rejected"] = rejected
    return out


# ---------------------------------------------------------------------------
# Record assessment
# ---------------------------------------------------------------------------


def _merge_rejected(existing: Any, new: List[Dict[str, str]]) -> List[Dict[str, str]]:
    merged: List[Dict[str, str]] = [dict(r) for r in (existing or []) if isinstance(r, dict)]
    seen = {(r.get("field"), r.get("value")) for r in merged}
    for item in new:
        key = (item.get("field"), item.get("value"))
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def assess_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Apply all quality rules to one normalized vacancy record (mutates and returns it)."""
    rec = record
    rejected: List[Dict[str, str]] = []
    company = _s(rec.get("company") or rec.get("firma"))
    listing = _s(rec.get("job_listing_url"))

    # Employer name: arbeitsgeber is the original employer, never a person or menu text.
    rec["arbeitsgeber"] = company

    # Website
    website, recovered = clean_website_url(rec.get("employer_website") or rec.get("employer_website_url"))
    raw_site = _s(rec.get("employer_website") or rec.get("employer_website_url"))
    if raw_site and not website:
        rejected.append({"field": "employer_website", "value": raw_site,
                         "reason": "malformed or non-employer website URL", "source_url": listing})
    if recovered and not _s(rec.get("email")):
        rec["email"] = recovered
        rec.setdefault("email_source_url", listing)
    website_ok, website_evidence = website_identity(website, company, rec) if website else (False, "no employer website")
    rec["employer_website_verified"] = website_ok
    rec["employer_website_evidence"] = website_evidence
    email_res = assess_email(rec, website, website_ok)
    if website and not website_ok:
        rejected.append({"field": "employer_website", "value": website,
                         "reason": f"not verified as the employer's website: {website_evidence}",
                         "source_url": listing})
        website = ""
    rec["employer_website"] = website
    rec["employer_website_url"] = website
    if is_aggregator_company(company):
        rec["employer_identity"] = "aggregator_listing"
        rec["employer_identity_evidence"] = f"'{company}' is a job board; the real employer is not named"

    # Email (assessed above against the website before an unverified site is dropped)
    rec["email"] = email_res["email"]
    rec["email_type"] = email_res["type"]
    rec["email_status"] = email_res["status"]
    rec["email_evidence"] = email_res["evidence"]
    if email_res["source_url"]:
        rec["email_source_url"] = email_res["source_url"]
    rec["email_verified"] = email_res["status"] == "verified_recruitment"
    rec["email_extracted"] = bool(email_res["email"])
    if email_res["rejected"]:
        rejected.append(email_res["rejected"])

    # Contact person and salutation
    raw_contact = rec.get("contact_person")
    name, honorific, reason = assess_contact_person(raw_contact, company)
    reliable, contact_evidence = contact_source_reliable(rec, website_ok) if name else (False, "")
    if name and not reliable and "not verified" in contact_evidence:
        reason = contact_evidence
        name, honorific = "", ""
    if reason and _s(raw_contact):
        rejected.append({"field": "contact_person", "value": _s(raw_contact), "reason": reason,
                         "source_url": _s(rec.get("contact_person_source"))})
    rec["contact_person"] = name
    rec["contact_person_reliable"] = bool(name and reliable)
    rec["contact_person_evidence"] = contact_evidence if name else ""
    provided = _s(rec.get("salutation_hint") or rec.get("anrede"))
    salutation = build_salutation(name, honorific, reliable)
    if salutation == GENERIC_SALUTATION and provided and is_complete_salutation(provided) and name:
        surname = name.split(" ")[-1]
        if reliable and provided.rstrip(",").endswith(surname):
            salutation = provided.rstrip(",").strip()
    rec["anrede"] = salutation

    # Application links
    had_link = bool(rec.get("direct_application_url") or rec.get("form_link"))
    links = classify_links(rec, website)
    rejected.extend(links.pop("rejected"))
    for key, value in links.items():
        rec[key] = value
    if not rec.get("direct_application_url") and not rec.get("form_link"):
        rec["has_form"] = False
        method = fold(rec.get("application_method"))
        if had_link and method in {"both", "external_link", "form"}:
            rec["application_method"] = "email" if rec.get("email") else "unknown"
    if rec.get("email") and rec.get("direct_application_url"):
        rec["application_method"] = "both"
    elif rec.get("email") and fold(rec.get("application_method")) in {"", "unknown", "none", "external_link"}:
        rec["application_method"] = "email"
    elif not rec.get("email") and fold(rec.get("application_method")) in {"email", "both"}:
        rec["application_method"] = "external_link" if rec.get("direct_application_url") else "unknown"

    status = fold(rec.get("extraction_status"))
    if status == "verified_email" and rec.get("email_status") != "verified_recruitment":
        rec["extraction_status"] = "email_found" if rec.get("email") else (
            "application_link_found" if rec.get("direct_application_url") else "no_contact_found")
    elif not status:
        rec["extraction_status"] = (
            "email_found" if rec.get("email") else (
                "application_link_found" if rec.get("direct_application_url") else "discovered"
            )
        )

    rec["vacancy_type"] = classify_vacancy_type(rec)
    rec["rejected_contacts"] = _merge_rejected(rec.get("rejected_contacts"), rejected)
    rec.pop("salutation_hint", None)
    rec["contact_quality_version"] = 1
    return rec


# ---------------------------------------------------------------------------
# Metrics and workbook sheets
# ---------------------------------------------------------------------------


def quality_metrics(rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    rows = [r for r in rows if isinstance(r, dict)]
    emails = [fold(r.get("email")) for r in rows if "@" in _s(r.get("email"))]
    types: Dict[str, int] = {}
    for r in rows:
        if "@" in _s(r.get("email")):
            t = _s(r.get("email_type")) or "unclassified"
            types[t] = types.get(t, 0) + 1
    statuses: Dict[str, int] = {}
    for r in rows:
        st = _s(r.get("email_status"))
        if st:
            statuses[st] = statuses.get(st, 0) + 1
    recruit = {fold(r.get("email")) for r in rows if _s(r.get("email_status")) == "verified_recruitment"}
    rejected_total = 0
    rejected_by_field: Dict[str, int] = {}
    for r in rows:
        for item in r.get("rejected_contacts") or []:
            if isinstance(item, dict):
                rejected_total += 1
                f = item.get("field", "?")
                rejected_by_field[f] = rejected_by_field.get(f, 0) + 1
    vacancy_types: Dict[str, int] = {}
    for r in rows:
        vt = _s(r.get("vacancy_type")) or classify_vacancy_type(r)
        vacancy_types[vt] = vacancy_types.get(vt, 0) + 1
    links: Dict[str, int] = {}
    for r in rows:
        lt = _s(r.get("application_link_type"))
        if lt:
            links[lt] = links.get(lt, 0) + 1
    return {
        "vacancies": len(rows),
        "rows_with_email": len(emails),
        "unique_emails": len(set(emails)),
        "email_types": dict(sorted(types.items())),
        "email_status": dict(sorted(statuses.items())),
        "valid_recruitment_emails": len(recruit),
        "verified_forms": sum(1 for r in rows if _s(r.get("verified_form_url")) or (
            _s(r.get("form_link")) and r.get("has_form") in (True, "True", "true"))),
        "direct_application_links": sum(1 for r in rows if _s(r.get("direct_application_url"))),
        "application_link_types": dict(sorted(links.items())),
        "rejected_contacts": rejected_total,
        "rejected_by_field": dict(sorted(rejected_by_field.items())),
        "missing_websites": sum(1 for r in rows if not _s(r.get("employer_website"))),
        "unverified_websites": sum(1 for r in rows for item in (r.get("rejected_contacts") or [])
                                   if isinstance(item, dict) and item.get("field") == "employer_website"),
        "reliable_contact_persons": sum(1 for r in rows if r.get("contact_person_reliable") is True),
        "personal_salutations": sum(1 for r in rows if _s(r.get("anrede")) not in {"", GENERIC_SALUTATION}),
        "vacancy_types": dict(sorted(vacancy_types.items())),
    }


EVIDENCE_COLUMNS = [
    "title", "company", "vacancy_type", "job_listing_url", "email", "email_status", "email_type",
    "email_source_url", "email_evidence", "contact_person", "contact_person_reliable",
    "contact_person_source", "contact_person_evidence", "anrede", "employer_website",
    "employer_website_verified", "employer_website_evidence", "application_link_type",
    "verified_form_url", "external_application_url", "career_page_url",
]
REJECTED_COLUMNS = ["title", "company", "job_listing_url", "field", "value", "reason", "source_url"]


def evidence_rows(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{c: ("" if r.get(c) is None else r.get(c)) for c in EVIDENCE_COLUMNS}
            for r in records if isinstance(r, dict)]


def rejected_rows(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for r in records:
        if not isinstance(r, dict):
            continue
        for item in r.get("rejected_contacts") or []:
            if isinstance(item, dict):
                out.append({"title": r.get("title", ""), "company": r.get("company", ""),
                            "job_listing_url": r.get("job_listing_url", ""), **{
                                k: item.get(k, "") for k in ("field", "value", "reason", "source_url")}})
    return out


def metrics_rows(metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for key, value in metrics.items():
        if isinstance(value, dict):
            for sub, n in value.items():
                rows.append({"metric": f"{key}.{sub}", "value": n})
        else:
            rows.append({"metric": key, "value": value})
    return rows
