"""
Integration tests for gosom/google-maps-scraper and OpenStreetMap/Overpass removal.
"""

import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app import app
from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier
from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.gosom_maps_scraper import (
    DEFAULT_BINARY_PATH,
    GosomMapsScraper,
    MAX_CONCURRENCY,
    MIN_CONCURRENCY,
    PROFESSION_GMAPS_QUERIES,
    build_german_queries,
    clamp_concurrency,
    get_profession_search_terms,
    parse_gosom_record,
    parse_results_file,
    sanitize_and_prioritize_emails,
)


def test_binary_exists_responds_to_help_and_is_gitignored():
    assert DEFAULT_BINARY_PATH.exists(), f"Missing executable: {DEFAULT_BINARY_PATH}"
    assert DEFAULT_BINARY_PATH.stat().st_size > 10_000_000

    status = GosomMapsScraper.get_binary_status(force_refresh=True)
    assert status["available"] is True
    assert "-email" in status["supported_flags"]
    assert "-json" in status["supported_flags"]
    assert "-input" in status["supported_flags"]
    assert "-results" in status["supported_flags"]
    assert "-c" in status["supported_flags"]
    assert status["catalog_professions_count"] == 48

    gi = subprocess.run(
        ["git", "check-ignore", "tools/gmaps-scraper/google-maps-scraper.exe"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert gi.returncode == 0


def test_all_48_ausbildungen_have_optimized_german_queries():
    assert len(AUSBILDUNG_CATALOG) == 48
    for entry in AUSBILDUNG_CATALOG:
        cid = entry["id"]
        assert cid in PROFESSION_GMAPS_QUERIES, f"Missing query mapping for {cid}"
        terms = get_profession_search_terms(entry["title"])
        assert len(terms) >= 2
        queries = build_german_queries(entry["title"], "München", max_terms=2, max_cities=1)
        assert len(queries) == 2
        assert all("München" in q["query"] for q in queries)


def test_concurrency_clamping_and_cli_args(tmp_path):
    assert clamp_concurrency(0) == MIN_CONCURRENCY
    assert clamp_concurrency(-5) == MIN_CONCURRENCY
    assert clamp_concurrency(99) == MAX_CONCURRENCY
    assert clamp_concurrency("4") == 4
    assert clamp_concurrency("invalid", default=2) == 2

    args = GosomMapsScraper.build_cli_args(
        binary_path=DEFAULT_BINARY_PATH,
        input_path=tmp_path / "q.txt",
        results_path=tmp_path / "out.json",
        concurrency=99,
        depth=10,
        extract_emails=True,
        output_format="json",
        lang="de",
        exit_on_inactivity="25s",
        resume=True,
    )
    assert args[args.index("-c") + 1] == str(MAX_CONCURRENCY)
    assert args[args.index("-depth") + 1] == "5"
    assert "-json" in args
    assert "-email" in args
    assert "-resume" in args
    assert args[args.index("-lang") + 1] == "de"


def test_jsonl_and_csv_parsing_and_email_prioritization(tmp_path):
    emails = sanitize_and_prioritize_emails(
        ["info@firma.de", "logo@2x.png", "noreply@firma.de", "ausbildung@firma.de", "bewerbung@firma.de"]
    )
    assert emails[0] in ("ausbildung@firma.de", "bewerbung@firma.de")
    assert "info@firma.de" in emails
    assert not any("noreply@" in e or e.endswith(".png") for e in emails)

    jsonl_path = tmp_path / "results.json"
    sample = {
        "title": "Handwerksbäckerei Meier GmbH",
        "category": "Bäckerei",
        "address": "Bäckerstr. 12, 10115 Berlin, Deutschland",
        "complete_address": {"street": "Bäckerstr. 12", "postal_code": "10115", "city": "Berlin"},
        "phone": "+49 30 987654",
        "web_site": "baeckerei-meier.de",
        "emails": ["info@baeckerei-meier.de", "ausbildung@baeckerei-meier.de"],
        "link": "https://www.google.com/maps/place/Meier",
        "review_rating": 4.7,
        "review_count": 88,
        "latitude": 52.53,
        "longitude": 13.38,
        "place_id": "ChIJTest123",
    }
    jsonl_path.write_text(json.dumps(sample) + "\n", encoding="utf-8")
    parsed_json = parse_results_file(jsonl_path, output_format="json")
    assert len(parsed_json) == 1
    assert parsed_json[0]["website"] == "https://baeckerei-meier.de"
    assert parsed_json[0]["email"] == "ausbildung@baeckerei-meier.de"
    assert parsed_json[0]["city"] == "Berlin"
    assert parsed_json[0]["opportunity_type"] == "POTENTIAL_EMPLOYER"

    csv_path = tmp_path / "results.csv"
    csv_path.write_text(
        "title,category,address,phone,web_site,emails,city,place_id\n"
        '"Elektro Schmidt","Elektrobetrieb","Hauptstr 5, 50667 Köln","+49 221 5555","https://elektro-schmidt.de","karriere@elektro-schmidt.de","Köln","PID2"\n',
        encoding="utf-8",
    )
    parsed_csv = parse_results_file(csv_path, output_format="csv")
    assert len(parsed_csv) == 1
    assert parsed_csv[0]["name"] == "Elektro Schmidt"
    assert parsed_csv[0]["email"] == "karriere@elektro-schmidt.de"


def test_verifier_preserves_gosom_emails_and_distinguishes_verified_vs_potential():
    verifier = GoogleMapsAusbildungVerifier()

    # 1. Website missing -> keeps gosom email if present, marks POTENTIAL_EMPLOYER, NOT VERIFIED_AUSBILDUNG
    no_site = {
        "name": "Ohne Website GmbH",
        "website": "",
        "emails": ["bewerbung@ohne-site.de"],
        "email": "bewerbung@ohne-site.de",
    }
    res1 = verifier.verify_business(no_site, profession_keyword="Bäcker")
    assert res1["email"] == "bewerbung@ohne-site.de"
    assert res1["is_verified_vacancy"] is False
    assert res1["opportunity_type"] == "POTENTIAL_EMPLOYER"

    # 2. Website present with matching Ausbildung -> merges gosom email + career email, marks VERIFIED_AUSBILDUNG
    with_vacancy = {
        "name": "Dachdecker Meister GmbH",
        "website": "https://dach-meister.de",
        "emails": ["info@dach-meister.de"],
    }
    html = "<html><body><h1>Karriere</h1><p>Wir bieten Ausbildung als Dachdecker ab September!</p></body></html>"
    with patch.object(verifier, "_fetch_page", return_value=html), patch.object(
        verifier, "discover_career_links", return_value=[]
    ):
        res2 = verifier.verify_business(with_vacancy, profession_keyword="Dachdecker", deep_form_discovery=False)
    assert res2["is_verified_vacancy"] is True
    assert res2["opportunity_type"] == "VERIFIED_AUSBILDUNG"
    assert "info@dach-meister.de" in res2["emails"]

    # 3. Website present without Ausbildung ad -> keeps email, marks POTENTIAL_EMPLOYER
    potential = {
        "name": "Normaler Betrieb GmbH",
        "website": "https://normal-betrieb.de",
        "emails": ["kontakt@normal-betrieb.de"],
    }
    with patch.object(verifier, "_fetch_page", return_value="<html><body><h1>Willkommen</h1></body></html>"), patch.object(
        verifier, "discover_career_links", return_value=[]
    ):
        res3 = verifier.verify_business(potential, profession_keyword="Dachdecker", deep_form_discovery=False)
    assert res3["is_verified_vacancy"] is False
    assert res3["opportunity_type"] == "POTENTIAL_EMPLOYER"
    assert res3["email"] == "kontakt@normal-betrieb.de"


def test_run_queries_resume_skips_completed_and_cancel_works(tmp_path):
    scraper = GosomMapsScraper(runs_dir=tmp_path)
    out_dir = tmp_path / "resume_run"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Pre-seed prior results file as if run was paused and resumed
    (out_dir / "results.json").write_text(
        json.dumps({"title": "Existing Bakery", "web_site": "https://existing.de", "emails": ["info@existing.de"]}) + "\n",
        encoding="utf-8",
    )

    res = scraper.run_queries(
        ["Bäckerei Berlin"],
        work_dir=out_dir,
        completed_queries=["Bäckerei Berlin"],
        resume=True,
    )
    assert res["cancelled"] is False
    assert len(res["businesses"]) == 1
    assert res["businesses"][0]["name"] == "Existing Bakery"


def test_zero_overpass_references_in_production_code():
    res = subprocess.run(
        [
            "git",
            "grep",
            "-n",
            "-i",
            "-E",
            "overpass|openstreetmap",
            "--",
            "app.py",
            "routes/",
            "services/",
            "scraper/",
            "templates/",
            "static/",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 1 and res.stdout.strip() == "", f"Found leftover Overpass refs:\n{res.stdout}"
    assert not Path("scraper/overpass_scraper.py").exists()


def test_flask_engine_status_and_search_cancel_endpoints():
    app.config["TESTING"] = True
    client = app.test_client()

    resp = client.get("/api/google-maps/engine-status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["success"] is True
    assert data["engine"] == "gosom/google-maps-scraper"
    assert data["available"] is True

    cancel_resp = client.post("/api/search/cancel/nonexistent_run_123")
    assert cancel_resp.status_code == 200
    assert cancel_resp.get_json()["success"] is True
