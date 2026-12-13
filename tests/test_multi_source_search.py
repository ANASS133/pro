import itertools
import json
import threading
import time
from unittest.mock import Mock, patch

import pytest

from services import multi_source_search as multi
from services.search_sources import SOURCES, parse_sources, validate_settings, ControlledSession

ALL_COMBINATIONS = [list(combination) for count in range(len(SOURCES) + 1) for combination in itertools.combinations(SOURCES, count)]


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(multi, "readiness", lambda key: (True, "test adapter"))
    monkeypatch.setattr(multi.SourceRun, "sync_results", lambda self: None)
    monkeypatch.setattr(multi, "RUNS", {})


@pytest.mark.parametrize("selected", ALL_COMBINATIONS, ids=lambda ids: "+".join(ids) or "none")
@pytest.mark.parametrize("execution", ["parallel", "sequential"])
def test_every_combination_dispatches_only_selected_engines(selected, execution, monkeypatch):
    """Exercise real source routing with every external fetch boundary mocked."""
    import services.search_engine as engine
    monkeypatch.setattr(engine, "search_cache", {})
    targets = {
        "google_maps": "services.gosom_maps_scraper.GosomMapsScraper.search_businesses",
        "linkedin": "services.linkedin_jobspy_scraper.LinkedInJobSpyScraper.fetch_jobs",
        "arbeitsagentur": "services.bundesapi_discovery.BundesAPIAusbildungScraper.fetch_all_jobs",
        "arbeitsagentur_scraper": "scraper.enhanced_api_scraper.EnhancedJobScraper.fetch_all_jobs",
        "ausbildung_de": "scraper.ausbildung_de_scraper.AusbildungDeScraper.fetch_jobs",
        "azubiyo": "scraper.azubiyo_scraper.AzubiyoScraper.fetch_jobs",
        "aubi_plus": "scraper.aubi_plus_scraper.AubiPlusScraper.fetch_jobs",
        "ihk": "scraper.ihk_scraper.IhkScraper.fetch_jobs",
    }
    from contextlib import ExitStack
    with ExitStack() as stack:
        mocks = {key: stack.enter_context(patch(target, return_value=[])) for key, target in targets.items()}
        stack.enter_context(patch("services.gosom_maps_scraper.GosomMapsScraper.run_queries", side_effect=AssertionError("Unmocked Maps execution")))
        rows, audit = engine._fetch_combined_jobs("Koch", "München", sources=selected,
            source_settings={}, execution_mode=execution, return_audit=True)
    assert {key for key, mock in mocks.items() if mock.called} == set(selected)
    assert all(mock.call_count == int(key in selected) for key, mock in mocks.items())
    assert set(audit["dashboard"]["portals"]) == set(selected)
    assert audit["dashboard"]["workers"]["total"] == len(selected)


def make_run(selected, runner, mode="parallel", **kwargs):
    return multi.SourceRun(selected, {}, mode, {"keyword": "Koch", "location": "München"}, runner, **kwargs)


def test_parallel_overlaps_and_sequential_is_ordered():
    active = set()
    overlap = []
    lock = threading.Lock()
    def runner(key, *_):
        with lock:
            active.add(key)
            overlap.append(len(active))
        time.sleep(.02)
        with lock:
            active.remove(key)
        return [], {}
    make_run(["linkedin", "ihk"], runner).execute()
    assert max(overlap) == 2
    overlap.clear()
    make_run(["linkedin", "ihk"], runner, "sequential").execute()
    assert max(overlap) == 1


def test_cancel_one_source_and_retry_does_not_restart_sibling():
    started, release = threading.Event(), threading.Event()
    calls = []
    def runner(key, config, cancel, *_):
        calls.append(key)
        if key == "linkedin" and calls.count(key) == 1:
            started.set()
            cancel.wait(2)
            release.wait(2)
        return [{"title": "Koch", "company": key, "city": "München", "source": key}], {}
    run = make_run(["linkedin", "ihk"], runner)
    worker = threading.Thread(target=run.execute)
    worker.start()
    assert started.wait(1)
    assert run.cancel("linkedin")
    with pytest.raises(ValueError, match="Wait"):
        run.retry("linkedin")
    release.set()
    worker.join(2)
    assert run.snapshot()["portals"]["linkedin"]["state"] == "cancelled"
    assert run.snapshot()["portals"]["ihk"]["state"] == "completed"
    run.retry("linkedin")
    deadline = time.monotonic() + 2
    while run.inflight and time.monotonic() < deadline:
        time.sleep(.01)
    assert calls.count("ihk") == 1 and calls.count("linkedin") == 2
    assert run.snapshot()["portals"]["linkedin"]["state"] == "completed"


def test_blocked_source_never_invokes_runner(monkeypatch):
    monkeypatch.setattr(multi, "readiness", lambda key: (key != "arbeitsagentur", "Authorization required"))
    runner = Mock(return_value=([], {}))
    state = make_run(["arbeitsagentur", "ihk"], runner).execute()
    assert [c.args[0] for c in runner.call_args_list] == ["ihk"]
    assert state["portals"]["arbeitsagentur"]["state"] == "blocked"


