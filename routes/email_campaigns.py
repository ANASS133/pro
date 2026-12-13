"""Email sending, bulk campaign management, and PDF batch attachment routes."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading
import uuid

from flask import Blueprint, jsonify, request, send_file

from services.app_helpers import (
    _extract_email_from_row,
    _is_valid_email,
    _load_bulk_rows_from_upload,
    _normalize_email,
    _normalize_field_name,
    _parse_uploaded_attachments,
    _render_app_shell,
    _render_email_template_with_row,
)
from services.email_verification import verify_emails_batch
from services.task_queue import dispatch_background_task, task_bulk_email_send
from services.bulk_email_worker import (
    _build_batch_pdf_index,
    _build_bulk_payload_from_request,
    _deserialize_campaign_attachments,
    _execute_bulk_send,
    _get_active_email_send_job_for_campaign,
    _get_email_sender_instance,
    _get_saved_email_campaign,
    _is_email_send_job_active,
    _list_saved_email_campaigns,
    _match_company_pdf_in_batch,
    _resolve_generated_pdf_batch_dir,
    _run_async_bulk_send_job,
    _serialize_email_send_job_for_response,
    _set_email_send_job_state,
    email_send_jobs,
    email_send_jobs_lock,
)
from services.pdf_session_store import PDF_GENERATOR_OUTPUT_DIR

email_campaigns_bp = Blueprint("email_campaigns", __name__)


@email_campaigns_bp.route("/send-emails", methods=["GET", "POST"])
def send_emails():
    return _render_app_shell("send-emails")


@email_campaigns_bp.route("/api/send-emails/generated-pdf-batches", methods=["GET"])
def send_emails_generated_pdf_batches_api():
    batches = []
    if PDF_GENERATOR_OUTPUT_DIR.exists():
        dirs = [d for d in PDF_GENERATOR_OUTPUT_DIR.iterdir() if d.is_dir()]
        dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
        for d in dirs:
            pdfs = sorted([p.name for p in d.glob("*.pdf") if p.is_file() and p.stat().st_size > 0])
            if not pdfs:
                continue
            batches.append({
                "folder": d.name,
                "pdf_count": len(pdfs),
                "modified_at": datetime.fromtimestamp(d.stat().st_mtime).strftime("%d.%m.%Y %H:%M"),
                "sample_files": pdfs[:8],
            })
    return jsonify({"success": True, "batches": batches})


@email_campaigns_bp.route("/api/send-emails/generated-pdf-batches/<folder>/files", methods=["GET"])
def send_emails_generated_pdf_batch_files_api(folder: str):
    batch_dir = _resolve_generated_pdf_batch_dir(folder)
    if not batch_dir:
        return jsonify({"success": False, "error": "PDF batch folder not found."}), 404
    pdfs = sorted([p.name for p in batch_dir.glob("*.pdf") if p.is_file() and p.stat().st_size > 0])
    return jsonify({
        "success": True,
        "folder": batch_dir.name,
        "count": len(pdfs),
        "files": pdfs,
    })


@email_campaigns_bp.route("/api/send-emails/preview-generated-pdf", methods=["GET"])
def send_emails_preview_generated_pdf_api():
    transfer_id = (request.args.get("transfer") or "").strip()
    campaign_id = (request.args.get("campaign") or "").strip()
    folder = (request.args.get("folder") or "").strip()
    filename = (request.args.get("filename") or "").strip()
    row_index_raw = request.args.get("row_index", "0")

    target_path: Optional[Path] = None
    try:
        row_index = max(0, int(row_index_raw))
    except ValueError:
        row_index = 0

    if transfer_id:
        transfer_payload = get_email_transfer_session(transfer_id)
        if transfer_payload:
            rows = transfer_payload.get("rows") or []
            if 0 <= row_index < len(rows):
                raw_p = str(rows[row_index].get("pdf_path") or "").strip()
                if raw_p:
                    target_path = Path(raw_p)
    elif campaign_id:
        campaign = _get_saved_email_campaign(campaign_id)
        if campaign:
            rows = campaign.get("rows") or []
            if 0 <= row_index < len(rows):
                raw_p = str(rows[row_index].get("pdf_path") or "").strip()
                if raw_p:
                    target_path = Path(raw_p)
    elif folder and filename:
        batch_dir = _resolve_generated_pdf_batch_dir(folder)
        safe_name = Path(filename).name
        if batch_dir and safe_name and safe_name.lower().endswith(".pdf"):
            try:
                candidate = (batch_dir / safe_name).resolve()
                candidate.relative_to(batch_dir.resolve())
                if candidate.is_file():
                    target_path = candidate
            except Exception:
                target_path = None

    if not target_path or not target_path.is_file():
        return jsonify({"error": "PDF file not found."}), 404

    return send_file(
        str(target_path),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=target_path.name,
    )


@email_campaigns_bp.route("/api/send-emails/campaigns", methods=["GET"])
def send_emails_campaigns_api():
    transfer_id = (request.args.get("transfer") or "").strip()
    campaign_id = (request.args.get("campaign") or "").strip()
    transfer_info = None
    transfer_error = ""
    campaign_info = None
    campaign_error = ""
    active_send_job = None

    if campaign_id:
        campaign = _get_saved_email_campaign(campaign_id)
        if not campaign:
            campaign_error = "Gespeicherte Vorlage nicht gefunden."
        else:
            campaign_info = _build_send_page_campaign_info(campaign)
            active_send_job = _serialize_email_send_job_for_response(
                _get_active_email_send_job_for_campaign(campaign_info["id"])
            )
    elif transfer_id:
        payload = get_email_transfer_session(transfer_id)
        if not payload:
            transfer_error = "Transfer session not found or expired."
        else:
            rows = payload.get("rows", [])
            first_ctx = (rows[0].get("context") or {}) if rows and isinstance(rows[0], dict) else {}
            columns = [str(k) for k in first_ctx.keys()]
            for base_col in ("company", "email", "filename"):
                if base_col not in columns:
                    columns.append(base_col)
            transfer_info = {
                "id": transfer_id,
                "total_rows": len(rows),
                "pdf_count": sum(1 for r in rows if r.get("pdf_path")),
                "columns": columns,
                "preview": rows[:25],
                "full_name": str(payload.get("full_name") or "").strip(),
                "sender_email": str(payload.get("sender_email") or "").strip(),
                "email_subject_template": str(payload.get("email_subject_template") or "").strip(),
                "email_body_template": str(payload.get("email_body_template") or "").strip(),
                "job_title": str(payload.get("job_title") or "").strip(),
                "company": str(payload.get("company") or "").strip(),
                "source_pdf_session_id": str(payload.get("source_pdf_session_id") or "").strip(),
            }

    return jsonify(
        {
            "success": True,
            "transfer_info": transfer_info,
            "transfer_error": transfer_error,
            "campaign_info": campaign_info,
            "campaign_error": campaign_error,
            "active_send_job": active_send_job,
            "updated_at": datetime.now().isoformat(),
        }
    )


@email_campaigns_bp.route("/send", methods=["POST"])
@email_campaigns_bp.route("/send-email", methods=["POST"])
def send_email():
    data = request.get_json(silent=True) or {}
    to_email = data.get("to")
    subject = data.get("subject")
    body = data.get("body")
    sender_email_input = data.get("sender_email")
    app_password_input = data.get("app_password")

    if not to_email or not subject or not body:
        return jsonify({"success": False, "message": "Bitte alle Felder ausfuellen"}), 400

    try:
        sender = _get_email_sender_instance(sender_email_input, app_password_input)
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 400

    success, message = sender.send(to_email, subject, body)
    status_code = 200 if success else 500
    return jsonify({"success": success, "message": message}), status_code


@email_campaigns_bp.route("/send-bulk", methods=["POST"])
def send_bulk_email():
    try:
        payload = _build_bulk_payload_from_request()
        response_payload, status_code = _execute_bulk_send(payload)
        return jsonify(response_payload), status_code
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


@email_campaigns_bp.route("/api/campaign/save", methods=["POST"])
def save_campaign_template():
    try:
        payload = _build_bulk_payload_from_request()
        payload["save_only"] = True
        response_payload, status_code = _execute_bulk_send(payload)
        return jsonify(response_payload), status_code
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


@email_campaigns_bp.route("/api/send-bulk/start", methods=["POST"])
def start_bulk_email_job():
    try:
        campaign_id = (request.form.get("campaign_id") or "").strip()
        if campaign_id:
            active_job = _get_active_email_send_job_for_campaign(campaign_id)
            if active_job:
                return jsonify(
                    {
                        "success": True,
                        "job_id": active_job["job_id"],
                        "already_running": True,
                        "message": "Für diese Vorlage existiert bereits ein laufender oder pausierter Massenversand.",
                    }
                )

        payload = _build_bulk_payload_from_request()

        job_id = str(uuid.uuid4())
        _set_email_send_job_state(
            job_id,
            status="running",
            message="Starte...",
            started_at=datetime.now().isoformat(),
            campaign_id=campaign_id,
            estimated_remaining_seconds=None,
            eta_at="",
            pause_requested=False,
            paused=False,
        )
        dispatch_background_task(
            task_bulk_email_send,
            _run_async_bulk_send_job,
            args=(job_id, payload),
            thread_cls=threading.Thread,
        )
        return jsonify({"success": True, "job_id": job_id})
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Unerwarteter Fehler: {exc}"}), 500


@email_campaigns_bp.route("/api/send-bulk/status/<job_id>", methods=["GET"])
def get_bulk_email_job_status(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        return jsonify({"success": True, "job": _serialize_email_send_job_for_response(job)})


@email_campaigns_bp.route("/api/send-bulk/active", methods=["GET"])
def get_active_bulk_email_job():
    campaign_id = (request.args.get("campaign_id") or "").strip()
    if not campaign_id:
        return jsonify({"success": False, "message": "campaign_id fehlt"}), 400

    job = _get_active_email_send_job_for_campaign(campaign_id)
    return jsonify({"success": True, "job": _serialize_email_send_job_for_response(job)})


@email_campaigns_bp.route("/api/send-bulk/pause/<job_id>", methods=["POST"])
def pause_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if str(job.get("status") or "") != "running":
            return jsonify({"success": False, "message": "Versandauftrag laeuft aktuell nicht"}), 400
        job["pause_requested"] = True
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Pause angefordert"})


@email_campaigns_bp.route("/api/send-bulk/continue/<job_id>", methods=["POST"])
def continue_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if str(job.get("status") or "") != "paused":
            return jsonify({"success": False, "message": "Versandauftrag ist nicht pausiert"}), 400
        job["pause_requested"] = False
        job["paused"] = False
        job["status"] = "running"
        job["message"] = "Versand wird fortgesetzt..."
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Versand wird fortgesetzt"})


@email_campaigns_bp.route("/api/send-bulk/stop/<job_id>", methods=["POST"])
def stop_bulk_email_job(job_id: str):
    with email_send_jobs_lock:
        job = email_send_jobs.get(job_id)
        if not job:
            return jsonify({"success": False, "message": "Versandauftrag nicht gefunden"}), 404
        if not _is_email_send_job_active(job):
            return jsonify({"success": False, "message": "Versandauftrag laeuft nicht mehr"}), 400
        job["stop_requested"] = True
        job["pause_requested"] = False
        job["paused"] = False
        job["updated_at"] = datetime.now().isoformat()
    return jsonify({"success": True, "message": "Speichern und Stoppen angefordert"})


@email_campaigns_bp.route("/api/send-bulk/preview-file", methods=["POST"])
def preview_bulk_upload_file():
    try:
        data_file = request.files.get("data_file")
        if not data_file or not data_file.filename:
            return jsonify({"success": False, "message": "Bitte wählen Sie eine CSV- oder Excel-Datei aus."}), 400

        rows = _load_bulk_rows_from_upload(data_file)
        if not rows:
            return jsonify({"success": False, "message": "Die Datei enthält keine Datenzeilen."}), 400

        columns = []
        for r in rows:
            for k in r.keys():
                if k not in columns:
                    columns.append(k)

        detected_col = ""
        email_keywords = ["email", "e-mail", "mail", "empfaenger", "recipient", "kontakt"]
        for col in columns:
            normalized = _normalize_field_name(col)
            if any(kw in normalized for kw in email_keywords):
                detected_col = col
                break

        if not detected_col:
            for col in columns:
                valid_count = sum(1 for r in rows[:20] if _is_valid_email(r.get(col, "")))
                if valid_count > 0:
                    detected_col = col
                    break
        if not detected_col and columns:
            detected_col = columns[0]

        seen_emails = set()
        duplicate_count = 0
        valid_email_count = 0
        for r in rows:
            val = _normalize_email(r.get(detected_col, ""))
            if _is_valid_email(val):
                valid_email_count += 1
                if val in seen_emails:
                    duplicate_count += 1
                else:
                    seen_emails.add(val)

        preview_rows = rows[:10]

        return jsonify({
            "success": True,
            "filename": Path(data_file.filename).name,
            "total_rows": len(rows),
            "columns": columns,
            "detected_recipient_column": detected_col,
            "valid_email_count": valid_email_count,
            "duplicate_count": duplicate_count,
            "preview_rows": preview_rows,
        })
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Fehler bei der Dateianalyse: {exc}"}), 500


@email_campaigns_bp.route("/api/send-bulk/verify-emails", methods=["POST"])
def verify_bulk_emails():
    """Optional pre-flight email verification via external Reacher HTTP service."""
    try:
        emails = []
        if request.is_json:
            payload = request.get_json(silent=True) or {}
            raw_list = payload.get("emails") or []
            if isinstance(raw_list, list):
                emails = [str(e).strip() for e in raw_list if str(e).strip()]
        else:
            data_file = request.files.get("data_file")
            rec_col = str(request.form.get("recipient_column") or "").strip()
            if data_file and data_file.filename:
                rows = _load_bulk_rows_from_upload(data_file)
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    candidate = (row.get(rec_col) if rec_col else None) or _extract_email_from_row(row)
                    if candidate:
                        emails.append(str(candidate).strip())
            elif request.form.get("emails"):
                import json as _json
                try:
                    parsed = _json.loads(request.form.get("emails") or "[]")
                    if isinstance(parsed, list):
                        emails = [str(e).strip() for e in parsed if str(e).strip()]
                except Exception:
                    emails = []

        verification = verify_emails_batch(emails)
        return jsonify({"success": True, **verification})
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Fehler bei der E-Mail-Prüfung: {exc}"}), 500


@email_campaigns_bp.route("/api/send-bulk/test-email", methods=["POST"])
def send_test_email():
    try:
        campaign_id = (request.form.get("campaign_id") or "").strip()
        saved_campaign = _get_saved_email_campaign(campaign_id) if campaign_id else None
        sender_email = (request.form.get("sender_email") or "").strip()
        app_password = (request.form.get("app_password") or "").strip()
        full_name = (request.form.get("full_name") or "").strip()
        if saved_campaign:
            sender_email = sender_email or str(saved_campaign.get("sender_email") or "").strip()
            app_password = app_password or str(saved_campaign.get("app_password") or "").strip()
            full_name = full_name or str(saved_campaign.get("full_name") or "").strip()
        test_recipient = (request.form.get("test_recipient") or sender_email).strip()
        subject = (request.form.get("subject_template") or "JobScout Test-E-Mail").strip()
        body = (request.form.get("body_template") or "Dies ist eine Test-E-Mail von JobScout.").strip()

        if not sender_email:
            return jsonify({"success": False, "message": "Bitte Absender-E-Mail angeben."}), 400
        if not app_password:
            return jsonify({"success": False, "message": "Bitte Gmail App-Passwort angeben."}), 400
        if not test_recipient:
            return jsonify({"success": False, "message": "Bitte Test-Empfänger angeben."}), 400
        if not _is_valid_email(test_recipient):
            return jsonify({"success": False, "message": "Ungültige Test-Empfänger-E-Mail-Adresse."}), 400

        sample_context = {
            "email": test_recipient,
            "company": "JobScout Musterfirma GmbH",
            "Unternehmen": "JobScout Musterfirma GmbH",
            "person": full_name or "Max Mustermann",
            "name": full_name or "Max Mustermann",
            "city": "Köln",
            "Stadt": "Köln",
        }
        rendered_subject = _render_email_template_with_row(subject, sample_context)
        rendered_body = _render_email_template_with_row(body, sample_context)

        sender = _get_email_sender_instance(sender_email, app_password)
        uploaded_attachments = _parse_uploaded_attachments(request.files.getlist("attachments"))
        if not uploaded_attachments and saved_campaign:
            uploaded_attachments = _deserialize_campaign_attachments(saved_campaign.get("attachments") or [])
        ok, msg = sender.send(test_recipient, rendered_subject, rendered_body, attachments=uploaded_attachments, validate=False)
        if not ok:
            return jsonify({"success": False, "message": f"Versand fehlgeschlagen: {msg}"}), 400

        return jsonify({
            "success": True,
            "message": f"Test-E-Mail wurde erfolgreich an {test_recipient} gesendet!"
        })
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400
    except Exception as exc:
        return jsonify({"success": False, "message": f"Fehler beim Senden der Test-E-Mail: {exc}"}), 500

