"""Intelligence API routes for Features 1, 2, 4, and 5."""

from fastapi import APIRouter, Depends, Query

from backend.database import get_db
from backend.schemas import UserResponse
from backend.services.auth_service import get_current_user
from backend.services.intelligence import (
    compute_ai_insights,
    compute_counterfactual_sandbox,
    compute_diversion_anomalies,
    compute_milk_run_bundles,
    compute_procurement_plan,
    compute_spoilage_alerts,
    compute_stockout_and_expiry,
    compute_substitution_recommendations,
    compute_transfer_recommendations,
)

router = APIRouter(prefix="/api", tags=["Intelligence"])


@router.get("/dashboard")
def get_dashboard(
    facility_id: int | None = Query(default=None),
    current_user: UserResponse = Depends(get_current_user),
):
    """Unified live dashboard payload computed strictly from SQLite state."""
    prefs = current_user.preferences
    with get_db() as conn:
        facilities = [
            dict(r)
            for r in conn.execute("SELECT * FROM facilities ORDER BY code").fetchall()
        ]
        medicines = [
            dict(r)
            for r in conn.execute("SELECT * FROM medicines ORDER BY id").fetchall()
        ]
        stockouts, expiry_batches = compute_stockout_and_expiry(conn, prefs=prefs)
        recommendations = compute_transfer_recommendations(conn, prefs=prefs)
        procurement = compute_procurement_plan(conn, prefs=prefs)
        substitutions = compute_substitution_recommendations(conn, prefs=prefs)
        spoilage_alerts = compute_spoilage_alerts(conn)
        milk_run_bundles = compute_milk_run_bundles(conn, recommendations)
        diversion_anomalies = compute_diversion_anomalies(conn, prefs=prefs)
        counterfactual = compute_counterfactual_sandbox(conn, prefs=prefs)
        ai_insights = compute_ai_insights(conn, prefs=prefs)

        surges_rows = conn.execute("SELECT * FROM outbreak_surges ORDER BY id").fetchall()
        admissions_rows = conn.execute(
            """
            SELECT sa.*, f.code AS facility_code, f.name AS facility_name,
                   m.name AS medicine_name, m.unit
            FROM scheduled_admissions sa
            JOIN facilities f ON sa.facility_id = f.id
            JOIN medicines m ON sa.medicine_id = m.id
            WHERE sa.is_active = 1
            ORDER BY sa.scheduled_days_ahead ASC, sa.id DESC
            """
        ).fetchall()

        routes_rows = conn.execute(
            """
            SELECT r.*, sf.code AS source_code, sf.name AS source_name,
                   tf.code AS target_code, tf.name AS target_name
            FROM facility_routes r
            JOIN facilities sf ON r.source_facility_id = sf.id
            JOIN facilities tf ON r.target_facility_id = tf.id
            ORDER BY sf.code, tf.code
            """
        ).fetchall()

        swap_history_rows = conn.execute(
            """
            SELECT sa.*, f.name AS facility_name,
                   m1.name AS primary_medicine_name, m1.unit AS primary_unit,
                   m2.name AS substitute_medicine_name, m2.unit AS substitute_unit,
                   u.full_name AS approved_by_name, u.role AS approved_by_role
            FROM substitution_approvals sa
            JOIN facilities f ON sa.facility_id = f.id
            JOIN medicines m1 ON sa.primary_medicine_id = m1.id
            JOIN medicines m2 ON sa.substitute_medicine_id = m2.id
            JOIN users u ON sa.approved_by_user_id = u.id
            ORDER BY sa.id DESC
            LIMIT 25
            """
        ).fetchall()

        transfers_rows = conn.execute(
            """
            SELECT t.*, m.name AS medicine_name, m.unit,
                   sf.name AS source_facility_name, tf.name AS target_facility_name,
                   u.full_name AS approved_by_name, u.role AS approved_by_role
            FROM transfers t
            JOIN medicines m ON t.medicine_id = m.id
            JOIN facilities sf ON t.source_facility_id = sf.id
            JOIN facilities tf ON t.target_facility_id = tf.id
            JOIN users u ON t.approved_by_user_id = u.id
            ORDER BY t.id DESC
            LIMIT 25
            """
        ).fetchall()

        po_rows = conn.execute(
            """
            SELECT p.*, m.name AS medicine_name, m.unit,
                   f.name AS facility_name,
                   u.full_name AS approved_by_name, u.role AS approved_by_role
            FROM procurement_orders p
            JOIN medicines m ON p.medicine_id = m.id
            JOIN facilities f ON p.facility_id = f.id
            JOIN users u ON p.approved_by_user_id = u.id
            ORDER BY p.id DESC
            LIMIT 25
            """
        ).fetchall()

        audit_rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 30"
        ).fetchall()

    # Optional facility filter for view lists while keeping network-level summary accurate
    filtered_stockouts = (
        [s for s in stockouts if s["facility_id"] == facility_id]
        if facility_id is not None
        else stockouts
    )
    filtered_expiry = (
        [e for e in expiry_batches if e["facility_id"] == facility_id]
        if facility_id is not None
        else expiry_batches
    )
    filtered_procurement = (
        [p for p in procurement if p["facility_id"] == facility_id]
        if facility_id is not None
        else procurement
    )
    filtered_recs = (
        [
            r
            for r in recommendations
            if r["source_facility_id"] == facility_id or r["target_facility_id"] == facility_id
        ]
        if facility_id is not None
        else recommendations
    )
    filtered_subs = (
        [s for s in substitutions if s["facility_id"] == facility_id]
        if facility_id is not None
        else substitutions
    )

    for fac in facilities:
        fac_rows = [s for s in stockouts if s["facility_id"] == fac["id"]]
        fac_exp = [e for e in expiry_batches if e["facility_id"] == fac["id"]]
        fac["total_units"] = round(sum(s["current_stock"] for s in fac_rows), 2)
        fac["critical_count"] = sum(1 for s in fac_rows if s["severity"] == "CRITICAL")
        fac["warning_count"] = sum(1 for s in fac_rows if s["severity"] == "WARNING")
        fac["at_risk_expiry_units"] = round(
            sum(e["at_risk_expiry_units"] for e in fac_exp), 2
        )
        fac["at_risk_value_inr"] = round(sum(e["at_risk_value_inr"] for e in fac_exp), 2)

    kpis = {
        "total_facilities": len(facilities),
        "total_medicines": len(medicines),
        "total_usable_units": round(sum(s["current_stock"] for s in filtered_stockouts), 2),
        "critical_stockouts": sum(1 for s in filtered_stockouts if s["severity"] == "CRITICAL"),
        "warning_stockouts": sum(1 for s in filtered_stockouts if s["severity"] == "WARNING"),
        "at_risk_expiry_units": round(
            sum(e["at_risk_expiry_units"] for e in filtered_expiry), 2
        ),
        "at_risk_expiry_value_inr": round(
            sum(e["at_risk_value_inr"] for e in filtered_expiry), 2
        ),
        "recommended_transfers": len(filtered_recs),
        "salvageable_expiry_units": round(
            sum(r["expiry_units_saved"] for r in filtered_recs), 2
        ),
        "procurement_orders_needed": sum(
            1 for p in filtered_procurement if p["status"] == "ORDER_REQUIRED"
        ),
        "procurement_estimated_inr": round(
            sum(
                p["estimated_order_cost_inr"]
                for p in filtered_procurement
                if p["status"] == "ORDER_REQUIRED"
            ),
            2,
        ),
        "completed_transfers_count": len(transfers_rows),
        "safe_swaps_available": len(filtered_subs),
        "vital_critical_count": sum(
            1 for s in filtered_stockouts if s["ven_class"] == "V" and s["severity"] == "CRITICAL"
        ),
        "spoilage_risk_units": round(sum(a["at_risk_spoilage_units"] for a in spoilage_alerts), 2),
        "milk_run_savings_inr": round(sum(b["transport_cost_saved_inr"] for b in milk_run_bundles), 2),
        "active_surges_count": sum(1 for s in surges_rows if s["is_active"]),
        "disrupted_routes_count": sum(1 for r in routes_rows if r["is_disrupted"]),
    }

    return {
        "kpis": kpis,
        "facilities": facilities,
        "medicines": medicines,
        "stockouts": filtered_stockouts,
        "expiry_batches": filtered_expiry,
        "transfer_recommendations": filtered_recs,
        "procurement_plan": filtered_procurement,
        "substitutions": filtered_subs,
        "substitution_history": [dict(r) for r in swap_history_rows],
        "routes": [dict(r) for r in routes_rows],
        "spoilage_alerts": spoilage_alerts,
        "milk_run_bundles": milk_run_bundles,
        "diversion_anomalies": diversion_anomalies,
        "counterfactual": counterfactual,
        "surges": [dict(r) for r in surges_rows],
        "admissions": [dict(r) for r in admissions_rows],
        "ai_insights": ai_insights,
        "recent_transfers": [dict(r) for r in transfers_rows],
        "procurement_orders": [dict(r) for r in po_rows],
        "audit_logs": [dict(r) for r in audit_rows],
    }


