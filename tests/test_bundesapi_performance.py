import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import Mock, patch

import pytest

from services import bundesapi_transport as transport
from services.bundesapi_client import BundesAPIClient, BundesAPIError, normalize_job
from services.bundesapi_discovery import BundesAPIDiscovery, catalog_queries, validate_filters
from services.bundesapi_settings import set_authorization
from test_bundesapi import vacancy, response


@pytest.fixture
def authorized():
    set_authorization(True)


class Client:
    pages, details_by_ref, calls = {}, {}, []

    def __init__(self, cancel_event):
        self.cancel = cancel_event

    def search(self, keyword, page, **kwargs):
        self.calls.append(("search", page))
        return self.pages[page]

    def details(self, reference):
        self.calls.append(("detail", reference))
        return self.details_by_ref[reference]


@pytest.fixture
def engine(tmp_path, authorized):
    Client.calls, Client.pages, Client.details_by_ref = [], {}, {}
    return BundesAPIDiscovery(tmp_path / "jobs.sqlite3", client_factory=Client)


def seed(rows, page_size=2):
    Client.pages = {i // page_size + 1: {"ergebnisliste": rows[i:i + page_size], "maxErgebnisse": len(rows)}
                    for i in range(0, len(rows), page_size)}
    Client.details_by_ref = {row["referenznummer"]: row for row in rows}


def run(engine, **filters):
    return engine.create({"category_ids": [catalog_queries()[0]["id"]], "page_size": 2,
                          "crawl_websites": False, **filters}, background=False)


def client(*responses, **kwargs):
    session = Mock(headers={})
    session.get.side_effect = responses
    obj = BundesAPIClient(session=session, **kwargs)
    obj._wait = Mock()
    return obj


def test_listing_pages_are_committed_before_any_detail_request(engine):
    seed([vacancy(f"10000-{i}-S") for i in range(4)])
    observations = []
    def progress(data):
        if data["jobs_delta"] and data["phase"] == "discovery":
            rows = engine.status(data["checkpoint_id"], include_results=True)["results"]
            observations.append(len(rows))
            assert all(row["detail_status"] == "pending" for row in rows)
            assert all(kind == "search" for kind, value in Client.calls)
    engine.progress_callback = progress
    state = run(engine)
    assert observations == [2, 4]
    assert Client.calls[:2] == [("search", 1), ("search", 2)]
    assert state["result_count"] == 4


def test_no_details_requested_for_definitely_rejected_or_duplicate_listings(engine):
    valid = vacancy()
    seed([valid, valid, vacancy("10000-old-S", start="2026-01-01"),
          vacancy("10000-foreign-S", stellenlokationen=[{"adresse": {"land": "OESTERREICH"}}]),
          vacancy("10000-expired-S", veroeffentlichungszeitraum={"bis": "2020-01-01"})])
    state = run(engine)
    assert state["duplicates"] == 1
    assert [ref for kind, ref in Client.calls if kind == "detail"] == [valid["referenznummer"]]


def test_explicit_cap_refills_from_saved_page_after_withdrawn_detail(engine):
    rows = [vacancy(f"10000-{i}-S") for i in range(4)]
    seed(rows, page_size=4)
    Client.details_by_ref[rows[0]["referenznummer"]] = None
    state = run(engine, page_size=4, max_results=2)
    saved = engine.status(state["id"], include_results=True)
    assert saved["result_count"] == 2 and saved["status"] == "limited"
    assert {row["reference"] for row in saved["results"]} == {rows[1]["referenznummer"], rows[2]["referenznummer"]}
    assert [value for kind, value in Client.calls if kind == "search"] == [1]


def test_newly_resolved_unknown_start_does_not_exceed_result_cap(engine):
    rows = [vacancy("10000-unknown-S", start=""), vacancy("10000-b-S"), vacancy("10000-c-S")]
    seed(rows, page_size=3)
    Client.details_by_ref[rows[0]["referenznummer"]] = vacancy("10000-unknown-S")
    counts = []
    engine.progress_callback = lambda progress: counts.append(progress["total_fetched"])
    state = run(engine, page_size=3, max_results=2)
    assert state["result_count"] == 2 and max(counts) == 2
    assert {row["reference"] for row in engine.status(state["id"], include_results=True)["results"]} == {"10000-unknown-S", "10000-b-S"}


