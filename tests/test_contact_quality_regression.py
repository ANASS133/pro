"""Regression tests for contact extraction quality.

Dataset: the real Hamburg LinkedIn search for "Pflegefachmann" of 2026-12-12
(AutoJob d29fb878): the exported workbook plus the raw extraction records with
their provenance. The fixture folder is git-ignored because it holds personal
contact data; tests that need it are skipped when it is absent.
"""
import json
import re
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from scraper.application_form_discovery import normalize_job_opportunity_row
from services.contact_quality import (
    GENERIC_SALUTATION,
    assess_record,
    auth_or_signup_reason,
    classify_vacancy_type,
    clean_website_url,
    collapse_legacy_greeting,
    quality_metrics,
    website_identity,
)

FIXTURES = Path(__file__).parent / "fixtures" / "hamburg_pflegefachmann_20261212"
WORKBOOK = FIXTURES / "ausbildung_als_pflegefachmann.xlsx"
RAW = FIXTURES / "extraction_progress.json"
needs_dataset = pytest.mark.skipif(not (WORKBOOK.exists() and RAW.exists()),
                                   reason="local regression dataset not present")
COMPLETE_SALUTATION = re.compile(r"^(Sehr geehrte Damen und Herren|Sehr geehrte Frau \S.*|Sehr geehrter Herr \S.*)$")


def workbook_rows():
    df = pd.read_excel(WORKBOOK, dtype=str).fillna("")
    return df.to_dict(orient="records")


def raw_records():
    return json.loads(RAW.read_text(encoding="utf-8"))["jobs"]


@pytest.fixture(scope="module")
def raw_by_company():
    if not RAW.exists():
        pytest.skip("local regression dataset not present")
    out = {}
    for rec in raw_records():
        out.setdefault(rec["company"], []).append(normalize_job_opportunity_row(rec))
    return out


@pytest.fixture(scope="module")
def normalized_workbook():
    if not WORKBOOK.exists():
        pytest.skip("local regression dataset not present")
    return [normalize_job_opportunity_row(r) for r in workbook_rows()]


def _one(raw_by_company, prefix, index=0):
    matches = [rows for name, rows in raw_by_company.items() if name.startswith(prefix)]
    assert matches, prefix
    return matches[0][index]


# ---------------------------------------------------------------------------
# Baseline: what the old pipeline exported (documents the defects)
# ---------------------------------------------------------------------------

@needs_dataset
def test_baseline_workbook_has_the_reported_defects():
    rows = workbook_rows()
    emails = [r["email"] for r in rows if r["email"]]
    assert len(rows) == 28 and len(emails) == 19 and len(set(emails)) == 15
    types = pd.Series([r["email_type"] for r in rows if r["email"]]).value_counts().to_dict()
    assert types == {"impressum": 14, "general": 4, "recruitment": 1}
    assert sum("linkedin.com/signup" in r["direct_application_url"] for r in rows) == 19
    assert any(r["employer_website"].startswith("https://mailto:") for r in rows)
    assert any("Haftungsausschluss" in r["contact_person"] for r in rows)
    assert any(r["anrede"] in {"Sehr geehrte", "Sehr geehrter"} for r in rows)


# ---------------------------------------------------------------------------
# Application links
# ---------------------------------------------------------------------------

@needs_dataset
def test_linkedin_signup_urls_are_never_application_links(normalized_workbook):
    for row in normalized_workbook:
        for field in ("direct_application_url", "form_link", "external_application_url", "career_page_url"):
            assert "linkedin.com" not in row.get(field, ""), (field, row[field])
        assert row["application_method"] != "both" or row["direct_application_url"]
    rejected = [x for r in normalized_workbook for x in r["rejected_contacts"]
                if x["field"] == "direct_application_url"]
    assert len(rejected) == 19 and all("linkedin.com" in x["reason"] for x in rejected)


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/signup/cold-join?source=jobs_registration&session_redirect=https%3A%2F%2Fde.linkedin.com%2Fjobs%2Fview%2Fx",
    "https://www.linkedin.com/login?session_redirect=%2Fjobs%2Fview%2F1",
    "https://www.linkedin.com/authwall?trk=gf&sessionRedirect=x",
    "https://www.linkedin.com/uas/login?session_redirect=x",
    "https://de.indeed.com/account/login?dest=%2Fviewjob",
    "https://accounts.google.com/o/oauth2/auth?client_id=1",
])
def test_auth_and_signup_urls_rejected(url):
    assert auth_or_signup_reason(url)
    from services.data_validator import validate_application_url
    assert validate_application_url(url)[0] is False


