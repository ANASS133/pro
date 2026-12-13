import copy
"""
Job Search & Multi-Portal Discovery API Routes.
Provides endpoints for synchronous and streaming job search across Arbeitsagentur,
Ausbildung.de, Azubiyo, AUBI-plus, IHK, and Google Maps.
"""

import json
import logging
import queue
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from flask import (
    Blueprint,
    abort,
    Response,
    jsonify,
    render_template,
    request,
    send_file,
    session,
    stream_with_context,
)

from scraper.aubi_plus_scraper import AubiPlusScraper
from scraper.ausbildung_de_scraper import AusbildungDeScraper
from scraper.azubiyo_scraper import AzubiyoScraper
from scraper.ihk_scraper import IhkScraper
from services.geographic_batching import geographic_batching
from services.gosom_maps_scraper import clamp_concurrency, clamp_depth
from services.linkedin_jobspy_scraper import clamp_results_wanted as clamp_linkedin_results
from services.profession_intelligence import profession_intelligence
from services.search_engine import _fetch_combined_jobs
from services.search_state import (
    search_cache,
    search_runs,
    search_runs_lock,
    _normalize_published_since,
    _published_since_to_days,
    _save_search_cache_to_disk,
    _save_search_runs_to_disk,
)
from routes.cover_letters import _prepare_download_jobs

logger = logging.getLogger(__name__)

search_bp = Blueprint("search", __name__)

AUTO_EXTRACTION_EXPORT_DIR = (Path("data") / "auto_extraction_exports").resolve()
AUTO_EXTRACTION_EXPORT_DIR.mkdir(parents=True, exist_ok=True)

_active_search_cancels_lock = threading.Lock()
_active_search_cancels: Dict[str, threading.Event] = {}


def _source_selection_args(values, run_id):
    if "sources" not in values:
        return {}
    from services.search_sources import parse_sources, validate_settings
    try:
        selected = parse_sources(json.loads(values.get("sources", "[]")))
        settings = validate_settings(selected, json.loads(values.get("source_settings", "{}")))
        execution = values.get("execution_mode", "parallel")
        if execution not in {"parallel", "sequential"}:
            raise ValueError("Invalid execution mode")
        return {"sources": selected, "source_settings": settings, "execution_mode": execution, "search_run_id": run_id}
    except (ValueError, TypeError) as exc:
        abort(400, description=str(exc))


@search_bp.get("/api/search/sources")
def api_source_catalog():
    from services.search_sources import source_catalog, PRESETS, validate_settings
    sources = source_catalog()
    return jsonify(success=True, sources=sources, presets=PRESETS, defaults=validate_settings(list(sources)))


@search_bp.post("/api/search/sources/check")
def api_source_check():
    from services.search_sources import check_reachability, source_catalog
    try:
        check_reachability((request.get_json(silent=True) or {}).get("sources", []))
        return jsonify(success=True, sources=source_catalog())
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400


@search_bp.get("/api/search/runs/<run_id>/sources")
def api_source_run_status(run_id):
    from services.multi_source_search import RUNS, RUNS_LOCK
    with RUNS_LOCK:
        run = RUNS.get(run_id)
    if not run:
        return jsonify(success=False, message="Search run not found"), 404
    return jsonify(success=True, **run.snapshot(results=True))


@search_bp.post("/api/search/runs/<run_id>/sources/<source_id>/<action>")
def api_source_action(run_id, source_id, action):
    from services.multi_source_search import RUNS, RUNS_LOCK
    with RUNS_LOCK:
        run = RUNS.get(run_id)
    if not run:
        return jsonify(success=False, message="Search run not found"), 404
    try:
        if action == "cancel":
            run.cancel(source_id)
        elif action == "retry":
            run.retry(source_id)
        else:
            return jsonify(success=False, message="Unknown action"), 404
        return jsonify(success=True, **run.snapshot()), 202
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 409


