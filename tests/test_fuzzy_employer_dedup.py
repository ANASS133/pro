"""Tests for Phase 2: rapidfuzz German employer de-duplication and caching."""
from __future__ import annotations

from unittest.mock import patch

import config
from scraper.search_filter_engine import filter_and_deduplicate_jobs
from services.employer_cache import (
    EmployerDomainCache,
    fuzzy_company_similarity,
    normalize_german_company_name,
)
from services.vacancy_identity import merge_vacancies


class _DummyPersistentCache:
    def get(self, namespace: str, key: str):
        return None

    def put(self, namespace: str, key: str, value, ttl=None, is_positive=True):
        pass


def test_german_company_normalization_strips_legal_forms_and_umlauts():
    assert normalize_german_company_name("Bäckerei Müller GmbH & Co. KG") == "baeckerei mueller"
    assert normalize_german_company_name("Schlossstraße Catering UG (haftungsbeschränkt)") == "schlossstrasse catering"
    assert normalize_german_company_name("Klinikum Köln AG") == "klinikum koeln"
    assert normalize_german_company_name("Autohaus Groß e.K.") == "autohaus gross"
    assert fuzzy_company_similarity("Bäckerei Müller GmbH", "Baeckerei Mueller GmbH & Co. KG") == 100.0


def test_cross_source_dedup_merges_fuzzy_german_variants_in_same_city():
    left = {
        "title": "Ausbildung zum Bäcker (m/w/d)",
        "company": "Bäckerei Müller GmbH",
        "arbeitsgeber": "Bäckerei Müller GmbH",
        "city": "Berlin",
        "location": "10115 Berlin",
        "source": "Ausbildung.de",
        "start_date": "2027-08-01",
        "published_date": "2026-12-01",
        "scraped_at": "2026-12-10T10:00:00",
        "job_listing_url": "https://ausbildung.de/stellen/1",
    }
    right = {
        "title": "Ausbildung zum Bäcker (m/w/d)",
        "company": "Baeckerei Mueller GmbH & Co. KG",
        "arbeitsgeber": "Mueller Backbetrieb",
        "city": "Berlin",
        "location": "10115 Berlin",
        "source": "Azubiyo",
        "start_date": "2027-08-01",
        "email": "bewerbung@mueller-back.test",
        "published_date": "2026-12-02",
        "scraped_at": "2026-12-11T12:00:00",
        "job_listing_url": "https://azubiyo.de/anzeige/99",
    }
    merged = merge_vacancies([left], [right])
    assert len(merged) == 1
    assert merged[0]["email"] == "bewerbung@mueller-back.test"
    # Semantically distinct fields stay separate
    assert merged[0]["published_date"] == "2026-12-01"
    assert merged[0]["scraped_at"] == "2026-12-10T10:00:00"
    assert merged[0]["company"] != merged[0]["arbeitsgeber"] or merged[0]["arbeitsgeber"] == "Bäckerei Müller GmbH"


def test_cross_source_dedup_merges_on_matching_employer_domain():
    left = {
        "title": "Koch Ausbildung",
        "company": "Hotel Adlon Kempinski AG",
        "city": "Berlin",
        "employer_website": "https://www.adlon-kempinski.test",
        "source": "Arbeitsagentur",
        "start_date": "2027-08-01",
        "job_listing_url": "https://arbeitsagentur.de/jobdetail/111-222-S",
    }
    right = {
        "title": "Koch Ausbildung",
        "company": "Hotel Adlon Kempinski e.K.",
        "city": "",
        "employer_website": "https://adlon-kempinski.test/karriere",
        "source": "IHK",
        "start_date": "2027-08-01",
        "job_listing_url": "https://ihk.de/offer/555",
    }
    merged = merge_vacancies([left], [right])
    assert len(merged) == 1


def test_same_company_different_city_must_not_merge():
    berlin = {
        "title": "Ausbildung zum Koch (m/w/d)",
        "company": "Bäckerei Müller GmbH",
        "city": "Berlin",
        "location": "10115 Berlin",
        "source": "Ausbildung.de",
        "job_listing_url": "https://ausbildung.de/stellen/berlin-1",
    }
    munich = {
        "title": "Ausbildung zum Koch (m/w/d)",
        "company": "Bäckerei Müller GmbH",
        "city": "München",
        "location": "80331 München",
        "source": "Azubiyo",
        "job_listing_url": "https://azubiyo.de/anzeige/munich-2",
    }
    merged = merge_vacancies([berlin], [munich])
    assert len(merged) == 2

    filtered = filter_and_deduplicate_jobs([berlin, munich], keyword="Koch", location="")
    assert len(filtered) == 2


def test_never_merges_on_company_name_alone_without_city_or_domain():
    a = {"title": "Koch Ausbildung", "company": "Gasthof Zur Post GmbH", "source": "SourceA"}
    b = {"title": "Koch Ausbildung", "company": "Gasthof Zur Post e.K.", "source": "SourceB"}
    assert len(merge_vacancies([a], [b])) == 2


def test_flag_disabled_turns_off_fuzzy_dedup():
    left = {
        "title": "Koch Ausbildung",
        "company": "Bäckerei Müller GmbH",
        "city": "Berlin",
        "location": "10115 Berlin",
        "source": "Ausbildung.de",
    }
    right = {
        "title": "Koch Ausbildung",
        "company": "Baeckerei Mueller UG",
        "city": "Berlin",
        "location": "10115 Berlin",
        "source": "Azubiyo",
    }
    with patch.object(config, "FUZZY_EMPLOYER_DEDUP_ENABLED", False):
        assert len(merge_vacancies([left], [right])) == 2


def test_employer_cache_fuzzy_lookup_requires_matching_city_or_domain():
    cache = EmployerDomainCache(persistent_cache=_DummyPersistentCache())
    cache.put(
        company="Bäckerei Müller GmbH",
        city="Berlin",
        url_or_domain="https://baeckerei-mueller.test",
        data={"email": "jobs@baeckerei-mueller.test", "employer_website": "https://baeckerei-mueller.test"},
    )
    # Same city + umlaut/legal form variant -> hit
    hit = cache.get(company="Baeckerei Mueller GmbH & Co. KG", city="Berlin")
    assert hit is not None
    assert hit["email"] == "jobs@baeckerei-mueller.test"

    # Different city with fuzzy variant -> must NOT hit fuzzy cache
    miss = cache.get(company="Baeckerei Mueller GmbH & Co. KG", city="Hamburg")
    assert miss is None