def test_employer_portal_login_kept_only_when_login_is_required():
    url = "https://karriere.portal-employer.de/login?ref=123"
    assert auth_or_signup_reason(url, allow_employer_login=True) == ""
    assert auth_or_signup_reason(url)
    base = {"title": "Ausbildung Kaufmann", "company": "Portal Employer GmbH",
            "job_listing_url": "https://www.azubiyo.de/stellenanzeigen/x/", "direct_application_url": url}
    kept = assess_record(dict(base, application_method="portal_login_required"))
    assert kept["direct_application_url"] == url
    dropped = assess_record(dict(base, application_method="external_link"))
    assert dropped["direct_application_url"] == ""


def test_link_types_distinguish_listing_career_external_and_form():
    common = {"title": "Pflegefachkraft", "company": "Helios Kliniken",
              "job_listing_url": "https://www.linkedin.com/jobs/view/1"}
    assert assess_record(dict(common))["application_link_type"] == "listing_only"
    career = assess_record(dict(common, direct_application_url="https://www.helios-gesundheit.de/karriere/"))
    assert career["application_link_type"] == "career_page" and career["career_page_url"]
    ext = assess_record(dict(common, direct_application_url="https://jobs.helios-gesundheit.de/job/12345/apply"))
    assert ext["application_link_type"] == "external_application" and ext["external_application_url"]
    form = assess_record(dict(common, form_link="https://jobs.helios-gesundheit.de/job/12345/apply",
                              direct_application_url="https://jobs.helios-gesundheit.de/job/12345/apply",
                              has_form=True))
    assert form["application_link_type"] == "verified_form" and form["verified_form_url"]


# ---------------------------------------------------------------------------
# Websites
# ---------------------------------------------------------------------------

def test_malformed_mailto_website_is_repaired():
    assert clean_website_url("https://mailto:michael.scheerer@pro-vital.com") == ("", "michael.scheerer@pro-vital.com")
    rec = assess_record({"title": "Pflegefachkraft", "company": "Pro Vital GmbH",
                         "employer_website": "https://mailto:michael.scheerer@pro-vital.com"})
    assert rec["employer_website"] == "" and rec["email"] == "michael.scheerer@pro-vital.com"
    from app import _is_valid_export_url
    assert not _is_valid_export_url("https://mailto:michael.scheerer@pro-vital.com")


@pytest.mark.parametrize("url,company,ok", [
    ("https://katholisches.de/", "Katholisches Marienkrankenhaus gGmbH", False),
    ("https://dsp.de/", "DSP Elbdiakonie gGmbH", False),
    ("https://www.helios.de/start.html", "Helios Kliniken", True),
    ("https://www.schoen-klinik.de/", "Schön Klinik Gruppe", True),
    ("https://www.frankwagner-pflegedomizile.de/alsterdomizil/", "Alsterdomizil Seniorenpflege Gut Wellingsbüttel", True),
    ("https://albertinen.de", "Albertinen Krankenhaus", True),
    ("https://www.linkedin.com/company/x", "Helios Kliniken", False),
])
def test_website_identity(url, company, ok):
    assert website_identity(url, company)[0] is ok


# ---------------------------------------------------------------------------
# Emails
# ---------------------------------------------------------------------------

def test_generic_info_is_not_recruitment_without_context(raw_by_company):
    for row in raw_by_company["Schön Klinik Gruppe"] if "Schön Klinik Gruppe" in raw_by_company else \
            next(v for k, v in raw_by_company.items() if k.startswith("Sch")):
        assert row["email"] == "info@schoen-klinik.de"
        assert row["email_type"] == "impressum" and row["email_status"] == "discovered"
    rec = assess_record({"title": "Pflegefachkraft", "company": "Muster Pflege GmbH",
                         "email": "info@muster-pflege.de", "email_source_section": "job_detail_page",
                         "job_listing_url": "https://www.linkedin.com/jobs/view/9",
                         "description": "Bitte senden Sie Ihre Bewerbungsunterlagen an info@muster-pflege.de"})
    assert rec["email_type"] == "recruitment" and "application instructions" in rec["email_evidence"]


