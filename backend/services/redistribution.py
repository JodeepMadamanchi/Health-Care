"""Feature 3 & Feature 4 transactional execution: transfers, procurement, stock updates."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from fastapi import HTTPException, status

from backend.database import get_db, record_audit_log, utc_now_iso
from backend.schemas import (
    AddBatchRequest,
    ApproveSubstitutionRequest,
    ApproveTransferRequest,
    ConsumeStockRequest,
    ConsumptionRateUpdateRequest,
    CreateProcurementOrderRequest,
    UserResponse,
    ValidateTransferRequest,
)
from backend.services.intelligence import (
    compute_procurement_plan,
    compute_stockout_and_expiry,
    evaluate_transfer_guardrails,
)


def validate_transfer_preflight(payload: ValidateTransferRequest) -> dict[str, Any]:
    """Run Features 6, 7, and 10 guardrails before dispatch without mutating SQLite."""
    if payload.source_facility_id == payload.target_facility_id:
        return {
            "found": False,
            "can_dispatch": False,
            "block_reasons": ["Source and target facilities must be different."],
        }
    with get_db() as conn:
        return evaluate_transfer_guardrails(
            conn,
            source_facility_id=payload.source_facility_id,
            target_facility_id=payload.target_facility_id,
            medicine_id=payload.medicine_id,
            source_batch_id=payload.source_batch_id,
            quantity=payload.quantity,
        )


def approve_and_dispatch_transfer(
    payload: ApproveTransferRequest,
    current_user: UserResponse,
) -> dict[str, Any]:
    """Atomically move batch stock from source to target facility and write audit logs."""
    if payload.source_facility_id == payload.target_facility_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source and target facilities must be different.",
        )

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        src_fac = conn.execute(
            "SELECT * FROM facilities WHERE id = ?", (payload.source_facility_id,)
        ).fetchone()
        tgt_fac = conn.execute(
            "SELECT * FROM facilities WHERE id = ?", (payload.target_facility_id,)
        ).fetchone()
        med = conn.execute(
            "SELECT * FROM medicines WHERE id = ?", (payload.medicine_id,)
        ).fetchone()
        if not src_fac or not tgt_fac or not med:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")

        src_batch = conn.execute(
            """
            SELECT * FROM batches
            WHERE id = ? AND facility_id = ? AND medicine_id = ?
            """,
            (payload.source_batch_id, payload.source_facility_id, payload.medicine_id),
        ).fetchone()
        if not src_batch:
            raise HTTPException(
                status_code=404,
                detail="Source batch not found for the specified facility and medicine.",
            )

        available_qty = float(src_batch["quantity"])
        if available_qty < payload.quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient stock in batch {src_batch['batch_code']}: {available_qty:g} available, {payload.quantity:g} requested.",
            )

        guard = evaluate_transfer_guardrails(
            conn,
            source_facility_id=payload.source_facility_id,
            target_facility_id=payload.target_facility_id,
            medicine_id=payload.medicine_id,
            source_batch_id=payload.source_batch_id,
            quantity=payload.quantity,
        )
        if not guard["can_dispatch"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=" | ".join(guard["block_reasons"]),
            )

        # Capture before snapshot for audit & impact calculation
        before_stockouts, before_expiry = compute_stockout_and_expiry(
            conn, prefs=current_user.preferences
        )
        before_src_at_risk = sum(
            b["at_risk_expiry_units"]
            for b in before_expiry
            if b["facility_id"] == payload.source_facility_id and b["medicine_id"] == payload.medicine_id
        )
        before_tgt_row = next(
            (
                s
                for s in before_stockouts
                if s["facility_id"] == payload.target_facility_id and s["medicine_id"] == payload.medicine_id
            ),
            None,
        )
        before_tgt_days = (before_tgt_row["days_to_stockout"] or 0.0) if before_tgt_row else 0.0
        before_tgt_stock = before_tgt_row["current_stock"] if before_tgt_row else 0.0

        # 1. Deduct from source batch
        new_src_batch_qty = round(available_qty - payload.quantity, 4)
        conn.execute(
            "UPDATE batches SET quantity = ? WHERE id = ?",
            (new_src_batch_qty, int(src_batch["id"])),
        )

        # 2. Credit target facility preserving batch_code & expiry_date for accurate FEFO
        existing_tgt_batch = conn.execute(
            """
            SELECT id, quantity FROM batches
            WHERE facility_id = ? AND medicine_id = ? AND batch_code = ? AND expiry_date = ?
            """,
            (
                payload.target_facility_id,
                payload.medicine_id,
                src_batch["batch_code"],
                src_batch["expiry_date"],
            ),
        ).fetchone()

        now = utc_now_iso()
        if existing_tgt_batch:
            conn.execute(
                "UPDATE batches SET quantity = ? WHERE id = ?",
                (
                    round(float(existing_tgt_batch["quantity"]) + payload.quantity, 4),
                    int(existing_tgt_batch["id"]),
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO batches (
                    batch_code, facility_id, medicine_id, quantity,
                    expiry_date, received_at, source_info
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    src_batch["batch_code"],
                    payload.target_facility_id,
                    payload.medicine_id,
                    payload.quantity,
                    src_batch["expiry_date"],
                    now,
                    f"Redistributed from {src_fac['name']}",
                ),
            )

        # Compute after impact
        after_stockouts, after_expiry = compute_stockout_and_expiry(
            conn, prefs=current_user.preferences
        )
        after_src_at_risk = sum(
            b["at_risk_expiry_units"]
            for b in after_expiry
            if b["facility_id"] == payload.source_facility_id and b["medicine_id"] == payload.medicine_id
        )
        after_tgt_row = next(
            (
                s
                for s in after_stockouts
                if s["facility_id"] == payload.target_facility_id and s["medicine_id"] == payload.medicine_id
            ),
            None,
        )
        after_tgt_days = (after_tgt_row["days_to_stockout"] or 0.0) if after_tgt_row else 0.0
        after_tgt_stock = after_tgt_row["current_stock"] if after_tgt_row else 0.0
        days_gained = round(after_tgt_days - before_tgt_days, 2)
        expiry_saved = round(max(0.0, before_src_at_risk - after_src_at_risk), 2)

        # 3. Record transfer row
        xfer_cur = conn.execute(
            """
            INSERT INTO transfers (
                medicine_id, source_facility_id, target_facility_id, source_batch_id,
                batch_code, quantity, expiry_date, status, rationale,
                days_gained_target, expiry_units_saved,
                transit_hours, usable_units, donor_days_before, donor_days_after, cold_chain_verified,
                approved_by_user_id, approved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'DISPATCHED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.medicine_id,
                payload.source_facility_id,
                payload.target_facility_id,
                int(src_batch["id"]),
                src_batch["batch_code"],
                payload.quantity,
                src_batch["expiry_date"],
                payload.rationale,
                days_gained,
                expiry_saved,
                guard["transit_hours"],
                guard["usable_units"],
                guard["donor_days_before"] or 0.0,
                guard["donor_days_after"] or 0.0,
                1 if guard["cold_chain_ok"] else 0,
                current_user.id,
                now,
            ),
        )
        transfer_id = int(xfer_cur.lastrowid)
        challan_no = f"CHLN-{date.today().year}-{transfer_id:04d}"
        coord_id = current_user.id if current_user.role in ("Regional Coordinator", "Admin") else None
        coord_at = now if coord_id else None
        conn.execute(
            "UPDATE transfers SET challan_number = ?, coordinator_approved_by_id = ?, coordinator_approved_at = ? WHERE id = ?",
            (challan_no, coord_id, coord_at, transfer_id),
        )

        # 4. Record audit log attributed to approving user
        summary = (
            f"Approved & dispatched {payload.quantity:g} {med['unit']} of {med['name']} "
            f"(batch {src_batch['batch_code']}) from {src_fac['name']} to {tgt_fac['name']}"
        )
        record_audit_log(
            conn,
            event_type="TRANSFER_APPROVED",
            entity_type="transfer",
            entity_id=transfer_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.target_facility_id,
            summary=summary,
            details={
                "medicine": med["name"],
                "batch_code": src_batch["batch_code"],
                "quantity": payload.quantity,
                "source_facility": src_fac["name"],
                "target_facility": tgt_fac["name"],
                "target_stock_before": before_tgt_stock,
                "target_stock_after": after_tgt_stock,
                "target_days_before": before_tgt_days,
                "target_days_after": after_tgt_days,
                "expiry_units_saved": expiry_saved,
                "usable_units": guard["usable_units"],
                "viability_status": guard["viability_status"],
                "donor_days_before": guard["donor_days_before"],
                "donor_days_after": guard["donor_days_after"],
                "cold_chain_status": guard["cold_chain_status"],
            },
        )

        return {
            "transfer_id": transfer_id,
            "status": "DISPATCHED",
            "medicine_name": med["name"],
            "batch_code": src_batch["batch_code"],
            "quantity": payload.quantity,
            "usable_units": guard["usable_units"],
            "viability_status": guard["viability_status"],
            "viability_reason": guard["viability_reason"],
            "donor_days_before": guard["donor_days_before"],
            "donor_days_after": guard["donor_days_after"],
            "cold_chain_status": guard["cold_chain_status"],
            "source_facility_name": src_fac["name"],
            "target_facility_name": tgt_fac["name"],
            "target_days_before": before_tgt_days,
            "target_days_after": after_tgt_days,
            "days_gained_target": days_gained,
            "expiry_units_saved": expiry_saved,
            "approved_by": current_user.full_name,
            "approved_at": now,
        }