def _register_cancel_event(search_run_id: str) -> threading.Event:
    ev = threading.Event()
    with _active_search_cancels_lock:
        with search_runs_lock:
            if search_run_id in _active_search_cancels or search_run_id in search_runs:
                abort(409, description="Search run ID already exists; start a new run with a new ID.")
            search_runs[search_run_id] = {"search_run_id": search_run_id, "jobs": [], "status": "starting"}
        _active_search_cancels[search_run_id] = ev
    return ev


def _release_cancel_event(search_run_id: str) -> None:
    with _active_search_cancels_lock:
        _active_search_cancels.pop(search_run_id, None)


def _trigger_cancel_event(search_run_id: str) -> bool:
    with _active_search_cancels_lock:
        ev = _active_search_cancels.get(search_run_id)
    if ev is not None:
        ev.set()
        return True
    return False


def _parse_optional_gmaps_concurrency(raw_val: Any) -> Optional[int]:
    if raw_val in (None, "", "auto"):
        return None
    return clamp_concurrency(raw_val)


def _parse_optional_linkedin_limit(raw_val: Any) -> Optional[int]:
    if raw_val in (None, "", "auto", "all", "unlimited", "0", 0):
        return None
    return clamp_linkedin_results(raw_val, default=None)


def _parse_optional_max_jobs(raw_val: Any) -> Optional[int]:
    if raw_val in (None, "", "auto", "all", "unlimited", "0", 0):
        return None
    try:
        val = int(str(raw_val).strip())
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def _sanitize_export_slug(keyword: str, fallback: str = "suchergebnisse") -> str:
    raw = str(keyword or "").strip().lower()
    clean = re.sub(r"[^a-z0-9äöüß]+", "_", raw).strip("_")
    return clean or fallback