def test_unrelated_third_party_emails_rejected(raw_by_company):
    for prefix, email in (("Katholisches Marien", "info@sarto.de"), ("DSP Elbdiakonie", "hello@dsp.de")):
        row = _one(raw_by_company, prefix)
        assert row["email"] == "" and row["email_status"] == "rejected"
        assert any(x["field"] == "email" and x["value"] == email for x in row["rejected_contacts"])
        assert row["employer_website"] == ""


def test_vacancy_contacts_with_matching_domain_are_verified_recruitment(raw_by_company):
    for prefix, email in (("Pro Vital", "michael.scheerer@pro-vital.com"),
                          ("Albertinen", "melanie.lemke@immanuelalbertinen.de")):
        row = _one(raw_by_company, prefix)
        assert row["email"] == email
        assert row["email_status"] == "verified_recruitment" and row["email_type"] == "recruitment"
    helios = [r for r in raw_by_company["Helios Kliniken"] if r["email"].startswith("ornela")][0]
    assert helios["email_status"] == "verified_recruitment"


def test_vacancy_email_on_unrelated_domain_is_kept_but_not_verified(raw_by_company):
    row = _one(raw_by_company, "Diakonie Schleswig")
    assert row["email"] == "v.mueller@gast-und-krankenhaus.de"
    assert row["email_status"] == "discovered"
    assert "published by the employer in the vacancy" in row["email_evidence"]


@needs_dataset
def test_every_contact_has_source_url_and_evidence(raw_by_company):
    for rows in raw_by_company.values():
        for row in rows:
            if row["email"]:
                assert row["email_source_url"].startswith("http"), row["company"]
                assert row["email_evidence"] and row["email_status"]
            for item in row["rejected_contacts"]:
                assert item["reason"] and "value" in item


# ---------------------------------------------------------------------------
# Contact persons, employer name, salutation
# ---------------------------------------------------------------------------

@needs_dataset
def test_navigation_legal_and_company_text_rejected_as_contact(normalized_workbook):
    names = {r["contact_person"] for r in normalized_workbook}
    for bad in ("Geschichte", "Haftungsausschluss", "Gmbh", "Krankenhaus", "Diakonie Schleswig-Holstein"):
        assert not any(bad in n for n in names), bad
    for row in normalized_workbook:
        assert row["contact_person"] != row["company"]


@needs_dataset
def test_employer_name_preserved(normalized_workbook):
    original = workbook_rows()
    for before, after in zip(original, normalized_workbook):
        assert after["company"] == before["company"]
        assert after["arbeitsgeber"] == before["company"]


@needs_dataset
def test_salutations_are_complete(normalized_workbook, raw_by_company):
    for row in normalized_workbook + [r for rows in raw_by_company.values() for r in rows]:
        assert COMPLETE_SALUTATION.match(row["anrede"]), row["anrede"]
        if row["anrede"] != GENERIC_SALUTATION:
            assert row["contact_person_reliable"] and row["contact_person"].split(" ")[0] in {"Herr", "Frau"}
    assert _one(raw_by_company, "newcare")["anrede"] == "Sehr geehrter Herr Niepaul"
    assert _one(raw_by_company, "Haus Burgwedel")["anrede"] == GENERIC_SALUTATION  # gender unknown


def test_contact_from_unverified_website_dropped(raw_by_company):
    row = _one(raw_by_company, "Katholisches Marien")
    assert row["contact_person"] == ""
    assert any(x["field"] == "contact_person" for x in row["rejected_contacts"])