def test_cancellation_returns_immediately_with_durable_previews_while_http_is_in_flight(engine):
    rows = [vacancy(), vacancy("10000-next-S")]
    seed(rows)
    entered, release = threading.Event(), threading.Event()
    class BlockingClient(Client):
        def details(self, reference):
            entered.set()
            assert release.wait(5)
            return super().details(reference)
    engine.client_factory = BlockingClient
    state = engine.create({"category_ids": [catalog_queries()[0]["id"]]}, background=True)
    try:
        assert entered.wait(3)
        started = time.perf_counter()
        assert engine.cancel(state["id"])
        assert time.perf_counter() - started < .25
        saved = engine.status(state["id"], include_results=True)
        assert len(saved["results"]) == 2
        assert saved["cancellation_requested"] is True
    finally:
        release.set()
    deadline = time.monotonic() + 3
    while state["id"] in engine.workers and time.monotonic() < deadline:
        time.sleep(.01)
    assert engine.status(state["id"])["status"] == "cancelled"


def test_cache_reused_across_clients_and_changed_listing_invalidates_it(authorized):
    raw = vacancy()
    first = client(response(data=raw))
    first.details(raw["referenznummer"], listing={"modifikationsTimestamp": "v1"})
    first.close()
    second = client(response(data={**raw, "stellenangebotsTitel": "Updated title"}))
    assert second.details(raw["referenznummer"], listing={"modifikationsTimestamp": "v1"}) == raw
    second.session.get.assert_not_called()
    assert second.metrics["cache_hits"] == 1
    assert second.details(raw["referenznummer"], listing={"modifikationsTimestamp": "v2"})["stellenangebotsTitel"] == "Updated title"
    assert second.session.get.call_count == 1
    second.close()


def test_expired_detail_and_withdrawn_negative_cache_have_bounded_lifetimes(authorized):
    raw = vacancy()
    obj = client(response(data=raw), response(404))
    obj.details(raw["referenznummer"])
    with obj.detail_cache._db() as db:
        db.execute("UPDATE details SET expires=0")
    assert obj.details(raw["referenznummer"]) is None
    assert obj.details(raw["referenznummer"]) is None
    assert obj.session.get.call_count == 2
    expires = obj.detail_cache._db().execute("SELECT expires FROM details").fetchone()[0]
    assert 0 < expires - time.time() <= 60
    obj.close()


def test_cache_does_not_override_authorization_revocation(authorized):
    raw = vacancy()
    obj = client(response(data=raw))
    obj.details(raw["referenznummer"])
    set_authorization(False)
    with pytest.raises(BundesAPIError, match="disabled"):
        obj.details(raw["referenznummer"])
    assert obj.session.get.call_count == 1
    obj.close()


@pytest.mark.parametrize("cached", ['{"referenznummer":"wrong-reference"}', 'not-json'])
def test_damaged_or_mismatched_cache_entry_is_refetched(authorized, cached):
    raw = vacancy()
    obj = client(response(data=raw))
    with obj.detail_cache._db() as db:
        db.execute("INSERT INTO details VALUES (?, ?, ?, ?)", (raw["referenznummer"], cached, time.time() + 60, ""))
    assert obj.details(raw["referenznummer"]) == raw
    assert obj.session.get.call_count == 1
    obj.close()


def test_pool_is_bounded_and_transport_has_no_hidden_retries():
    obj = BundesAPIClient(cache=False)
    adapter = obj.session.get_adapter("https://rest.arbeitsagentur.de/")
    assert adapter._pool_maxsize == 1 and adapter._pool_block is True
    assert adapter.max_retries.total == 0
    obj.close()


def test_spacing_uses_start_times_not_response_time_plus_interval(authorized, monkeypatch):
    clock, starts = [0.0], []
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    obj = client(cache=False)
    obj._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    def get(*args, **kwargs):
        starts.append(clock[0])
        clock[0] += .3
        return response(data={"ergebnisliste": [], "maxErgebnisse": 0})
    obj.session.get.side_effect = get
    obj.search("Koch")
    obj.search("Koch")
    assert starts == pytest.approx([0, 1])


def test_original_and_bundesapi_sources_share_the_upstream_request_budget(authorized, monkeypatch):
    clock, starts = [100.0], []
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    data = {"ergebnisliste": [], "maxErgebnisse": 0}
    obj = client(cache=False)
    obj._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    def get(*args, **kwargs):
        starts.append(clock[0])
        return response(data=data)
    obj.session.get.side_effect = get
    original = transport.source_session(threading.Event(), 1, 30)
    original._wait = obj._wait
    obj.search("Koch")
    with patch("requests.Session.request", side_effect=get):
        original.get("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs")
    obj.search("Koch")
    original.close()
    assert starts == pytest.approx([100, 101, 102])


