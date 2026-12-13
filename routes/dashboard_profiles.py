"""Dashboard, candidate profile, and legacy Firebase application routes."""
from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import re

from flask import Blueprint, flash, jsonify, redirect, request, url_for

from services.firebase_service import _get_firebase_applications, _get_firebase_db

logger = logging.getLogger(__name__)

dashboard_profiles_bp = Blueprint("dashboard_profiles", __name__)
BASE_DIR = Path(__file__).resolve().parent.parent


@dashboard_profiles_bp.route("/api/profile/<profile_id>", methods=["GET"])
def get_candidate_profile(profile_id: str):
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", profile_id or "anass_sibbi")
    profile_path = BASE_DIR / "ai-job-autofill" / "server" / "profiles" / f"{safe_id}.json"
    if not profile_path.exists():
        profile_path = BASE_DIR / "ai-job-autofill" / "server" / "profiles" / "anass_sibbi.json"
    if not profile_path.exists():
        return jsonify({"success": False, "message": "Profile not found"}), 404
    try:
        with open(profile_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return jsonify({"success": True, "profile": data})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@dashboard_profiles_bp.route("/api/profile/<profile_id>", methods=["POST"])
def update_candidate_profile(profile_id: str):
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", profile_id or "anass_sibbi")
    profile_path = BASE_DIR / "ai-job-autofill" / "server" / "profiles" / f"{safe_id}.json"
    if not profile_path.exists():
        return jsonify({"success": False, "message": "Profile not found"}), 404
    try:
        body = request.get_json(silent=True) or {}
        with open(profile_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        applicant = data.setdefault("applicant", {})
        prof = applicant.setdefault("professional_profile", {})

        if "summary_de" in body:
            prof["summary_de"] = str(body["summary_de"]).strip()
        if "headline" in body:
            prof["headline"] = str(body["headline"]).strip()
        if "skills" in body and isinstance(body["skills"], list):
            prof["skills"] = [str(s).strip() for s in body["skills"] if str(s).strip()]

        with open(profile_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        return jsonify({"success": True, "message": "Profil erfolgreich aktualisiert", "profile": data})
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@dashboard_profiles_bp.route("/api/firebase/applications", methods=["GET"])
def firebase_applications_api():
    firebase_applications = _get_firebase_applications()
    return jsonify(
        {
            "success": True,
            "applications": firebase_applications,
            "updated_at": datetime.now().isoformat(),
        }
    )


@dashboard_profiles_bp.route("/api/dashboard/campaigns", methods=["GET"])
def dashboard_campaigns_api():
    from services.bulk_email_worker import _list_dashboard_campaigns_with_jobs
    campaigns = _list_dashboard_campaigns_with_jobs()
    return jsonify(
        {
            "success": True,
            "campaigns": campaigns,
            "updated_at": datetime.now().isoformat(),
        }
    )


@dashboard_profiles_bp.route("/api/campaign/delete/<campaign_id>", methods=["POST"])
def delete_campaign_template_api(campaign_id: str):
    from services.bulk_email_worker import _delete_saved_email_campaign_with_guard
    success, message, status_code = _delete_saved_email_campaign_with_guard(campaign_id)
    return jsonify({"success": success, "message": message, "campaign_id": campaign_id}), status_code


@dashboard_profiles_bp.route("/dashboard/delete/<campaign_id>", methods=["POST"])
def delete_dashboard_campaign(campaign_id: str):
    from services.bulk_email_worker import _delete_saved_email_campaign_with_guard
    success, message, _ = _delete_saved_email_campaign_with_guard(campaign_id)
    flash(message, "success" if success else "error")
    return redirect(url_for("pages.dashboard"))


@dashboard_profiles_bp.route("/api/firebase/delete/<application_id>", methods=["POST"])
def delete_firebase_application(application_id: str):
    """Delete an application from Firebase Firestore."""
    try:
        db = _get_firebase_db()
        if db is None:
            return jsonify({"success": False, "message": "Firebase not available"}), 500

        db.collection("applications").document(application_id).delete()
        return jsonify({"success": True, "message": f"Application {application_id} deleted from Firebase"})
    except Exception as e:
        logger.error(f"Failed to delete Firebase application: {e}")
        return jsonify({"success": False, "message": str(e)}), 500