def test_legacy_greeting_templates_render_once():
    row = {"anrede": "Sehr geehrte Frau Dukic", "arbeitsgeber": "Helios Kliniken", "company": "Helios Kliniken"}
    tpl = "{{anrede}} {{arbeitsgeber}},\n\nhiermit bewerbe ich mich bei {{company}}."
    assert collapse_legacy_greeting(tpl, row).startswith("{{anrede}},")
    from pdf_generator.services.template_service import TemplateService
    assert TemplateService().replace_placeholders(tpl, row, list(row)).startswith("Sehr geehrte Frau Dukic,\n")
    from app import _render_email_template_with_row
    assert _render_email_template_with_row(tpl, row).startswith("Sehr geehrte Frau Dukic,\n")
    old_style = {"anrede": "Sehr geehrte", "arbeitsgeber": "Frau Dukic"}
    assert collapse_legacy_greeting(tpl, old_style) == tpl


# ---------------------------------------------------------------------------
# Vacancy type and export files
# ---------------------------------------------------------------------------

@needs_dataset
def test_hamburg_results_are_direct_employment(normalized_workbook):
    assert {r["vacancy_type"] for r in normalized_workbook} == {"employment"}


@pytest.mark.parametrize("title,source,expected", [
    ("Ausbildung zum Pflegefachmann (m/w/d) 2027", "LinkedIn", "ausbildung"),
    ("Auszubildende Pflegefachfrau", "LinkedIn", "ausbildung"),
    ("Duales Studium Pflege", "LinkedIn", "ausbildung"),
    ("Pflegefachkraft nach abgeschlossener Ausbildung (m/w/d)", "LinkedIn", "employment"),
    ("Pflegefachkraft mit Ausbildung (m/w/d)", "LinkedIn", "employment"),
    ("Kaufmann/-frau für Büromanagement", "Azubiyo", "ausbildung"),
    ("Kaufmann/-frau für Büromanagement", "Arbeitsagentur", "ausbildung"),
])
def test_vacancy_type(title, source, expected):
    assert classify_vacancy_type({"title": title, "source": source}) == expected


@needs_dataset
def test_export_moves_employment_out_of_ausbildung_file(tmp_path, monkeypatch):
    import shutil
    import app as host
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(host, "AUTO_EXTRACTION_EXPORT_DIR", exports)
    monkeypatch.setattr(host, "EXPORT_BACKUP_DIR", tmp_path / "backups")
    shutil.copy(WORKBOOK, exports / "ausbildung_als_pflegefachmann.xlsx")

    path = host._save_auto_extraction_export_records(
        [normalize_job_opportunity_row(r) for r in raw_records()], "Pflegefachmann",
        fallback_slug="x", include_cached_unconfirmed=False)

    assert path.name == "stellen_pflegefachmann.xlsx"
    assert len(pd.read_excel(exports / "ausbildung_als_pflegefachmann.xlsx")) == 0
    employment = pd.read_excel(path, dtype=str).fillna("")
    # Every distinct vacancy is preserved (e.g. both DOMICIL vacancies share one email).
    assert len(employment) == 28
    assert (employment["company"] == "DOMICIL Senioren-Residenzen Hamburg SE").sum() == 2
    assert list(employment.columns) == host.EXCEL_EXPORT_COLUMNS
    assert list(pd.ExcelFile(path).sheet_names) == [
        "Stellenangebote", "Kontaktnachweise", "Abgelehnte Kontakte", "Qualität"]
    assert list((tmp_path / "backups").rglob("ausbildung_als_pflegefachmann.xlsx"))
    cards = __import__("services.ausbildung_catalog", fromlist=["build_catalog_cards"]).build_catalog_cards(
        [{"filename": "stellen_pflegefachmann.xlsx", "row_count": 28}])
    assert not any(c.get("scraped") for c in cards)


