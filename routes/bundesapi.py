"""Dedicated Arbeitsagentur discovery controls. Existing datasets are read only."""
import io

from flask import Blueprint, current_app, jsonify, request, send_file

from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.bundesapi_client import BundesAPIError, authorization_status
from services.bundesapi_discovery import BundesAPILockError, bundesapi_discovery
from services import bundesapi_settings

bundesapi_bp = Blueprint("bundesapi", __name__, url_prefix="/api/bundesapi")


@bundesapi_bp.get("/status")
def status():
    status = authorization_status()
    technical = status["settings"]
    return jsonify(success=True, **status, categories=AUSBILDUNG_CATALOG,
                   active_job=bundesapi_discovery.active_job(),
                   defaults={"start_from": "2027-01-01", "location": "", "page_size": technical["page_size"],
                             "max_pages": technical["max_pages"], "max_results": technical["default_max_results"]})


@bundesapi_bp.get("/jobs/active")
def active_job():
    return jsonify(success=True, active_job=bundesapi_discovery.active_job())


@bundesapi_bp.get("/settings")
def get_settings():
    return jsonify(success=True, settings={**bundesapi_settings.get_technical(),
                                           "concurrency": bundesapi_settings.CONCURRENCY},
                   limits={k: {"min": low, "max": high} for k, (_, low, high) in bundesapi_settings.TECHNICAL_LIMITS.items()})


@bundesapi_bp.post("/settings")
def save_settings():
    body = request.get_json(silent=True)
    try:
        saved = bundesapi_settings.save_technical(body)
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400
    return jsonify(success=True, settings={**saved, "concurrency": bundesapi_settings.CONCURRENCY})


@bundesapi_bp.post("/authorization")
def set_authorization():
    """Operator confirmation only; kept apart from technical settings."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or set(body) != {"confirmed"}:
        return jsonify(success=False, message='Expected {"confirmed": true|false}'), 400
    try:
        bundesapi_settings.set_authorization(body["confirmed"])
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400
    return jsonify(success=True, **authorization_status())


@bundesapi_bp.post("/jobs")
def create():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(success=False, message="Expected a JSON object"), 400
    try:
        job = bundesapi_discovery.create(body)
        return jsonify(success=True, job=job), 202
    except BundesAPILockError as exc:
        return jsonify(success=False, message=str(exc), blocking_job=exc.blocking_job), 409
    except (ValueError, TypeError) as exc:
        return jsonify(success=False, message=str(exc)), 400
    except BundesAPIError as exc:
        return jsonify(success=False, message=str(exc)), 403


@bundesapi_bp.get("/jobs/<job_id>")
def job_status(job_id):
    job = bundesapi_discovery.status(job_id)
    return (jsonify(success=True, job=job) if job else (jsonify(success=False, message="Job not found"), 404))


@bundesapi_bp.post("/jobs/<job_id>/cancel")
def cancel(job_id):
    if not bundesapi_discovery.status(job_id):
        return jsonify(success=False, message="Job not found"), 404
    return jsonify(success=True, cancellation_requested=bundesapi_discovery.cancel(job_id))


@bundesapi_bp.post("/jobs/<job_id>/resume")
def resume(job_id):
    try:
        bundesapi_discovery.resume(job_id)
        return jsonify(success=True, job=bundesapi_discovery.status(job_id)), 202
    except KeyError:
        return jsonify(success=False, message="Job not found"), 404
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 409
    except BundesAPIError as exc:
        return jsonify(success=False, message=str(exc)), 403


@bundesapi_bp.post("/jobs/<job_id>/enrich")
def enrich(job_id):
    try:
        bundesapi_discovery.enrich(job_id)
        return jsonify(success=True, job=bundesapi_discovery.status(job_id)), 202
    except KeyError:
        return jsonify(success=False, message="Job not found"), 404
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 409
    except BundesAPIError as exc:
        return jsonify(success=False, message=str(exc)), 403


@bundesapi_bp.get("/jobs/<job_id>/results")
def results(job_id):
    excel = request.args.get("format") == "xlsx"
    job = bundesapi_discovery.status(job_id, include_results=excel)
    if not job:
        return jsonify(success=False, message="Job not found"), 404
    # The host provides the existing cross-source merge/export contracts.
    if excel:
        rows = current_app.extensions["bundesapi_prepare_results"](job["results"])
        stream = io.BytesIO()
        current_app.extensions["bundesapi_excel_dataframe"](rows).to_excel(stream, index=False, engine="openpyxl")
        stream.seek(0)
        return send_file(stream, as_attachment=True, download_name=f"arbeitsagentur_{job_id}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = min(500, max(1, int(request.args.get("limit", 100))))
    except ValueError:
        return jsonify(success=False, message="offset and limit must be integers"), 400
    rows = current_app.extensions["bundesapi_prepare_results"](bundesapi_discovery.results_page(job_id, offset, limit))
    return jsonify(success=True, total=job["result_count"], results=rows)
