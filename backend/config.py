"""Application configuration for MedPulse AI."""

from __future__ import annotations

from pathlib import Path
import os
import secrets

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

DEFAULT_DB_PATH = str(DATA_DIR / "medpulse.db")
JWT_ALGORITHM = "HS256"
TOKEN_EXPIRY_HOURS = 24
_RUNTIME_SECRET_KEY = os.getenv("SECRET_KEY") or os.getenv("MEDPULSE_JWT_SECRET") or secrets.token_hex(32)

DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "https://medpulse-ai-psg4.onrender.com",
]

DEFAULT_USER_PREFERENCES = {
    "critical_days": 7,
    "warning_days": 14,
    "expiry_window_days": 30,
    "default_facility_id": None,
    "compact_view": False,
}


def get_db_path() -> str:
    """Return active SQLite database path, respecting MEDPULSE_DB_PATH overrides."""
    return os.environ.get("MEDPULSE_DB_PATH") or DEFAULT_DB_PATH


def get_jwt_secret() -> str:
    """Return signing secret for session JWT tokens."""
    return os.getenv("SECRET_KEY") or os.getenv("MEDPULSE_JWT_SECRET") or _RUNTIME_SECRET_KEY


def get_allowed_origins() -> list[str]:
    """Return CORS allowed origins from ALLOWED_ORIGINS env var or safe defaults."""
    raw = os.getenv("ALLOWED_ORIGINS", "").strip()
    if raw:
        return [o.strip() for o in raw.split(",") if o.strip()]
    return list(DEFAULT_ALLOWED_ORIGINS)
