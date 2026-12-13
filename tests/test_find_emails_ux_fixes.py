"""Tests for Find Emails default source selection and Advanced Filters cleanup."""

import json
import subprocess
from pathlib import Path

import app as flask_app
from services.multi_source_search import SourceRun

ROOT = Path(__file__).resolve().parents[1]


def test_default_source_selection_first_visit_saved_and_intentional_empty():
    script = """
    const { resolveInitialSelection } = require("./static/spa/source-selector.js");
    const defs = {
        google_maps: { ready: true },
        linkedin: { ready: true },
        arbeitsagentur: { ready: false },
        ausbildung_de: { ready: true },
        azubiyo: { ready: true },
        aubi_plus: { ready: true },
        ihk: { ready: true },
    };
    const presets = {
        all: Object.keys(defs),
        job_portals: ["linkedin", "arbeitsagentur", "ausbildung_de", "azubiyo", "aubi_plus", "ihk"],
        google_maps: ["google_maps"],
        linkedin: ["linkedin"],
        none: [],
    };
    const out = {
        first_visit: resolveInitialSelection({}, defs, presets),
        first_visit_all_ready: resolveInitialSelection({}, { ...defs, arbeitsagentur: { ready: true } }, presets),
        saved_prefs: resolveInitialSelection({ sources: ["google_maps", "linkedin"] }, defs, presets),
        intentional_empty: resolveInitialSelection({ sources: [] }, defs, presets),
    };
    console.log(JSON.stringify(out));
    """
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    res = json.loads(proc.stdout.strip())

    # First visit selects all ready/authorized job portals (excludes unauthorized BA & google_maps)
    assert res["first_visit"] == ["linkedin", "ausbildung_de", "azubiyo", "aubi_plus", "ihk"]
    # When BA is authorized/ready, it is automatically included too
    assert "arbeitsagentur" in res["first_visit_all_ready"]
    assert "google_maps" not in res["first_visit_all_ready"]
    # Saved user preferences are preserved
    assert res["saved_prefs"] == ["google_maps", "linkedin"]
    # Intentional deselection of all sources is respected
    assert res["intentional_empty"] == []


def test_advanced_filters_removed_duplicates_and_preserved_global_radius():
    client = flask_app.app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Duplicate per-source controls removed from Advanced Filters
    for removed_id in (
        'id="filter_item_published_since"',
        'id="published_since"',
        'id="filter_item_gmaps_concurrency"',
        'id="gmaps_concurrency"',
        'id="filter_item_linkedin_limit"',
        'id="linkedin_results_wanted"',
    ):
        assert removed_id not in html, f"Redundant control {removed_id} should be removed"

    # Global functional radius filter preserved
    assert 'id="filter_item_radius"' in html
    assert 'id="search_radius"' in html

    # Source-specific settings remain exclusively inside source-selector.js
    js = client.get("/static/spa/source-selector.js").get_data(as_text=True)
    assert 'data-setting="publication_days"' in js
    assert 'data-limit-mode=' in js
    assert 'field(id, "concurrency"' in js


def test_backend_applies_source_settings_and_global_radius():
    captured = {}

    def runner(key, config, _event, _progress, params):
        captured[key] = {"config": config, "radius": params.get("radius")}
        return [], {}

    run = SourceRun(
        ["linkedin", "google_maps"],
        {
            "linkedin": {"limit": 75, "publication_days": 14, "interval": 3},
            "google_maps": {"limit": None, "concurrency": 4},
        },
        "sequential",
        {"keyword": "Koch", "location": "Berlin", "radius": "25"},
        runner,
    )
    run.execute()

    assert captured["linkedin"]["config"]["limit"] == 75
    assert captured["linkedin"]["config"]["publication_days"] == 14
    assert captured["linkedin"]["radius"] == "25"
    assert captured["google_maps"]["config"]["limit"] is None
    assert captured["google_maps"]["config"]["concurrency"] == 4
