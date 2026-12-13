import os
from pathlib import Path
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

# Flask Settings
SECRET_KEY = os.getenv("SECRET_KEY", "change-me-local")
DEBUG = os.getenv("DEBUG", "True").lower() in ("true", "1", "yes")
# Testing & Dev Guards
TEST_BLOCK_NETWORK = os.getenv("TEST_BLOCK_NETWORK", "true").lower() in ("true", "1", "yes")

# Employer Fuzzy De-duplication (rapidfuzz)
FUZZY_EMPLOYER_DEDUP_ENABLED = os.getenv("FUZZY_EMPLOYER_DEDUP_ENABLED", "true").lower() in ("true", "1", "yes")
FUZZY_EMPLOYER_NAME_THRESHOLD = float(os.getenv("FUZZY_EMPLOYER_NAME_THRESHOLD", "88"))

# Email Verification via Reacher Docker HTTP Service (optional)
EMAIL_VERIFICATION_ENABLED = os.getenv("EMAIL_VERIFICATION_ENABLED", "false").lower() in ("true", "1", "yes")
REACHER_URL = os.getenv("REACHER_URL", "http://127.0.0.1:8080").strip().rstrip("/")
REACHER_TIMEOUT_SECONDS = float(os.getenv("REACHER_TIMEOUT_SECONDS", "5.0"))

# HTML-to-PDF Renderer ('selenium', 'weasyprint', or 'auto')
PDF_RENDERER = os.getenv("PDF_RENDERER", "auto").strip().lower()

# Background Task Queue (Huey SQLite backend)
HUEY_ENABLED = os.getenv("HUEY_ENABLED", "false").lower() in ("true", "1", "yes")
HUEY_IMMEDIATE = os.getenv("HUEY_IMMEDIATE", "false").lower() in ("true", "1", "yes")

# Company Website Crawler Backend ('current', 'http_first_fallback', or 'crawl4ai')
CRAWLER_BACKEND = os.getenv("CRAWLER_BACKEND", "current").strip().lower()
CRAWLER_MAX_RAM_MB = int(os.getenv("CRAWLER_MAX_RAM_MB", "1024"))
CRAWLER_RECYCLE_AFTER_PAGES = int(os.getenv("CRAWLER_RECYCLE_AFTER_PAGES", "25"))

# CV Parser Backend ('current' or 'docling')
CV_PARSER_BACKEND = os.getenv("CV_PARSER_BACKEND", "current").strip().lower()

# Third-party API Credentials
CAPTCHA_USERID = os.getenv("TRUECAPTCHA_USERID", "").strip()
CAPTCHA_APIKEY = os.getenv("TRUECAPTCHA_APIKEY", "").strip()
# AI Provider Settings (Official OpenAI API - GPT Luna & Optional Gemini)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna").strip()
OPENAI_ENDPOINT = os.getenv("OPENAI_ENDPOINT", "https://api.openai.com/v1").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
AI_PROVIDER = os.getenv("AI_PROVIDER", "openai").strip()

# Supabase Configuration
SUPABASE_URL = os.environ.get("VITE_SUPABASE_URL", os.environ.get("SUPABASE_URL", "")).rstrip("/")
SUPABASE_ANON_KEY = os.environ.get("VITE_SUPABASE_ANON_KEY", os.environ.get("SUPABASE_ANON_KEY", ""))
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
SUPABASE_STORAGE_BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "applications").strip()

# Firebase Configuration
FIREBASE_CONFIG = {
    "apiKey": os.getenv("FIREBASE_API_KEY", "AIzaSyD3xQalpdCJZK2GNCYRP8noiY5ei6oOtFw"),
    "authDomain": os.getenv("FIREBASE_AUTH_DOMAIN", "clients-9d7fe.firebaseapp.com"),
    "projectId": os.getenv("FIREBASE_PROJECT_ID", "clients-9d7fe"),
    "storageBucket": os.getenv("FIREBASE_STORAGE_BUCKET", "clients-9d7fe.firebasestorage.app"),
    "messagingSenderId": os.getenv("FIREBASE_MESSAGING_SENDER_ID", "489647859812"),
    "appId": os.getenv("FIREBASE_APP_ID", "1:489647859812:web:6f0f06a20beef2ea6a9771"),
}

# Runtime & Data Directories
DATA_DIR = BASE_DIR / "data"
HUEY_DB_PATH = os.getenv("HUEY_DB_PATH", str(DATA_DIR / "huey_tasks.db")).strip()
PROGRESS_DIR = DATA_DIR / "progress"
DOWNLOAD_EXPORT_DIR = DATA_DIR / "exports"
PARALLEL_EXPORT_DIR = DATA_DIR / "parallel_exports"
AUTO_EXTRACTION_EXPORT_DIR = DATA_DIR / "auto_extraction_exports"
EMAIL_CAMPAIGN_ASSET_DIR = DATA_DIR / "email_campaign_assets"
GOOGLE_MAPS_EXPORT_DIR = DATA_DIR / "google_maps_exports"

PDF_GENERATOR_DIR = BASE_DIR / "pdf_generator"
PDF_GENERATOR_FRONTEND_DIR = PDF_GENERATOR_DIR / "frontend"
PDF_GENERATOR_SERVICES_DIR = PDF_GENERATOR_DIR / "services"
PDF_GENERATOR_RUNTIME_DIR = DATA_DIR / "pdf_generator"
PDF_GENERATOR_UPLOAD_DIR = PDF_GENERATOR_RUNTIME_DIR / "uploads"
PDF_GENERATOR_TEMP_DIR = PDF_GENERATOR_RUNTIME_DIR / "temp"
PDF_GENERATOR_OUTPUT_DIR = PDF_GENERATOR_RUNTIME_DIR / "generated_pdfs"

# Ensure runtime directories exist
for directory in [
    DATA_DIR,
    PROGRESS_DIR,
    DOWNLOAD_EXPORT_DIR,
    PARALLEL_EXPORT_DIR,
    AUTO_EXTRACTION_EXPORT_DIR,
    EMAIL_CAMPAIGN_ASSET_DIR,
    GOOGLE_MAPS_EXPORT_DIR,
    PDF_GENERATOR_RUNTIME_DIR,
    PDF_GENERATOR_UPLOAD_DIR,
    PDF_GENERATOR_TEMP_DIR,
    PDF_GENERATOR_OUTPUT_DIR,
]:
    directory.mkdir(parents=True, exist_ok=True)
