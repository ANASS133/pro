"""Contract checks from profession input to displayed category to Maps stdin."""
import json
from unittest.mock import Mock, patch

import pytest
from bs4 import BeautifulSoup

from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.gosom_maps_scraper import (
    GosomMapsScraper, PROFESSION_GMAPS_QUERIES, build_discovery_queries,
    get_profession_search_terms,
)
from services.profession_intelligence import profession_intelligence
from services.profession_query_matching import ALIASES_BY_ORDER, resolve_maps_profession


@pytest.mark.parametrize("entry", AUSBILDUNG_CATALOG, ids=lambda e: e["id"])
def test_all_48_classifier_preview_and_scraper_agree(entry, tmp_path):
    terms = PROFESSION_GMAPS_QUERIES[entry["id"]]
    assert len(terms) >= 4 and len(terms) == len(set(terms))
    assert all("?" not in t and "Ausbildung" not in t and "Spezialbetrieb" not in t and "Fachabteilung" not in t for t in terms)
    with patch.object(profession_intelligence, "_classify_with_ai", side_effect=AssertionError("Known profession must not call AI")):
        classification = profession_intelligence.classify_profession(entry["title"])
    assert classification["catalog_id"] == entry["id"]
    assert [c["category"] for c in classification["employer_categories"]] == terms
    assert [c["search_term"] for c in classification["employer_categories"]] == terms
    assert get_profession_search_terms(entry["title"]) == terms
    expected = [f"{term} München" for term in terms]
    assert [q["query"] for q in build_discovery_queries(entry["title"], "München")] == expected
    scraper = GosomMapsScraper(binary_path=tmp_path / "unused.exe")
    with patch.object(scraper, "run_queries", return_value={"businesses": []}) as runner:
        scraper.search_businesses("München", profession_context=entry["title"])
    assert [q["query"] for q in runner.call_args.args[0]] == expected
    with patch.object(scraper, "run_queries", return_value={"businesses": []}) as runner:
        scraper.search_region({"name": "Bayern", "target_cities": ["München"]}, profession=entry["title"])
    assert [q["query"] for q in runner.call_args.args[0]] == expected


@pytest.mark.parametrize("entry", AUSBILDUNG_CATALOG, ids=lambda e: e["id"])
def test_all_48_prefix_gender_and_synonym_variations(entry):
    title = entry["title"].removeprefix("Ausbildung als ")
    variants = [title, "Lehre als " + title, "Ausbildung zum " + title + " (m/w/d)",
                "Ausbildung als " + title + "/in", *ALIASES_BY_ORDER[entry["order"]]]
    for variant in variants:
        match = resolve_maps_profession(variant)
        assert match and match["id"] == entry["id"], variant
        assert get_profession_search_terms(variant) == PROFESSION_GMAPS_QUERIES[entry["id"]], variant


def test_pflege_assistance_specific_queries_and_typo():
    expected = ["Pflegeheim", "Altenheim", "Krankenhaus", "Ambulante Pflegedienste", "Pflegezentrum",
                "Sozialstation", "Seniorenresidenz", "Rehabilitationsklinik", "Pflegeschule"]
    for text in ("Ausbildung als Pflegefachassistent", "Pflegefachassistentin", "Pflegefachassistent/in",
                 "Pflegefachasistent", "Pflegeassistenz", "Altenpflegehelferin"):
        assert get_profession_search_terms(text) == expected


def test_stale_generic_cache_cannot_override_catalog(monkeypatch):
    monkeypatch.setattr(profession_intelligence, "_cache", {"pflegefachassistent": {
        "source": "heuristic_fallback", "employer_categories": [{"category": "Pflegefachassistent Fachbetrieb"}]}})
    result = profession_intelligence.classify_profession("Ausbildung als Pflegefachassistent")
    assert result["source"] == "profession_gmaps_queries"
    assert result["employer_categories"][0]["category"] == "Pflegeheim"


