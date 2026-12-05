"""SQLite connection management, schema initialization, and audit helpers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from backend.config import get_db_path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS facilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    facility_type TEXT NOT NULL,
    lead_staff_name TEXT NOT NULL,
    lead_staff_role TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    fridge_status TEXT NOT NULL DEFAULT 'HEALTHY',
    fridge_temp_c REAL NOT NULL DEFAULT 4.5,
    ambient_temp_c REAL NOT NULL DEFAULT 29.0,
    heatwave_alert INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL,
    facility_id INTEGER REFERENCES facilities(id),
    preferences_json TEXT NOT NULL DEFAULT '{}',
    is_demo_user INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    unit TEXT NOT NULL,
    unit_cost_inr REAL NOT NULL,
    lead_time_days INTEGER NOT NULL,
    safety_stock_days INTEGER NOT NULL,
    target_cover_days INTEGER NOT NULL,
    expiry_alert_days INTEGER NOT NULL DEFAULT 30,
    ven_class TEXT NOT NULL DEFAULT 'E',
    requires_cold_chain INTEGER NOT NULL DEFAULT 0,
    storage_temp_range TEXT NOT NULL DEFAULT '15°C–25°C',
    crash_cart_reserve_units REAL NOT NULL DEFAULT 0,
    supplier_delay_days INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS facility_consumption (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    daily_consumption_rate REAL NOT NULL CHECK (daily_consumption_rate >= 0),
    updated_at TEXT NOT NULL,
    UNIQUE(facility_id, medicine_id)
);

CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_code TEXT NOT NULL,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    quantity REAL NOT NULL CHECK (quantity >= 0),
    expiry_date TEXT NOT NULL,
    received_at TEXT NOT NULL,
    source_info TEXT NOT NULL DEFAULT 'Seeded Inventory',
    is_quarantined INTEGER NOT NULL DEFAULT 0,
    quarantine_reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id),
    source_facility_id INTEGER NOT NULL REFERENCES facilities(id),
    target_facility_id INTEGER NOT NULL REFERENCES facilities(id),
    source_batch_id INTEGER REFERENCES batches(id),
    batch_code TEXT NOT NULL,
    quantity REAL NOT NULL CHECK (quantity > 0),
    expiry_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DISPATCHED',
    rationale TEXT NOT NULL,
    days_gained_target REAL NOT NULL DEFAULT 0,
    expiry_units_saved REAL NOT NULL DEFAULT 0,
    transit_hours REAL NOT NULL DEFAULT 0,
    usable_units REAL NOT NULL DEFAULT 0,
    donor_days_before REAL NOT NULL DEFAULT 0,
    donor_days_after REAL NOT NULL DEFAULT 0,
    cold_chain_verified INTEGER NOT NULL DEFAULT 1,
    challan_number TEXT NOT NULL DEFAULT '',
    coordinator_approved_by_id INTEGER REFERENCES users(id),
    coordinator_approved_at TEXT,
    approved_by_user_id INTEGER NOT NULL REFERENCES users(id),
    approved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS facility_routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    target_facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    distance_km REAL NOT NULL,
    transit_hours REAL NOT NULL,
    transit_days REAL NOT NULL,
    cold_chain_capable INTEGER NOT NULL DEFAULT 1,
    insulated_box_holdover_hours REAL NOT NULL DEFAULT 12.0,
    route_notes TEXT NOT NULL DEFAULT '',
    is_disrupted INTEGER NOT NULL DEFAULT 0,
    disruption_reason TEXT NOT NULL DEFAULT '',
    UNIQUE(source_facility_id, target_facility_id)
);

CREATE TABLE IF NOT EXISTS outbreak_surges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category_pattern TEXT NOT NULL,
    demand_multiplier REAL NOT NULL DEFAULT 1.0 CHECK (demand_multiplier >= 0.5),
    is_active INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_admissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id) ON DELETE CASCADE,
    medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    patient_count INTEGER NOT NULL CHECK (patient_count > 0),
    extra_units_per_patient REAL NOT NULL CHECK (extra_units_per_patient > 0),
    scheduled_days_ahead INTEGER NOT NULL CHECK (scheduled_days_ahead > 0),
    notes TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS therapeutic_substitutes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    primary_medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    substitute_medicine_id INTEGER NOT NULL REFERENCES medicines(id) ON DELETE CASCADE,
    equivalence_type TEXT NOT NULL,
    conversion_ratio REAL NOT NULL CHECK (conversion_ratio > 0),
    dose_rule TEXT NOT NULL,
    pharmacist_signoff_notes TEXT NOT NULL,
    requires_pharmacist_signoff INTEGER NOT NULL DEFAULT 1,
    UNIQUE(primary_medicine_id, substitute_medicine_id)
);

CREATE TABLE IF NOT EXISTS substitution_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id),
    primary_medicine_id INTEGER NOT NULL REFERENCES medicines(id),
    substitute_medicine_id INTEGER NOT NULL REFERENCES medicines(id),
    primary_quantity_equivalent REAL NOT NULL CHECK (primary_quantity_equivalent > 0),
    substitute_quantity_allocated REAL NOT NULL CHECK (substitute_quantity_allocated > 0),
    dose_rule TEXT NOT NULL,
    pharmacist_notes TEXT NOT NULL,
    approved_by_user_id INTEGER NOT NULL REFERENCES users(id),
    approved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS procurement_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    facility_id INTEGER NOT NULL REFERENCES facilities(id),
    medicine_id INTEGER NOT NULL REFERENCES medicines(id),
    quantity REAL NOT NULL CHECK (quantity > 0),
    reorder_point REAL NOT NULL,
    unit_cost_inr REAL NOT NULL,
    total_cost_inr REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'ORDERED',
    rationale TEXT NOT NULL,
    approved_by_user_id INTEGER NOT NULL REFERENCES users(id),
    approved_at TEXT NOT NULL,
    received_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    user_id INTEGER REFERENCES users(id),
    user_name TEXT NOT NULL,
    user_role TEXT NOT NULL,
    facility_id INTEGER REFERENCES facilities(id),
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_batches_fac_med_exp
    ON batches(facility_id, medicine_id, expiry_date);
CREATE INDEX IF NOT EXISTS idx_batches_facility_id
    ON batches(facility_id);
CREATE INDEX IF NOT EXISTS idx_batches_medicine_id
    ON batches(medicine_id);
CREATE INDEX IF NOT EXISTS idx_batches_batch_code
    ON batches(batch_code);
CREATE INDEX IF NOT EXISTS idx_batches_expiry_date
    ON batches(expiry_date);
CREATE INDEX IF NOT EXISTS idx_users_facility_id
    ON users(facility_id);
CREATE INDEX IF NOT EXISTS idx_fc_fac_med
    ON facility_consumption(facility_id, medicine_id);
CREATE INDEX IF NOT EXISTS idx_transfers_medicine_id
    ON transfers(medicine_id);
CREATE INDEX IF NOT EXISTS idx_transfers_src_fac
    ON transfers(source_facility_id);
CREATE INDEX IF NOT EXISTS idx_transfers_tgt_fac
    ON transfers(target_facility_id);
CREATE INDEX IF NOT EXISTS idx_transfers_status
    ON transfers(status);
CREATE INDEX IF NOT EXISTS idx_po_fac_med_status
    ON procurement_orders(facility_id, medicine_id, status);
CREATE INDEX IF NOT EXISTS idx_adm_fac_med
    ON scheduled_admissions(facility_id, medicine_id);
CREATE INDEX IF NOT EXISTS idx_transfers_approved_at
    ON transfers(approved_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_created_at
    ON audit_logs(created_at DESC);
"""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def create_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Open a configured SQLite connection with foreign keys enabled."""
    target = db_path or get_db_path()
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def get_db(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield a transactional SQLite connection, committing on success."""
    conn = create_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Idempotently add a column to an existing SQLite table if missing."""
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Upgrade existing Batch 1/2 SQLite tables with Batch 2/3 columns."""
    _ensure_column(conn, "facilities", "fridge_status", "TEXT NOT NULL DEFAULT 'HEALTHY'")
    _ensure_column(conn, "facilities", "fridge_temp_c", "REAL NOT NULL DEFAULT 4.5")
    _ensure_column(conn, "facilities", "ambient_temp_c", "REAL NOT NULL DEFAULT 29.0")
    _ensure_column(conn, "facilities", "heatwave_alert", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "facility_routes", "is_disrupted", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "facility_routes", "disruption_reason", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "medicines", "ven_class", "TEXT NOT NULL DEFAULT 'E'")
    _ensure_column(conn, "medicines", "requires_cold_chain", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "medicines", "storage_temp_range", "TEXT NOT NULL DEFAULT '15°C–25°C'")
    _ensure_column(conn, "medicines", "crash_cart_reserve_units", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "medicines", "supplier_delay_days", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "batches", "is_quarantined", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "batches", "quarantine_reason", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "transfers", "transit_hours", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "transfers", "usable_units", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "transfers", "donor_days_before", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "transfers", "donor_days_after", "REAL NOT NULL DEFAULT 0")
    _ensure_column(conn, "transfers", "cold_chain_verified", "INTEGER NOT NULL DEFAULT 1")
    _ensure_column(conn, "transfers", "challan_number", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "transfers", "coordinator_approved_by_id", "INTEGER REFERENCES users(id)")
    _ensure_column(conn, "transfers", "coordinator_approved_at", "TEXT")


def init_db(db_path: str | None = None) -> None:
    """Create all MedPulse AI database tables and indexes if absent."""
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_schema(conn)


def record_audit_log(
    conn: sqlite3.Connection,
    *,
    event_type: str,
    entity_type: str,
    entity_id: int | None,
    user_id: int | None,
    user_name: str,
    user_role: str,
    facility_id: int | None,
    summary: str,
    details: dict[str, Any] | None = None,
) -> int:
    """Insert an immutable audit trail entry within the active transaction."""
    cursor = conn.execute(
        """
        INSERT INTO audit_logs (
            event_type, entity_type, entity_id, user_id, user_name,
            user_role, facility_id, summary, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_type,
            entity_type,
            entity_id,
            user_id,
            user_name,
            user_role,
            facility_id,
            summary,
            json.dumps(details or {}),
            utc_now_iso(),
        ),
    )
    return int(cursor.lastrowid)
