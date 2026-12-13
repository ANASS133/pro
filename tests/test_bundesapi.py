import threading
from unittest.mock import Mock

import pytest
import requests

from services.bundesapi_client import BundesAPIClient, BundesAPIError, CollectionCancelled, normalize_job
from services.bundesapi_discovery import BundesAPIDiscovery, catalog_queries, validate_filters
from services.vacancy_identity import merge_vacancies


@pytest.fixture
def authorized():
    from services.bundesapi_settings import set_authorization
    set_authorization(True)


def vacancy(ref="10000-123-S", start="2027-08-01", **extra):
    return {"referenznummer": ref, "stellenangebotsart": "AUSBILDUNG", "firma": "Example GmbH",
            "stellenangebotsTitel": "Ausbildung Fachinformatiker", "eintrittszeitraum": {"von": start},
            "veroeffentlichungszeitraum": {"von": "2026-12-10"},
            "stellenlokationen": [{"adresse": {"ort": "Berlin", "plz": "10115", "land": "DEUTSCHLAND"}}], **extra}


def response(code=200, data=None, headers=None):
    obj = Mock(status_code=code, headers=headers or {})
    obj.json.return_value = data
    if code >= 400:
        obj.raise_for_status.side_effect = requests.HTTPError(str(code))
    return obj


def client_with(*responses):
    session = Mock(headers={})
    session.get.side_effect = list(responses)
    client = BundesAPIClient(session=session, delay=0)
    client._wait = Mock()
    return client


def test_disabled_never_makes_network_call():
    c = client_with()
    with pytest.raises(BundesAPIError, match="disabled"):
        c.search("Koch")
    c.session.get.assert_not_called()


def test_live_contract_headers_params_and_encoding(authorized):
    raw = vacancy()
    c = client_with(response(data={"ergebnisliste": [raw], "maxErgebnisse": 1}), response(data=raw))
    assert c.search("Koch")["maxErgebnisse"] == 1
    params = c.session.get.call_args.kwargs["params"]
    assert params["angebotsart"] == 4 and "wo" not in params
    assert c.session.headers["X-API-Key"] == "jobboerse-jobsuche"
    assert c.details(raw["referenznummer"]) == raw
    assert c.session.get.call_args.args[0].endswith("/pc/v4/jobdetails/MTAwMDAtMTIzLVM%3D")


@pytest.mark.parametrize("code", [401, 403])
def test_denied_access_never_retries(authorized, code):
    c = client_with(response(code))
    with pytest.raises(BundesAPIError, match="denied"):
        c.search("Koch")
    assert c.session.get.call_count == 1


def test_retry_after_respected(authorized):
    c = client_with(response(429, headers={"Retry-After": "12"}), response(data={"ergebnisliste": [], "maxErgebnisse": 0}))
    c.search("Koch")
    assert any(call.args == (12.0,) for call in c._wait.call_args_list)


def test_transient_timeout_retries(authorized):
    c = client_with(requests.Timeout(), response(data={"ergebnisliste": [], "maxErgebnisse": 0}))
    c.search("Koch")
    assert c.session.get.call_count == 2


def test_schema_change_not_silently_empty(authorized):
    c = client_with(response(data={"stellenangebote": []}))
    with pytest.raises(BundesAPIError, match="schema"):
        c.search("Koch")


def test_withdrawn_detail(authorized):
    assert client_with(response(404)).details("10000-123-S") is None


def test_detail_wrong_reference(authorized):
    with pytest.raises(BundesAPIError, match="mismatch"):
        client_with(response(data={"referenznummer": "other"})).details("10000-123-S")


def test_real_shape_normalization_and_contact_evidence():
    r = normalize_job(vacancy(stellenangebotsBeschreibung='<p>Email: jobs@example.de</p><a href="tel:+4912345">Call</a>', externeURL="https://portal.test/listing/1"))
    assert r["start_date"] == "2027-08-01" and r["published_date"] == "2026-12-10"
    assert r["email"] == "jobs@example.de" and r["phone"] == "+4912345"
    assert r["city"] == "Berlin" and r["company"] == "Example GmbH"
    assert not r["direct_application_url"] and not r["has_form"] and not r["email_verified"]


