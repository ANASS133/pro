"""Conservative vacancy matching: contacts and general application pages are not IDs."""
import copy
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import config
from services.employer_cache import EmployerDomainCache, fuzzy_company_similarity


def canonical_listing_url(value):
    try:
        p = urlsplit(str(value or "").strip())
        if p.scheme not in {"http", "https"} or not p.hostname:
            return ""
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in {"trk", "trackingid", "source", "fbclid", "gclid"}]
        if not p.path.strip("/") and not any(k.lower() in {"id", "jobid", "job_id", "jk", "refnr", "positionid"} for k, v in query):
            return ""
        if p.hostname == "linkedin.com" or p.hostname.endswith(".linkedin.com"):
            job = re.search(r"/jobs/view/(?:[^/?]*-)?(\d+)(?:/|$)", p.path)
            if job:
                return "https://linkedin.com/jobs/view/" + job[1]
        fragment = p.fragment if re.search(r"(?:offer|job|vacancy|stelle).*\d", p.fragment, re.I) else ""
        return urlunsplit(("https", p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), urlencode(sorted(query)), fragment))
    except ValueError:
        return ""


def same_vacancy_url(source, listing):
    """Match exact ads, including LinkedIn's auth redirect to that same job ID."""
    canonical = canonical_listing_url(listing)
    if not canonical:
        return False
    if canonical_listing_url(source) == canonical:
        return True
    try:
        p = urlsplit(str(source or ""))
        if p.hostname == "linkedin.com" or (p.hostname or "").endswith(".linkedin.com"):
            for key, value in parse_qsl(p.query):
                if key.lower() in {"session_redirect", "sessionredirect"} and canonical_listing_url(value) == canonical:
                    return True
    except ValueError:
        pass
    return False


def opportunity_kind(row):
    explicit = str(row.get("opportunity_type") or "").upper()
    maps = "maps" in str(row.get("source") or "").lower() or bool(row.get("maps_url"))
    potential_title = bool(re.search(r"poten[tz]iell|unbestätigt|potential employer", str(row.get("title") or ""), re.I))
    if explicit == "POTENTIAL_EMPLOYER" or potential_title:
        return "POTENTIAL_EMPLOYER"
    listing = str(row.get("job_listing_url") or "")
    try:
        host = (urlsplit(listing).hostname or "").lower()
        maps_listing = host.startswith("maps.google.") or host == "maps.app.goo.gl" or ("google." in host and "/maps" in urlsplit(listing).path)
    except ValueError:
        maps_listing = True
    if maps and not (row.get("is_verified_vacancy") is True and
                     canonical_listing_url(row.get("job_listing_url")) and
                     not maps_listing):
        return "POTENTIAL_EMPLOYER"
    return "PUBLISHED_VACANCY"


def _norm(value):
    text = str(value or "").casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(a, b)
    return re.sub(r"[^\w]+", "", text)


def _blank(value):
    return str(value or "").strip().lower() in {"", "n/a", "k. a.", "k.a.", "none", "nan", "unknown", "null"}


def _start(row):
    value = str(row.get("start_date") or "").strip()
    if value.lower() in {"", "unknown", "nan", "none", "n/a", "k. a."}:
        return ""
    match = re.match(r"(\d{4}-\d{2}-\d{2})(?:[ T].*)?$", value)
    if match:
        return match[1]
    match = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", value)
    return f"{match[3]}-{match[2]}-{match[1]}" if match else _norm(value)


def identities(row):
    keys = set()
    namespace = _norm(row.get("source"))
    for field in ("reference", "refnr", "referenznummer", "job_id", "external_id", "id"):
        ref = str(row.get(field) or "").strip().lower()
        if ref:
            keys.add("ba:" + ref if re.fullmatch(r"\d+-[\w-]+-[a-z]", ref) else f"ref:{namespace}:{ref}")
    for field in ("job_listing_url", "url", "external_listing_url"):
        value = canonical_listing_url(row.get(field))
        if value and (value == canonical_listing_url(row.get("employer_website")) or
                      re.fullmatch(r"/(?:de/|en/)?(?:jobs?|careers?|karriere|stellenangebote|bewerbung|apply)", urlsplit(value).path, re.I)):
            continue
        if value:
            keys.add("url:" + value)
            match = re.search(r"/jobdetail/([^/?#]+)", value)
            if match:
                keys.add("ba:" + match[1].lower())
    company, title = _norm(row.get("company")), _norm(row.get("title"))
    city = _norm(row.get("city") or row.get("location"))
    if company and title and city:
        keys.add(f"vacancy:{company}|{title}|{city}|{_start(row) or 'unknown'}")
    for provenance in row.get("vacancy_provenance") or []:
        if isinstance(provenance, dict):
            keys.update(identities({k: v for k, v in provenance.items() if k != "vacancy_provenance"}))
    return keys


def _fuzzy_candidate_keys(row):
    """Candidate bucket keys for fuzzy company matching (never name alone)."""
    if not getattr(config, "FUZZY_EMPLOYER_DEDUP_ENABLED", True):
        return set()
    title = _norm(row.get("title"))
    if not title:
        return set()
    keys = set()
    city = _norm(row.get("city") or row.get("location"))
    if city:
        keys.add(f"fuzzy_tc:{title}|{city}")
    plz_match = re.search(r"\b\d{5}\b", str(row.get("location") or row.get("postal_code") or ""))
    if plz_match:
        keys.add(f"fuzzy_tp:{title}|{plz_match.group(0)}")
    domain = EmployerDomainCache.normalize_domain(str(row.get("employer_website") or ""))
    if domain:
        keys.add(f"fuzzy_td:{title}|{domain}")
    return keys


