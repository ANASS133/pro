import logging
import re
import time
from datetime import datetime
from typing import Dict, List, Optional

import requests

logger = logging.getLogger(__name__)


class EnhancedJobScraper:
    """Fetch all available jobs via paginated Arbeitsagentur API."""

    def __init__(self, session=None):
        self.base_url = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
        self.session = session or requests.Session()
        self.setup_headers()
        self.total_jobs_fetched = 0

    def setup_headers(self):
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "de,en-US;q=0.9,en;q=0.8",
                "Referer": "https://www.arbeitsagentur.de/jobsuche",
                "Origin": "https://www.arbeitsagentur.de",
                "X-API-Key": "jobboerse-jobsuche",
            }
        )

    @staticmethod
    def normalize_keyword(keyword: str) -> str:
        """Correct common search typos rejected by the upstream API."""
        value = str(keyword or "").strip()
        return re.sub(r"\bausbildungplatz\b", "Ausbildungsplatz", value, flags=re.IGNORECASE)

    def fetch_all_jobs(
        self,
        keyword: str,
        location: str = "",
        max_jobs: Optional[int] = None,
        published_since_days: Optional[int] = None,
        angebotsart: int = 4,
        umkreis: Optional[int] = None,
        progress_callback=None,
        should_stop=None,
    ) -> List[Dict]:
        """Fetch all available jobs via API pagination until exhausted, source limit, cancellation, or optional max_jobs."""
        all_jobs: List[Dict] = []
        seen_refs = set()
        page = 1
        effective_limit: Optional[int] = int(max_jobs) if (max_jobs is not None and int(max_jobs) > 0) else None
        size = min(100, effective_limit) if effective_limit is not None else 100
        size = max(25, size)
        stop_reason = "exhausted"
        stop_note = ""

        search_keyword = self.normalize_keyword(keyword)
        logger.info(
            "Start fetch: keyword=%s location=%s max_jobs=%s angebotsart=%s umkreis=%s",
            search_keyword,
            location,
            effective_limit if effective_limit is not None else "unlimited",
            angebotsart,
            umkreis,
        )

        while effective_limit is None or len(all_jobs) < effective_limit:
            if callable(should_stop) and should_stop():
                stop_reason = "cancelled"
                stop_note = f"Stopped early at page {page} (cancellation or inactivity)."
                logger.info("Fetch stopped early via should_stop callback at page %s", page)
                break

            params = {
                "angebotsart": int(angebotsart),
                "was": search_keyword,
                "page": page,
                "size": size,
                "pav": "false",
                "facetten": "false",
            }
            if location.strip():
                params["wo"] = location.strip()
                if umkreis is not None and int(umkreis) > 0:
                    params["umkreis"] = int(umkreis)
            if published_since_days is not None:
                params["veroeffentlichtseit"] = int(published_since_days)

            logger.info("Fetching page %s", page)

            try:
                response = self.session.get(self.base_url, params=params, timeout=30)
                if response.status_code == 429:
                    stop_reason = "rate_limited"
                    stop_note = f"Arbeitsagentur API rate limit (HTTP 429) reached at page {page}; results may be partial."
                    logger.warning(stop_note)
                    break
                if response.status_code == 400 and page > 1:
                    stop_reason = "source_limit"
                    stop_note = f"Arbeitsagentur API pagination ceiling reached at page {page - 1} ({len(all_jobs)} listings)."
                    logger.info(stop_note)
                    break
                response.raise_for_status()
                response.encoding = "utf-8"
                data = response.json()
            except requests.RequestException as exc:
                stop_reason = "source_error"
                stop_note = f"Arbeitsagentur request stopped at page {page}: {exc}"
                logger.error("Error on page %s: %s", page, exc)
                break

            jobs_on_page = data.get("ergebnisliste", [])
            if not jobs_on_page:
                stop_reason = "exhausted"
                logger.info("No more jobs available")
                break

            parsed_jobs = self.parse_jobs(jobs_on_page)
            added_this_page = 0
            for job in parsed_jobs:
                ref = job.get("reference")
                if ref and ref in seen_refs:
                    continue
                if ref:
                    seen_refs.add(ref)
                all_jobs.append(job)
                added_this_page += 1
                if effective_limit is not None and len(all_jobs) >= effective_limit:
                    stop_reason = "custom_limit"
                    stop_note = f"Stopped at custom limit ({effective_limit} vacancies)."
                    break

            logger.info("Page %s -> %s jobs (total=%s)", page, len(parsed_jobs), len(all_jobs))
            if callable(progress_callback):
                try:
                    progress_callback(
                        {
                            "page": page,
                            "page_jobs": len(parsed_jobs),
                            "total_fetched": len(all_jobs),
                            "max_jobs": effective_limit,
                        }
                    )
                except Exception:
                    pass

            if effective_limit is not None and len(all_jobs) >= effective_limit:
                break

            if added_this_page == 0:
                stop_reason = "exhausted"
                logger.info("No new unique jobs on page %s; stopping pagination", page)
                break

            if len(jobs_on_page) < size:
                stop_reason = "exhausted"
                logger.info("Reached last page")
                break

            if callable(should_stop) and should_stop():
                stop_reason = "cancelled"
                stop_note = f"Stopped after page {page} (cancellation or inactivity)."
                break

            page += 1
            time.sleep(0.2)

        self.total_jobs_fetched = len(all_jobs)
        self.coverage_info = {
            "stop_reason": stop_reason,
            "note": stop_note,
            "pages_fetched": page,
            "total_fetched": self.total_jobs_fetched,
            "custom_limit": effective_limit,
        }
        logger.info("Finished fetch total=%s (reason=%s)", self.total_jobs_fetched, stop_reason)
        return all_jobs

    def parse_jobs(self, jobs_list: List[Dict]) -> List[Dict]:
        """Parse raw API jobs into clean format."""
        from .search_filter_engine import clean_extracted_location

        parsed: List[Dict] = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for job in jobs_list:
            try:
                city = "k. A."
                postal_code = "N/A"
                location = "k. A."

                if job.get("stellenlokationen"):
                    addr = job["stellenlokationen"][0].get("adresse", {})
                    city = addr.get("ort", "k. A.")
                    postal_code = addr.get("plz", "N/A")
                    location = f"{postal_code} {city}".strip() if postal_code != "N/A" else city

                loc_meta = clean_extracted_location(location, city)

                reference = job.get("referenznummer", "")
                raw_pub_date = job.get("veroeffentlichungszeitraum", {}).get("von", "")
                pub_date = str(raw_pub_date)[:10] if raw_pub_date else "k. A."

                raw_title = str(job.get("titel") or job.get("stellenangebotsTitel") or "").strip()
                hauptberuf = str(job.get("beruf") or job.get("hauptberuf") or "N/A").strip()
                if not raw_title or raw_title in ("N/A", "None"):
                    raw_title = f"Ausbildung {hauptberuf}" if hauptberuf and hauptberuf != "N/A" else "N/A"

                parsed.append(
                    {
                        "title": raw_title,
                        "company": job.get("firma") or job.get("arbeitgeber") or "N/A",
                        "location": loc_meta["location"],
                        "city": loc_meta["city"],
                        "postal_code": loc_meta["postal_code"] if loc_meta["postal_code"] != "N/A" else postal_code,
                        "reference": reference or "N/A",
                        "job_type": "Vollzeit" if job.get("arbeitszeitVollzeit") else "Teilzeit",
                        "published_date": pub_date,
                        "start_date": job.get("eintrittszeitraum", {}).get("von", "nach Absprache"),
                        "hauptberuf": hauptberuf,
                        "url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{reference}" if reference else "",
                        "source": "Arbeitsagentur",
                        "scraped_at": now_str,
                        "email_extracted": False,
                        "email": None,
                        "phone": None,
                    }
                )
            except Exception as exc:
                logger.error("Error parsing job: %s", exc)

        return parsed