def _build_download_filename(keyword: str, fallback: str = "suchergebnisse") -> str:
    raw = str(keyword or "").strip()
    cleaned = re.sub(r'[<>:"/\\|?*]+', " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(".")
    return f"{cleaned or fallback}.xlsx"


def _save_auto_extraction_export_records(
    records: List[Dict],
    keyword: str,
    fallback_slug: str = "suche",
    suffix: str = "",
    search_run_id: str = "",
    selected_sources=None,
    filter_mode="all",
) -> Path:
    from flask import current_app
    if search_run_id:
        from services.search_exports import save_run_export
        builder = current_app.extensions.get("search_excel_dataframe")
        if builder is None:
            raise RuntimeError("Search export builder is not configured")
        return save_run_export(records, keyword, search_run_id, builder,
                               metadata={"selected_sources": selected_sources, "filter": filter_mode})
    writer = current_app.extensions.get("save_search_export_records")
    if writer:
        return writer(records, keyword, fallback_slug=fallback_slug, suffix=suffix)
    from services.ausbildung_catalog import match_catalog_entry

    catalog_entry = match_catalog_entry(keyword)
    if catalog_entry:
        file_path = AUTO_EXTRACTION_EXPORT_DIR / catalog_entry["filename"]
    else:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        slug = _sanitize_export_slug(keyword, fallback=fallback_slug)
        normalized_suffix = str(suffix or "").strip()
        file_stem = f"{timestamp}_{slug}"
        if normalized_suffix:
            file_stem = f"{file_stem}_{normalized_suffix}"

        file_path = AUTO_EXTRACTION_EXPORT_DIR / f"{file_stem}.xlsx"
    df = pd.DataFrame(records or []).fillna("")
    with pd.ExcelWriter(file_path, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Stellenangebote", index=False)
    return file_path


def _save_run_snapshot(jobs, keyword, run_id, selected_sources=None):
    """Persist a run-owned file without touching cumulative catalog exports."""
    try:
        path = _save_auto_extraction_export_records(jobs, keyword, search_run_id=run_id,
                                                   selected_sources=selected_sources)
        with search_runs_lock:
            if run_id in search_runs:
                search_runs[run_id]["export_file"] = str(path)
                _save_search_runs_to_disk()
    except Exception as exc:
        logger.warning("Could not save export snapshot for search run %s: %s", run_id, exc)


# ---------------------------------------------------------------------------
# Search Routes
# ---------------------------------------------------------------------------

@search_bp.route("/search", methods=["POST"])
def search():
    keyword = request.form.get("keyword", "").strip()
    location = request.form.get("location", "").strip()
    source = request.form.get("source", "all").strip().lower()
    mode = request.form.get("mode", "ausbildung").strip().lower()
    radius = request.form.get("radius", "").strip()
    published_since = _normalize_published_since(request.form.get("published_since", "all"))
    search_scope = request.form.get("search_scope", "both").strip().lower()
    auto_categories = request.form.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.form.get("custom_categories", "")
    gmaps_concurrency = _parse_optional_gmaps_concurrency(
        request.form.get("gmaps_concurrency") or request.form.get("concurrency")
    )
    gmaps_depth = clamp_depth(request.form.get("gmaps_depth"), default=1)
    resume_checkpoint_id = request.form.get("resume_checkpoint_id", "").strip() or None
    linkedin_results_wanted = _parse_optional_linkedin_limit(request.form.get("linkedin_results_wanted"))
    linkedin_fetch_description = request.form.get("linkedin_fetch_description", "false").lower() in ("true", "1", "yes", "on")
    linkedin_crawl_emails = request.form.get("linkedin_crawl_emails", "false").lower() in ("true", "1", "yes", "on")

    search_run_id = f"form_{uuid.uuid4().hex}"
    selection_args = _source_selection_args(request.form, search_run_id)
    try:
        fetch_res = _fetch_combined_jobs(
            keyword,
            location,
            source=source,
            mode=mode,
            radius=radius,
            max_jobs=_parse_optional_max_jobs(request.form.get("max_jobs")),
            published_since_days=_published_since_to_days(published_since),
            return_audit=True,
            search_scope=search_scope,
            auto_categories=auto_categories,
            custom_categories=custom_categories,
            gmaps_concurrency=gmaps_concurrency,
            gmaps_depth=gmaps_depth,
            resume_checkpoint_id=resume_checkpoint_id,
            linkedin_results_wanted=linkedin_results_wanted,
            linkedin_fetch_description=linkedin_fetch_description,
            linkedin_crawl_emails=linkedin_crawl_emails,
            **selection_args,
        )
        if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
            jobs, audit = fetch_res
        else:
            jobs = fetch_res
            audit = search_cache.get("last_search_audit") or {}

        from services.search_exports import prepare_run_rows
        jobs = prepare_run_rows(jobs, search_run_id)
        with search_runs_lock:
            search_runs[search_run_id] = {"search_run_id": search_run_id, "keyword": keyword,
                "location": location, "mode": mode, "source": source, "jobs": jobs,
                "total": len(jobs), "audit": audit, "created_at": datetime.now().isoformat()}
            _save_search_runs_to_disk()
        _save_run_snapshot(jobs, keyword, search_run_id, selection_args.get("sources"))
        search_cache["search_run_id"] = search_run_id
        search_cache["jobs"] = jobs
        search_cache["keyword"] = keyword
        search_cache["location"] = location
        search_cache["source"] = source
        search_cache["mode"] = mode
        search_cache["radius"] = radius
        search_cache["published_since"] = published_since
        search_cache["last_search_audit"] = audit
        _save_search_cache_to_disk(jobs, keyword, location, published_since)

        session["last_search_meta"] = {
            "keyword": keyword,
            "location": location,
            "source": source,
            "mode": mode,
            "radius": radius,
            "published_since": published_since,
            "total": len(jobs),
        }

        return render_template(
            "results.html",
            search_run_id=search_run_id,
            jobs=jobs,
            keyword=keyword,
            location=location,
            source=source,
            mode=mode,
            radius=radius,
            published_since=published_since,
            total=len(jobs),
            audit=audit,
        )
    except Exception as exc:
        return render_template("error.html", error=str(exc))


@search_bp.route("/api/search")
def api_search():
    search_run_id = request.args.get("search_run_id", "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    source = request.args.get("source", "all").strip().lower()
    mode = request.args.get("mode", "ausbildung").strip().lower()
    radius = request.args.get("radius", "").strip()
    published_since = _normalize_published_since(request.args.get("published_since", "all"))
    max_jobs = _parse_optional_max_jobs(request.args.get("max_jobs"))
    search_scope = request.args.get("search_scope", "both").strip().lower()
    auto_categories = request.args.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.args.get("custom_categories", "")
    gmaps_concurrency = _parse_optional_gmaps_concurrency(
        request.args.get("gmaps_concurrency") or request.args.get("concurrency")
    )
    gmaps_depth = clamp_depth(request.args.get("gmaps_depth"), default=1)
    resume_checkpoint_id = request.args.get("resume_checkpoint_id", "").strip() or None
    linkedin_results_wanted = _parse_optional_linkedin_limit(request.args.get("linkedin_results_wanted"))
    linkedin_fetch_description = request.args.get("linkedin_fetch_description", "false").lower() in ("true", "1", "yes", "on")
    linkedin_crawl_emails = request.args.get("linkedin_crawl_emails", "false").lower() in ("true", "1", "yes", "on")
    selection_args = _source_selection_args(request.args, search_run_id)
    cancel_ev = _register_cancel_event(search_run_id)

    try:
        fetch_res = _fetch_combined_jobs(
            keyword,
            location,
            source=source,
            mode=mode,
            radius=radius,
            max_jobs=max_jobs,
            published_since_days=_published_since_to_days(published_since),
            return_audit=True,
            search_scope=search_scope,
            auto_categories=auto_categories,
            custom_categories=custom_categories,
            gmaps_concurrency=gmaps_concurrency,
            gmaps_depth=gmaps_depth,
            resume_checkpoint_id=resume_checkpoint_id,
            cancel_event=cancel_ev,
            linkedin_results_wanted=linkedin_results_wanted,
            linkedin_fetch_description=linkedin_fetch_description,
            linkedin_crawl_emails=linkedin_crawl_emails,
            **selection_args,
        )
    finally:
        _release_cancel_event(search_run_id)
    if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
        jobs, audit = fetch_res
    else:
        jobs = fetch_res
        audit = search_cache.get("last_search_audit") or {}

    from services.search_exports import prepare_run_rows
    jobs = prepare_run_rows(jobs, search_run_id, selection_args.get("sources"))
    with search_runs_lock:
        search_runs[search_run_id] = {
            "search_run_id": search_run_id,
            "keyword": keyword,
            "location": location,
            "source": source,
            "mode": mode,
            "radius": radius,
            "published_since": published_since,
            "jobs": [dict(j) for j in jobs],
            "total": len(jobs),
            "audit": audit,
            "created_at": datetime.now().isoformat(),
            "auto_job_id": None,
            "selected_sources": selection_args.get("sources"),
        }
        _save_search_runs_to_disk()

    _save_run_snapshot(jobs, keyword, search_run_id, selection_args.get("sources"))

    search_cache["search_run_id"] = search_run_id
    search_cache["jobs"] = jobs
    search_cache["keyword"] = keyword
    search_cache["location"] = location
    search_cache["source"] = source
    search_cache["mode"] = mode
    search_cache["radius"] = radius
    search_cache["published_since"] = published_since
    search_cache["last_search_audit"] = audit
    _save_search_cache_to_disk(jobs, keyword, location, published_since)

    return jsonify({
        "status": "success",
        "search_run_id": search_run_id,
        "total": len(jobs),
        "source": source,
        "mode": mode,
        "radius": radius,
        "published_since": published_since,
        "search_scope": search_scope,
        "jobs": jobs,
        "audit": audit,
        "profession_intelligence": search_cache.get("profession_intelligence"),
        "geographic_coverage": search_cache.get("geographic_coverage"),
    })


@search_bp.route("/api/search/audit", methods=["GET"])
def api_search_audit():
    audit = search_cache.get("last_search_audit") or {}
    return jsonify({
        "success": True,
        "audit": audit,
    })


@search_bp.route("/api/profession/classify", methods=["GET", "POST"])
def api_classify_profession():
    """Classifies a user-provided profession title, returning normalized job title, sector, and employer categories."""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        keyword = data.get("keyword") or request.form.get("keyword") or ""
        location = data.get("location") or request.form.get("location") or ""
    else:
        keyword = request.args.get("keyword", "")
        location = request.args.get("location", "")

    keyword = str(keyword or "").strip()
    if not keyword:
        return jsonify({"status": "error", "message": "Stichwort/Beruf ist erforderlich."}), 400

    try:
        classification = profession_intelligence.classify_profession(keyword)
        geo_coverage = geographic_batching.resolve_targets(location, max_hubs=3) if location is not None else None
        from services.gosom_maps_scraper import build_discovery_queries, get_profession_search_terms
        custom = (data.get("custom_categories") if request.method == "POST" else request.args.get("custom_categories"))
        terms = get_profession_search_terms(keyword, custom_categories=custom)
        search_queries = build_discovery_queries(keyword, location or "", custom_categories=terms)
        categories = [{"category": term, "search_term": term, "relevance": 1.0} for term in terms]
        classification = {**classification, "employer_categories": categories}
        return jsonify({
            "status": "success",
            "classification": classification,
            "geographic_coverage": geo_coverage,
            "search_queries": search_queries,
            "input": classification.get("input", keyword),
            "normalized_profession": classification.get("normalized_profession", keyword),
            "sector": classification.get("sector", "Allgemein"),
            "employer_categories": categories,
        })
    except Exception as exc:
        logger.warning("api_classify_profession error: %s", exc)
        return jsonify({"status": "error", "message": str(exc)}), 500


@search_bp.route("/api/search/stream", methods=["GET"])
def api_search_stream():
    search_run_id = request.args.get("search_run_id", "").strip() or f"run_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    source = request.args.get("source", "all").strip().lower()
    mode = request.args.get("mode", "ausbildung").strip().lower()
    radius = request.args.get("radius", "").strip()
    published_since = _normalize_published_since(request.args.get("published_since", "all"))
    max_jobs = _parse_optional_max_jobs(request.args.get("max_jobs"))
    search_scope = request.args.get("search_scope", "both").strip().lower()
    auto_categories = request.args.get("auto_categories", "true").lower() in ("true", "1", "yes", "on")
    custom_categories = request.args.get("custom_categories", "")
    gmaps_concurrency = _parse_optional_gmaps_concurrency(
        request.args.get("gmaps_concurrency") or request.args.get("concurrency")
    )
    gmaps_depth = clamp_depth(request.args.get("gmaps_depth"), default=1)
    resume_checkpoint_id = request.args.get("resume_checkpoint_id", "").strip() or None
    linkedin_results_wanted = _parse_optional_linkedin_limit(request.args.get("linkedin_results_wanted"))
    linkedin_fetch_description = request.args.get("linkedin_fetch_description", "false").lower() in ("true", "1", "yes", "on")
    linkedin_crawl_emails = request.args.get("linkedin_crawl_emails", "false").lower() in ("true", "1", "yes", "on")
    days = _published_since_to_days(published_since)

    if not keyword:
        return jsonify({"status": "error", "message": "Bitte ein Stichwort eingeben"}), 400

    selection_args = _source_selection_args(request.args, search_run_id)
    cancel_ev = _register_cancel_event(search_run_id)

    @stream_with_context
    def generate_events():
        q = queue.Queue()

        def progress_cb(data):
            if isinstance(data, dict):
                data["search_run_id"] = search_run_id
            q.put(("progress", data))

        def worker():
            try:
                fetch_res = _fetch_combined_jobs(
                    keyword=keyword,
                    location=location,
                    source=source,
                    mode=mode,
                    radius=radius,
                    max_jobs=max_jobs,
                    published_since_days=days,
                    progress_callback=progress_cb,
                    return_audit=True,
                    search_scope=search_scope,
                    auto_categories=auto_categories,
                    custom_categories=custom_categories,
                    gmaps_concurrency=gmaps_concurrency,
                    gmaps_depth=gmaps_depth,
                    resume_checkpoint_id=resume_checkpoint_id,
                    cancel_event=cancel_ev,
                    linkedin_results_wanted=linkedin_results_wanted,
                    linkedin_fetch_description=linkedin_fetch_description,
                    linkedin_crawl_emails=linkedin_crawl_emails,
            **selection_args,
                )
                if isinstance(fetch_res, tuple) and len(fetch_res) == 2:
                    jobs, audit = fetch_res
                else:
                    jobs = fetch_res
                    audit = {}
                q.put(("done", {"jobs": jobs, "audit": audit}))
            except Exception as e:
                q.put(("error", str(e)))
            finally:
                _release_cancel_event(search_run_id)

        t = threading.Thread(target=worker, daemon=True)
        t.start()

        yield f"event: start\ndata: {json.dumps({'message': 'Suche gestartet', 'keyword': keyword, 'source': source, 'search_run_id': search_run_id})}\n\n"

        while True:
            try:
                evt_type, payload = q.get(timeout=30.0)
                if evt_type == "progress":
                    yield f"event: progress\ndata: {json.dumps(payload)}\n\n"
                elif evt_type == "done":
                    from services.search_exports import prepare_run_rows
                    jobs = prepare_run_rows(payload.get("jobs", []), search_run_id, selection_args.get("sources"))
                    audit = payload.get("audit", {})
                    search_cache["jobs"] = jobs
                    search_cache["keyword"] = keyword
                    search_cache["location"] = location
                    search_cache["source"] = source
                    search_cache["mode"] = mode
                    search_cache["radius"] = radius
                    search_cache["published_since"] = published_since
                    search_cache["last_search_audit"] = audit
                    _save_search_cache_to_disk(jobs, keyword, location, published_since)

                    with search_runs_lock:
                        search_runs[search_run_id] = {
                            "search_run_id": search_run_id,
                            "keyword": keyword,
                            "location": location,
                            "source": source,
                            "mode": mode,
                            "radius": radius,
                            "published_since": published_since,
                            "jobs": jobs,
                            "total": len(jobs),
                            "audit": audit,
                            "created_at": datetime.now().isoformat(),
                            "selected_sources": selection_args.get("sources"),
                        }
                        _save_search_runs_to_disk()

                    _save_run_snapshot(jobs, keyword, search_run_id, selection_args.get("sources"))

                    complete_payload = {
                        "status": "success",
                        "search_run_id": search_run_id,
                        "total": len(jobs),
                        "source": source,
                        "mode": mode,
                        "radius": radius,
                        "published_since": published_since,
                        "search_scope": search_scope,
                        "jobs": jobs,
                        "audit": audit,
                        "profession_intelligence": search_cache.get("profession_intelligence"),
                        "geographic_coverage": search_cache.get("geographic_coverage"),
                    }
                    yield f"event: complete\ndata: {json.dumps(complete_payload)}\n\n"
                    break
                elif evt_type == "error":
                    yield f"event: error\ndata: {json.dumps({'error': payload})}\n\n"
                    break
            except queue.Empty:
                yield ": ping\n\n"

    response = Response(generate_events(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Connection"] = "keep-alive"
    return response


@search_bp.route("/api/ausbildung-de/search", methods=["GET"])
def api_ausbildung_de_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 50))
    scraper = AusbildungDeScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify({
        "success": True,
        "status": "success",
        "source": "ausbildung.de",
        "total": len(jobs),
        "jobs": jobs,
    })


@search_bp.route("/api/azubiyo/search", methods=["GET"])
def api_azubiyo_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 50))
    scraper = AzubiyoScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify({
        "success": True,
        "status": "success",
        "source": "azubiyo.de",
        "total": len(jobs),
        "jobs": jobs,
    })


@search_bp.route("/api/aubi-plus/search", methods=["GET"])
def api_aubi_plus_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 40))
    scraper = AubiPlusScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify({
        "success": True,
        "status": "success",
        "source": "aubi-plus.de",
        "total": len(jobs),
        "jobs": jobs,
    })