def _fuzzy_location_or_domain_matches(left, right):
    dom_l = EmployerDomainCache.normalize_domain(str(left.get("employer_website") or ""))
    dom_r = EmployerDomainCache.normalize_domain(str(right.get("employer_website") or ""))
    if dom_l and dom_r and dom_l == dom_r:
        return True
    plz_l = re.search(r"\b\d{5}\b", str(left.get("location") or left.get("postal_code") or ""))
    plz_r = re.search(r"\b\d{5}\b", str(right.get("location") or right.get("postal_code") or ""))
    if plz_l and plz_r:
        return plz_l.group(0) == plz_r.group(0)
    city_l = _norm(left.get("city") or left.get("location"))
    city_r = _norm(right.get("city") or right.get("location"))
    return bool(city_l and city_r and city_l == city_r)


def _can_merge(left, right):
    if opportunity_kind(left) != opportunity_kind(right):
        return False
    if left.get("search_run_id") and right.get("search_run_id") and left["search_run_id"] != right["search_run_id"]:
        return False
    if _start(left) and _start(right) and _start(left) != _start(right):
        return False
    a, b = identities(left), identities(right)
    # Explicit IDs from the same publisher outrank a reused/shared landing URL.
    namespaces = {key.rsplit(":", 1)[0] for key in a | b if key.startswith(("ref:", "ba:"))}
    for namespace in namespaces:
        refs_a = {key for key in a if key.rsplit(":", 1)[0] == namespace}
        refs_b = {key for key in b if key.rsplit(":", 1)[0] == namespace}
        if refs_a and refs_b and not refs_a & refs_b:
            return False
    shared = a & b
    if any(not k.startswith("vacancy:") for k in shared):
        return True
    strong_a = {k for k in a if not k.startswith("vacancy:")}
    strong_b = {k for k in b if not k.startswith("vacancy:")}
    sources_a = {_norm(s) for s in (left.get("sources") or [left.get("source")])}
    sources_b = {_norm(s) for s in (right.get("sources") or [right.get("source")])}
    same_source = bool((sources_a & sources_b) - {""}) or sources_a == sources_b == {""}
    if same_source and strong_a and strong_b:
        return False
    if strong_a and strong_b and not (_start(left) and _start(right)):
        return False  # unknown start dates cannot prove that two different ads are one vacancy
    if left.get("location") and right.get("location"):
        locations = [str(row["location"]) for row in (left, right)]
        zips = [re.search(r"\b\d{5}\b", value) for value in locations]
        if all(zips) and zips[0][0] != zips[1][0]:
            return False
        details = []
        for row, location in zip((left, right), locations):
            detail = _norm(re.sub(r"\b\d{5}\b", "", location))
            city = _norm(row.get("city"))
            details.append(detail.replace(city, "") if city else detail)
        if all(details) and details[0] != details[1]:
            return False
    if bool(shared):
        return True
    if getattr(config, "FUZZY_EMPLOYER_DEDUP_ENABLED", True):
        title_l, title_r = _norm(left.get("title")), _norm(right.get("title"))
        if title_l and title_l == title_r and _fuzzy_location_or_domain_matches(left, right):
            comp_l = str(left.get("company") or "")
            comp_r = str(right.get("company") or "")
            threshold = float(getattr(config, "FUZZY_EMPLOYER_NAME_THRESHOLD", 88.0))
            if fuzzy_company_similarity(comp_l, comp_r) >= threshold:
                return True
    return False


def merge_vacancies(primary, existing=(), only_primary=False):
    result, index = [], {}
    for is_primary, rows in ((True, primary), (False, existing)):
        for row in rows:
            provenance = row.get("vacancy_provenance") or [{k: copy.deepcopy(row[k]) for k in (
                "source", "source_ids", "reference", "refnr", "referenznummer", "id", "job_id", "external_id",
                "job_listing_url", "url", "external_listing_url", "company", "title", "city", "location", "start_date") if k in row}]
            keys = identities(row)
            lookup_keys = keys | _fuzzy_candidate_keys(row)
            candidates = []
            for key in sorted(lookup_keys):
                for candidate in index.get(key, []):
                    if not any(candidate is c for c in candidates):
                        candidates.append(candidate)
            match = next((c for c in candidates if _can_merge(c, row)), None)
            if match is None:
                if only_primary and not is_primary:
                    continue
                match = copy.deepcopy(row)
                match["vacancy_provenance"] = copy.deepcopy(provenance)
                result.append(match)
            else:
                for evidence in provenance:
                    if evidence not in match["vacancy_provenance"]:
                        match["vacancy_provenance"].append(copy.deepcopy(evidence))
                contact_fields = {
                    "email": ("email_", "emails"), "phone": ("phone_",),
                    "contact_person": ("contact_person_",),
                    "direct_application_url": ("application_url_",), "form_link": ("form_link_",),
                }
                protected = set()
                for field, prefixes in contact_fields.items():
                    related = {k for k in row if k == field or any(k.startswith(p) for p in prefixes)}
                    protected.update(related)
                    if not _blank(row.get(field)) and _blank(match.get(field)):
                        for key in related:
                            match[key] = copy.deepcopy(row[key])
                        match[field + "_origin_source"] = row.get("source", "")
                for key, value in row.items():
                    if key in protected:
                        continue
                    if value and _blank(match.get(key)):
                        match[key] = copy.deepcopy(value)
                sources = set(match.get("sources") or [match.get("source", "")])
                sources.update(row.get("sources") or [row.get("source", "")])
                match["sources"] = sorted(sources - {""})
                match["source_ids"] = sorted(set(match.get("source_ids", [])) | set(row.get("source_ids", [])))
            for key in lookup_keys:
                if not any(match is c for c in index.get(key, [])):
                    index.setdefault(key, []).append(match)
    return result
