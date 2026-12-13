"""SPA page shell and navigation routes."""
from flask import Blueprint, redirect, url_for

from services.app_helpers import _render_app_shell

pages_bp = Blueprint("pages", __name__)


@pages_bp.route("/")
def index():
    return _render_app_shell("search")


@pages_bp.route("/add")
def add():
    return redirect(url_for("pages.index"))


@pages_bp.route("/ausbildungen")
def ausbildungen():
    return _render_app_shell("ausbildungen")


@pages_bp.route("/money")
def money():
    return _render_app_shell("money")


@pages_bp.route("/dashboard", methods=["GET"])
def dashboard():
    return _render_app_shell("dashboard")


@pages_bp.route("/firebase", methods=["GET"])
def firebase_page():
    return redirect(url_for("pages.supabase_page"))


@pages_bp.route("/supabase", methods=["GET"])
def supabase_page():
    return _render_app_shell("supabase")


@pages_bp.route("/autofill", methods=["GET"])
@pages_bp.route("/autofill-hub", methods=["GET"])
def autofill_hub_page():
    return _render_app_shell("autofill")


@pages_bp.route("/google-maps")
def google_maps_page():
    return redirect(url_for("pages.index", source="google_maps"), code=302)


@pages_bp.route("/job/<path:refnr>")
def job_detail(refnr):
    return f"Job details for reference: {refnr}"