@search_bp.route("/api/ihk/search", methods=["GET"])
def api_ihk_search():
    keyword = request.args.get("keyword", "").strip()
    location = request.args.get("location", "").strip()
    max_jobs = int(request.args.get("max_jobs", 40))
    scraper = IhkScraper()
    jobs = scraper.fetch_jobs(keyword=keyword, location=location, max_jobs=max_jobs)
    return jsonify({
        "success": True,
        "status": "success",
        "source": "ihk.de",
        "total": len(jobs),
        "jobs": jobs,
    })


@search_bp.route("/api/search/cancel/<search_run_id>", methods=["POST"])
def api_cancel_search(search_run_id: str):
    """Cancel an active running search run and terminate active Google Maps scraper subprocesses."""
    cancelled = _trigger_cancel_event(search_run_id)
    from services.multi_source_search import RUNS, RUNS_LOCK
    with RUNS_LOCK:
        run = RUNS.get(search_run_id)
    if run:
        run.parent_cancel.set()
        for source_id in run.selected:
            cancelled = run.cancel(source_id) or cancelled
    return jsonify({
        "success": True,
        "search_run_id": search_run_id,
        "cancelled": cancelled,
        "message": "Abbruchsignal gesendet." if cancelled else "Kein aktiver Suchlauf gefunden.",
    })