def approve_substitution(
    payload: ApproveSubstitutionRequest,
    current_user: UserResponse,
) -> dict[str, Any]:
    """Feature 8: Approve a therapeutic substitute with pharmacist sign-off and FEFO allocation."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (payload.facility_id,)).fetchone()
        pri = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.primary_medicine_id,)).fetchone()
        sub = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.substitute_medicine_id,)).fetchone()
        if not fac or not pri or not sub:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")

        rule = conn.execute(
            """
            SELECT * FROM therapeutic_substitutes
            WHERE primary_medicine_id = ? AND substitute_medicine_id = ?
            """,
            (payload.primary_medicine_id, payload.substitute_medicine_id),
        ).fetchone()
        if not rule:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No approved clinical equivalence rule exists for this medicine pair.",
            )

        ratio = float(rule["conversion_ratio"])
        sub_qty_needed = round(payload.primary_quantity_equivalent * ratio, 4)
        sub_batches = conn.execute(
            """
            SELECT * FROM batches
            WHERE facility_id = ? AND medicine_id = ? AND quantity > 0
            ORDER BY expiry_date ASC, id ASC
            """,
            (payload.facility_id, payload.substitute_medicine_id),
        ).fetchall()
        total_sub_avail = sum(float(b["quantity"]) for b in sub_batches)
        if total_sub_avail < sub_qty_needed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Insufficient {sub['name']} stock at {fac['name']}: {total_sub_avail:g} available, {sub_qty_needed:g} required.",
            )

        remaining = sub_qty_needed
        for b in sub_batches:
            if remaining <= 0:
                break
            b_qty = float(b["quantity"])
            take = min(b_qty, remaining)
            conn.execute(
                "UPDATE batches SET quantity = ? WHERE id = ?",
                (round(b_qty - take, 4), int(b["id"])),
            )
            remaining = round(remaining - take, 4)

        now = utc_now_iso()
        cur = conn.execute(
            """
            INSERT INTO substitution_approvals (
                facility_id, primary_medicine_id, substitute_medicine_id,
                primary_quantity_equivalent, substitute_quantity_allocated,
                dose_rule, pharmacist_notes, approved_by_user_id, approved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.facility_id,
                payload.primary_medicine_id,
                payload.substitute_medicine_id,
                payload.primary_quantity_equivalent,
                sub_qty_needed,
                rule["dose_rule"],
                payload.pharmacist_notes.strip(),
                current_user.id,
                now,
            ),
        )
        swap_id = int(cur.lastrowid)

        record_audit_log(
            conn,
            event_type="SUBSTITUTION_APPROVED",
            entity_type="substitution_approval",
            entity_id=swap_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.facility_id,
            summary=(
                f"Approved therapeutic swap at {fac['name']}: {sub_qty_needed:g} {sub['unit']} of {sub['name']} "
                f"substituting for {payload.primary_quantity_equivalent:g} {pri['unit']} of {pri['name']}"
            ),
            details={
                "swap_id": swap_id,
                "dose_rule": rule["dose_rule"],
                "pharmacist_notes": payload.pharmacist_notes.strip(),
                "conversion_ratio": ratio,
            },
        )
        return {
            "swap_id": swap_id,
            "facility_name": fac["name"],
            "primary_medicine_name": pri["name"],
            "substitute_medicine_name": sub["name"],
            "primary_quantity_equivalent": payload.primary_quantity_equivalent,
            "substitute_quantity_allocated": sub_qty_needed,
            "dose_rule": rule["dose_rule"],
            "pharmacist_notes": payload.pharmacist_notes.strip(),
            "approved_by": current_user.full_name,
            "approved_at": now,
        }