def test_retry_after_cooldown_survives_retry_exhaustion_and_is_shared(authorized, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    budget = transport.RequestBudget()
    first = client(response(429, headers={"Retry-After": "12"}), retries=0, cache=False, budget=budget)
    first._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    with pytest.raises(BundesAPIError, match="retry budget"):
        first.search("Koch")
    second = client(response(data={"ergebnisliste": [], "maxErgebnisse": 0}), cache=False, budget=budget)
    second._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    second.search("Koch")
    assert clock[0] >= 12


def test_http_date_retry_after_is_respected(authorized):
    header = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=20), usegmt=True)
    obj = client(response(429, headers={"Retry-After": header}), response(data={"ergebnisliste": [], "maxErgebnisse": 0}), cache=False)
    obj.search("Koch")
    assert max(call.args[0] for call in obj._wait.call_args_list) >= 18


def test_success_response_retry_after_applies_to_next_request(authorized, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    data = {"ergebnisliste": [], "maxErgebnisse": 0}
    obj = client(response(data=data, headers={"Retry-After": "5"}), response(data=data), cache=False)
    obj._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    obj.search("Koch")
    obj.search("Koch")
    assert clock[0] >= 5


def test_api_redirect_is_not_followed_or_retried(authorized):
    obj = client(response(302, headers={"Location": "https://other.test"}), cache=False)
    with pytest.raises(BundesAPIError, match="redirect"):
        obj.search("Koch")
    assert obj.session.get.call_count == 1
    assert obj.session.get.call_args.kwargs["allow_redirects"] is False


def test_multiple_clients_never_have_more_than_one_active_http_request(authorized):
    active, peak = [0], [0]
    lock = threading.Lock()
    def get(*args, **kwargs):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(.01)
        with lock:
            active[0] -= 1
        return response(data={"ergebnisliste": [], "maxErgebnisse": 0})
    clients = [client(cache=False), client(cache=False)]
    for obj in clients:
        obj.session.get.side_effect = get
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda obj: obj.search("Koch"), clients))
    assert peak[0] == 1


def test_empty_listing_normalization_does_not_parse_html():
    with patch("bs4.BeautifulSoup") as soup:
        assert normalize_job(vacancy())["reference"] == "10000-123-S"
        soup.assert_not_called()


def test_json_discovery_never_starts_browser_or_contact_extractor(engine):
    seed([vacancy()])
    with patch("subprocess.Popen", side_effect=AssertionError("Browser process not permitted")), patch(
            "scraper.arbeitsagentur_extractor.ArbeitsagenturDetailExtractor", side_effect=AssertionError("No legacy enrichment")):
        assert run(engine)["status"] == "completed"


def test_explicit_enrichment_uses_saved_rows_without_refetching_api(engine):
    seed([vacancy(arbeitgeberWebsite="https://example.test")])
    state = run(engine)
    calls = list(Client.calls)
    engine.crawler = Mock()
    engine.crawler.crawl_website.return_value = {"emails": ["jobs@example.test"]}
    with patch("subprocess.Popen", side_effect=AssertionError("No browser")):
        engine.enrich(state["id"], background=False)
    saved = engine.status(state["id"], include_results=True)
    assert Client.calls == calls
    assert saved["enrichment_deferred"] is False
    assert saved["results"][0]["email"] == "jobs@example.test"
    assert saved["metrics"]["enrichment_seconds"] >= 0


def test_shared_employer_crawl_reused_only_for_matching_employer_identity(engine):
    seed([vacancy(arbeitgeberWebsite="https://example.test"), vacancy("10000-next-S", arbeitgeberWebsite="https://example.test")])
    engine.crawler = Mock()
    engine.crawler.crawl_website.return_value = {"emails": ["jobs@example.test"]}
    state = run(engine, crawl_websites=True)
    assert state["result_count"] == 2
    assert engine.crawler.crawl_website.call_count == 1


