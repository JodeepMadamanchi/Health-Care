"""Application configuration for MedPulse AI."""

from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"

DEFAULT_DB_PATH = str(DATA_DIR / "medpulse.db")
JWT_ALGORITHM = "HS256"
TOKEN_EXPIRY_HOURS = 24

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
    return os.environ.get("MEDPULSE_JWT_SECRET") or "medpulse-ai-bengaluru-supply-intel-secret-key"