def create_procurement_order(
    payload: CreateProcurementOrderRequest,
    current_user: UserResponse,
) -> dict[str, Any]:
    """Create a persisted purchase order in SQLite and log user attribution."""
    with get_db() as conn:
        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (payload.facility_id,)).fetchone()
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.medicine_id,)).fetchone()
        if not fac or not med:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")

        plan = compute_procurement_plan(conn, prefs=current_user.preferences)
        plan_row = next(
            (p for p in plan if p["facility_id"] == payload.facility_id and p["medicine_id"] == payload.medicine_id),
            None,
        )
        rop = float(plan_row["reorder_point"]) if plan_row else 0.0
        unit_cost = float(med["unit_cost_inr"])
        total_cost = round(payload.quantity * unit_cost, 2)
        now = utc_now_iso()

        cur = conn.execute(
            """
            INSERT INTO procurement_orders (
                facility_id, medicine_id, quantity, reorder_point,
                unit_cost_inr, total_cost_inr, status, rationale,
                approved_by_user_id, approved_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'ORDERED', ?, ?, ?)
            """,
            (
                payload.facility_id,
                payload.medicine_id,
                payload.quantity,
                rop,
                unit_cost,
                total_cost,
                payload.rationale,
                current_user.id,
                now,
            ),
        )
        order_id = int(cur.lastrowid)

        record_audit_log(
            conn,
            event_type="PROCUREMENT_ORDERED",
            entity_type="procurement_order",
            entity_id=order_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.facility_id,
            summary=(
                f"Approved PO #{order_id} for {payload.quantity:g} {med['unit']} of {med['name']} "
                f"at {fac['name']} (₹{total_cost:,.0f})"
            ),
            details={
                "order_id": order_id,
                "facility": fac["name"],
                "medicine": med["name"],
                "quantity": payload.quantity,
                "reorder_point": rop,
                "total_cost_inr": total_cost,
            },
        )

        return {
            "order_id": order_id,
            "facility_name": fac["name"],
            "medicine_name": med["name"],
            "quantity": payload.quantity,
            "total_cost_inr": total_cost,
            "status": "ORDERED",
            "approved_by": current_user.full_name,
            "approved_at": now,
        }


