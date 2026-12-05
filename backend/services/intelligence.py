"""Features 1, 2, 4, 5: Stockout prediction, FEFO expiry, procurement, and AI Decision Intelligence."""

from datetime import date, timedelta
import math
import sqlite3
from typing import Any

from backend.config import DEFAULT_USER_PREFERENCES
from backend.schemas import UserPreferences

VEN_RANK = {"V": 0, "E": 1, "N": 2}
VEN_LABELS = {"V": "Vital", "E": "Essential", "N": "Non-Essential"}
DONOR_SAFETY_MIN_DAYS = 14.0


def _ven_rank(ven_class: str | None) -> int:
    return VEN_RANK.get((ven_class or "E").upper(), 1)


def _ven_label(ven_class: str | None) -> str:
    return VEN_LABELS.get((ven_class or "E").upper(), "Essential")


def _load_routes_map(conn: sqlite3.Connection) -> dict[tuple[int, int], dict[str, Any]]:
    return {
        (int(r["source_facility_id"]), int(r["target_facility_id"])): dict(r)
        for r in conn.execute("SELECT * FROM facility_routes").fetchall()
    }


def _resolve_effective_route(
    routes_map: dict[tuple[int, int], dict[str, Any]],
    src_fac_id: int,
    tgt_fac_id: int,
    facilities: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Feature 14: Return direct route or best 2-hop alternate if direct route is disrupted."""
    direct = routes_map.get((src_fac_id, tgt_fac_id))
    src_code = facilities.get(src_fac_id, {}).get("code", str(src_fac_id))
    tgt_code = facilities.get(tgt_fac_id, {}).get("code", str(tgt_fac_id))
    if not direct:
        return {
            "viable": True,
            "rerouted": False,
            "path_codes": [src_code, tgt_code],
            "distance_km": 6.0,
            "transit_hours": 4.0,
            "transit_days": round(4.0 / 24.0, 3),
            "cold_chain_capable": True,
            "insulated_box_holdover_hours": 8.0,
            "route_notes": "Standard Intra-City Corridor",
            "disruption_reason": "",
        }
    if not bool(direct.get("is_disrupted", 0)):
        return {
            "viable": True,
            "rerouted": False,
            "path_codes": [src_code, tgt_code],
            "distance_km": float(direct["distance_km"]),
            "transit_hours": float(direct["transit_hours"]),
            "transit_days": float(direct["transit_days"]),
            "cold_chain_capable": bool(direct["cold_chain_capable"]),
            "insulated_box_holdover_hours": float(direct["insulated_box_holdover_hours"]),
            "route_notes": direct["route_notes"],
            "disruption_reason": "",
        }

    # Direct route disrupted -> find best 2-hop alternate
    best_alt: dict[str, Any] | None = None
    for mid_id, mid_fac in facilities.items():
        if mid_id in (src_fac_id, tgt_fac_id):
            continue
        leg1 = routes_map.get((src_fac_id, mid_id))
        leg2 = routes_map.get((mid_id, tgt_fac_id))
        if not leg1 or not leg2:
            continue
        if bool(leg1.get("is_disrupted", 0)) or bool(leg2.get("is_disrupted", 0)):
            continue
        total_hrs = round(float(leg1["transit_hours"]) + float(leg2["transit_hours"]), 2)
        if best_alt is None or total_hrs < best_alt["transit_hours"]:
            best_alt = {
                "viable": True,
                "rerouted": True,
                "path_codes": [src_code, mid_fac["code"], tgt_code],
                "distance_km": round(float(leg1["distance_km"]) + float(leg2["distance_km"]), 2),
                "transit_hours": total_hrs,
                "transit_days": round(total_hrs / 24.0, 3),
                "cold_chain_capable": bool(leg1["cold_chain_capable"]) and bool(leg2["cold_chain_capable"]),
                "insulated_box_holdover_hours": min(
                    float(leg1["insulated_box_holdover_hours"]),
                    float(leg2["insulated_box_holdover_hours"]),
                ),
                "disruption_reason": direct.get("disruption_reason") or "Route Disrupted",
                "route_notes": f"Rerouted via {mid_fac['code']} ({direct.get('disruption_reason') or 'Disruption'})",
            }
    if best_alt:
        return best_alt

    return {
        "viable": False,
        "rerouted": False,
        "path_codes": [src_code, tgt_code],
        "distance_km": float(direct["distance_km"]),
        "transit_hours": float(direct["transit_hours"]),
        "transit_days": float(direct["transit_days"]),
        "cold_chain_capable": False,
        "insulated_box_holdover_hours": 0.0,
        "disruption_reason": direct.get("disruption_reason") or "Route Disrupted",
        "route_notes": f"Blocked: {direct.get('disruption_reason') or 'Route Disrupted'}",
    }


def evaluate_transfer_guardrails(
    conn: sqlite3.Connection,
    *,
    source_facility_id: int,
    target_facility_id: int,
    medicine_id: int,
    source_batch_id: int,
    quantity: float,
    today: date | None = None,
) -> dict[str, Any]:
    """Evaluate Features 6 (viability), 7 (14d donor shield), and 10 (cold-chain thermal window)."""
    ref_today = today or date.today()
    src_fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (source_facility_id,)).fetchone()
    tgt_fac = conn.execute("SELECT * FROM facilities WHERE id = ?", (target_facility_id,)).fetchone()
    med = conn.execute("SELECT * FROM medicines WHERE id = ?", (medicine_id,)).fetchone()
    src_batch = conn.execute(
        "SELECT * FROM batches WHERE id = ? AND facility_id = ? AND medicine_id = ?",
        (source_batch_id, source_facility_id, medicine_id),
    ).fetchone()
    route = conn.execute(
        "SELECT * FROM facility_routes WHERE source_facility_id = ? AND target_facility_id = ?",
        (source_facility_id, target_facility_id),
    ).fetchone()

    if not src_fac or not tgt_fac or not med or not src_batch:
        return {"found": False, "can_dispatch": False, "block_reasons": ["Facility, medicine, or source batch not found."]}

    # Compute donor & receiver usable stock and daily rates
    today_iso = ref_today.isoformat()
    donor_stock = float(
        conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) AS s FROM batches WHERE facility_id = ? AND medicine_id = ? AND quantity > 0 AND expiry_date >= ?",
            (source_facility_id, medicine_id, today_iso),
        ).fetchone()["s"]
    )
    donor_rate_row = conn.execute(
        "SELECT daily_consumption_rate FROM facility_consumption WHERE facility_id = ? AND medicine_id = ?",
        (source_facility_id, medicine_id),
    ).fetchone()
    donor_rate = float(donor_rate_row["daily_consumption_rate"]) if donor_rate_row else 0.0

    recv_rate_row = conn.execute(
        "SELECT daily_consumption_rate FROM facility_consumption WHERE facility_id = ? AND medicine_id = ?",
        (target_facility_id, medicine_id),
    ).fetchone()
    receiver_rate = float(recv_rate_row["daily_consumption_rate"]) if recv_rate_row else 0.0

    facilities_map = {
        int(r["id"]): dict(r)
        for r in conn.execute("SELECT * FROM facilities ORDER BY code").fetchall()
    }
    routes_map = _load_routes_map(conn)
    eff_route = _resolve_effective_route(routes_map, source_facility_id, target_facility_id, facilities_map)
    if not eff_route["viable"]:
        return {
            "found": True,
            "can_dispatch": False,
            "block_reasons": [f"Route disrupted ({eff_route['disruption_reason']}) with no alternate corridor available."],
            "viability_status": "BLOCKED",
            "viability_reason": eff_route["route_notes"],
            "donor_shield_ok": True,
            "donor_shield_reason": "Not evaluated due to route disruption.",
            "cold_chain_ok": False,
            "cold_chain_status": "BLOCKED",
            "cold_chain_reason": eff_route["route_notes"],
            "transit_hours": eff_route["transit_hours"],
            "transit_days": eff_route["transit_days"],
            "usable_units": 0.0,
            "donor_days_before": None,
            "donor_days_after": None,
            "rerouted": False,
            "route_path": " -> ".join(eff_route["path_codes"]),
        }

    transit_hours = eff_route["transit_hours"]
    transit_days = eff_route["transit_days"]
    distance_km = eff_route["distance_km"]
    cold_chain_capable = eff_route["cold_chain_capable"]
    holdover_hours = eff_route["insulated_box_holdover_hours"]
    route_notes = eff_route["route_notes"]

    # Feature 6: Shelf-life vs travel-time viability
    days_to_expiry = (date.fromisoformat(src_batch["expiry_date"]) - ref_today).days
    effective_days_at_receiver = max(0.0, round(days_to_expiry - transit_days, 3))
    if days_to_expiry <= transit_days:
        usable_units = 0.0
    elif receiver_rate > 0:
        usable_units = round(min(quantity, effective_days_at_receiver * receiver_rate), 2)
    else:
        usable_units = round(quantity, 2)
    wasted_units = round(max(0.0, quantity - usable_units), 2)

    if days_to_expiry <= transit_days or usable_units <= 0:
        viability_status = "BLOCKED"
        viability_reason = (
            f"Shelf-life check blocked: batch {src_batch['batch_code']} expires in {days_to_expiry}d "
            f"against {transit_days}d ({transit_hours:g}h) transit; usable units = 0."
        )
    elif usable_units < quantity:
        viability_status = "WARNING"
        viability_reason = (
            f"Partial expiry warning: {usable_units:g} of {quantity:g} {med['unit']} consumable at "
            f"{tgt_fac['name']} before expiry ({wasted_units:g} units at risk of wasting)."
        )
    else:
        viability_status = "VIABLE"
        viability_reason = (
            f"Viable: all {usable_units:g} {med['unit']} consumable before expiry "
            f"({days_to_expiry}d shelf life vs {transit_hours:g}h transit)."
        )

    # Feature 7: Donor Safety Shield (minimum 14-day local safety stock buffer)
    donor_min_buffer_units = round(donor_rate * DONOR_SAFETY_MIN_DAYS, 2)
    donor_stock_after = round(donor_stock - quantity, 2)
    donor_days_before = round(donor_stock / donor_rate, 2) if donor_rate > 0 else None
    donor_days_after = round(donor_stock_after / donor_rate, 2) if donor_rate > 0 else None
    donor_shield_ok = (donor_rate == 0.0) or (donor_stock_after >= donor_min_buffer_units - 1e-6)
    if donor_shield_ok:
        donor_shield_reason = (
            f"Donor Safety Shield passed: {src_fac['name']} keeps {donor_days_after}d "
            f"({donor_stock_after:g} {med['unit']}) >= {int(DONOR_SAFETY_MIN_DAYS)}d buffer."
            if donor_days_after is not None
            else "Donor has zero local consumption burn."
        )
    else:
        donor_shield_reason = (
            f"Donor Safety Shield blocked: transfer drains {src_fac['name']} from {donor_days_before}d "
            f"to {donor_days_after}d, below mandatory {int(DONOR_SAFETY_MIN_DAYS)}d buffer ({donor_min_buffer_units:g} {med['unit']})."
        )

    # Feature 10: Fridge-Safe Delivery & Thermal Window Guardrail
    requires_cold_chain = bool(med["requires_cold_chain"])
    storage_temp = med["storage_temp_range"]
    thermal_margin_hours = round(holdover_hours - transit_hours, 2)
    if not requires_cold_chain:
        cold_chain_status = "NOT_REQUIRED"
        cold_chain_ok = True
        cold_chain_reason = f"Ambient product ({storage_temp}); standard courier permitted."
    elif not cold_chain_capable:
        cold_chain_status = "BLOCKED"
        cold_chain_ok = False
        cold_chain_reason = (
            f"Thermal guardrail blocked: {src_fac['code']} -> {tgt_fac['code']} lacks cold-chain transport "
            f"required for {storage_temp} biologic {med['name']}."
        )
    elif transit_hours > holdover_hours:
        cold_chain_status = "BLOCKED"
        cold_chain_ok = False
        cold_chain_reason = (
            f"Thermal window exceeded: transit {transit_hours:g}h > insulated box holdover {holdover_hours:g}h "
            f"for {storage_temp} biologic {med['name']}."
        )
    else:
        cold_chain_status = "VERIFIED"
        cold_chain_ok = True
        cold_chain_reason = (
            f"Fridge-safe {storage_temp} verified: {transit_hours:g}h transit <= {holdover_hours:g}h box holdover "
            f"(+{thermal_margin_hours:g}h margin)."
        )

    batch_stock_ok = float(src_batch["quantity"]) >= quantity
    not_quarantined = not bool(src_batch["is_quarantined"])
    crash_reserve = float(med["crash_cart_reserve_units"] or 0.0)
    crash_cart_ok = (donor_stock - quantity) >= (crash_reserve - 1e-6)

    block_reasons: list[str] = []
    if not not_quarantined:
        block_reasons.append(
            f"Batch {src_batch['batch_code']} is quarantined ({src_batch['quarantine_reason'] or 'Recall/Quality Hold'})."
        )
    if not batch_stock_ok:
        block_reasons.append(
            f"Insufficient stock in batch {src_batch['batch_code']}: {float(src_batch['quantity']):g} available, {quantity:g} requested."
        )
    if not crash_cart_ok:
        block_reasons.append(
            f"Crash-cart emergency reserve lock: {src_fac['name']} must retain >= {crash_reserve:g} {med['unit']} of {med['name']}."
        )
    if viability_status == "BLOCKED":
        block_reasons.append(viability_reason)
    if not donor_shield_ok:
        block_reasons.append(donor_shield_reason)
    if not cold_chain_ok:
        block_reasons.append(cold_chain_reason)

    return {
        "found": True,
        "can_dispatch": len(block_reasons) == 0,
        "block_reasons": block_reasons,
        "distance_km": distance_km,
        "transit_hours": transit_hours,
        "transit_days": transit_days,
        "route_notes": route_notes,
        "days_to_expiry": days_to_expiry,
        "usable_units": usable_units,
        "wasted_units": wasted_units,
        "viability_status": viability_status,
        "viability_reason": viability_reason,
        "donor_stock_before": round(donor_stock, 2),
        "donor_stock_after": donor_stock_after,
        "donor_days_before": donor_days_before,
        "donor_days_after": donor_days_after,
        "donor_min_buffer_days": DONOR_SAFETY_MIN_DAYS,
        "donor_min_buffer_units": donor_min_buffer_units,
        "donor_shield_ok": donor_shield_ok,
        "donor_shield_reason": donor_shield_reason,
        "requires_cold_chain": requires_cold_chain,
        "storage_temp_range": storage_temp,
        "cold_chain_capable": cold_chain_capable,
        "insulated_box_holdover_hours": holdover_hours,
        "thermal_margin_hours": thermal_margin_hours,
        "cold_chain_status": cold_chain_status,
        "cold_chain_ok": cold_chain_ok,
        "cold_chain_reason": cold_chain_reason,
    }


def _load_network_rows(conn: sqlite3.Connection) -> tuple[
    dict[int, dict[str, Any]],
    dict[int, dict[str, Any]],
    dict[tuple[int, int], float],
    dict[tuple[int, int], list[dict[str, Any]]],
    dict[tuple[int, int], float],
]:
    facilities = {
        int(r["id"]): dict(r)
        for r in conn.execute("SELECT * FROM facilities ORDER BY code").fetchall()
    }
    medicines = {
        int(r["id"]): dict(r)
        for r in conn.execute("SELECT * FROM medicines ORDER BY id").fetchall()
    }
    consumption: dict[tuple[int, int], float] = {}
    for r in conn.execute("SELECT facility_id, medicine_id, daily_consumption_rate FROM facility_consumption").fetchall():
        consumption[(int(r["facility_id"]), int(r["medicine_id"]))] = float(r["daily_consumption_rate"])

    batches_by_pair: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for r in conn.execute(
        "SELECT * FROM batches WHERE quantity > 0 AND is_quarantined = 0 ORDER BY expiry_date ASC, id ASC"
    ).fetchall():
        key = (int(r["facility_id"]), int(r["medicine_id"]))
        batches_by_pair.setdefault(key, []).append(dict(r))

    open_orders: dict[tuple[int, int], float] = {}
    for r in conn.execute(
        """
        SELECT facility_id, medicine_id, COALESCE(SUM(quantity), 0) AS qty
        FROM procurement_orders
        WHERE status = 'ORDERED'
        GROUP BY facility_id, medicine_id
        """
    ).fetchall():
        open_orders[(int(r["facility_id"]), int(r["medicine_id"]))] = float(r["qty"])

    return facilities, medicines, consumption, batches_by_pair, open_orders


def _load_demand_adjustments(
    conn: sqlite3.Connection, medicines: dict[int, dict[str, Any]]
) -> tuple[dict[int, float], dict[tuple[int, int], float]]:
    """Features 13 & 15: Load active outbreak surge multipliers and scheduled admission demand."""
    active_surges = [
        dict(r)
        for r in conn.execute("SELECT * FROM outbreak_surges WHERE is_active = 1").fetchall()
    ]
    med_surge: dict[int, float] = {}
    for med_id, med in medicines.items():
        mult = 1.0
        cat_lower = med["category"].lower()
        for s in active_surges:
            if s["category_pattern"].lower() in cat_lower:
                mult = round(mult * float(s["demand_multiplier"]), 3)
        med_surge[med_id] = mult

    adm_extra: dict[tuple[int, int], float] = {}
    for r in conn.execute(
        """
        SELECT facility_id, medicine_id,
               SUM((patient_count * extra_units_per_patient) / scheduled_days_ahead) AS extra_daily
        FROM scheduled_admissions
        WHERE is_active = 1
        GROUP BY facility_id, medicine_id
        """
    ).fetchall():
        adm_extra[(int(r["facility_id"]), int(r["medicine_id"]))] = round(float(r["extra_daily"]), 3)

    return med_surge, adm_extra


def compute_stockout_and_expiry(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
    today: date | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute Feature 1 (stockouts) and Feature 2 (FEFO expiry) dynamically from SQLite."""
    prefs = prefs or UserPreferences(**DEFAULT_USER_PREFERENCES)
    ref_today = today or date.today()
    facilities, medicines, consumption, batches_by_pair, _ = _load_network_rows(conn)
    med_surge, adm_extra = _load_demand_adjustments(conn, medicines)

    stockouts: list[dict[str, Any]] = []
    expiry_batches: list[dict[str, Any]] = []

    for fac_id, fac in facilities.items():
        for med_id, med in medicines.items():
            pair_batches = batches_by_pair.get((fac_id, med_id), [])
            base_rate = consumption.get((fac_id, med_id), 0.0)
            surge_mult = med_surge.get(med_id, 1.0)
            scheduled_extra = adm_extra.get((fac_id, med_id), 0.0)
            daily_rate = round(base_rate * surge_mult + scheduled_extra, 2)

            usable_stock = 0.0
            expired_stock = 0.0
            used_demand = 0.0
            pair_at_risk_units = 0.0
            pair_at_risk_value = 0.0

            for batch in pair_batches:
                qty = float(batch["quantity"])
                exp_date = date.fromisoformat(batch["expiry_date"])
                days_until_expiry = (exp_date - ref_today).days

                if days_until_expiry <= 0:
                    expired_stock += qty
                    at_risk = qty
                    consumable = 0.0
                    batch_status = "EXPIRED"
                else:
                    usable_stock += qty
                    if daily_rate > 0:
                        demand_capacity = days_until_expiry * daily_rate
                        remaining_window = max(0.0, demand_capacity - used_demand)
                        consumable = min(qty, remaining_window)
                    else:
                        consumable = 0.0
                    at_risk = round(max(0.0, qty - consumable), 2)
                    used_demand += consumable

                    if at_risk > 0 and days_until_expiry <= prefs.expiry_window_days:
                        batch_status = "AT_RISK_HIGH"
                    elif at_risk > 0:
                        batch_status = "AT_RISK_EXCESS"
                    elif days_until_expiry <= prefs.expiry_window_days:
                        batch_status = "EXPIRING_SOON"
                    else:
                        batch_status = "SAFE"

                at_risk_val = round(at_risk * float(med["unit_cost_inr"]), 2)
                pair_at_risk_units = round(pair_at_risk_units + at_risk, 2)
                pair_at_risk_value = round(pair_at_risk_value + at_risk_val, 2)

                expiry_batches.append(
                    {
                        "batch_id": int(batch["id"]),
                        "batch_code": batch["batch_code"],
                        "facility_id": fac_id,
                        "facility_code": fac["code"],
                        "facility_name": fac["name"],
                        "staff_name": fac["lead_staff_name"],
                        "staff_role": fac["lead_staff_role"],
                        "medicine_id": med_id,
                        "medicine_code": med["code"],
                        "medicine_name": med["name"],
                        "ven_class": med.get("ven_class", "E"),
                        "ven_label": _ven_label(med.get("ven_class", "E")),
                        "requires_cold_chain": bool(med.get("requires_cold_chain", 0)),
                        "storage_temp_range": med.get("storage_temp_range", "15°C–25°C"),
                        "unit": med["unit"],
                        "unit_cost_inr": float(med["unit_cost_inr"]),
                        "quantity": round(qty, 2),
                        "daily_consumption_rate": round(daily_rate, 2),
                        "expiry_date": batch["expiry_date"],
                        "days_until_expiry": days_until_expiry,
                        "expected_consumed_before_expiry": round(consumable, 2),
                        "at_risk_expiry_units": at_risk,
                        "at_risk_value_inr": at_risk_val,
                        "status": batch_status,
                        "source_info": batch["source_info"],
                    }
                )

            usable_stock = round(usable_stock, 2)
            if daily_rate > 0:
                days_to_stockout: float | None = round(usable_stock / daily_rate, 2)
                projected_date: str | None = (
                    ref_today + timedelta(days=int(math.floor(days_to_stockout)))
                ).isoformat()
            else:
                days_to_stockout = None
                projected_date = None

            if days_to_stockout is not None and days_to_stockout <= prefs.critical_days:
                severity = "CRITICAL"
            elif days_to_stockout is not None and days_to_stockout <= prefs.warning_days:
                severity = "WARNING"
            else:
                severity = "HEALTHY"

            stockouts.append(
                {
                    "facility_id": fac_id,
                    "facility_code": fac["code"],
                    "facility_name": fac["name"],
                    "staff_name": fac["lead_staff_name"],
                    "staff_role": fac["lead_staff_role"],
                    "medicine_id": med_id,
                    "medicine_code": med["code"],
                    "medicine_name": med["name"],
                    "category": med["category"],
                    "ven_class": med.get("ven_class", "E"),
                    "ven_label": _ven_label(med.get("ven_class", "E")),
                    "requires_cold_chain": bool(med.get("requires_cold_chain", 0)),
                    "storage_temp_range": med.get("storage_temp_range", "15°C–25°C"),
                    "unit": med["unit"],
                    "unit_cost_inr": float(med["unit_cost_inr"]),
                    "current_stock": usable_stock,
                    "expired_stock": round(expired_stock, 2),
                    "base_daily_rate": round(base_rate, 2),
                    "surge_multiplier": surge_mult,
                    "scheduled_extra_daily": round(scheduled_extra, 2),
                    "daily_consumption_rate": round(daily_rate, 2),
                    "days_to_stockout": days_to_stockout,
                    "projected_stockout_date": projected_date,
                    "severity": severity,
                    "at_risk_expiry_units": pair_at_risk_units,
                    "at_risk_value_inr": pair_at_risk_value,
                    "batch_count": len(pair_batches),
                }
            )

    # Feature 9: Rank active alerts by VEN clinical criticality first (V -> E -> N)
    stockouts.sort(
        key=lambda x: (
            0 if x["severity"] in ("CRITICAL", "WARNING") else 1,
            _ven_rank(x["ven_class"]),
            0 if x["severity"] == "CRITICAL" else (1 if x["severity"] == "WARNING" else 2),
            x["days_to_stockout"] if x["days_to_stockout"] is not None else 99999.0,
        )
    )
    expiry_batches.sort(
        key=lambda b: (
            -b["at_risk_expiry_units"],
            _ven_rank(b["ven_class"]),
            b["days_until_expiry"],
        )
    )
    return stockouts, expiry_batches


def compute_transfer_recommendations(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Feature 3 matcher: pair near-expiry/surplus batches to deficit facilities."""
    prefs = prefs or UserPreferences(**DEFAULT_USER_PREFERENCES)
    ref_today = today or date.today()
    stockouts, expiry_batches = compute_stockout_and_expiry(conn, prefs=prefs, today=ref_today)
    routes_map = _load_routes_map(conn)
    facilities_map = {
        int(r["id"]): dict(r)
        for r in conn.execute("SELECT * FROM facilities ORDER BY code").fetchall()
    }

    # Index usable batches per (facility, medicine) in FEFO order
    batches_map: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for b in sorted(expiry_batches, key=lambda x: (x["days_until_expiry"], x["batch_id"])):
        if b["days_until_expiry"] > 0 and b["quantity"] > 0:
            batches_map.setdefault((b["facility_id"], b["medicine_id"]), []).append(dict(b))

    # Group stockouts by medicine
    by_med: dict[int, list[dict[str, Any]]] = {}
    for row in stockouts:
        by_med.setdefault(row["medicine_id"], []).append(row)

    recommendations: list[dict[str, Any]] = []
    rec_counter = 1

    for med_id, rows in by_med.items():
        # Deficit facilities: days_to_stockout < warning_days
        deficits = [
            dict(r)
            for r in rows
            if r["days_to_stockout"] is not None
            and r["days_to_stockout"] < prefs.warning_days
            and r["daily_consumption_rate"] > 0
        ]
        deficits.sort(key=lambda r: r["days_to_stockout"])
        if not deficits:
            continue

        # Track remaining need for each deficit facility
        target_cover_days = max(prefs.warning_days + 8, 22)
        remaining_need: dict[int, float] = {}
        projected_stock: dict[int, float] = {}
        for d in deficits:
            fac_id = d["facility_id"]
            desired = round(target_cover_days * d["daily_consumption_rate"], 2)
            need = max(0.0, round(desired - d["current_stock"], 2))
            remaining_need[fac_id] = need
            projected_stock[fac_id] = d["current_stock"]

        # Build donor batch pool: Priority 1 = at-risk expiry batches, Priority 2 = healthy surplus > 21d
        # Feature 7: Donor Safety Shield strictly enforces >= 14.0 day local safety buffer
        donor_candidates: list[dict[str, Any]] = []
        surplus_floor_days = 21.0

        donor_remaining_buffer: dict[int, float] = {}
        donor_current_stock: dict[int, float] = {}
        donor_rates: dict[int, float] = {}
        for r in rows:
            fac_id = r["facility_id"]
            rate = r["daily_consumption_rate"]
            if r["days_to_stockout"] is not None and r["days_to_stockout"] < prefs.warning_days:
                continue
            fac_batches = batches_map.get((fac_id, med_id), [])
            has_at_risk = any(b["at_risk_expiry_units"] > 0 for b in fac_batches)
            floor_days = DONOR_SAFETY_MIN_DAYS if has_at_risk else surplus_floor_days
            max_shield_safe = max(0.0, round(r["current_stock"] - rate * DONOR_SAFETY_MIN_DAYS, 2))
            available_total = min(max_shield_safe, max(0.0, round(r["current_stock"] - rate * floor_days, 2)))
            if available_total < 1.0:
                continue
            donor_remaining_buffer[fac_id] = available_total
            donor_current_stock[fac_id] = float(r["current_stock"])
            donor_rates[fac_id] = float(rate)

            for b in fac_batches:
                if b["days_until_expiry"] < 7:
                    continue
                is_near_expiry = b["at_risk_expiry_units"] > 0
                donor_candidates.append(
                    {
                        "priority": 0 if is_near_expiry else 1,
                        "facility_id": fac_id,
                        "facility_code": r["facility_code"],
                        "facility_name": r["facility_name"],
                        "staff_name": r["staff_name"],
                        "staff_role": r["staff_role"],
                        "donor_stock": r["current_stock"],
                        "donor_rate": rate,
                        "donor_days": r["days_to_stockout"],
                        "batch_id": b["batch_id"],
                        "batch_code": b["batch_code"],
                        "batch_qty": b["quantity"],
                        "expiry_date": b["expiry_date"],
                        "days_until_expiry": b["days_until_expiry"],
                        "at_risk_units": b["at_risk_expiry_units"],
                    }
                )

        donor_candidates.sort(
            key=lambda c: (c["priority"], -c["at_risk_units"], c["days_until_expiry"])
        )

        for cand in donor_candidates:
            src_fac = cand["facility_id"]
            avail_from_donor = donor_remaining_buffer.get(src_fac, 0.0)
            if avail_from_donor < 1.0 or cand["batch_qty"] < 1.0:
                continue

            for target in deficits:
                tgt_fac = target["facility_id"]
                need = remaining_need.get(tgt_fac, 0.0)
                if need < 1.0 or avail_from_donor < 1.0 or cand["batch_qty"] < 1.0:
                    continue

                eff_route = _resolve_effective_route(routes_map, src_fac, tgt_fac, facilities_map)
                if not eff_route["viable"]:
                    continue
                transit_hours = eff_route["transit_hours"]
                transit_days = eff_route["transit_days"]
                cold_chain_capable = eff_route["cold_chain_capable"]
                holdover_hours = eff_route["insulated_box_holdover_hours"]

                # Feature 10: Fridge-Safe Delivery & Thermal Window Guardrail
                if target["requires_cold_chain"]:
                    if not cold_chain_capable or transit_hours > holdover_hours:
                        continue

                # Feature 6: Shelf-life vs travel-time viability check
                effective_days = max(0.0, cand["days_until_expiry"] - transit_days)
                if effective_days <= 0:
                    continue
                max_useful_before_exp = round(effective_days * target["daily_consumption_rate"], 2)
                if max_useful_before_exp < 1.0:
                    continue
                cap_for_expiry = max_useful_before_exp if cand["priority"] == 0 else need

                # Prefer sending at-risk units cleanly first, rounded to whole units
                desired_send = min(need, avail_from_donor, cand["batch_qty"], max(1.0, cap_for_expiry))
                if cand["at_risk_units"] > 0:
                    desired_send = min(
                        max(cand["at_risk_units"], min(need, cap_for_expiry)),
                        avail_from_donor,
                        cand["batch_qty"],
                        max_useful_before_exp,
                    )
                    if desired_send > need + 3:
                        desired_send = min(need, avail_from_donor, cand["batch_qty"], max_useful_before_exp)

                qty_to_send = float(int(round(desired_send)))
                if qty_to_send > cand["batch_qty"]:
                    qty_to_send = float(int(math.floor(cand["batch_qty"])))
                if qty_to_send > avail_from_donor:
                    qty_to_send = float(int(math.floor(avail_from_donor)))
                if qty_to_send > max_useful_before_exp:
                    qty_to_send = float(int(math.floor(max_useful_before_exp)))
                if qty_to_send < 1.0:
                    continue

                # Compute Feature 6 usable_units & Feature 7 donor buffer before/after
                usable_units = round(min(qty_to_send, effective_days * target["daily_consumption_rate"]), 2)
                donor_rate = donor_rates[src_fac]
                donor_stock_before = round(donor_current_stock[src_fac], 2)
                donor_stock_after = round(donor_stock_before - qty_to_send, 2)
                donor_days_before = round(donor_stock_before / donor_rate, 2) if donor_rate > 0 else None
                donor_days_after = round(donor_stock_after / donor_rate, 2) if donor_rate > 0 else None
                donor_min_buffer_units = round(donor_rate * DONOR_SAFETY_MIN_DAYS, 2)
                if donor_rate > 0 and donor_stock_after < donor_min_buffer_units - 1e-6:
                    continue

                before_days = round(projected_stock[tgt_fac] / target["daily_consumption_rate"], 2)
                after_stock = round(projected_stock[tgt_fac] + qty_to_send, 2)
                after_days = round(after_stock / target["daily_consumption_rate"], 2)
                days_gained = round(after_days - before_days, 2)
                expiry_saved = round(min(qty_to_send, cand["at_risk_units"]), 2)
                value_saved = round(expiry_saved * float(target["unit_cost_inr"]), 2)

                tag = "FEFO Expiry Salvage" if expiry_saved > 0 else "Surplus Rebalancing"
                rationale = (
                    f"{tag} [{target['ven_class']}-{target['ven_label']}]: Move {int(qty_to_send)} {target['unit']} of {target['medicine_name']} "
                    f"(batch {cand['batch_code']}, exp {cand['expiry_date']}) from {cand['facility_name']} "
                    f"to {target['facility_name']} ({transit_hours:g}h transit), lifting runway from {before_days}d to {after_days}d"
                )
                if expiry_saved > 0:
                    rationale += f" and preventing {int(expiry_saved)} at-risk expiry units."
                else:
                    rationale += "."

                recommendations.append(
                    {
                        "recommendation_id": f"REC-{rec_counter:03d}",
                        "priority_type": "FEFO_SALVAGE" if expiry_saved > 0 else "SURPLUS_REBALANCE",
                        "medicine_id": med_id,
                        "medicine_code": target["medicine_code"],
                        "medicine_name": target["medicine_name"],
                        "ven_class": target["ven_class"],
                        "ven_label": target["ven_label"],
                        "requires_cold_chain": target["requires_cold_chain"],
                        "storage_temp_range": target["storage_temp_range"],
                        "unit": target["unit"],
                        "unit_cost_inr": float(target["unit_cost_inr"]),
                        "source_facility_id": src_fac,
                        "source_facility_code": cand["facility_code"],
                        "source_facility_name": cand["facility_name"],
                        "source_staff_name": cand["staff_name"],
                        "source_batch_id": cand["batch_id"],
                        "source_batch_code": cand["batch_code"],
                        "batch_expiry_date": cand["expiry_date"],
                        "days_until_expiry": cand["days_until_expiry"],
                        "target_facility_id": tgt_fac,
                        "target_facility_code": target["facility_code"],
                        "target_facility_name": target["facility_name"],
                        "target_staff_name": target["staff_name"],
                        "recommended_quantity": qty_to_send,
                        "usable_units": usable_units,
                        "viability_status": "VIABLE" if usable_units >= qty_to_send else "WARNING",
                        "transit_hours": transit_hours,
                        "transit_days": transit_days,
                        "rerouted": eff_route["rerouted"],
                        "route_path": " -> ".join(eff_route["path_codes"]),
                        "disruption_reason": eff_route["disruption_reason"],
                        "insulated_box_holdover_hours": holdover_hours,
                        "cold_chain_status": "VERIFIED" if target["requires_cold_chain"] else "NOT_REQUIRED",
                        "donor_stock_before": donor_stock_before,
                        "donor_stock_after": donor_stock_after,
                        "donor_days_before": donor_days_before,
                        "donor_days_after": donor_days_after,
                        "donor_min_buffer_days": DONOR_SAFETY_MIN_DAYS,
                        "donor_min_buffer_units": donor_min_buffer_units,
                        "target_current_stock": round(projected_stock[tgt_fac], 2),
                        "target_days_before": before_days,
                        "target_days_after": after_days,
                        "days_gained_target": days_gained,
                        "expiry_units_saved": expiry_saved,
                        "waste_value_saved_inr": value_saved,
                        "rationale": rationale,
                    }
                )
                rec_counter += 1

                # Update running allocations
                cand["batch_qty"] = round(cand["batch_qty"] - qty_to_send, 2)
                cand["at_risk_units"] = max(0.0, round(cand["at_risk_units"] - qty_to_send, 2))
                avail_from_donor = round(avail_from_donor - qty_to_send, 2)
                donor_remaining_buffer[src_fac] = avail_from_donor
                donor_current_stock[src_fac] = donor_stock_after
                projected_stock[tgt_fac] = after_stock
                remaining_need[tgt_fac] = max(0.0, round(remaining_need[tgt_fac] - qty_to_send, 2))

    # Feature 9: VEN clinical criticality first, then FEFO salvage, then target urgency
    recommendations.sort(
        key=lambda r: (
            _ven_rank(r["ven_class"]),
            0 if r["expiry_units_saved"] > 0 else 1,
            r["target_days_before"],
            -r["expiry_units_saved"],
        )
    )
    return recommendations


def compute_substitution_recommendations(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Feature 8: Recommend therapeutic substitutes when <5d stockout has no valid transfer."""
    prefs = prefs or UserPreferences(**DEFAULT_USER_PREFERENCES)
    stockouts, _ = compute_stockout_and_expiry(conn, prefs=prefs, today=today)
    recs = compute_transfer_recommendations(conn, prefs=prefs, today=today)

    covered_by_transfer = {
        (int(r["target_facility_id"]), int(r["medicine_id"]))
        for r in recs
    }
    stock_index = {
        (int(s["facility_id"]), int(s["medicine_id"])): s
        for s in stockouts
    }
    sub_rules = conn.execute(
        """
        SELECT ts.*, m2.name AS sub_name, m2.code AS sub_code, m2.unit AS sub_unit,
               m2.ven_class AS sub_ven_class
        FROM therapeutic_substitutes ts
        JOIN medicines m2 ON ts.substitute_medicine_id = m2.id
        """
    ).fetchall()
    rules_by_primary: dict[int, list[dict[str, Any]]] = {}
    for row in sub_rules:
        rules_by_primary.setdefault(int(row["primary_medicine_id"]), []).append(dict(row))

    substitutions: list[dict[str, Any]] = []
    for s in stockouts:
        fac_id = int(s["facility_id"])
        med_id = int(s["medicine_id"])
        days = s["days_to_stockout"]
        if days is None or days >= 5.0:
            continue
        if (fac_id, med_id) in covered_by_transfer:
            continue

        for rule in rules_by_primary.get(med_id, []):
            sub_id = int(rule["substitute_medicine_id"])
            sub_stock_row = stock_index.get((fac_id, sub_id))
            if not sub_stock_row:
                continue
            ratio = float(rule["conversion_ratio"])
            sub_avail = float(sub_stock_row["current_stock"])
            if sub_avail < ratio:
                continue

            rate = float(s["daily_consumption_rate"])
            # Target 14-day bridge cover using local substitute stock
            needed_primary = max(1.0, round(max(0.0, rate * 14.0 - s["current_stock"]), 2))
            max_equiv_from_sub = round(sub_avail / ratio, 2)
            recommended_primary_equiv = float(int(max(1, min(needed_primary, max_equiv_from_sub))))
            allocated_sub_qty = round(recommended_primary_equiv * ratio, 2)
            days_bridge = round(recommended_primary_equiv / rate, 2) if rate > 0 else 0.0

            substitutions.append(
                {
                    "facility_id": fac_id,
                    "facility_code": s["facility_code"],
                    "facility_name": s["facility_name"],
                    "staff_name": s["staff_name"],
                    "staff_role": s["staff_role"],
                    "primary_medicine_id": med_id,
                    "primary_medicine_code": s["medicine_code"],
                    "primary_medicine_name": s["medicine_name"],
                    "primary_unit": s["unit"],
                    "primary_stock": s["current_stock"],
                    "primary_days_to_stockout": days,
                    "ven_class": s["ven_class"],
                    "ven_label": s["ven_label"],
                    "substitute_medicine_id": sub_id,
                    "substitute_medicine_code": rule["sub_code"],
                    "substitute_medicine_name": rule["sub_name"],
                    "substitute_unit": rule["sub_unit"],
                    "substitute_available_stock": sub_avail,
                    "equivalence_type": rule["equivalence_type"],
                    "conversion_ratio": ratio,
                    "dose_rule": rule["dose_rule"],
                    "pharmacist_signoff_notes": rule["pharmacist_signoff_notes"],
                    "recommended_primary_equivalent": recommended_primary_equiv,
                    "recommended_substitute_quantity": allocated_sub_qty,
                    "bridge_days_gained": days_bridge,
                }
            )

    substitutions.sort(
        key=lambda item: (_ven_rank(item["ven_class"]), item["primary_days_to_stockout"])
    )
    return substitutions


def compute_procurement_plan(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Feature 4: ROP, safety stock, lead time, and net deficit after transfers."""
    prefs = prefs or UserPreferences(**DEFAULT_USER_PREFERENCES)
    _, medicines, _, _, open_orders = _load_network_rows(conn)
    stockouts, _ = compute_stockout_and_expiry(conn, prefs=prefs, today=today)
    recs = compute_transfer_recommendations(conn, prefs=prefs, today=today)

    incoming_by_pair: dict[tuple[int, int], float] = {}
    outgoing_by_pair: dict[tuple[int, int], float] = {}
    for rec in recs:
        qty = float(rec["recommended_quantity"])
        med_id = int(rec["medicine_id"])
        incoming_by_pair[(int(rec["target_facility_id"]), med_id)] = (
            incoming_by_pair.get((int(rec["target_facility_id"]), med_id), 0.0) + qty
        )
        outgoing_by_pair[(int(rec["source_facility_id"]), med_id)] = (
            outgoing_by_pair.get((int(rec["source_facility_id"]), med_id), 0.0) + qty
        )

    plan_rows: list[dict[str, Any]] = []
    for row in stockouts:
        fac_id = int(row["facility_id"])
        med_id = int(row["medicine_id"])
        med = medicines[med_id]
        rate = float(row["daily_consumption_rate"])
        lead_days = int(med["lead_time_days"]) + int(med.get("supplier_delay_days", 0))
        safety_days = int(med["safety_stock_days"])
        target_days = int(med["target_cover_days"])

        lead_time_demand = round(rate * lead_days, 2)
        safety_stock = round(rate * safety_days, 2)
        reorder_point = round(lead_time_demand + safety_stock, 2)
        target_stock = round(rate * target_days, 2)

        in_xfer = round(incoming_by_pair.get((fac_id, med_id), 0.0), 2)
        out_xfer = round(outgoing_by_pair.get((fac_id, med_id), 0.0), 2)
        open_po = round(open_orders.get((fac_id, med_id), 0.0), 2)

        effective_stock = round(row["current_stock"] + in_xfer - out_xfer + open_po, 2)
        raw_deficit = max(0.0, round(target_stock - row["current_stock"], 2))
        net_deficit = max(0.0, round(target_stock - effective_stock, 2))

        needs_order = rate > 0 and effective_stock <= reorder_point and net_deficit > 0
        recommended_qty = int(math.ceil(net_deficit)) if needs_order else 0
        estimated_cost = round(recommended_qty * float(med["unit_cost_inr"]), 2)

        if open_po > 0 and not needs_order:
            status = "PO_IN_TRANSIT"
        elif needs_order:
            status = "ORDER_REQUIRED"
        elif in_xfer > 0 and row["current_stock"] <= reorder_point:
            status = "COVERED_BY_TRANSFER"
        else:
            status = "SUFFICIENT"

        plan_rows.append(
            {
                "facility_id": fac_id,
                "facility_code": row["facility_code"],
                "facility_name": row["facility_name"],
                "staff_name": row["staff_name"],
                "medicine_id": med_id,
                "medicine_code": row["medicine_code"],
                "medicine_name": row["medicine_name"],
                "ven_class": row["ven_class"],
                "ven_label": row["ven_label"],
                "requires_cold_chain": row["requires_cold_chain"],
                "storage_temp_range": row["storage_temp_range"],
                "unit": row["unit"],
                "unit_cost_inr": float(med["unit_cost_inr"]),
                "current_stock": row["current_stock"],
                "daily_consumption_rate": rate,
                "lead_time_days": lead_days,
                "safety_stock_days": safety_days,
                "target_cover_days": target_days,
                "lead_time_demand": lead_time_demand,
                "safety_stock": safety_stock,
                "reorder_point": reorder_point,
                "target_stock": target_stock,
                "pending_transfer_in": in_xfer,
                "pending_transfer_out": out_xfer,
                "open_purchase_order_qty": open_po,
                "effective_stock": effective_stock,
                "raw_deficit": raw_deficit,
                "remaining_deficit_after_transfers": net_deficit,
                "recommended_order_qty": recommended_qty,
                "estimated_order_cost_inr": estimated_cost,
                "status": status,
            }
        )

    plan_rows.sort(
        key=lambda p: (
            0 if p["status"] == "ORDER_REQUIRED" else (1 if p["status"] == "COVERED_BY_TRANSFER" else 2),
            _ven_rank(p["ven_class"]),
            -p["recommended_order_qty"],
            p["facility_code"],
        )
    )
    return plan_rows


def compute_ai_insights(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Feature 5: Plain-English WHY / WHICH / HOW causal decision intelligence."""
    prefs = prefs or UserPreferences(**DEFAULT_USER_PREFERENCES)
    stockouts, expiry_batches = compute_stockout_and_expiry(conn, prefs=prefs, today=today)
    recs = compute_transfer_recommendations(conn, prefs=prefs, today=today)
    procurement = compute_procurement_plan(conn, prefs=prefs, today=today)
    substitutions = compute_substitution_recommendations(conn, prefs=prefs, today=today)

    # Find regional coordinator for context
    coord_row = conn.execute(
        "SELECT lead_staff_name, name FROM facilities WHERE lead_staff_role = 'Regional Coordinator' LIMIT 1"
    ).fetchone()
    coordinator_label = (
        f"{coord_row['lead_staff_name']} ({coord_row['name']})"
        if coord_row
        else "Regional Coordinator"
    )

    insights: list[dict[str, Any]] = []
    covered_pairs: set[tuple[int, int]] = set()

    # 1. Redistribution insights (especially FEFO salvage)
    for idx, rec in enumerate(recs, start=1):
        tgt_pair = (int(rec["target_facility_id"]), int(rec["medicine_id"]))
        covered_pairs.add(tgt_pair)
        tgt_row = next(
            (s for s in stockouts if s["facility_id"] == rec["target_facility_id"] and s["medicine_id"] == rec["medicine_id"]),
            None,
        )
        tgt_rate = tgt_row["daily_consumption_rate"] if tgt_row else 0.0
        tgt_stock = rec["target_current_stock"]
        qty = int(rec["recommended_quantity"])
        med_name = rec["medicine_name"]
        unit = rec["unit"]

        if rec["expiry_units_saved"] > 0:
            why = (
                f"{rec['target_facility_name']} holds only {tgt_stock:g} {unit} of {med_name} "
                f"against a consumption rate of {tgt_rate:g} {unit}/day (projected stockout in {rec['target_days_before']} days). "
                f"Simultaneously, {rec['source_facility_name']} holds batch {rec['source_batch_code']} expiring on {rec['batch_expiry_date']} "
                f"({rec['days_until_expiry']} days remaining), with {int(rec['expiry_units_saved'])} {unit} exceeding local demand capacity."
            )
            how = (
                f"Approving & dispatching {qty} {unit} from batch {rec['source_batch_code']} ({rec['transit_hours']:g}h transit, "
                f"usable units {rec['usable_units']:g}) increases {rec['target_facility_name']}'s supply runway from "
                f"{rec['target_days_before']} to {rec['target_days_after']} days (+{rec['days_gained_target']} days) while preventing "
                f"{int(rec['expiry_units_saved'])} expiry-waste {unit} (saving ₹{rec['waste_value_saved_inr']:,.0f}). "
                f"Donor buffer stays safe at {rec['donor_days_after']}d (>= 14d)."
            )
            severity = "CRITICAL" if rec["target_days_before"] <= prefs.critical_days else "HIGH"
            title = f"FEFO Salvage Transfer: {med_name} -> {rec['target_facility_name']}"
        else:
            why = (
                f"{rec['target_facility_name']} is down to {tgt_stock:g} {unit} of {med_name} "
                f"({rec['target_days_before']} days at {tgt_rate:g} {unit}/day), while {rec['source_facility_name']} "
                f"carries surplus stock above its 21-day safety reserve."
            )
            how = (
                f"Redistributing {qty} {unit} (batch {rec['source_batch_code']}, {rec['transit_hours']:g}h transit) extends {rec['target_facility_name']}'s "
                f"coverage from {rec['target_days_before']} to {rec['target_days_after']} days while keeping donor buffer at {rec['donor_days_after']}d (>= 14d)."
            )
            severity = "CRITICAL" if rec["target_days_before"] <= prefs.critical_days else "HIGH"
            title = f"Surplus Redistribution: {med_name} -> {rec['target_facility_name']}"

        which = (
            f"Source: {rec['source_facility_name']} ({rec['source_staff_name']}) | "
            f"Target: {rec['target_facility_name']} ({rec['target_staff_name']}) | "
            f"Batch: {rec['source_batch_code']} | Coordinator: {coordinator_label}"
        )

        insights.append(
            {
                "id": f"AI-XFER-{idx:03d}",
                "severity": severity,
                "ven_class": rec["ven_class"],
                "ven_label": rec["ven_label"],
                "requires_cold_chain": rec["requires_cold_chain"],
                "category": "REDISTRIBUTION",
                "title": title,
                "why": why,
                "which": which,
                "how": how,
                "action_type": "TRANSFER",
                "action_label": f"Approve & Dispatch {qty} {unit}",
                "action_payload": {
                    "source_facility_id": rec["source_facility_id"],
                    "target_facility_id": rec["target_facility_id"],
                    "medicine_id": rec["medicine_id"],
                    "source_batch_id": rec["source_batch_id"],
                    "quantity": rec["recommended_quantity"],
                    "rationale": rec["rationale"],
                },
            }
        )

    # 2. Procurement insights where transfers alone leave a deficit
    for idx, proc in enumerate(
        [p for p in procurement if p["status"] == "ORDER_REQUIRED"], start=1
    ):
        fac_id = int(proc["facility_id"])
        med_id = int(proc["medicine_id"])
        pair_row = next(
            (s for s in stockouts if s["facility_id"] == fac_id and s["medicine_id"] == med_id),
            None,
        )
        days_left = pair_row["days_to_stockout"] if pair_row else None
        days_text = f"{days_left} days" if days_left is not None else "N/A"

        why = (
            f"{proc['facility_name']} holds {proc['current_stock']:g} {proc['unit']} of {proc['medicine_name']} "
            f"({days_text} at {proc['daily_consumption_rate']:g}/day), which is below its Reorder Point of "
            f"{proc['reorder_point']:g} {proc['unit']} ({proc['lead_time_days']}d supplier lead time + "
            f"{proc['safety_stock_days']}d safety stock). No network peer holds sufficient surplus to cover the deficit."
        )
        which = (
            f"Facility: {proc['facility_name']} ({proc['staff_name']}) | "
            f"Medicine: {proc['medicine_name']} ({proc['medicine_code']}) | "
            f"Oversight: {coordinator_label}"
        )
        how = (
            f"Placing a supplier purchase order for {proc['recommended_order_qty']} {proc['unit']} "
            f"(₹{proc['estimated_order_cost_inr']:,.0f}) restores stock to the {proc['target_cover_days']}-day "
            f"target cover ({proc['target_stock']:g} {proc['unit']}) and eliminates lead-time stockout exposure."
        )
        insights.append(
            {
                "id": f"AI-PROC-{idx:03d}",
                "severity": "CRITICAL" if (days_left is not None and days_left <= prefs.critical_days) else "MEDIUM",
                "ven_class": proc["ven_class"],
                "ven_label": proc["ven_label"],
                "requires_cold_chain": proc["requires_cold_chain"],
                "category": "PROCUREMENT",
                "title": f"Supplier Replenishment Needed: {proc['medicine_name']} at {proc['facility_name']}",
                "why": why,
                "which": which,
                "how": how,
                "action_type": "PROCURE",
                "action_label": f"Order {proc['recommended_order_qty']} {proc['unit']}",
                "action_payload": {
                    "facility_id": fac_id,
                    "medicine_id": med_id,
                    "quantity": proc["recommended_order_qty"],
                    "rationale": f"AI ROP replenishment: {proc['current_stock']:g} <= ROP {proc['reorder_point']:g}",
                },
            }
        )

    # 3. Remaining unaddressed expiry risks
    for idx, batch in enumerate(
        [b for b in expiry_batches if b["at_risk_expiry_units"] > 0], start=1
    ):
        already_planned = any(
            r["source_batch_id"] == batch["batch_id"] and r["expiry_units_saved"] > 0
            for r in recs
        )
        if already_planned:
            continue
        why = (
            f"Batch {batch['batch_code']} of {batch['medicine_name']} at {batch['facility_name']} expires in "
            f"{batch['days_until_expiry']} days ({batch['expiry_date']}). At {batch['daily_consumption_rate']:g} "
            f"{batch['unit']}/day, only {batch['expected_consumed_before_expiry']:g} {batch['unit']} can be dispensed locally."
        )
        which = f"Facility: {batch['facility_name']} ({batch['staff_name']}) | Batch: {batch['batch_code']}"
        how = (
            f"Prioritize FEFO dispensing for {int(batch['at_risk_expiry_units'])} {batch['unit']} or expand regional "
            f"inter-hospital outreach to recover ₹{batch['at_risk_value_inr']:,.0f} in potential expiry loss."
        )
        insights.append(
            {
                "id": f"AI-EXP-{idx:03d}",
                "severity": "MEDIUM",
                "ven_class": batch["ven_class"],
                "ven_label": batch["ven_label"],
                "requires_cold_chain": batch["requires_cold_chain"],
                "category": "EXPIRY_WATCH",
                "title": f"Unmatched FEFO Expiry Risk: {batch['medicine_name']} ({batch['batch_code']})",
                "why": why,
                "which": which,
                "how": how,
                "action_type": "MONITOR",
                "action_label": "Flagged for FEFO Priority",
                "action_payload": {},
            }
        )

    # 4. Safe Medicine Swap insights when <5d critical stockout has no valid transfer
    for idx, sub in enumerate(substitutions, start=1):
        why = (
            f"{sub['facility_name']} faces a critical stockout of {sub['primary_medicine_name']} "
            f"({sub['primary_stock']:g} {sub['primary_unit']}, {sub['primary_days_to_stockout']} days left < 5d) "
            f"with no feasible inter-hospital transfer available."
        )
        which = (
            f"Facility: {sub['facility_name']} ({sub['staff_name']}) | "
            f"Swap: {sub['primary_medicine_name']} -> {sub['substitute_medicine_name']} ({sub['substitute_available_stock']:g} {sub['substitute_unit']} on hand)"
        )
        how = (
            f"Applying '{sub['dose_rule']}' allocates {sub['recommended_substitute_quantity']:g} {sub['substitute_unit']} "
            f"to cover {sub['recommended_primary_equivalent']:g} {sub['primary_unit']} (+{sub['bridge_days_gained']} days bridge) "
            f"with pharmacist sign-off."
        )
        insights.append(
            {
                "id": f"AI-SWAP-{idx:03d}",
                "severity": "CRITICAL",
                "ven_class": sub["ven_class"],
                "ven_label": sub["ven_label"],
                "requires_cold_chain": False,
                "category": "THERAPEUTIC_SWAP",
                "title": f"Safe Medicine Swap: {sub['primary_medicine_name']} -> {sub['substitute_medicine_name']} at {sub['facility_name']}",
                "why": why,
                "which": which,
                "how": how,
                "action_type": "MONITOR",
                "action_label": "Review in Safe Swaps Tab",
                "action_payload": {},
            }
        )

    severity_rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
    insights.sort(key=lambda item: (_ven_rank(item.get("ven_class")), severity_rank.get(item["severity"], 3)))
    return insights



def compute_spoilage_alerts(
    conn: sqlite3.Connection,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Feature 11: Flag 2C-8C cold-chain stock at risk from broken/degraded fridges or heatwaves."""
    ref_today = today or date.today()
    facilities = {
        int(r["id"]): dict(r)
        for r in conn.execute("SELECT * FROM facilities ORDER BY code").fetchall()
    }
    batches = conn.execute(
        """
        SELECT b.*, m.name AS medicine_name, m.code AS medicine_code, m.unit,
               m.unit_cost_inr, m.ven_class, m.requires_cold_chain, m.storage_temp_range
        FROM batches b
        JOIN medicines m ON b.medicine_id = m.id
        WHERE b.quantity > 0 AND m.requires_cold_chain = 1 AND b.expiry_date >= ?
        ORDER BY b.expiry_date ASC
        """,
        (ref_today.isoformat(),),
    ).fetchall()

    alerts: list[dict[str, Any]] = []
    for fac_id, fac in facilities.items():
        fridge_status = fac.get("fridge_status", "HEALTHY")
        fridge_temp = float(fac.get("fridge_temp_c", 4.5))
        ambient_temp = float(fac.get("ambient_temp_c", 29.0))
        heatwave = bool(fac.get("heatwave_alert", 0))
        if fridge_status == "HEALTHY" and not heatwave and fridge_temp <= 8.0:
            continue

        fac_batches = [dict(b) for b in batches if int(b["facility_id"]) == fac_id]
        if not fac_batches:
            continue

        total_units = round(sum(float(b["quantity"]) for b in fac_batches), 2)
        total_val = round(sum(float(b["quantity"]) * float(b["unit_cost_inr"]) for b in fac_batches), 2)
        if fridge_status == "BROKEN" or fridge_temp > 10.0:
            risk_level = "CRITICAL"
            action = "Immediate cold-chain evacuation or backup generator / dry-ice transfer required within 2 hours."
        elif fridge_status == "DEGRADED" or fridge_temp > 8.0:
            risk_level = "HIGH"
            action = "Dispatch mobile reefer technician, shift 2C-8C stock to backup insulated carriers, and prioritize FEFO transfer."
        else:
            risk_level = "WARNING"
            action = "Monitor fridge compressor load during ambient heatwave (>35C) and verify backup power."

        alerts.append(
            {
                "facility_id": fac_id,
                "facility_code": fac["code"],
                "facility_name": fac["name"],
                "staff_name": fac["lead_staff_name"],
                "staff_role": fac["lead_staff_role"],
                "fridge_status": fridge_status,
                "fridge_temp_c": fridge_temp,
                "ambient_temp_c": ambient_temp,
                "heatwave_alert": heatwave,
                "risk_level": risk_level,
                "affected_batch_count": len(fac_batches),
                "at_risk_spoilage_units": total_units,
                "at_risk_spoilage_value_inr": total_val,
                "medicines_affected": sorted({b["medicine_name"] for b in fac_batches}),
                "recommended_action": action,
            }
        )

    risk_rank = {"CRITICAL": 0, "HIGH": 1, "WARNING": 2}
    alerts.sort(key=lambda a: (risk_rank.get(a["risk_level"], 3), -a["at_risk_spoilage_value_inr"]))
    return alerts


def compute_milk_run_bundles(
    conn: sqlite3.Connection,
    recommendations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Feature 12: Bundle >=2 outbound transfers from one donor into a 1-van multi-stop milk-run."""
    routes_map = _load_routes_map(conn)
    cost_per_km_inr = 28.0

    by_donor: dict[int, list[dict[str, Any]]] = {}
    for rec in recommendations:
        by_donor.setdefault(int(rec["source_facility_id"]), []).append(rec)

    bundles: list[dict[str, Any]] = []
    for donor_id, recs in by_donor.items():
        # Group by distinct target facilities
        stops_map: dict[int, list[dict[str, Any]]] = {}
        for r in recs:
            stops_map.setdefault(int(r["target_facility_id"]), []).append(r)
        if len(stops_map) < 2:
            continue

        donor_code = recs[0]["source_facility_code"]
        donor_name = recs[0]["source_facility_name"]
        donor_staff = recs[0]["source_staff_name"]
        stop_ids = list(stops_map.keys())

        # Separate round-trip distance
        sep_dist = 0.0
        for tgt_id in stop_ids:
            rt_out = routes_map.get((donor_id, tgt_id))
            rt_back = routes_map.get((tgt_id, donor_id))
            d_out = float(rt_out["distance_km"]) if rt_out else 6.0
            d_back = float(rt_back["distance_km"]) if rt_back else d_out
            sep_dist += d_out + d_back
        sep_dist = round(sep_dist, 2)

        # Nearest-neighbor multi-stop tour: Donor -> Stop1 -> Stop2 -> ... -> Donor
        unvisited = set(stop_ids)
        curr = donor_id
        tour_codes = [donor_code]
        milk_dist = 0.0
        while unvisited:
            nxt = min(
                unvisited,
                key=lambda s: float(routes_map[(curr, s)]["distance_km"]) if (curr, s) in routes_map else 6.0,
            )
            leg_d = float(routes_map[(curr, nxt)]["distance_km"]) if (curr, nxt) in routes_map else 6.0
            milk_dist += leg_d
            tour_codes.append(stops_map[nxt][0]["target_facility_code"])
            curr = nxt
            unvisited.remove(nxt)
        return_d = float(routes_map[(curr, donor_id)]["distance_km"]) if (curr, donor_id) in routes_map else 6.0
        milk_dist = round(milk_dist + return_d, 2)
        tour_codes.append(donor_code)

        dist_saved = round(max(0.0, sep_dist - milk_dist), 2)
        cost_saved = round(dist_saved * cost_per_km_inr, 2)

        bundles.append(
            {
                "bundle_id": f"VAN-{donor_code}",
                "donor_facility_id": donor_id,
                "donor_facility_code": donor_code,
                "donor_facility_name": donor_name,
                "donor_staff_name": donor_staff,
                "stop_count": len(stop_ids),
                "total_transfers": len(recs),
                "total_units": round(sum(float(r["recommended_quantity"]) for r in recs), 2),
                "route_sequence": " → ".join(tour_codes),
                "separate_trips_distance_km": sep_dist,
                "milk_run_distance_km": milk_dist,
                "distance_saved_km": dist_saved,
                "transport_cost_saved_inr": cost_saved,
                "stops": [
                    {
                        "target_facility_code": stops_map[tid][0]["target_facility_code"],
                        "target_facility_name": stops_map[tid][0]["target_facility_name"],
                        "items": [
                            f"{int(x['recommended_quantity'])} {x['unit']} {x['medicine_name']}"
                            for x in stops_map[tid]
                        ],
                    }
                    for tid in stop_ids
                ],
            }
        )

    bundles.sort(key=lambda b: -b["transport_cost_saved_inr"])
    return bundles



def compute_diversion_anomalies(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
) -> list[dict[str, Any]]:
    """Feature 18: Flag abnormal burn-rate spikes (>=1.8x peer average) indicating potential diversion."""
    stockouts, _ = compute_stockout_and_expiry(conn, prefs=prefs)
    by_med: dict[int, list[dict[str, Any]]] = {}
    for s in stockouts:
        by_med.setdefault(int(s["medicine_id"]), []).append(s)

    anomalies: list[dict[str, Any]] = []
    for med_id, rows in by_med.items():
        rates = [r["daily_consumption_rate"] for r in rows if r["daily_consumption_rate"] > 0]
        if len(rates) < 2:
            continue
        avg_rate = sum(rates) / len(rates)
        for r in rows:
            ratio = round(r["daily_consumption_rate"] / avg_rate, 2) if avg_rate > 0 else 1.0
            if ratio >= 1.8:
                anomalies.append(
                    {
                        "facility_id": r["facility_id"],
                        "facility_code": r["facility_code"],
                        "facility_name": r["facility_name"],
                        "staff_name": r["staff_name"],
                        "medicine_id": med_id,
                        "medicine_name": r["medicine_name"],
                        "daily_rate": r["daily_consumption_rate"],
                        "network_avg_rate": round(avg_rate, 2),
                        "spike_ratio": ratio,
                        "severity": "CRITICAL" if ratio >= 2.5 else "HIGH",
                        "summary": (
                            f"{r['facility_name']} burn rate ({r['daily_consumption_rate']}/d) is {ratio}x "
                            f"the network average ({avg_rate:.2f}/d) for {r['medicine_name']}."
                        ),
                    }
                )
    return anomalies


def compute_counterfactual_sandbox(
    conn: sqlite3.Connection,
    prefs: UserPreferences | None = None,
) -> dict[str, Any]:
    """Feature 20: Compare With MedPulse AI vs Without MedPulse AI (baseline do-nothing)."""
    stockouts, expiry_batches = compute_stockout_and_expiry(conn, prefs=prefs)
    recs = compute_transfer_recommendations(conn, prefs=prefs)
    milk_runs = compute_milk_run_bundles(conn, recs)
    spoilage = compute_spoilage_alerts(conn)

    dispatched = conn.execute(
        "SELECT COALESCE(SUM(expiry_units_saved), 0) AS exp_saved, COALESCE(SUM(days_gained_target), 0) AS days_gained FROM transfers"
    ).fetchone()

    planned_expiry_saved = sum(float(r["expiry_units_saved"]) for r in recs)
    planned_expiry_inr = sum(float(r["waste_value_saved_inr"]) for r in recs)
    planned_days_gained = sum(float(r["days_gained_target"]) for r in recs)
    milk_run_savings_inr = sum(float(b["transport_cost_saved_inr"]) for b in milk_runs)
    baseline_expiry_inr = sum(float(b["at_risk_value_inr"]) for b in expiry_batches)
    spoilage_exposure_inr = sum(float(a["at_risk_spoilage_value_inr"]) for a in spoilage)

    return {
        "without_medpulse": {
            "critical_stockouts": sum(1 for s in stockouts if s["severity"] == "CRITICAL"),
            "expiry_waste_exposure_inr": round(baseline_expiry_inr, 2),
            "spoilage_exposure_inr": round(spoilage_exposure_inr, 2),
            "separate_logistics_overhead_inr": round(milk_run_savings_inr, 2),
        },
        "with_medpulse": {
            "stockout_days_protected": round(planned_days_gained + float(dispatched["days_gained"]), 2),
            "expiry_units_salvaged": round(planned_expiry_saved + float(dispatched["exp_saved"]), 2),
            "expiry_waste_saved_inr": round(planned_expiry_inr, 2),
            "milk_run_transport_saved_inr": round(milk_run_savings_inr, 2),
            "total_value_protected_inr": round(planned_expiry_inr + milk_run_savings_inr, 2),
        },
    }
