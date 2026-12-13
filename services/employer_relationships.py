"""Evidence-backed domain relationships, separate from vacancy/employer identities."""
import re
from urllib.parse import urlsplit

# Verified against official brand directories on 2026-12-13. Brand affiliation
# establishes a website relationship, not the legal employer or a live vacancy.
DOMAIN_RELATIONSHIPS = (
    {"brand": "intercityhotel", "domain": "hrewards.com", "relationship": "brand website",
     "source_url": "https://hrewards.com/en/intercityhotel"},
    {"brand": "ibis", "domain": "accor.com", "relationship": "brand network",
     "source_url": "https://group.accor.com/en/brands-and-experiences/our-hotel-brands/ibis"},
)


def _host(value):
    try:
        return (urlsplit(str(value or "")).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _within(host, domain):
    return bool(domain) and (host == domain or host.endswith("." + domain))


def relationship_evidence(url, company, record=None):
    host = _host(url)
    for relation in DOMAIN_RELATIONSHIPS:
        if _within(host, relation["domain"]) and re.search(r"\b" + re.escape(relation["brand"]) + r"\b", company, re.I):
            return f"{relation['relationship']} for {relation['brand']}; official evidence: {relation['source_url']}"
    # Extractors may supply additional parent/subsidiary relationships supported by
    # the exact vacancy or an official employer page. A bare 'verified' flag is insufficient.
    for relation in (record or {}).get("employer_relationships", []):
        if not isinstance(relation, dict):
            continue
        domain = str(relation.get("domain") or "").lower().strip(".")
        source = relation.get("source_url", "")
        text = str(relation.get("evidence_text") or "").casefold()
        related = str(relation.get("related_company") or "").strip()
        company_match = str(relation.get("company") or "").casefold() == company.casefold()
        listing = (record or {}).get("job_listing_url")
        trusted_source = (source == listing and bool(listing)) or _within(_host(source), domain)
        if (company_match and related and _within(host, domain) and trusted_source and
                company.casefold() in text and related.casefold() in text and
                relation.get("relationship") in {"parent", "subsidiary", "brand", "operator"}):
            return f"{relation['relationship']} relationship to {related}; evidence: {source}"
    return ""


def matches_hotel_branch(business, vacancy):
    """A chain's central jobs page must not turn one property's ad into another's."""
    def words(value):
        text = str(value or "").casefold()
        for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
            text = text.replace(a, b)
        return set(re.findall(r"[a-z0-9]+", text))
    site = urlsplit(str(business.get("website") or business.get("employer_website") or ""))
    name = words(business.get("company") or business.get("name"))
    generic = {"hotel", "hotels", "conference", "resort", "spa", "gmbh", "co", "kg", "berlin", "germany", "deutschland"}
    qualifiers = name - words(site.hostname) - words(business.get("city")) - generic
    # A property identifier in its own URL is supporting branch evidence. If the
    # extracted ad points elsewhere, require that same identifier in the ad.
    property_tokens = qualifiers & words(site.path)
    evidence = words(str(vacancy.get("title", "")) + " " + str(vacancy.get("snippet", "")) + " " + str(vacancy.get("vacancy_url", "")))
    city = words(business.get("city"))
    if city and relationship_evidence(str(business.get("website") or business.get("employer_website") or ""),
                                      str(business.get("company") or business.get("name") or ""), business) and not city <= evidence:
        return False
    if not property_tokens:
        return True
    return property_tokens <= evidence