def receive_procurement_order(order_id: int, current_user: UserResponse) -> dict[str, Any]:
    """Mark an ORDERED purchase order as RECEIVED and insert fresh batch stock."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        order = conn.execute(
            "SELECT * FROM procurement_orders WHERE id = ?", (order_id,)
        ).fetchone()
        if not order:
            raise HTTPException(status_code=404, detail="Procurement order not found.")
        if order["status"] == "RECEIVED":
            raise HTTPException(status_code=400, detail="Order has already been received.")

        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (order["facility_id"],)).fetchone()
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (order["medicine_id"],)).fetchone()
        now = utc_now_iso()
        exp_date = (date.today() + timedelta(days=365)).isoformat()
        batch_code = f"PO-{order_id:04d}-{med['code']}"

        conn.execute(
            "UPDATE procurement_orders SET status = 'RECEIVED', received_at = ? WHERE id = ?",
            (now, order_id),
        )
        batch_cur = conn.execute(
            """
            INSERT INTO batches (
                batch_code, facility_id, medicine_id, quantity,
                expiry_date, received_at, source_info
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                batch_code,
                int(order["facility_id"]),
                int(order["medicine_id"]),
                float(order["quantity"]),
                exp_date,
                now,
                f"Supplier Delivery (PO #{order_id})",
            ),
        )
        record_audit_log(
            conn,
            event_type="PROCUREMENT_RECEIVED",
            entity_type="procurement_order",
            entity_id=order_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=int(order["facility_id"]),
            summary=(
                f"Received PO #{order_id}: +{float(order['quantity']):g} {med['unit']} of {med['name']} "
                f"into batch {batch_code} at {fac['name']}"
            ),
            details={"batch_id": int(batch_cur.lastrowid), "batch_code": batch_code, "expiry_date": exp_date},
        )
        return {
            "order_id": order_id,
            "status": "RECEIVED",
            "batch_code": batch_code,
            "quantity": float(order["quantity"]),
            "expiry_date": exp_date,
        }


