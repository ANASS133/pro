"""
Dedicated LinkedIn Job Discovery API Routes (powered by python-jobspy).
Provides status checks, durable background discovery across all 48 Ausbildung categories,
live progress & log polling, cancellation, checkpoint resume, and XLSX/CSV/JSON exports.
"""

from __future__ import annotations

import csv
import io
import json
from flask import Blueprint, current_app, jsonify, request, send_file

from services.ausbildung_catalog import AUSBILDUNG_CATALOG
from services.linkedin_jobspy_scraper import LinkedInJobSpyScraper, linkedin_jobspy_manager

linkedin_bp = Blueprint("linkedin", __name__, url_prefix="/api/linkedin")


@linkedin_bp.get("/status")
def api_linkedin_status():
    """Return python-jobspy LinkedIn-only readiness, parameters, and all 48 Ausbildung categories."""
    engine_status = LinkedInJobSpyScraper.get_engine_status()
    defaults = dict(engine_status.get("defaults") or {})
    defaults.setdefault("save_to_ausbildung_cards", True)
    payload = {
        **engine_status,
        "success": True,
        "categories": AUSBILDUNG_CATALOG,
        "defaults": defaults,
    }
    return jsonify(payload)


@linkedin_bp.get("/jobs")
def api_linkedin_list_jobs():
    """List recent and resumable LinkedIn discovery jobs."""
    limit = min(100, max(1, int(request.args.get("limit") or 25)))
    return jsonify(success=True, jobs=linkedin_jobspy_manager.list_jobs(limit=limit))


@linkedin_bp.post("/jobs")
def api_linkedin_create_job():
    """Create and start a LinkedIn-only background discovery job."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(success=False, message="Expected a JSON object"), 400
    try:
        job = linkedin_jobspy_manager.create_job(body)
        return jsonify(success=True, job=job), 202
    except (ValueError, TypeError) as exc:
        return jsonify(success=False, message=str(exc)), 400
    except Exception as exc:
        return jsonify(success=False, message=str(exc)), 500


@linkedin_bp.get("/jobs/<job_id>")
def api_linkedin_job_status(job_id: str):
    """Fetch live progress, metrics, and logs for a LinkedIn discovery job."""
    job = linkedin_jobspy_manager.get_job(job_id)
    if not job:
        return jsonify(success=False, message="LinkedIn job not found"), 404
    return jsonify(success=True, job=job)


@linkedin_bp.post("/jobs/<job_id>/cancel")
def api_linkedin_cancel_job(job_id: str):
    """Cancel an active LinkedIn discovery job and preserve partial results."""
    job = linkedin_jobspy_manager.get_job(job_id)
    if not job:
        return jsonify(success=False, message="LinkedIn job not found"), 404
    cancelled = linkedin_jobspy_manager.cancel_job(job_id)
    return jsonify(success=True, cancellation_requested=cancelled, job=linkedin_jobspy_manager.get_job(job_id))


@linkedin_bp.post("/jobs/<job_id>/resume")
def api_linkedin_resume_job(job_id: str):
    """Resume a cancelled, failed, or interrupted LinkedIn discovery job from checkpoint."""
    try:
        job = linkedin_jobspy_manager.resume_job(job_id)
        return jsonify(success=True, job=job), 202
    except KeyError:
        return jsonify(success=False, message="LinkedIn job not found"), 404
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 409


@linkedin_bp.get("/jobs/<job_id>/results")
def api_linkedin_job_results(job_id: str):
    """Export or paginate results for a LinkedIn discovery job (xlsx, csv, json)."""
    job = linkedin_jobspy_manager.get_job(job_id, include_results=True)
    if not job:
        return jsonify(success=False, message="LinkedIn job not found"), 404

    results = list(job.get("results") or [])
    fmt = str(request.args.get("format") or "json").strip().lower()

    if fmt == "xlsx":
        preparer = current_app.extensions.get("bundesapi_prepare_results")
        df_builder = current_app.extensions.get("bundesapi_excel_dataframe")
        if callable(preparer) and callable(df_builder):
            rows = preparer(results)
            df = df_builder(rows)
        else:
            import pandas as pd
            df = pd.DataFrame(results).fillna("")
        stream = io.BytesIO()
        df.to_excel(stream, index=False, engine="openpyxl")
        stream.seek(0)
        return send_file(
            stream,
            as_attachment=True,
            download_name=f"linkedin_{job_id}.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    if fmt == "csv":
        output = io.StringIO()
        fieldnames = [
            "title",
            "company",
            "arbeitsgeber",
            "location",
            "city",
            "published_date",
            "start_date",
            "email",
            "email_type",
            "phone",
            "employer_website",
            "direct_application_url",
            "job_listing_url",
            "application_method",
            "source",
            "extraction_status",
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in results:
            writer.writerow(row)
        return send_file(
            io.BytesIO(output.getvalue().encode("utf-8-sig")),
            mimetype="text/csv",
            as_attachment=True,
            download_name=f"linkedin_{job_id}.csv",
        )

    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = min(500, max(1, int(request.args.get("limit", 100))))
    except ValueError:
        return jsonify(success=False, message="offset and limit must be integers"), 400

    return jsonify(
        success=True,
        total=len(results),
        results=results[offset : offset + limit],
    )


@linkedin_bp.post("/import")
def api_linkedin_import_urls():
    """Import user-provided LinkedIn job URLs and/or job-alert text."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(success=False, message="Expected a JSON object"), 400
    job_urls = body.get("job_urls")
    alert_text = str(body.get("alert_text") or body.get("job_alert_text") or "").strip()
    if not job_urls and not alert_text:
        return jsonify(success=False, message="Provide job_urls or alert_text"), 400

    mode = str(body.get("mode") or "ausbildung").strip().lower()
    if mode not in {"ausbildung", "arbeit"}:
        mode = "ausbildung"
    location = str(body.get("location") or "Deutschland").strip() or "Deutschland"
    crawl_emails = bool(body.get("crawl_emails", False))

    scraper = LinkedInJobSpyScraper(
        crawl_emails=crawl_emails,
        cache_db_path=linkedin_jobspy_manager.db_path,
        use_persistent_cache=True,
    )
    records = scraper.import_job_urls(
        job_urls=job_urls,
        alert_text=alert_text,
        mode=mode,
        fallback_location=location,
        crawl_emails=crawl_emails,
    )
    return jsonify(
        success=True,
        imported=len(records),
        missing_descriptions=sum(1 for r in records if not str(r.get("description") or "").strip()),
        results=records,
    )
