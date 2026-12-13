import shutil
from datetime import datetime, timezone
from flask import Blueprint, jsonify
from config import DATA_DIR, CAPTCHA_USERID, CAPTCHA_APIKEY, OPENAI_API_KEY, GEMINI_API_KEY, SUPABASE_URL
from services.system_monitor import system_monitor

health_bp = Blueprint("health", __name__)


@health_bp.get("/api/health/live")
def backend_liveness():
    """Uncached backend heartbeat independent of disk/provider diagnostics."""
    response = jsonify(status="ok", service="jobscout")
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@health_bp.route("/health", methods=["GET"])
@health_bp.route("/api/health", methods=["GET"])
def health_check():
    """System health check and diagnostic endpoint."""
    total, used, free = shutil.disk_usage(DATA_DIR)
    
    return jsonify({
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "services": {
            "true_captcha": bool(CAPTCHA_USERID and CAPTCHA_APIKEY),
            "openai": bool(OPENAI_API_KEY),
            "gemini": bool(GEMINI_API_KEY),
            "supabase": bool(SUPABASE_URL),
        },
        "storage": {
            "data_dir": str(DATA_DIR),
            "free_gb": round(free / (1024 ** 3), 2),
            "total_gb": round(total / (1024 ** 3), 2),
        }
    }), 200


@health_bp.route("/api/system/resources", methods=["GET"])
def system_resources():
    """Lightweight real-time host and scraper resource telemetry endpoint."""
    snapshot = system_monitor.get_snapshot()
    response = jsonify(snapshot)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response, 200