def consume_stock_fefo(payload: ConsumeStockRequest, current_user: UserResponse) -> dict[str, Any]:
    """Deduct dispensed stock strictly following FEFO (earliest expiry batch first)."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (payload.facility_id,)).fetchone()
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.medicine_id,)).fetchone()
        if not fac or not med:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")

        batches = conn.execute(
            """
            SELECT * FROM batches
            WHERE facility_id = ? AND medicine_id = ? AND quantity > 0
            ORDER BY expiry_date ASC, id ASC
            """,
            (payload.facility_id, payload.medicine_id),
        ).fetchall()
        total_avail = sum(float(b["quantity"]) for b in batches)
        if total_avail < payload.quantity:
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient stock to dispense {payload.quantity:g} {med['unit']} ({total_avail:g} available).",
            )

        remaining = payload.quantity
        deducted_batches: list[dict[str, Any]] = []
        for b in batches:
            if remaining <= 0:
                break
            b_qty = float(b["quantity"])
            take = min(b_qty, remaining)
            conn.execute(
                "UPDATE batches SET quantity = ? WHERE id = ?",
                (round(b_qty - take, 4), int(b["id"])),
            )
            deducted_batches.append({"batch_code": b["batch_code"], "deducted": round(take, 2)})
            remaining = round(remaining - take, 4)

        record_audit_log(
            conn,
            event_type="STOCK_CONSUMED",
            entity_type="inventory",
            entity_id=payload.medicine_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.facility_id,
            summary=f"Dispensed {payload.quantity:g} {med['unit']} of {med['name']} at {fac['name']} (FEFO)",
            details={"batches": deducted_batches},
        )
        return {
            "facility_name": fac["name"],
            "medicine_name": med["name"],
            "dispensed_quantity": payload.quantity,
            "batches_used": deducted_batches,
        }


def update_consumption_rate(
    payload: ConsumptionRateUpdateRequest, current_user: UserResponse
) -> dict[str, Any]:
    """Update daily consumption burn rate in SQLite and recalculate downstream metrics."""
    with get_db() as conn:
        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (payload.facility_id,)).fetchone()
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.medicine_id,)).fetchone()
        if not fac or not med:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO facility_consumption (facility_id, medicine_id, daily_consumption_rate, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(facility_id, medicine_id)
            DO UPDATE SET daily_consumption_rate = excluded.daily_consumption_rate, updated_at = excluded.updated_at
            """,
            (payload.facility_id, payload.medicine_id, payload.daily_consumption_rate, now),
        )
        record_audit_log(
            conn,
            event_type="CONSUMPTION_RATE_UPDATED",
            entity_type="facility_consumption",
            entity_id=payload.medicine_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.facility_id,
            summary=(
                f"Updated {med['name']} burn rate at {fac['name']} to "
                f"{payload.daily_consumption_rate:g} {med['unit']}/day"
            ),
            details={"daily_consumption_rate": payload.daily_consumption_rate},
        )
        return {
            "facility_id": payload.facility_id,
            "medicine_id": payload.medicine_id,
            "daily_consumption_rate": payload.daily_consumption_rate,
        }


def add_inventory_batch(payload: AddBatchRequest, current_user: UserResponse) -> dict[str, Any]:
    """Add a new medicine batch to SQLite inventory."""
    with get_db() as conn:
        fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (payload.facility_id,)).fetchone()
        med = conn.execute("SELECT * FROM medicines WHERE id = ?", (payload.medicine_id,)).fetchone()
        if not fac or not med:
            raise HTTPException(status_code=404, detail="Facility or medicine not found.")
        now = utc_now_iso()
        cur = conn.execute(
            """
            INSERT INTO batches (
                batch_code, facility_id, medicine_id, quantity,
                expiry_date, received_at, source_info
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.batch_code.strip(),
                payload.facility_id,
                payload.medicine_id,
                payload.quantity,
                payload.expiry_date,
                now,
                payload.source_info,
            ),
        )
        batch_id = int(cur.lastrowid)
        record_audit_log(
            conn,
            event_type="BATCH_ADDED",
            entity_type="batch",
            entity_id=batch_id,
            user_id=current_user.id,
            user_name=current_user.full_name,
            user_role=current_user.role,
            facility_id=payload.facility_id,
            summary=(
                f"Received batch {payload.batch_code.strip()} (+{payload.quantity:g} {med['unit']} "
                f"of {med['name']}, exp {payload.expiry_date}) at {fac['name']}"
            ),
            details={"batch_id": batch_id, "expiry_date": payload.expiry_date},
        )
        return {
            "batch_id": batch_id,
            "batch_code": payload.batch_code.strip(),
            "quantity": payload.quantity,
            "expiry_date": payload.expiry_date,
        }