@search_bp.route("/api/search/runs/<search_run_id>", methods=["GET"])
def api_get_search_run(search_run_id: str):
    with search_runs_lock:
        s_run = search_runs.get(search_run_id)
        if not s_run:
            return jsonify({"success": False, "message": "Suchlauf nicht gefunden"}), 404
        return jsonify({
            "success": True,
            "search_run": {
                "search_run_id": s_run.get("search_run_id"),
                "keyword": s_run.get("keyword"),
                "location": s_run.get("location"),
                "total": s_run.get("total"),
                "jobs": s_run.get("jobs", []),
                "auto_job_id": s_run.get("auto_job_id"),
                "created_at": s_run.get("created_at"),
            }
        })


@search_bp.route("/api/search/download", methods=["GET"])
def api_search_download():
    """Direct Excel export of the matching search results."""
    search_run_id = request.args.get("search_run_id", "").strip()
    if not search_run_id:
        return jsonify(error="search_run_id is required for search downloads."), 400
    from services.search_exports import normalize_export_filter
    emails_only = request.args.get("emails_only", "").strip().lower() in ("1", "true", "yes")
    try:
        filter_mode = normalize_export_filter(request.args.get("filter", "all"), emails_only=emails_only)
    except ValueError:
        return jsonify(error="Unknown search export filter"), 400
    jobs = []
    keyword = ""
    from services.multi_source_search import RUNS, RUNS_LOCK
    with RUNS_LOCK:
        run = RUNS.get(search_run_id)
    if run:
        jobs = run.snapshot(results=True)["jobs"]
        keyword = str(run.kwargs.get("keyword") or "")
        selected_sources = run.selected
    else:
        with search_runs_lock:
            s_run = search_runs.get(search_run_id)
            if s_run is None:
                return jsonify(error="Search run not found."), 404
            jobs = copy.deepcopy(s_run.get("jobs") or [])
            keyword = str(s_run.get("keyword") or "")
            selected_sources = s_run.get("selected_sources", s_run.get("audit", {}).get("dashboard", {}).get("selected_sources"))
    if not jobs:
        return jsonify({"error": "Keine Suchergebnisse zum Download vorhanden."}), 400

    # Deduplicate with source-aware vacancy identities; never use emails or shared forms.
    from services.search_exports import prepare_run_rows
    try:
        prepared_jobs = prepare_run_rows(jobs, search_run_id, selected_sources)
    except ValueError as exc:
        return jsonify(error=str(exc)), 409
    if not prepared_jobs:
        return jsonify({"error": "Keine passenden Stellenangebote zum Download verfügbar."}), 400

    try:
        temp_file = _save_auto_extraction_export_records(
            prepared_jobs, keyword, fallback_slug="suchergebnisse",
            search_run_id=search_run_id, selected_sources=selected_sources,
            filter_mode=filter_mode,
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return send_file(
        temp_file,
        as_attachment=True,
        download_name=_build_download_filename(f"{keyword or 'suchergebnisse'}_{search_run_id}"),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