@needs_dataset
def test_counters_match_excel_contents(tmp_path, monkeypatch):
    import app as host
    records = [normalize_job_opportunity_row(r) for r in raw_records()]
    df = host._build_excel_export_dataframe(records)
    path = tmp_path / "out.xlsx"
    metrics = host._write_quality_workbook(path, df)
    sheet = pd.read_excel(path, dtype=str).fillna("")
    emails = sheet.loc[sheet["email"] != "", "email"]
    assert metrics["rows_with_email"] == len(emails)
    assert metrics["unique_emails"] == emails.nunique()
    assert metrics["email_types"] == sheet.loc[sheet["email"] != "", "email_type"].value_counts().to_dict()
    assert metrics["missing_websites"] == (sheet["employer_website"] == "").sum()
    quality = pd.read_excel(path, sheet_name="Qualität")
    assert int(quality.loc[quality["metric"] == "unique_emails", "value"].iloc[0]) == metrics["unique_emails"]

    job_id = "test-sync"
    with host.auto_extraction_jobs_lock:
        host.auto_extraction_jobs[job_id] = {"emails_found": 99, "recruitment_emails": 99}
    try:
        host._sync_auto_job_quality_counters(job_id, records)
        job = host.auto_extraction_jobs[job_id]
        assert job["emails_found"] == metrics["unique_emails"]
        assert job["recruitment_emails"] == metrics["valid_recruitment_emails"]
    finally:
        host.auto_extraction_jobs.pop(job_id, None)


@needs_dataset
def test_before_and_after_quality_metrics():
    before = {"rows_with_email": 19, "unique_emails": 15,
              "email_types": {"impressum": 14, "general": 4, "recruitment": 1}}
    after = quality_metrics([normalize_job_opportunity_row(r) for r in raw_records()])
    assert after["vacancies"] == 28
    # Third-party addresses removed, nothing else lost.
    assert after["rows_with_email"] == before["rows_with_email"] - 3
    assert after["email_types"].get("general", 0) == 0
    assert after["valid_recruitment_emails"] == 3
    assert after["email_status"]["rejected"] == 3
    assert after["direct_application_links"] == 0  # 19 LinkedIn signup walls removed
    assert after["rejected_by_field"]["employer_website"] == 4
    assert after["vacancy_types"] == {"employment": 28}


# ---------------------------------------------------------------------------
# Performance: LinkedIn listings never load linkedin.com
# ---------------------------------------------------------------------------

def test_linkedin_listing_processed_http_only_with_exact_source_page():
    import threading
    from scraper.working_email_extractor import WorkingEmailExtractor
    ext = object.__new__(WorkingEmailExtractor)
    ext.session = MagicMock()
    ext.job_cache = MagicMock(get=MagicMock(return_value=None))
    ext.employer_cache = MagicMock(get=MagicMock(return_value=None))
    ext.stats = {"processed": 0, "fast_path_hits": 0, "emails_found": 0}
    ext._stats_lock = threading.Lock()
    ext.known_emails = set()
    ext.aa_extractor = MagicMock()
    ext.aa_extractor.discover_employer_email.return_value = {
        "email": "bewerbung@helios-gesundheit.de", "email_type": "recruitment",
        "employer_website": "https://www.helios-gesundheit.de/",
        "email_source_url": "https://www.helios-gesundheit.de/impressum/",
        "email_source_section": "employer_website_impressum", "phone": "", "contact_person": "",
    }
    job = {"title": "Pflegefachkraft (w/m/d)", "company": "Helios Kliniken", "city": "Hamburg",
           "source": "LinkedIn", "url": "https://www.linkedin.com/jobs/view/4499019144",
           "job_listing_url": "https://www.linkedin.com/jobs/view/4499019144",
           "apply_url": "https://www.linkedin.com/signup/cold-join?session_redirect=x"}
    out = ext.process_job(job)
    requested = [str(c.args[0]) for c in ext.session.get.call_args_list]
    assert not any("linkedin.com" in u for u in requested)
    assert getattr(ext, "driver", None) is None
    assert out["email"] == "bewerbung@helios-gesundheit.de"
    assert out["email_status"] == "verified_recruitment"
    assert out["email_source_url"] == "https://www.helios-gesundheit.de/impressum/"
    assert out["job_listing_url"] == job["job_listing_url"]