def test_source_attribution_and_potential_employer_separation():
    job = {"title": "Koch", "company": "Hotel", "city": "München", "start_date": "2027-08-01"}
    rows = multi.merge_source_results({"linkedin": [job], "ihk": [job], "google_maps": [job]})
    assert len(rows) == 2
    vacancy = next(row for row in rows if row["opportunity_type"] == "PUBLISHED_VACANCY")
    assert set(vacancy["source_ids"]) == {"linkedin", "ihk"}
    assert "LinkedIn" in vacancy["source"] and "IHK" in vacancy["source"]


@pytest.mark.parametrize("selected,settings", [(["bad"], {}), (["ihk"], {"ihk": {"limit": -1}}),
    (["google_maps"], {"google_maps": {"publication_days": 7}}), (["ihk"], {"ihk": {"concurrency": 2}}),
    (["linkedin"], {"linkedin": {"interval": 0}}), (["arbeitsagentur"], {"arbeitsagentur": {"publication_days": 101}})])
def test_settings_reject_unsupported_or_unsafe_controls(selected, settings):
    with pytest.raises(ValueError):
        validate_settings(selected, settings)


def test_source_settings_reach_each_runner():
    seen = {}
    def runner(key, config, *_):
        seen[key] = config
        return [], {}
    run = multi.SourceRun(["linkedin", "google_maps"], {"linkedin": {"limit": 7, "interval": 4, "publication_days": 7, "timeout": 25},
        "google_maps": {"limit": 12, "concurrency": 3}}, "sequential", {"keyword": "Koch", "location": ""}, runner)
    run.execute()
    assert seen["linkedin"]["limit"] == 7 and seen["linkedin"]["interval"] == 4
    assert seen["google_maps"]["concurrency"] == 3


def test_http_cancel_prevents_new_requests():
    event = threading.Event()
    event.set()
    session = ControlledSession(event)
    with patch("requests.Session.request") as request:
        with pytest.raises(Exception, match="cancelled"):
            session.get("https://example.test")
        request.assert_not_called()


@pytest.mark.parametrize("execution", ["parallel", "sequential"])
def test_parent_cancel_before_dispatch_starts_no_engine(execution):
    cancelled = threading.Event()
    cancelled.set()
    runner = Mock(return_value=([], {}))
    state = make_run(["linkedin", "ihk"], runner, execution, parent_cancel=cancelled).execute()
    runner.assert_not_called()
    assert all(p["state"] == "cancelled" for p in state["portals"].values())


def test_rate_limit_cooldown_prevents_immediate_retry():
    run = make_run(["ihk"], Mock(return_value=([], {})))
    run.portals["ihk"].update(state="blocked", status="blocked")
    run.events["ihk"].retry_until = time.time() + 60
    with pytest.raises(ValueError, match="Retry-After"):
        run.retry("ihk")


def test_retry_stays_sequential_while_sibling_is_active():
    active, overlap = set(), []
    sibling_started, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    def runner(key, *_):
        with lock:
            active.add(key)
            overlap.append(len(active))
        if key == "ihk":
            sibling_started.set()
            release.wait(2)
        with lock:
            active.remove(key)
        return [], {}
    run = make_run(["linkedin", "ihk"], runner, "sequential")
    run.portals["linkedin"].update(state="failed", status="failed")
    sibling = threading.Thread(target=run._attempt, args=("ihk",))
    sibling.start()
    assert sibling_started.wait(1)
    run.retry("linkedin")
    release.set()
    sibling.join(2)
    deadline = time.monotonic() + 2
    while run.inflight and time.monotonic() < deadline:
        time.sleep(.01)
    assert max(overlap) == 1


@pytest.mark.parametrize('selected', [[], ['arbeitsagentur_scraper'], ['arbeitsagentur'], ['arbeitsagentur_scraper', 'arbeitsagentur']])
def test_original_scraper_never_switches_to_bundesapi_and_shared_jobs_deduplicate(selected, monkeypatch):
    import services.search_engine as engine
    monkeypatch.setattr(engine, 'search_cache', {})
    job = {'title': 'Ausbildung Koch', 'company': 'Hotel Beispiel', 'city': 'München',
           'location': 'München', 'reference': '10000-12345-S', 'start_date': '2027-08-01',
           'url': 'https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-12345-S'}
    with patch('services.bundesapi_client.authorization_status', return_value={'enabled': True}), patch(
        'scraper.enhanced_api_scraper.EnhancedJobScraper.fetch_all_jobs', side_effect=lambda *a, **kw: [dict(job)]) as original, patch(
        'services.bundesapi_discovery.BundesAPIAusbildungScraper.fetch_all_jobs', side_effect=lambda *a, **kw: [dict(job)]) as api:
        rows, audit = engine._fetch_combined_jobs('Koch', 'München', sources=selected, return_audit=True)
    assert original.call_count == int('arbeitsagentur_scraper' in selected)
    assert api.call_count == int('arbeitsagentur' in selected)
    assert set(audit['dashboard']['portals']) == set(selected)
    if selected:
        assert len(rows) == 1
        assert set(rows[0]['source_ids']) == set(selected)
    if len(selected) == 2:
        assert 'Original Scraper' in rows[0]['source'] and 'BundesAPI' in rows[0]['source']
