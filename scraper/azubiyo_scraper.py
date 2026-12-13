import logging
import re
import time
import urllib.parse
from datetime import datetime
from typing import Dict, List, Optional

import bs4
import requests

logger = logging.getLogger(__name__)


def slugify_german(text: str) -> str:
    """Converts German text into clean URL slugs with umlaut handling."""
    if not text:
        return ""
    s = str(text).lower().strip()
    s = s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


class AzubiyoScraper:
    """
    Scraper for Azubiyo.de - one of Germany's top apprenticeship and dual study portals.
    Supports semantic slug resolution, card parsing, salary detection, and deduplication.
    """

    BASE_URL = "https://www.azubiyo.de/ausbildung/"

    # Common German profession shortcuts mapped to Azubiyo slugs
    PROFESSION_SLUG_MAP = {
        "informatik": "fachinformatiker-anwendungsentwicklung",
        "fachinformatiker": "fachinformatiker-anwendungsentwicklung",
        "fachinformatiker anwendungsentwicklung": "fachinformatiker-anwendungsentwicklung",
        "fachinformatiker systemintegration": "fachinformatiker-systemintegration",
        "softwareentwickler": "fachinformatiker-anwendungsentwicklung",
        "it": "fachinformatiker-anwendungsentwicklung",
        "e-commerce": "kaufmann-e-commerce",
        "kaufmann im e-commerce": "kaufmann-e-commerce",
        "einzelhandel": "kaufmann-einzelhandel",
        "bueromanagement": "kaufmann-bueromanagement",
        "buero": "kaufmann-bueromanagement",
        "bankkaufmann": "bankkaufmann",
        "industriekaufmann": "industriekaufmann",
        "marketing": "kaufmann-marketingkommunikation",
        "pflege": "pflegefachmann",
        "pflegefachfrau": "pflegefachmann",
        "pflegefachmann": "pflegefachmann",
        "krankenpflege": "pflegefachmann",
        "erzieher": "erzieher",
        "erzieherin": "erzieher",
        "mechatroniker": "mechatroniker",
        "mechatronikerin": "mechatroniker",
        "elektroniker": "elektroniker",
        "elektronikerin": "elektroniker",
        "kfz": "kfz-mechatroniker",
        "logistik": "fachkraft-lagerlogistik",
        "koch": "koch",
        "köchin": "koch",
        "bäcker": "baecker",
        "bäckerin": "baecker",
        "verkäufer": "verkaeufer",
        "verkäuferin": "verkaeufer",
    }

    def __init__(self, session: Optional[requests.Session] = None):
        self.session = session or requests.Session()
        self.setup_headers()
        self.total_jobs_fetched = 0

    def setup_headers(self):
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "de,en-US;q=0.9,en;q=0.8",
                "Referer": "https://www.azubiyo.de/",
            }
        )

    def _resolve_profession_slug(self, keyword: str) -> str:
        """Resolves free-form keyword into best Azubiyo profession slug."""
        clean = keyword.lower().strip()
        # Strip generic stopwords to isolate profession
        from .search_filter_engine import extract_profession_tokens
        token_info = extract_profession_tokens(clean)
        core_tokens = list(token_info.get("core_tokens", []))
        if core_tokens:
            primary_token = core_tokens[0]
            if primary_token in self.PROFESSION_SLUG_MAP:
                return self.PROFESSION_SLUG_MAP[primary_token]
            for key, slug in self.PROFESSION_SLUG_MAP.items():
                if key in primary_token or primary_token in key:
                    return slug
            if primary_token.endswith("erin") and len(primary_token) > 5:
                primary_token = primary_token[:-2]
            elif primary_token.endswith("frau") and len(primary_token) > 5:
                primary_token = primary_token[:-4] + "mann"
            return slugify_german(primary_token)

        if clean in self.PROFESSION_SLUG_MAP:
            return self.PROFESSION_SLUG_MAP[clean]
        for key, slug in self.PROFESSION_SLUG_MAP.items():
            if key in clean or clean in key:
                return slug
        return slugify_german(keyword)

    def build_candidate_urls(self, keyword: str, location: str) -> List[str]:
        """Builds prioritized list of URL candidates for Azubiyo search."""
        kw_slug = self._resolve_profession_slug(keyword) if keyword else ""
        loc_slug = slugify_german(location) if location else ""

        urls = []

        # 1. Location + Profession
        if loc_slug and kw_slug:
            urls.append(f"https://www.azubiyo.de/ausbildung/{loc_slug}/{kw_slug}/")
            urls.append(f"https://www.azubiyo.de/ausbildung/{kw_slug}/{loc_slug}/")

        # 2. Profession only
        if kw_slug:
            urls.append(f"https://www.azubiyo.de/ausbildung/{kw_slug}/")

        # 3. Location only (ONLY if no keyword specified, to prevent returning unrelated jobs)
        if loc_slug and not kw_slug:
            urls.append(f"https://www.azubiyo.de/ausbildung/{loc_slug}/")

        # 4. Fallback: general current vacancies (only if nothing specific)
        if not kw_slug:
            urls.append("https://www.azubiyo.de/ausbildung/aktuelle-ausbildungsplaetze/")

        return urls

    def fetch_jobs(
        self,
        keyword: str = "",
        location: str = "",
        max_jobs: Optional[int] = None,
        progress_callback=None,
        should_stop=None,
    ) -> List[Dict]:
        """
        Fetches apprenticeship positions from Azubiyo.de across all available pages until
        no new vacancies appear, source limit/rate limit, cancellation, or optional max_jobs.
        """
        from .search_filter_engine import is_profession_relevant

        candidate_urls = self.build_candidate_urls(keyword, location)
        all_jobs: List[Dict] = []
        seen_refs = set()
        effective_limit: Optional[int] = int(max_jobs) if (max_jobs is not None and int(max_jobs) > 0) else None
        stop_reason = "exhausted"
        stop_note = ""

        search_kw = str(keyword or "").strip()

        logger.info(
            "Azubiyo fetch start: keyword='%s', location='%s', max_jobs=%s",
            keyword,
            location,
            effective_limit if effective_limit is not None else "unlimited",
        )

        pages_fetched = 0
        for target_url in candidate_urls:
            if effective_limit is not None and len(all_jobs) >= effective_limit:
                break
            if callable(should_stop) and should_stop():
                stop_reason = "cancelled"
                break

            url_found_any = False
            page = 1
            while True:
                if effective_limit is not None and len(all_jobs) >= effective_limit:
                    break
                if callable(should_stop) and should_stop():
                    stop_reason = "cancelled"
                    stop_note = f"Stopped early at page {page}."
                    break

                try:
                    req_params = {"page": page} if page > 1 else None
                    logger.info("Trying Azubiyo URL: %s (page=%s)", target_url, page)
                    resp = self.session.get(target_url, params=req_params, timeout=15)
                    resp.encoding = "utf-8"

                    if resp.status_code == 429:
                        stop_reason = "rate_limited"
                        stop_note = f"Azubiyo rate limit (HTTP 429) at page {page}; results may be partial."
                        break
                    if resp.status_code != 200:
                        logger.debug("Azubiyo URL %s page %s returned HTTP %s", target_url, page, resp.status_code)
                        break

                    soup = bs4.BeautifulSoup(resp.text, "html.parser")
                    cards = soup.find_all("div", class_=lambda c: c and "job-offer-teaser" in c)
                    if not cards:
                        cards = soup.find_all(
                            "div",
                            class_=lambda c: c and ("card" in c and any("job" in x.lower() for x in c)),
                        )

                    if not cards:
                        break

                    page_jobs = self._parse_cards(cards)
                    new_jobs_count = 0

                    for job in page_jobs:
                        ref = job.get("reference") or job.get("url")
                        if not ref or ref in seen_refs:
                            continue

                        # If broad fallback URL was used, apply gentle check
                        if search_kw and target_url.endswith("/aktuelle-ausbildungsplaetze/"):
                            if not is_profession_relevant(job.get("title", ""), job.get("hauptberuf", ""), search_kw):
                                continue

                        seen_refs.add(ref)
                        all_jobs.append(job)
                        new_jobs_count += 1
                        url_found_any = True
                        if effective_limit is not None and len(all_jobs) >= effective_limit:
                            stop_reason = "custom_limit"
                            stop_note = f"Stopped at custom limit ({effective_limit} vacancies)."
                            break

                    pages_fetched += 1
                    logger.info("Found %s total valid jobs from %s (page=%s)", len(all_jobs), target_url, page)
                    if callable(progress_callback):
                        try:
                            progress_callback({"page": pages_fetched, "total_fetched": len(all_jobs), "page_jobs": new_jobs_count})
                        except Exception:
                            pass

                    if new_jobs_count == 0 or (effective_limit is not None and len(all_jobs) >= effective_limit):
                        break

                    page += 1
                    time.sleep(0.25)

                except Exception as exc:
                    stop_reason = "source_error"
                    stop_note = f"Azubiyo stopped at page {page}: {exc}"
                    logger.warning("Error querying Azubiyo URL %s page %s: %s", target_url, page, exc)
                    break

            if (effective_limit is not None and len(all_jobs) >= effective_limit) or (
                url_found_any and not target_url.endswith("/aktuelle-ausbildungsplaetze/")
            ):
                break

        self.total_jobs_fetched = len(all_jobs)
        self.coverage_info = {
            "stop_reason": stop_reason,
            "note": stop_note,
            "pages_fetched": pages_fetched,
            "total_fetched": self.total_jobs_fetched,
            "custom_limit": effective_limit,
        }
        logger.info("Azubiyo fetch completed. Total jobs: %s", self.total_jobs_fetched)
        return all_jobs

    def _parse_cards(self, cards: List[bs4.Tag]) -> List[Dict]:
        """Parses Azubiyo job card DOM tags into standard job dictionaries."""
        from .search_filter_engine import clean_extracted_location

        parsed: List[Dict] = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for card in cards:
            try:
                # 1. Title
                title_el = (
                    card.find("span", class_=lambda cl: cl and "h3" in cl)
                    or card.find("h3")
                    or card.find("a", class_=lambda cl: cl and "text-decoration-none" in cl)
                )
                title = title_el.get_text(strip=True) if title_el else "Ausbildungsplatz"

                # 2. Company (skip single-letter avatar/initial badges like "M")
                company = "N/A"
                for cand_sp in card.find_all("span", class_=lambda cl: cl and "text-secondary" in cl):
                    cand_txt = cand_sp.get_text(strip=True)
                    if cand_txt and len(cand_txt) > 1:
                        company = cand_txt
                        break
                if company == "N/A":
                    comp_el = card.find("span", class_=lambda cl: cl and "text-secondary" in cl)
                    if comp_el:
                        cand_txt = comp_el.get_text(strip=True)
                        if len(cand_txt) > 1:
                            company = cand_txt

                # 3. URL & Reference
                from services.data_validator import is_advice_or_generic_page
                link_el = card.find("a", href=lambda h: h and "/stellenanzeigen/" in h) or card.find("a", href=True)
                relative_url = link_el["href"] if link_el else ""
                full_url = urllib.parse.urljoin("https://www.azubiyo.de", relative_url)
                if is_advice_or_generic_page(full_url):
                    for a_cand in card.find_all("a", href=True):
                        cand_url = urllib.parse.urljoin("https://www.azubiyo.de", a_cand["href"])
                        if not is_advice_or_generic_page(cand_url) and "/stellenanzeigen/" in cand_url:
                            full_url = cand_url
                            relative_url = a_cand["href"]
                            break

                slug_match = re.search(r"/stellenanzeigen/([^/]+)/?", relative_url)
                if slug_match:
                    ref = f"azubiyo_{slug_match.group(1)[:80]}"
                elif relative_url:
                    ref = f"azubiyo_{abs(hash(relative_url)) % 100000000}"
                else:
                    ref = f"azubiyo_{abs(hash(title + company)) % 100000000}"

                # 4. Details list (Start date, location, salary)
                ul = card.find("ul")
                start_date = "nach Absprache"
                location = "k. A."
                city = "k. A."
                postal_code = "N/A"
                salary = None

                if ul:
                    for li in ul.find_all("li"):
                        txt = li.get_text(" ", strip=True)
                        if not txt:
                            continue
                        # Date check: e.g. 01.08.2025
                        if re.search(r"\d{2}\.\d{2}\.\d{4}", txt):
                            start_date = txt
                        # Salary check: e.g. 1.250 € pro Monat
                        elif any(s in txt for s in ["€", "EUR", "pro Monat", "Vergütung"]):
                            salary = txt
                        # Location check (ignoring badges like 'Video', 'Online', 'Duales Studium')
                        elif len(txt) > 2:
                            loc_meta = clean_extracted_location(txt)
                            if loc_meta["city"] != "k. A." or loc_meta["location"] != "k. A.":
                                location = loc_meta["location"]
                                city = loc_meta["city"]
                                postal_code = loc_meta["postal_code"]

                parsed.append(
                    {
                        "title": title,
                        "company": company,
                        "location": location,
                        "city": city,
                        "postal_code": postal_code,
                        "reference": ref,
                        "job_type": "Ausbildung",
                        "published_date": "k. A.",
                        "start_date": start_date,
                        "vacancies": "1 Platz",
                        "salary": salary,
                        "hauptberuf": title,
                        "url": full_url,
                        "source": "azubiyo.de",
                        "scraped_at": now_str,
                        "email_extracted": False,
                        "email": None,
                        "phone": None,
                    }
                )
            except Exception as exc:
                logger.debug("Failed parsing Azubiyo card: %s", exc)

        return parsed