def test_guessed_employer_website_must_match_employer_name():
    from scraper.arbeitsagentur_extractor import ArbeitsagenturDetailExtractor, _EMPLOYER_EMAIL_CACHE
    _EMPLOYER_EMAIL_CACHE.clear()
    session = MagicMock(headers={})
    page = MagicMock(status_code=200, text="<html>" + "x" * 300 + " info@sarto.de</html>",
                     url="https://www.katholisches.de/")
    ddg = MagicMock(status_code=200, text="<html>" + "y" * 300 + "</html>", url="https://html.duckduckgo.com/html/")
    session.get.side_effect = lambda url, **kw: ddg if "duckduckgo" in url else page
    ext = ArbeitsagenturDetailExtractor(session=session)
    res = ext.discover_employer_email(company="Katholisches Marienkrankenhaus gGmbH", location="Hamburg")
    assert res["employer_website"] == "" and res["email"] == ""
    _EMPLOYER_EMAIL_CACHE.clear()


# --- Regressions found while running the full suite against the new rules -------------------

def test_impressum_mailbox_is_never_a_named_recruitment_contact():
    rec = assess_record({
        "title": "Tischler", "company": "Möbelmanufaktur Schmidt GmbH", "email": "impressum@schmidt-moebel.de",
        "email_type": "impressum", "email_source_section": "arbeitsagentur_kontaktdaten",
        "email_source_url": "https://www.arbeitsagentur.de/jobsuche/jobdetail/1",
        "employer_website": "https://schmidt-moebel.de",
        "job_listing_url": "https://www.arbeitsagentur.de/jobsuche/jobdetail/1"})
    assert rec["email_type"] == "impressum"
    assert rec["email_status"] != "verified_recruitment"


def test_portal_hosted_application_form_is_kept():
    form = "https://www.azubiyo.de/stellenanzeigen/x_3e3ade4a/schnellbewerbung/"
    rec = assess_record({
        "title": "Ausbildung Pflegefachmann", "company": "WBS Training", "source": "azubiyo.de",
        "job_listing_url": "https://www.azubiyo.de/stellenanzeigen/x_3e3ade4a/",
        "form_link": form, "direct_application_url": form, "has_form": True,
        "application_method": "form", "application_url_type": "same_page_application_form"})
    assert rec["form_link"] == form
    assert rec["application_link_type"] == "verified_form"


def test_application_method_without_link_is_not_downgraded():
    rec = normalize_job_opportunity_row({"title": "Tischler", "company": "Holzbau AG", "application_method": "portal"})
    assert rec["application_method"] != "unknown"


def test_email_on_listing_redirect_destination_is_owned_by_the_vacancy():
    rec = assess_record({
        "title": "Fachinformatiker", "company": "Giesecke+Devrient GmbH", "email": "ausbildung@gi-de.com",
        "email_source_section": "ihk_redirect_destination",
        "email_source_url": "https://karriere.gi-de.com/stellenangebot/fisi-2027",
        "job_listing_url": "https://jobs.meine-ausbildung-in-deutschland.de/klick_zaehler.cfm?anzeige=102"})
    assert rec["email"] == "ausbildung@gi-de.com"
    assert rec["email_status"] == "verified_recruitment"


def test_employer_named_only_with_generic_words_matches_its_domain():
    ok, _ = website_identity("https://www.klinikum-muenchen.de", "Klinikum München")
    assert ok
    rec = assess_record({"title": "Pflegefachmann", "company": "Klinikum Muenchen",
                         "email": "personal@klinikum-muenchen.de",
                         "email_source_section": "verified_employer_cache",
                         "job_listing_url": "https://portal.de/job/1"})
    assert rec["email"] == "personal@klinikum-muenchen.de"
    # ...while a generic word alone still proves nothing
    assert not website_identity("https://www.klinikum.de", "Klinikum München")[0]


def test_contamination_detector_does_not_read_employer_name_as_contact():
    from services.contamination_detector import detect_and_clean_cross_employer_contamination
    rows = [assess_record({"title": f"Azubi {i}", "company": f"UniqueEmployer_{i} GmbH",
                           "email": f"bewerbung@unique-employer-{i}.de",
                           "job_listing_url": f"https://www.ausbildung.de/stellen/{i}/"}) for i in range(4)]
    cleaned, report = detect_and_clean_cross_employer_contamination(rows)
    assert report["contaminated_rows_cleaned"] == 0
    for i, row in enumerate(cleaned):
        assert row["contact_person"] == ""
        assert row["arbeitsgeber"] == f"UniqueEmployer_{i} GmbH"
