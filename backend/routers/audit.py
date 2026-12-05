"""Procurement execution and immutable audit log routes."""

from fastapi import APIRouter, Depends

from backend.database import get_db
from backend.schemas import CreateProcurementOrderRequest, UserResponse
from backend.services.auth_service import get_current_user
from backend.services.redistribution import (
    create_procurement_order,
    receive_procurement_order,
)

router = APIRouter(prefix="/api", tags=["Procurement & Audit"])


@router.get("/procurement/orders")
def list_procurement_orders(_: UserResponse = Depends(get_current_user)):
    """List persisted purchase orders with approving user attribution."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT p.*, m.name AS medicine_name, m.unit,
                   f.name AS facility_name,
                   u.full_name AS approved_by_name, u.role AS approved_by_role
            FROM procurement_orders p
            JOIN medicines m ON p.medicine_id = m.id
            JOIN facilities f ON p.facility_id = f.id
            JOIN users u ON p.approved_by_user_id = u.id
            ORDER BY p.id DESC
            """
        ).fetchall()
    return {"orders": [dict(r) for r in rows]}


@router.post("/procurement/order", status_code=201)
def place_procurement_order(
    payload: CreateProcurementOrderRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Approve and persist a procurement purchase order in SQLite."""
    return create_procurement_order(payload, current_user)


@router.post("/procurement/{order_id}/receive")
def mark_procurement_received(
    order_id: int,
    current_user: UserResponse = Depends(get_current_user),
):
    """Receive an ordered PO into SQLite batch inventory."""
    return receive_procurement_order(order_id, current_user)


@router.get("/audit-logs")
def list_audit_logs(_: UserResponse = Depends(get_current_user)):
    """Return immutable SQLite audit log entries."""
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT a.*, f.name AS facility_name
            FROM audit_logs a
            LEFT JOIN facilities f ON a.facility_id = f.id
            ORDER BY a.id DESC
            LIMIT 100
            """
        ).fetchall()
    return {"audit_logs": [dict(r) for r in rows]}