def test_combined_run_persists_partial_rows_and_final_filter_replaces_previews(tmp_path, monkeypatch):
    from services import multi_source_search as multi
    import services.search_state as search_state
    monkeypatch.setattr(multi, "readiness", lambda key: (True, "authorized"))
    first, second = normalize_job(vacancy()), normalize_job(vacancy("10000-next-S"))
    saved = []
    def runner(key, settings, event, progress, kwargs):
        progress({"source_results": {key: {"upserts": [first, second], "removed_references": []}}})
        saved.append(len(search_state.search_runs["stream"]["jobs"]))
        progress({"source_results": {key: {"upserts": [], "removed_references": [first["reference"]]}}})
        saved.append(len(search_state.search_runs["stream"]["jobs"]))
        return [], {}  # The final relevance filter rejects the remaining preview.
    events = []
    run = multi.SourceRun(["arbeitsagentur"], {}, "parallel", {"keyword": "Koch", "location": ""}, runner,
                          run_id="stream", progress=events.append)
    state = run.execute()
    assert saved == [2, 1]
    assert state["jobs"] == []
    final_change = [event["source_results"]["arbeitsagentur"] for event in events if event.get("source_results")][-1]
    assert final_change["upserts"] == []
    assert final_change["removed_references"] == [second["reference"]]


def test_combined_run_retains_previews_when_details_later_fail(monkeypatch):
    from services import multi_source_search as multi
    monkeypatch.setattr(multi, "readiness", lambda key: (True, "authorized"))
    row = {**normalize_job(vacancy()), "detail_status": "pending", "extraction_status": "details_pending"}
    def runner(key, settings, event, progress, kwargs):
        progress({"source_results": {key: {"upserts": [row], "removed_references": []}}})
        return [], {"dashboard": {"portals": {key: {"state": "failed"}}}}
    run = multi.SourceRun(["arbeitsagentur"], {}, "parallel", {"keyword": "Koch", "location": ""}, runner)
    state = run.execute()
    assert len(state["jobs"]) == 1
    assert state["jobs"][0]["detail_status"] == "pending"
    assert state["portals"]["arbeitsagentur"]["state"] == "failed"


def test_cached_stream_bursts_keep_rows_current_without_rewriting_all_search_runs_per_row(monkeypatch):
    from services import multi_source_search as multi
    import services.search_state as state
    monkeypatch.setattr(multi, "readiness", lambda key: (True, "authorized"))
    monkeypatch.setattr(multi.time, "monotonic", lambda: 100.0)
    write = Mock()
    monkeypatch.setattr(state, "_save_search_runs_to_disk", write)
    rows = [normalize_job(vacancy(f"10000-{i}-S")) for i in range(10)]
    def runner(key, settings, event, progress, kwargs):
        for index, row in enumerate(rows):
            progress({"source_results": {key: {"upserts": [row], "removed_references": []}}})
            assert len(state.search_runs["cached-stream"]["jobs"]) == index + 1
        return rows, {}
    run = multi.SourceRun(["arbeitsagentur"], {}, "parallel", {"keyword": "Koch", "location": ""}, runner, run_id="cached-stream")
    assert len(run.execute()["jobs"]) == 10
    assert write.call_count == 3  # First publication, source completion, run completion.


def test_legacy_checkpoint_preserves_rows_and_resumes_saved_page_without_refetch(engine):
    rows = [vacancy(), vacancy("10000-next-S")]
    seed(rows)
    filters = validate_filters({"category_ids": [catalog_queries()[0]["id"]], "crawl_websites": False})
    old = {"id": "legacy", "status": "cancelled", "filters": filters, "queries": catalog_queries(filters["category_ids"]),
           "query_index": 0, "page": 1, "item_index": 1, "pending_page": {"ergebnisliste": rows, "maxErgebnisse": 2},
           "persisted_refs": 1, "persisted_results": 1, "result_count": 1, "scanned": 1, "rejected": 0,
           "duplicates": 0, "pages_fetched": 1, "detail_missing": 0, "enrichment_errors": 0,
           "coverage": [], "page_signatures": [], "last_error": ""}
    original = json.dumps(normalize_job(rows[0]))
    with engine._connect() as db, db:
        db.execute("INSERT INTO discovery_jobs VALUES (?, ?)", ("legacy", json.dumps(old)))
        db.execute("INSERT INTO discovery_results VALUES (?, ?, ?)", ("legacy", 0, original))
        db.execute("INSERT INTO discovery_seen VALUES (?, ?)", ("legacy", rows[0]["referenznummer"]))
    engine.resume("legacy", background=False)
    assert engine.status("legacy")["result_count"] == 2
    assert all(kind != "search" for kind, value in Client.calls)
    with engine._connect() as db:
        assert db.execute("SELECT data FROM discovery_results WHERE job_id='legacy' AND position=0").fetchone()[0] == original