def test_explicit_custom_selection_and_empty_selection(tmp_path):
    assert get_profession_search_terms("Pflegefachassistent", '["Sozialstation", "Pflegeschule"]') == ["Sozialstation", "Pflegeschule"]
    assert build_discovery_queries("Pflegefachassistent", "Berlin", "[]") == []
    scraper = GosomMapsScraper(binary_path=tmp_path / "unused.exe")
    with patch.object(scraper, "run_queries", return_value={"businesses": []}) as runner:
        scraper.search_businesses("Berlin", categories=[], profession_context="Pflegefachassistent")
    assert runner.call_args.args[0] == []


@pytest.mark.parametrize("location", ["Berlin", "Bayern", ""])
def test_api_preview_equals_execution_plan(location):
    from app import app
    response = app.test_client().get("/api/profession/classify", query_string={
        "keyword": "Ausbildung als Pflegefachassistent", "location": location})
    assert response.status_code == 200
    payload = response.get_json()
    terms = [c["search_term"] for c in payload["employer_categories"]]
    assert terms == get_profession_search_terms("Pflegefachassistent")
    assert payload["search_queries"] == build_discovery_queries("Ausbildung als Pflegefachassistent", location)
    assert set(q["term"] for q in payload["search_queries"]) == set(terms)


def test_search_widget_has_unique_visible_queries():
    from pathlib import Path
    soup = BeautifulSoup(Path("templates/partials/sections/search.html").read_text(encoding="utf-8"), "html.parser")
    assert len(soup.select("#employer_categories_chips")) == 1
    for element_id in ("prof_search_terms_preview", "mon_gmaps_actual_queries", "mon_gmaps_scraper_progress"):
        element = soup.find(id=element_id)
        assert element is not None
        assert not any("display: none !important" in a.get("style", "") or a.has_attr("hidden") for a in element.parents)


def test_subprocess_progress_reports_exact_stdin_queries(tmp_path):
    import io
    binary = tmp_path / "scraper.exe"
    binary.touch()
    queries = build_discovery_queries("Pflegefachassistent", "München")
    process = Mock(stdout=io.StringIO(""), returncode=0)
    process.poll.return_value = 0
    scraper = GosomMapsScraper(binary_path=binary, runs_dir=tmp_path)
    events = []
    with patch("services.gosom_maps_scraper.subprocess.Popen", return_value=process), patch.object(
        scraper, "build_cli_args", return_value=[str(binary)]):
        result = scraper.run_queries(queries, work_dir=tmp_path / "run", on_progress=events.append)
    submitted = (tmp_path / "run" / "queries.txt").read_text(encoding="utf-8").splitlines()
    assert len(submitted) == 9
    assert events[0]["stage"] == "submitted" and events[0]["queries"] == submitted
    assert events[-1]["stage"] == "batch_finished"
    assert result["stats"]["queries_submitted"] == 9


def test_query_progress_reaches_combined_search_dashboard(monkeypatch):
    import services.search_engine as engine
    import importlib
    checkpoint_module = importlib.import_module("services.geographic_checkpoint_manager")
    checkpoints = Mock()
    checkpoints.create_checkpoint.return_value = {}
    monkeypatch.setattr(checkpoint_module, "geographic_checkpoint_manager", checkpoints)
    monkeypatch.setattr(engine, "search_cache", dict(engine.search_cache))
    events = []
    submitted = []

    def fake_run(scraper, queries, **kwargs):
        submitted.extend(q["query"] for q in queries)
        kwargs["on_progress"]({"stage": "submitted", "queries": submitted.copy(), "businesses_found": 0})
        kwargs["on_progress"]({"stage": "scraping", "queries": submitted.copy(), "businesses_found": 2, "emails_found": 1})
        return {"businesses": []}

    with patch.object(GosomMapsScraper, "run_queries", fake_run):
        engine._fetch_combined_jobs("Ausbildung als Pflegefachassistent", "München",
                                   source="google_maps", progress_callback=events.append)
    live = [e["google_maps_metrics"] for e in events if e.get("google_maps_metrics", {}).get("scraper_stage") == "scraping"]
    assert live and live[-1]["submitted_queries"] == submitted
    assert live[-1]["queries_submitted"] == 9
    assert any(e["companies_found"] == 2 and e["batch_emails_found"] == 1 for e in live)
