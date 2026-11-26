"""Application configuration and domain constants."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from dotenv import load_dotenv

APP_NAME = "ROAD HAZARD SAFETY SYSTEM"

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# Paths
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
ANNOTATED_DIR = DATA_DIR / "annotated"
SAMPLE_DIR = DATA_DIR / "sample_images"
SQLITE_DB_PATH = Path(os.getenv("SQLITE_DB_PATH", str(DATA_DIR / "road_hazard.db")))

for _dir in (DATA_DIR, UPLOAD_DIR, ANNOTATED_DIR, SAMPLE_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

# AI Model Weights (preserved from original repository)
MODEL_1_PATH = Path(
    os.getenv(
        "MODEL_1_PATH",
        str(
            BASE_DIR
            / "RoadDetectionModel"
            / "RoadModel_yolov8m.pt_rounds120_b9"
            / "weights"
            / "best.pt"
        ),
    )
)
MODEL_2_PATH = Path(
    os.getenv("MODEL_2_PATH", str(BASE_DIR / "YOLOv8_Small_2nd_Model.pt"))
)

MODEL_1_CONF = float(os.getenv("MODEL_1_CONF", "0.25"))
MODEL_2_CONF = float(os.getenv("MODEL_2_CONF", "0.28"))

# Classes explicitly excluded (vehicle & pedestrian traffic analytics removed)
EXCLUDED_DETECTION_CLASSES = {
    "heavy-vehicle",
    "light-vehicle",
    "pedestrian",
    "car",
    "truck",
    "bus",
    "motorcycle",
    "bicycle",
    "person",
}

# Domain Enums
HAZARD_CATEGORIES = [
    "Pothole",
    "Broken Road",
    "Waterlogging",
    "Road Damage",
    "Dangerous Obstruction",
    "Other Road Hazard",
]

SEVERITY_LEVELS = ["Low", "Medium", "High", "Critical"]

REPORT_STATUSES = [
    "Pending",
    "Verified",
    "Assigned",
    "In Progress",
    "Resolved",
    "Rejected",
]

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".jfif"}

# Security & Auth
JWT_SECRET = os.getenv("JWT_SECRET") or secrets.token_urlsafe(32)
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))

# Supabase (optional cloud backend; falls back to local SQLite + disk storage when unset)
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "").strip()
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
SUPABASE_STORAGE_BUCKET = os.getenv("SUPABASE_STORAGE_BUCKET", "hazard-photos").strip()

SUPABASE_CONFIGURED = bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)

# Email Notification (optional real SMTP; records demo_queued when unset)
SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
SMTP_FROM_EMAIL = os.getenv("SMTP_FROM_EMAIL", SMTP_USER).strip()
SMTP_USE_TLS = os.getenv("SMTP_USE_TLS", "true").lower() in ("1", "true", "yes")
SMTP_CONFIGURED = bool(SMTP_HOST and SMTP_USER and SMTP_PASSWORD and SMTP_FROM_EMAIL)

# Optional External Maps / Push / AI Credentials (server-side awareness only)
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
FCM_SERVER_KEY = os.getenv("FCM_SERVER_KEY", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

DEFAULT_ALERT_RADIUS_METERS = int(os.getenv("DEFAULT_ALERT_RADIUS_METERS", "500"))