def test_all_48_categories_are_unique():
    queries = catalog_queries()
    assert len(queries) == len({q["id"] for q in queries}) == 48
    assert all(q["keyword"] and not q["keyword"].startswith("Ausbildung als") for q in queries)


@pytest.mark.parametrize("filters", [{"page_size": 101}, {"max_pages": 101}, {"start_from": "soon"},
                                      {"published_since": 101}, {"include_unknown_start": "false"},
                                      {"category_ids": ["wrong"]}, {"other": True}])
def test_filter_validation(filters):
    with pytest.raises(ValueError):
        validate_filters(filters)


class FakeClient:
    pages = {}
    calls = []
    fail_ref = None
    cancel_ref = None

    def __init__(self, cancel_event):
        self.cancel = cancel_event

    def check_cancel(self):
        if self.cancel.is_set():
            raise CollectionCancelled()

    def search(self, keyword, page, **kwargs):
        self.calls.append(page)
        return self.pages[page]

    def details(self, ref):
        if ref == self.cancel_ref:
            self.cancel.set()
            raise CollectionCancelled()
        if ref == self.fail_ref:
            raise BundesAPIError("temporary detail failure")
        return next(r for p in self.pages.values() for r in p["ergebnisliste"] if r["referenznummer"] == ref)


@pytest.fixture
def engine(tmp_path, authorized):
    FakeClient.calls = []
    FakeClient.fail_ref = FakeClient.cancel_ref = None
    FakeClient.pages = {}
    return BundesAPIDiscovery(tmp_path / "checkpoints.sqlite3", client_factory=FakeClient)


def run(engine, **filters):
    return engine.create({"category_ids": [catalog_queries()[0]["id"]], "crawl_websites": False, **filters}, background=False)


def test_pagination_dedupe_and_dates(engine):
    FakeClient.pages = {
        1: {"ergebnisliste": [vacancy(), vacancy("10000-124-S", "2026-08-01")], "maxErgebnisse": 4},
        2: {"ergebnisliste": [vacancy(), vacancy("10000-125-S", "2028-09-01")], "maxErgebnisse": 4}}
    job = run(engine, page_size=2)
    assert job["status"] == "completed" and job["result_count"] == 2
    assert job["duplicates"] == 1 and job["rejected"] == 1
    assert FakeClient.calls == [1, 2]


def test_resume_after_detail_failure_reuses_saved_page(engine):
    FakeClient.pages = {1: {"ergebnisliste": [vacancy(), vacancy("10000-125-S")], "maxErgebnisse": 2}}
    FakeClient.fail_ref = "10000-125-S"
    job = run(engine)
    assert job["status"] == "failed" and job["result_count"] == 2
    assert [row["detail_status"] for row in engine.status(job["id"], include_results=True)["results"]] == ["complete", "pending"]
    FakeClient.fail_ref = None
    restarted = BundesAPIDiscovery(engine.db_path, client_factory=FakeClient)
    restarted.resume(job["id"], background=False)
    state = restarted.status(job["id"])
    assert state["status"] == "completed" and state["result_count"] == 2
    assert FakeClient.calls == [1]


def test_cancellation_retains_cursor_and_can_resume(engine):
    FakeClient.pages = {1: {"ergebnisliste": [vacancy(), vacancy("10000-125-S")], "maxErgebnisse": 2}}
    FakeClient.cancel_ref = "10000-125-S"
    job = run(engine)
    assert job["status"] == "cancelled" and job["result_count"] == 2
    assert [row["detail_status"] for row in engine.status(job["id"], include_results=True)["results"]] == ["complete", "pending"]
    FakeClient.cancel_ref = None
    engine.resume(job["id"], background=False)
    assert engine.status(job["id"])["result_count"] == 2


