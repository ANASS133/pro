import time
from unittest.mock import MagicMock, patch

import pytest

from scraper.google_maps_ausbildung_verifier import GoogleMapsAusbildungVerifier
from services.gosom_maps_scraper import GosomMapsScraper, build_german_queries, parse_gosom_record


def test_gosom_consolidated_query_generation():
    queries = build_german_queries(
        profession="Ausbildung als Koch",
        location="Berlin",
        custom_categories=["Restaurant", "Hotel", "Catering"],
        max_terms=3,
        max_cities=1,
    )
    assert len(queries) == 3
    assert all("Berlin" in q["query"] for q in queries)


def test_gosom_search_businesses_parses_records():
    rec = parse_gosom_record(
        {
            "title": "Bau & IT Partner GmbH",
            "web_site": "https://bau-it-berlin.de",
            "address": "Friedrichstraße 10, 10117 Berlin",
            "emails": ["info@bau-it-berlin.de", "karriere@bau-it-berlin.de"],
            "phone": "+49 30 123456",
        },
        default_city="Berlin",
    )
    assert rec is not None
    assert rec["name"] == "Bau & IT Partner GmbH"
    assert rec["website"] == "https://bau-it-berlin.de"
    assert rec["email"] == "karriere@bau-it-berlin.de"
    assert rec["city"] == "Berlin"


# ---------------------------------------------------------------------------
# Priority 4: Fast HTTP Verification & Lower Connect Timeout
# ---------------------------------------------------------------------------

def test_verifier_lowered_socket_timeout():
    verifier = GoogleMapsAusbildungVerifier()
    # Default socket timeout lowered from 10 to 6
    assert verifier.timeout <= 6

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = "<html><body><h1>Tech Ausbildung</h1><p>Wir bilden aus: Koch</p></body></html>"

    with patch.object(verifier.session, "get", return_value=mock_resp) as mock_get:
        verifier._fetch_page("https://example.com")
        assert mock_get.call_count == 1
        # Timeout passed as tuple (connect_timeout <= 3.5, read_timeout <= 6.0)
        timeout_arg = mock_get.call_args[1]["timeout"]
        assert isinstance(timeout_arg, tuple)
        assert timeout_arg[0] <= 3.5
        assert timeout_arg[1] <= 6.0


def test_verifier_skips_deep_form_discovery_during_search():
    verifier = GoogleMapsAusbildungVerifier()

    biz = {
        "name": "Testbetrieb GmbH",
        "website": "https://testbetrieb-gmbh.de",
    }

    homepage_html = "<html><body><h1>Karriere</h1><p>Ausbildung zum Koch bei uns!</p></body></html>"

    with patch.object(verifier, "_fetch_page", return_value=homepage_html), \
         patch.object(verifier, "discover_career_links", return_value=[]), \
         patch.object(verifier, "extract_emails_from_html", return_value=[]), \
         patch.object(verifier.form_discovery, "discover_application_form") as mock_discover:

        # In fast search mode, deep_form_discovery=False
        res = verifier.verify_business(biz, profession_keyword="Koch", deep_form_discovery=False)

        assert res.get("is_verified_vacancy") is True
        assert res.get("has_form") is False
        assert res.get("bewerbung_link") == "https://testbetrieb-gmbh.de"
        # Deep form crawler was NOT called during fast search
        mock_discover.assert_not_called()