@router.get("/stockouts")
def get_stockouts(
    facility_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    """Feature 1: Predictive Stockout Intelligence."""
    with get_db() as conn:
        stockouts, _ = compute_stockout_and_expiry(conn, prefs=current_user.preferences)
    if facility_id is not None:
        stockouts = [s for s in stockouts if s["facility_id"] == facility_id]
    return {"stockouts": stockouts[offset : offset + limit]}


@router.get("/expiry")
def get_expiry_intelligence(
    facility_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    """Feature 2: Batch-level FEFO Expiry Intelligence."""
    with get_db() as conn:
        _, expiry_batches = compute_stockout_and_expiry(conn, prefs=current_user.preferences)
    if facility_id is not None:
        expiry_batches = [b for b in expiry_batches if b["facility_id"] == facility_id]
    return {
        "expiry_batches": expiry_batches[offset : offset + limit],
        "total_at_risk_units": round(
            sum(b["at_risk_expiry_units"] for b in expiry_batches), 2
        ),
        "total_at_risk_value_inr": round(
            sum(b["at_risk_value_inr"] for b in expiry_batches), 2
        ),
    }


@router.get("/procurement")
def get_procurement_plan(
    facility_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    """Feature 4: Intelligent Procurement Planning."""
    with get_db() as conn:
        plan = compute_procurement_plan(conn, prefs=current_user.preferences)
    if facility_id is not None:
        plan = [p for p in plan if p["facility_id"] == facility_id]
    return {"procurement_plan": plan[offset : offset + limit]}


@router.get("/ai-insights")
def get_ai_insights(current_user: UserResponse = Depends(get_current_user)):
    """Feature 5: AI Decision Intelligence plain-English causal explainers."""
    with get_db() as conn:
        insights = compute_ai_insights(conn, prefs=current_user.preferences)
    return {"ai_insights": insights}


@router.get("/sandbox/counterfactual")
def get_counterfactual_sandbox(current_user: UserResponse = Depends(get_current_user)):
    """Feature 20: Counterfactual What-If Crisis Sandbox comparison."""
    with get_db() as conn:
        return compute_counterfactual_sandbox(conn, prefs=current_user.preferences)