def test_page_limit_reports_partial_coverage(engine):
    FakeClient.pages = {1: {"ergebnisliste": [vacancy()], "maxErgebnisse": 99999}}
    job = run(engine, page_size=1, max_pages=1)
    assert job["status"] == "limited" and not job["coverage"][0]["complete"]


def test_unknown_foreign_and_expired_are_filtered(engine):
    rows = [vacancy(start=""), vacancy("10000-124-S", veroeffentlichungszeitraum={"bis": "2020-01-01"}),
            vacancy("10000-125-S", stellenlokationen=[{"adresse": {"land": "OESTERREICH"}}])]
    FakeClient.pages = {1: {"ergebnisliste": rows, "maxErgebnisse": 3}}
    assert run(engine)["result_count"] == 0


def test_merge_across_sources_preserves_different_start_years():
    ba = normalize_job(vacancy())
    linkedin = {**ba, "source": "LinkedIn", "reference": "", "refnr": "", "email": "jobs@example.de"}
    rows = merge_vacancies([ba, linkedin])
    assert len(rows) == 1 and rows[0]["email"] == "jobs@example.de"
    other_year = {**linkedin, "start_date": "2028-08-01", "url": "", "job_listing_url": ""}
    assert len(merge_vacancies([ba, other_year])) == 2


def test_results_enrich_without_importing_unrelated_records():
    ba = normalize_job(vacancy())
    old = {**ba, "source": "Google Maps", "phone": "+491234"}
    assert not merge_vacancies([ba], [old, {"company": "Unrelated"}], only_primary=True)[0].get("phone")
    old["is_verified_vacancy"] = True
    assert merge_vacancies([ba], [old, {"company": "Unrelated"}], only_primary=True)[0]["phone"] == "+491234"


def test_cancel_interrupts_rate_wait():
    event = threading.Event()
    event.set()
    with pytest.raises(CollectionCancelled):
        BundesAPIClient(cancel_event=event)._wait(100)


def test_repeated_page_is_failure_with_resume_cursor(engine):
    FakeClient.pages = {p: {"ergebnisliste": [vacancy()], "maxErgebnisse": 3} for p in (1, 2)}
    job = run(engine, page_size=1)
    assert job["status"] == "failed" and "repeated" in job["last_error"]
    assert job["page"] == 2 and job["result_count"] == 1


def test_settings_limits_cannot_be_overridden():
    from services.bundesapi_settings import save_technical
    save_technical({"page_size": 25, "max_pages": 3})
    filters = validate_filters({"page_size": 100, "max_pages": 100})
    assert filters["page_size"] == 25 and filters["max_pages"] == 3


def test_shared_search_dedupe_keeps_distinct_start_years():
    from scraper.search_filter_engine import filter_and_deduplicate_jobs
    base = normalize_job(vacancy())
    other = {**base, "source": "LinkedIn", "start_date": "2028-08-01"}
    assert len(filter_and_deduplicate_jobs([base, other])) == 2


def test_settings_validation_and_separation():
    from services import bundesapi_settings as st
    with pytest.raises(ValueError):
        st.save_technical({"page_size": 1000})
    with pytest.raises(ValueError):
        st.save_technical({"min_interval_seconds": 0})
    with pytest.raises(ValueError):
        st.save_technical({"authorization": True})
    saved = st.save_technical({"min_interval_seconds": 2, "default_max_results": None})
    assert saved["min_interval_seconds"] == 2.0 and saved["default_max_results"] is None
    assert not st.get_authorization()["confirmed"]  # technical changes never authorize
    assert BundesAPIClient(session=Mock(headers={})).delay == 2.0
    st.set_authorization(True)
    assert st.get_authorization()["confirmed_at"]
    st.set_authorization(False)
    assert st.get_authorization() == {"confirmed": False, "confirmed_at": None}
