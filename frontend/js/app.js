/** Main MedPulse AI SPA controller wired 100% to live FastAPI + SQLite state. */

import { apiRequest, clearToken } from "./api.js";
import { initAuthHandlers, loadAuthMetadata, restoreSession } from "./auth.js";
import { renderRunwayChart } from "./charts.js";

const state = {
  user: null,
  dashboard: null,
  selectedFacilityId: "",
  activeView: "overview",
  stockoutSearch: "",
  stockoutSeverity: "ALL",
  stockoutVen: "ALL",
};

const VIEW_META = {
  overview: ["Network Command Center", "Live SQLite-backed Bengaluru last-mile inventory telemetry"],
  stockouts: ["Predictive Stockout Watchlist", "VEN-prioritized Days-to-Stockout computed from SQLite batches & burn rates"],
  expiry: ["FEFO Expiry Intelligence", "First-Expired-First-Out batch risk & salvageable waste value"],
  transfers: ["Smart Resource Redistribution", "Viability, 14-day Donor Safety Shield & 2°C–8°C Cold-Chain guardrails"],
  swaps: ["Safe Medicine Swaps", "Therapeutic substitution & dose-split engine for < 5d transfer-blocked stockouts"],
  resilience: ["Resilience & Demand Ops", "Spoilage early warning, 1-van milk-runs, outbreak surges & scheduled admissions"],
  governance: ["Governance & Crisis Sandbox", "Crash-cart locks, quarantine controls, diversion anomalies, challans & counterfactuals"],
  procurement: ["Intelligent Procurement Planning", "VEN-ranked Transfer-Adjusted Reorder Points (ROP) & purchase orders"],
  ai: ["AI Decision Intelligence", "Plain-English WHY, WHICH & HOW causal recommendations"],
  audit: ["Audit Trail & Preferences", "SQLite user preferences and immutable operational ledger"],
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[m]);
}

function showToast(message, isError = false) {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${isError ? "error" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function venPill(venClass, venLabel) {
  const c = (venClass || "E").toUpperCase();
  const cls = c === "V" ? "pill-ven-v" : c === "N" ? "pill-ven-n" : "pill-ven-e";
  return `<span class="pill ${cls}">${esc(c)} · ${esc(venLabel || c)}</span>`;
}

function coldChainBadge(requiresColdChain, tempRange) {
  if (!requiresColdChain) return "";
  return `<span class="pill pill-cold">❄ ${esc(tempRange || "2°C–8°C")}</span>`;
}

function severityPill(sev) {
  if (sev === "CRITICAL" || sev === "AT_RISK_HIGH" || sev === "EXPIRED" || sev === "ORDER_REQUIRED") {
    return `<span class="pill pill-critical">${esc(sev.replace(/_/g, " "))}</span>`;
  }
  if (sev === "WARNING" || sev === "AT_RISK_EXCESS" || sev === "EXPIRING_SOON" || sev === "PO_IN_TRANSIT") {
    return `<span class="pill pill-warning">${esc(sev.replace(/_/g, " "))}</span>`;
  }
  if (sev === "COVERED_BY_TRANSFER" || sev === "FEFO_SALVAGE") {
    return `<span class="pill pill-info">${esc(sev.replace(/_/g, " "))}</span>`;
  }
  return `<span class="pill pill-healthy">${esc(sev.replace(/_/g, " "))}</span>`;
}

function debounce(fn, delayMs = 150) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delayMs);
  };
}

let lastFocusedElement = null;

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    const isActive = btn.dataset.view === viewName;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-selected", String(isActive));
  });
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `view-${viewName}`);
  });
  const [title, sub] = VIEW_META[viewName] || VIEW_META.overview;
  document.getElementById("view-title").textContent = title;
  document.getElementById("view-subtitle").textContent = sub;
  window.scrollTo({ top: 0, behavior: "instant" });
}

function applyCompactClass() {
  const shell = document.getElementById("app-screen");
  shell.classList.toggle("compact", Boolean(state.user?.preferences?.compact_view));
}

function renderUserChrome() {
  const u = state.user;
  if (!u) return;
  const initials = u.full_name
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0].toUpperCase())
    .join("");
  document.getElementById("user-avatar").textContent = initials || "MP";
  document.getElementById("user-full-name").textContent = u.full_name;
  document.getElementById("user-role-facility").textContent = `${u.role}${u.facility_code ? ` · ${u.facility_code}` : ""}`;

  document.getElementById("pref-critical-days").value = u.preferences.critical_days;
  document.getElementById("pref-warning-days").value = u.preferences.warning_days;
  document.getElementById("pref-expiry-window").value = u.preferences.expiry_window_days;
  document.getElementById("pref-compact-view").checked = u.preferences.compact_view;

  document.getElementById("account-details-box").innerHTML = `
    <div><strong>Name:</strong> ${esc(u.full_name)}</div>
    <div><strong>Email:</strong> <span class="mono">${esc(u.email)}</span></div>
    <div><strong>Role:</strong> ${esc(u.role)}</div>
    <div><strong>Assigned Facility:</strong> ${esc(u.facility_name || "Regional Oversight")}</div>
    <div><strong>Active Thresholds:</strong> Critical ≤ ${u.preferences.critical_days}d · Warning ≤ ${u.preferences.warning_days}d · Expiry Window ${u.preferences.expiry_window_days}d</div>
  `;
  applyCompactClass();
}

async function refreshDashboard() {
  const qs = state.selectedFacilityId ? `?facility_id=${state.selectedFacilityId}` : "";
  try {
    state.dashboard = await apiRequest(`/api/dashboard${qs}`);
    renderDashboard();
  } catch (err) {
    showToast(`Failed to load live dashboard: ${err.message}`, true);
    const kpiStrip = document.getElementById("kpi-strip");
    if (kpiStrip && !state.dashboard) {
      kpiStrip.innerHTML = `<div class="alert-error" role="alert">Unable to fetch live supply telemetry (${esc(err.message)}). Click "Refresh Live Data" to retry.</div>`;
    }
  }
}

function renderDashboard() {
  const d = state.dashboard;
  if (!d) return;
  const k = d.kpis;

  // Sidebar live badges
  document.getElementById("nav-badge-critical").textContent = k.critical_stockouts;
  document.getElementById("nav-badge-expiry").textContent = Math.round(k.at_risk_expiry_units);
  document.getElementById("nav-badge-transfers").textContent = k.recommended_transfers;
  document.getElementById("nav-badge-swaps").textContent = k.safe_swaps_available || 0;
  document.getElementById("nav-badge-resilience").textContent =
    (d.spoilage_alerts?.length || 0) + (k.active_surges_count || 0) + (k.disrupted_routes_count || 0);
  document.getElementById("nav-badge-procurement").textContent = k.procurement_orders_needed;
  document.getElementById("nav-badge-ai").textContent = d.ai_insights.length;

  // Populate facility filter options cleanly while keeping selection
  const facSelect = document.getElementById("facility-filter");
  facSelect.innerHTML =
    `<option value="">All Facilities (Bengaluru Network)</option>` +
    d.facilities.map((f) => `<option value="${f.id}">${esc(f.code)} · ${esc(f.name)}</option>`).join("");
  facSelect.value = state.selectedFacilityId;

  // 1. Overview KPI Strip
  document.getElementById("kpi-strip").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Critical Stockouts</div>
      <div class="kpi-value" style="color:${k.critical_stockouts > 0 ? "#fca5a5" : "#6ee7b7"}">${k.critical_stockouts}</div>
      <div class="kpi-sub">${k.warning_stockouts} warning · ${k.total_usable_units.toLocaleString()} usable units</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">At-Risk Expiry Units</div>
      <div class="kpi-value" style="color:${k.at_risk_expiry_units > 0 ? "#fcd34d" : "#6ee7b7"}">${k.at_risk_expiry_units}</div>
      <div class="kpi-sub">₹${k.at_risk_expiry_value_inr.toLocaleString()} potential expiry loss</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Smart Redistribution</div>
      <div class="kpi-value" style="color:#7dd3fc">${k.recommended_transfers}</div>
      <div class="kpi-sub">${k.salvageable_expiry_units} expiry units salvageable · ${k.completed_transfers_count} dispatched</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Net Procurement Needed</div>
      <div class="kpi-value">${k.procurement_orders_needed}</div>
      <div class="kpi-sub">Est. ₹${k.procurement_estimated_inr.toLocaleString()} after transfer offset</div>
    </div>
  `;

  // Facility Cards
  document.getElementById("facility-cards").innerHTML = d.facilities
    .map((f) => {
      const isSelected = String(f.id) === String(state.selectedFacilityId);
      return `
        <div class="facility-card ${isSelected ? "selected" : ""}" data-facility-card="${f.id}" role="button" tabindex="0" aria-pressed="${isSelected}">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="pill pill-neutral">${esc(f.code)}</span>
            ${f.critical_count > 0 ? `<span class="pill pill-critical">${f.critical_count} Critical</span>` : `<span class="pill pill-healthy">Stable</span>`}
          </div>
          <h4>${esc(f.name)}</h4>
          <div class="facility-staff">${esc(f.lead_staff_role)}: ${esc(f.lead_staff_name)}</div>
          <div class="facility-stats">
            <span>Stock: <strong>${f.total_units}</strong></span>
            <span>At-Risk Exp: <strong>${f.at_risk_expiry_units}</strong></span>
          </div>
        </div>
      `;
    })
    .join("");

  // Runway Chart
  renderRunwayChart(
    document.getElementById("runway-chart"),
    d.stockouts,
    state.user.preferences.critical_days,
    state.user.preferences.warning_days
  );

  // Overview AI Feed (top 3)
  document.getElementById("overview-ai-feed").innerHTML =
    d.ai_insights.slice(0, 3).map((ins) => renderAiCardHtml(ins, true)).join("") ||
    `<p class="muted-note">All supply lines are balanced with zero critical alerts.</p>`;

  // 2. Stockout Table
  renderStockoutsTable();

  // 3. FEFO Expiry Table
  document.getElementById("expiry-summary-banner").innerHTML = `
    <div>
      <strong>FEFO Expiry Risk Summary:</strong>
      ${k.at_risk_expiry_units} total units across active batches will expire before local consumption at current burn rates.
    </div>
    <span class="pill pill-warning">Potential Waste Exposure: ₹${k.at_risk_expiry_value_inr.toLocaleString()}</span>
  `;

  document.getElementById("expiry-tbody").innerHTML = d.expiry_batches
    .map(
      (b) => `
      <tr>
        <td class="mono">${esc(b.batch_code)}</td>
        <td>${esc(b.facility_name)}</td>
        <td><strong>${esc(b.medicine_name)}</strong><br/>${venPill(b.ven_class, b.ven_label)} ${coldChainBadge(b.requires_cold_chain, b.storage_temp_range)}</td>
        <td>${b.quantity} ${esc(b.unit)}</td>
        <td class="mono">${esc(b.expiry_date)}</td>
        <td>${b.days_until_expiry}d</td>
        <td>${b.expected_consumed_before_expiry} ${esc(b.unit)}</td>
        <td><strong style="color:${b.at_risk_expiry_units > 0 ? "#fcd34d" : "#6ee7b7"}">${b.at_risk_expiry_units}</strong></td>
        <td>₹${b.at_risk_value_inr.toLocaleString()}</td>
        <td>${severityPill(b.status)}</td>
      </tr>`
    )
    .join("");

  // 4. Smart Redistribution Recommendations, Guardrails, History & Routes
  document.getElementById("transfer-recs-list").innerHTML = d.transfer_recommendations.length
    ? d.transfer_recommendations
        .map(
          (r, idx) => `
          <div class="rec-card">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
              <div>
                <span class="mono" style="color:#7dd3fc;">${esc(r.recommendation_id)} · ${esc(r.medicine_name)}</span>
                ${venPill(r.ven_class, r.ven_label)}
                ${coldChainBadge(r.requires_cold_chain, r.storage_temp_range)}
              </div>
              ${severityPill(r.priority_type)}
            </div>
            <div class="rec-route">
              <div>
                <strong>${esc(r.source_facility_name)}</strong><br/>
                <span class="muted-note">${esc(r.source_staff_name)} · Batch ${esc(r.source_batch_code)}</span>
              </div>
              <div style="font-weight:800; color:#5eead4;">→ ${r.recommended_quantity} ${esc(r.unit)} →</div>
              <div style="text-align:right;">
                <strong>${esc(r.target_facility_name)}</strong><br/>
                <span class="muted-note">${esc(r.target_staff_name)}</span>
              </div>
            </div>
            <div class="guardrail-strip">
              <div class="guardrail-box ok">
                <strong>Shelf-Life Viability</strong>
                <span>${r.usable_units}/${r.recommended_quantity} usable · ${r.transit_hours}h transit (${r.days_until_expiry}d exp)</span>
              </div>
              <div class="guardrail-box ok">
                <strong>Donor Safety Shield</strong>
                <span>Buffer ${r.donor_days_before}d → ${r.donor_days_after}d (≥ ${r.donor_min_buffer_days}d)</span>
              </div>
              <div class="guardrail-box ok">
                <strong>Thermal Guardrail</strong>
                <span>${r.requires_cold_chain ? `❄ 2°C–8°C Verified (${r.transit_hours}h/${r.insulated_box_holdover_hours}h)` : "Ambient (15°C–25°C)"}</span>
              </div>
            </div>
            <div class="rec-metrics">
              <span>Runway: <strong>${r.target_days_before}d → ${r.target_days_after}d</strong> (+${r.days_gained_target}d)</span>
              <span>Expiry Saved: <strong>${r.expiry_units_saved} ${esc(r.unit)}</strong> (₹${r.waste_value_saved_inr.toLocaleString()})</span>
            </div>
            <p class="muted-note">${esc(r.rationale)}</p>
            <button class="btn btn-accent btn-sm" data-approve-rec="${idx}" type="button">
              Approve &amp; Dispatch ${r.recommended_quantity} ${esc(r.unit)}
            </button>
          </div>`
        )
        .join("")
    : `<p class="muted-note">No redistribution transfers currently needed for the selected scope.</p>`;

  document.getElementById("transfers-history-tbody").innerHTML = d.recent_transfers.length
    ? d.recent_transfers
        .map(
          (t) => `
          <tr>
            <td class="mono">#${t.id}</td>
            <td><strong>${esc(t.medicine_name)}</strong> ${venPill(t.ven_class, t.ven_class)}<br/><span class="mono muted-note">${esc(t.batch_code)} (exp ${esc(t.expiry_date)})</span></td>
            <td>${esc(t.source_facility_name)} → ${esc(t.target_facility_name)}</td>
            <td><strong>${t.quantity} ${esc(t.unit)}</strong><br/><span class="muted-note">Usable: ${t.usable_units || t.quantity}</span></td>
            <td>${t.donor_days_before ? `${t.donor_days_before}d → ${t.donor_days_after}d` : `+${t.days_gained_target}d`}</td>
            <td>${t.requires_cold_chain ? (t.cold_chain_verified ? `<span class="pill pill-cold">❄ Verified</span>` : `<span class="pill pill-critical">Blocked</span>`) : `<span class="pill pill-neutral">Ambient</span>`}</td>
            <td>${esc(t.approved_by_name)}<br/><span class="muted-note">${esc(t.approved_by_role)}</span></td>
            <td class="mono muted-note">
              ${esc(t.challan_number || `#${t.id}`)}
              <div style="margin-top:4px; display:flex; gap:4px; flex-wrap:wrap;">
                <button class="btn btn-outline btn-sm" data-download-challan="${t.id}" type="button">Challan</button>
                ${t.coordinator_approved_by_id ? `<span class="pill pill-healthy">2-Tier Signed</span>` : `<button class="btn btn-primary btn-sm" data-coord-signoff="${t.id}" type="button">Sign-Off</button>`}
              </div>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="8" class="muted-note">No transfers dispatched yet. Click "Approve &amp; Dispatch" above to execute an atomic transfer.</td></tr>`;

  document.getElementById("routes-tbody").innerHTML = (d.routes || [])
    .map(
      (rt) => `
      <tr>
        <td><strong>${esc(rt.source_code)}</strong> (${esc(rt.source_name)}) → <strong>${esc(rt.target_code)}</strong> (${esc(rt.target_name)})</td>
        <td>${rt.distance_km} km</td>
        <td>${rt.transit_hours}h (${rt.transit_days}d)</td>
        <td>${rt.cold_chain_capable ? `<span class="pill pill-cold">❄ 2°C–8°C Ready</span>` : `<span class="pill pill-critical">No Reefer</span>`}</td>
        <td>${rt.insulated_box_holdover_hours}h</td>
        <td>
          ${rt.is_disrupted ? `<span class="pill pill-critical">⛔ ${esc(rt.disruption_reason || "Disrupted")}</span>` : `<span class="muted-note">${esc(rt.route_notes)}</span>`}
          <button class="btn btn-outline btn-sm" style="margin-left:6px;" data-toggle-route="${rt.id}:${rt.is_disrupted ? 0 : 1}" type="button">
            ${rt.is_disrupted ? "Restore" : "Simulate Flood"}
          </button>
        </td>
      </tr>`
    )
    .join("");

  // 4B. Safe Medicine Swaps
  document.getElementById("swaps-list").innerHTML = (d.substitutions || []).length
    ? d.substitutions
        .map(
          (sw, idx) => `
          <div class="rec-card">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
              <div>
                <span class="mono" style="color:#fcd34d;">${esc(sw.facility_code)} · ${esc(sw.facility_name)}</span>
                ${venPill(sw.ven_class, sw.ven_label)}
              </div>
              <span class="pill pill-critical">${sw.primary_days_to_stockout}d left (&lt; 5d, No Transfer)</span>
            </div>
            <div class="rec-route">
              <div>
                <strong>Out/Critical: ${esc(sw.primary_medicine_name)}</strong><br/>
                <span class="muted-note">${sw.primary_stock} ${esc(sw.primary_unit)} left</span>
              </div>
              <div style="font-weight:800; color:#fcd34d;">⇄ Swap (${sw.conversion_ratio}:1) ⇄</div>
              <div style="text-align:right;">
                <strong>Use: ${esc(sw.substitute_medicine_name)}</strong><br/>
                <span class="muted-note">${sw.substitute_available_stock} ${esc(sw.substitute_unit)} on hand</span>
              </div>
            </div>
            <div class="rec-metrics">
              <span>Rule: <strong>${esc(sw.dose_rule)}</strong></span>
              <span>Allocate: <strong>${sw.recommended_substitute_quantity} ${esc(sw.substitute_unit)}</strong> (+${sw.bridge_days_gained}d bridge)</span>
            </div>
            <div class="field">
              <label for="swap-notes-${idx}">Pharmacist Sign-Off Notes</label>
              <input id="swap-notes-${idx}" type="text" value="${esc(sw.pharmacist_signoff_notes)}" />
            </div>
            <button class="btn btn-primary btn-sm" data-approve-swap="${idx}" type="button">
              Approve Clinical Swap (${sw.recommended_substitute_quantity} ${esc(sw.substitute_unit)})
            </button>
          </div>`
        )
        .join("")
    : `<p class="muted-note">No &lt; 5-day transfer-blocked stockouts requiring therapeutic substitution right now.</p>`;

  document.getElementById("swaps-history-tbody").innerHTML = (d.substitution_history || []).length
    ? d.substitution_history
        .map(
          (sh) => `
          <tr>
            <td class="mono">#${sh.id}</td>
            <td>${esc(sh.facility_name)}</td>
            <td>${esc(sh.primary_medicine_name)} → <strong>${esc(sh.substitute_medicine_name)}</strong></td>
            <td>${sh.substitute_quantity_allocated} ${esc(sh.substitute_unit)}</td>
            <td class="muted-note">${esc(sh.dose_rule)}</td>
            <td>${esc(sh.pharmacist_notes)}</td>
            <td>${esc(sh.approved_by_name)}<br/><span class="muted-note">${esc(sh.approved_by_role)}</span></td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="muted-note">No clinical substitutions approved yet.</td></tr>`;

  // 4C. Resilience & Demand Ops (Features 11, 12, 13, 15)
  document.getElementById("spoilage-alerts-list").innerHTML = (d.spoilage_alerts || []).length
    ? d.spoilage_alerts
        .map(
          (al) => `
          <div class="rec-card">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <strong>${esc(al.facility_code)} · ${esc(al.facility_name)}</strong>
              ${severityPill(al.risk_level)}
            </div>
            <div class="rec-metrics">
              <span>Fridge: <strong>${esc(al.fridge_status)} (${al.fridge_temp_c}°C)</strong></span>
              <span>Ambient: <strong>${al.ambient_temp_c}°C</strong> ${al.heatwave_alert ? "🔥 Heatwave" : ""}</span>
              <span>At-Risk 2°C–8°C: <strong>${al.at_risk_spoilage_units} units</strong> (₹${al.at_risk_spoilage_value_inr.toLocaleString()})</span>
            </div>
            <p class="muted-note">${esc(al.recommended_action)}</p>
            <div style="display:flex; gap:8px;">
              <button class="btn btn-outline btn-sm" data-thermal="${al.facility_id}:BROKEN:12.5:40.0:1" type="button">Simulate Broken Fridge</button>
              <button class="btn btn-accent btn-sm" data-thermal="${al.facility_id}:HEALTHY:4.2:30.0:0" type="button">Restore Healthy</button>
            </div>
          </div>`
        )
        .join("")
    : `<p class="muted-note">All hospital cold-storage fridges are healthy.</p>`;

  document.getElementById("milk-run-list").innerHTML = (d.milk_run_bundles || []).length
    ? d.milk_run_bundles
        .map(
          (b) => `
          <div class="rec-card">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <span class="mono" style="color:#5eead4;">${esc(b.bundle_id)} · ${esc(b.donor_facility_name)}</span>
              <span class="pill pill-healthy">Saves ₹${b.transport_cost_saved_inr.toLocaleString()}</span>
            </div>
            <div class="rec-route">
              <strong>Tour: ${esc(b.route_sequence)}</strong>
              <span>${b.stop_count} stops · ${b.total_units} units</span>
            </div>
            <div class="rec-metrics">
              <span>Separate Trips: <strong>${b.separate_trips_distance_km} km</strong></span>
              <span>Milk-Run: <strong>${b.milk_run_distance_km} km</strong></span>
              <span>Saved: <strong>${b.distance_saved_km} km</strong></span>
            </div>
          </div>`
        )
        .join("")
    : `<p class="muted-note">No multi-stop milk-run bundles available (requires ≥ 2 outbound stops from one donor).</p>`;

  document.getElementById("surges-list").innerHTML = (d.surges || [])
    .map(
      (sg) => `
      <div class="ai-card" style="padding:12px;">
        <div class="ai-card-header">
          <div>
            <strong>${esc(sg.name)}</strong>
            <span class="pill ${sg.is_active ? "pill-critical" : "pill-neutral"}" style="margin-left:6px;">
              ${sg.is_active ? `ACTIVE (${sg.demand_multiplier}x)` : `Inactive (${sg.demand_multiplier}x)`}
            </span>
          </div>
          <button class="btn ${sg.is_active ? "btn-outline" : "btn-primary"} btn-sm" data-toggle-surge="${sg.id}:${sg.is_active ? 0 : 1}" type="button">
            ${sg.is_active ? "Deactivate" : "Activate Surge"}
          </button>
        </div>
        <p class="muted-note">${esc(sg.notes)}</p>
      </div>`
    )
    .join("");

  document.getElementById("admissions-tbody").innerHTML = (d.admissions || []).length
    ? d.admissions
        .map(
          (ad) => `
          <tr>
            <td>${esc(ad.facility_code)}</td>
            <td><strong>${esc(ad.medicine_name)}</strong></td>
            <td><span class="pill pill-info">${esc(ad.event_type)}</span></td>
            <td>${ad.patient_count} (+${(ad.patient_count * ad.extra_units_per_patient).toFixed(0)} ${esc(ad.unit)})</td>
            <td>${ad.scheduled_days_ahead}d</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="5" class="muted-note">No upcoming scheduled admissions.</td></tr>`;

  // 4D. Governance & Crisis Sandbox (Features 16-20)
  const cf = d.counterfactual;
  if (cf) {
    document.getElementById("counterfactual-box").innerHTML = `
      <div class="rec-card" style="border-color:rgba(239,68,68,0.4);">
        <strong style="color:#fca5a5;">Without MedPulse AI (Baseline Do-Nothing)</strong>
        <div class="rec-metrics">
          <span>Critical Stockouts: <strong>${cf.without_medpulse.critical_stockouts}</strong></span>
          <span>Expiry Exposure: <strong>₹${cf.without_medpulse.expiry_waste_exposure_inr.toLocaleString()}</strong></span>
          <span>Spoilage Exposure: <strong>₹${cf.without_medpulse.spoilage_exposure_inr.toLocaleString()}</strong></span>
        </div>
      </div>
      <div class="rec-card" style="border-color:rgba(16,185,129,0.45);">
        <strong style="color:#6ee7b7;">With MedPulse AI (Active Intelligence)</strong>
        <div class="rec-metrics">
          <span>Runway Protected: <strong>+${cf.with_medpulse.stockout_days_protected}d</strong></span>
          <span>Expiry Salvaged: <strong>${cf.with_medpulse.expiry_units_salvaged} units</strong> (₹${cf.with_medpulse.expiry_waste_saved_inr.toLocaleString()})</span>
          <span>Total Value Protected: <strong>₹${cf.with_medpulse.total_value_protected_inr.toLocaleString()}</strong></span>
        </div>
      </div>
    `;
  }

  document.getElementById("anomalies-list").innerHTML = (d.diversion_anomalies || []).length
    ? d.diversion_anomalies
        .map(
          (an) => `
          <div class="ai-card" style="padding:12px;">
            <div class="ai-card-header">
              <strong>${esc(an.facility_name)} · ${esc(an.medicine_name)}</strong>
              ${severityPill(an.severity)}
            </div>
            <p class="muted-note">${esc(an.summary)}</p>
          </div>`
        )
        .join("")
    : `<p class="muted-note">No burn-rate diversion anomalies (&ge; 1.8x peer average) detected.</p>`;

  document.getElementById("supplier-delay-box").innerHTML = `
    <div class="field"><label>Select Medicine</label>
      <select id="sd-med">${d.medicines.map((m) => `<option value="${m.id}">${esc(m.name)} (Current delay: +${m.supplier_delay_days || 0}d)</option>`).join("")}</select>
    </div>
    <div class="field"><label>Supplier Delay (Days)</label><input id="sd-days" type="number" min="0" max="60" value="5" /></div>
    <button id="sd-apply-btn" class="btn btn-primary btn-sm" type="button">Apply Supplier Delay Shift</button>
  `;

  // 5. Procurement Plan & Orders
  document.getElementById("procurement-tbody").innerHTML = d.procurement_plan
    .map(
      (p, idx) => `
      <tr>
        <td>${esc(p.facility_name)}</td>
        <td><strong>${esc(p.medicine_name)}</strong><br/>${venPill(p.ven_class, p.ven_label)} ${coldChainBadge(p.requires_cold_chain, p.storage_temp_range)}</td>
        <td>${p.current_stock} ${esc(p.unit)}</td>
        <td><strong>${p.reorder_point}</strong> <span class="muted-note">(${p.lead_time_days}d + ${p.safety_stock_days}d)</span></td>
        <td>+${p.pending_transfer_in} / -${p.pending_transfer_out}</td>
        <td>${p.effective_stock}</td>
        <td>${p.remaining_deficit_after_transfers}</td>
        <td><strong>${p.recommended_order_qty}</strong></td>
        <td>₹${p.estimated_order_cost_inr.toLocaleString()}</td>
        <td>
          ${
            p.status === "ORDER_REQUIRED"
              ? `<button class="btn btn-primary btn-sm" data-approve-po="${idx}" type="button">Approve PO (${p.recommended_order_qty})</button>`
              : severityPill(p.status)
          }
        </td>
      </tr>`
    )
    .join("");

  document.getElementById("po-history-tbody").innerHTML = d.procurement_orders.length
    ? d.procurement_orders
        .map(
          (po) => `
          <tr>
            <td class="mono">PO-${String(po.id).padStart(4, "0")}</td>
            <td>${esc(po.facility_name)}</td>
            <td>${esc(po.medicine_name)}</td>
            <td>${po.quantity} ${esc(po.unit)}</td>
            <td>₹${Number(po.total_cost_inr).toLocaleString()}</td>
            <td>${severityPill(po.status)}</td>
            <td>${esc(po.approved_by_name)}</td>
            <td>
              ${
                po.status === "ORDERED"
                  ? `<button class="btn btn-outline btn-sm" data-receive-po="${po.id}" type="button">Mark Received</button>`
                  : `<span class="muted-note">Stocked</span>`
              }
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="8" class="muted-note">No purchase orders placed yet.</td></tr>`;

  // 6. Full AI Decision Intelligence
  document.getElementById("ai-insights-full").innerHTML = d.ai_insights.length
    ? d.ai_insights.map((ins) => renderAiCardHtml(ins, false)).join("")
    : `<p class="muted-note">No active anomalies or decisions requiring intervention.</p>`;

  // 7. Audit Logs
  document.getElementById("audit-tbody").innerHTML = d.audit_logs
    .map(
      (a) => `
      <tr>
        <td class="mono muted-note">${esc(a.created_at.slice(0, 19).replace("T", " "))}</td>
        <td><span class="pill pill-neutral">${esc(a.event_type)}</span></td>
        <td>${esc(a.user_name)}<br/><span class="muted-note">${esc(a.user_role)}</span></td>
        <td>${esc(a.facility_name || "Network")}</td>
        <td>${esc(a.summary)}</td>
      </tr>`
    )
    .join("");
}

function renderStockoutsTable() {
  const d = state.dashboard;
  if (!d) return;
  const q = state.stockoutSearch.toLowerCase();
  const sev = state.stockoutSeverity;
  const ven = state.stockoutVen;

  const filtered = d.stockouts.filter((s) => {
    if (sev !== "ALL" && s.severity !== sev) return false;
    if (ven !== "ALL" && (s.ven_class || "E") !== ven) return false;
    if (q) {
      const hay = `${s.facility_name} ${s.staff_name} ${s.medicine_name} ${s.medicine_code}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  document.getElementById("stockouts-tbody").innerHTML = filtered
    .map((s) => {
      const pct = s.days_to_stockout === null ? 100 : Math.min(100, (s.days_to_stockout / 30) * 100);
      const fillCol = s.severity === "CRITICAL" ? "#ef4444" : s.severity === "WARNING" ? "#f59e0b" : "#10b981";
      return `
        <tr>
          <td><strong>${esc(s.facility_name)}</strong><br/><span class="muted-note">${esc(s.staff_role)}: ${esc(s.staff_name)}</span></td>
          <td><strong>${esc(s.medicine_name)}</strong><br/>${venPill(s.ven_class, s.ven_label)} ${coldChainBadge(s.requires_cold_chain, s.storage_temp_range)}</td>
          <td><strong>${s.current_stock}</strong> ${esc(s.unit)}</td>
          <td>${s.daily_consumption_rate} ${esc(s.unit)}/d</td>
          <td>
            <div class="runway-bar-wrap">
              <div class="runway-bar"><div class="runway-fill" style="width:${pct}%; background:${fillCol}"></div></div>
              <strong class="mono">${s.days_to_stockout === null ? "∞" : `${s.days_to_stockout}d`}</strong>
            </div>
          </td>
          <td class="mono muted-note">${esc(s.projected_stockout_date || "—")}</td>
          <td>${severityPill(s.severity)}</td>
          <td>
            <button class="btn btn-outline btn-sm" data-edit-rate="${s.facility_id}:${s.medicine_id}:${s.daily_consumption_rate}" type="button">Edit Rate</button>
          </td>
        </tr>`;
    })
    .join("");
}

function renderAiCardHtml(ins, compact = false) {
  let actionHtml = "";
  if (ins.action_type === "TRANSFER") {
    actionHtml = `<button class="btn btn-accent btn-sm" data-ai-action="TRANSFER" data-payload='${esc(JSON.stringify(ins.action_payload))}' type="button">${esc(ins.action_label)}</button>`;
  } else if (ins.action_type === "PROCURE") {
    actionHtml = `<button class="btn btn-primary btn-sm" data-ai-action="PROCURE" data-payload='${esc(JSON.stringify(ins.action_payload))}' type="button">${esc(ins.action_label)}</button>`;
  }

  return `
    <article class="ai-card">
      <div class="ai-card-header">
        <div>
          ${venPill(ins.ven_class, ins.ven_label)}
          ${severityPill(ins.severity)}
          ${coldChainBadge(ins.requires_cold_chain, "2°C–8°C")}
          <span class="ai-card-title" style="margin-left:8px;">${esc(ins.title)}</span>
        </div>
        ${actionHtml}
      </div>
      <div class="ai-triad" style="${compact ? "grid-template-columns:1fr;" : ""}">
        <div class="ai-block">
          <span class="ai-block-label ai-why">WHY (Causal Root)</span>
          <div>${esc(ins.why)}</div>
        </div>
        <div class="ai-block">
          <span class="ai-block-label ai-which">WHICH (Facilities &amp; Staff)</span>
          <div>${esc(ins.which)}</div>
        </div>
        <div class="ai-block">
          <span class="ai-block-label ai-how">HOW (Risk Reduction)</span>
          <div>${esc(ins.how)}</div>
        </div>
      </div>
    </article>
  `;
}

function openModal(title, bodyHtml) {
  lastFocusedElement = document.activeElement;
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = bodyHtml;
  const overlay = document.getElementById("modal-overlay");
  overlay.classList.remove("hidden");
  const focusable = overlay.querySelector("input, select, textarea, button");
  if (focusable) focusable.focus();
}

function closeModal() {
  document.getElementById("modal-overlay").classList.add("hidden");
  if (lastFocusedElement && typeof lastFocusedElement.focus === "function") {
    lastFocusedElement.focus();
  }
}

function openReceiveBatchModal() {
  const d = state.dashboard;
  const todayPlus60 = new Date(Date.now() + 60 * 86400000).toISOString().slice(0, 10);
  openModal(
    "Receive New Medicine Batch",
    `<form id="modal-batch-form" class="modal-form">
      <div class="field"><label>Facility</label>
        <select id="mb-fac">${d.facilities.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("")}</select>
      </div>
      <div class="field"><label>Medicine</label>
        <select id="mb-med">${d.medicines.map((m) => `<option value="${m.id}">${esc(m.name)} (${esc(m.unit)})</option>`).join("")}</select>
      </div>
      <div class="field-row">
        <div class="field"><label>Batch Code</label><input id="mb-code" required value="BATCH-${Math.floor(1000 + Math.random() * 9000)}" /></div>
        <div class="field"><label>Quantity</label><input id="mb-qty" type="number" step="1" min="1" required value="30" /></div>
      </div>
      <div class="field"><label>Expiry Date</label><input id="mb-exp" type="date" required value="${todayPlus60}" /></div>
      <button type="submit" class="btn btn-primary">Save Batch to SQLite</button>
    </form>`
  );
  document.getElementById("modal-batch-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiRequest("/api/inventory/batches", {
        method: "POST",
        body: JSON.stringify({
          facility_id: Number(document.getElementById("mb-fac").value),
          medicine_id: Number(document.getElementById("mb-med").value),
          batch_code: document.getElementById("mb-code").value.trim(),
          quantity: Number(document.getElementById("mb-qty").value),
          expiry_date: document.getElementById("mb-exp").value,
        }),
      });
      closeModal();
      showToast("Batch received and persisted to SQLite.");
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openDispenseModal() {
  const d = state.dashboard;
  openModal(
    "Dispense Stock (FEFO Deduction)",
    `<form id="modal-dispense-form" class="modal-form">
      <div class="field"><label>Facility</label>
        <select id="md-fac">${d.facilities.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("")}</select>
      </div>
      <div class="field"><label>Medicine</label>
        <select id="md-med">${d.medicines.map((m) => `<option value="${m.id}">${esc(m.name)}</option>`).join("")}</select>
      </div>
      <div class="field"><label>Quantity to Dispense</label><input id="md-qty" type="number" step="0.5" min="0.5" required value="2" /></div>
      <button type="submit" class="btn btn-primary">Dispense via FEFO</button>
    </form>`
  );
  document.getElementById("modal-dispense-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiRequest("/api/inventory/consume", {
        method: "POST",
        body: JSON.stringify({
          facility_id: Number(document.getElementById("md-fac").value),
          medicine_id: Number(document.getElementById("md-med").value),
          quantity: Number(document.getElementById("md-qty").value),
        }),
      });
      closeModal();
      showToast(`Dispensed ${res.dispensed_quantity} units of ${res.medicine_name}.`);
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openCustomTransferModal() {
  const d = state.dashboard;
  const usableBatches = d.expiry_batches.filter((b) => b.quantity > 0 && b.days_until_expiry > 0);
  openModal(
    "Manual Inter-Facility Transfer",
    `<form id="modal-xfer-form" class="modal-form">
      <div class="field"><label>Source Batch (Facility · Medicine · Qty)</label>
        <select id="mx-batch">
          ${usableBatches
            .map(
              (b) => `<option value="${b.batch_id}" data-fac="${b.facility_id}" data-med="${b.medicine_id}">${esc(b.facility_code)} · ${esc(b.medicine_name)} · ${esc(b.batch_code)} (${b.quantity} avail, ${b.days_until_expiry}d exp)</option>`
            )
            .join("")}
        </select>
      </div>
      <div class="field"><label>Target Facility</label>
        <select id="mx-tgt">${d.facilities.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("")}</select>
      </div>
      <div class="field"><label>Quantity</label><input id="mx-qty" type="number" step="1" min="1" required value="5" /></div>
      <div id="mx-guardrails" class="muted-note" style="background:var(--surface); padding:10px; border-radius:8px; border:1px solid var(--border);">
        Checking Shelf-Life Viability, 14-Day Donor Safety Shield &amp; Cold-Chain Guardrails...
      </div>
      <div class="field"><label>Rationale</label><input id="mx-rat" required value="Manual coordinator transfer" /></div>
      <button id="mx-submit" type="submit" class="btn btn-accent">Approve &amp; Dispatch</button>
    </form>`
  );

  async function runPreflightCheck() {
    const sel = document.getElementById("mx-batch");
    const opt = sel.options[sel.selectedIndex];
    const box = document.getElementById("mx-guardrails");
    const submitBtn = document.getElementById("mx-submit");
    if (!opt) return;
    try {
      const check = await apiRequest("/api/transfers/validate", {
        method: "POST",
        body: JSON.stringify({
          source_facility_id: Number(opt.dataset.fac),
          target_facility_id: Number(document.getElementById("mx-tgt").value),
          medicine_id: Number(opt.dataset.med),
          source_batch_id: Number(sel.value),
          quantity: Number(document.getElementById("mx-qty").value || 1),
        }),
      });
      if (!check.found && check.block_reasons?.length) {
        box.innerHTML = `<span style="color:#fca5a5;">⛔ ${esc(check.block_reasons[0])}</span>`;
        submitBtn.disabled = true;
        return;
      }
      const lines = [
        `<div><strong>Viability:</strong> ${esc(check.viability_reason)}</div>`,
        `<div><strong>Donor Shield:</strong> ${esc(check.donor_shield_reason)}</div>`,
        `<div><strong>Cold-Chain:</strong> ${esc(check.cold_chain_reason)}</div>`,
      ];
      if (!check.can_dispatch) {
        lines.push(`<div style="color:#fca5a5; margin-top:4px;"><strong>⛔ Transfer Blocked:</strong> ${esc(check.block_reasons.join(" | "))}</div>`);
        submitBtn.disabled = true;
      } else {
        submitBtn.disabled = false;
      }
      box.innerHTML = lines.join("");
    } catch (err) {
      box.textContent = err.message;
    }
  }
  ["mx-batch", "mx-tgt", "mx-qty"].forEach((id) => {
    document.getElementById(id).addEventListener("change", runPreflightCheck);
    document.getElementById(id).addEventListener("input", runPreflightCheck);
  });
  runPreflightCheck();
  document.getElementById("modal-xfer-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const sel = document.getElementById("mx-batch");
    const opt = sel.options[sel.selectedIndex];
    try {
      const res = await apiRequest("/api/transfers/approve", {
        method: "POST",
        body: JSON.stringify({
          source_facility_id: Number(opt.dataset.fac),
          target_facility_id: Number(document.getElementById("mx-tgt").value),
          medicine_id: Number(opt.dataset.med),
          source_batch_id: Number(sel.value),
          quantity: Number(document.getElementById("mx-qty").value),
          rationale: document.getElementById("mx-rat").value.trim(),
        }),
      });
      closeModal();
      showToast(`Dispatched ${res.quantity} units to ${res.target_facility_name}.`);
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

async function handleEnterApp(user) {
  state.user = user;
  state.selectedFacilityId = user.preferences?.default_facility_id
    ? String(user.preferences.default_facility_id)
    : "";
  document.getElementById("auth-screen").classList.add("hidden");
  document.getElementById("app-screen").classList.remove("hidden");
  renderUserChrome();
  await refreshDashboard();
}

function handleSignOut() {
  clearToken();
  state.user = null;
  state.dashboard = null;
  document.getElementById("app-screen").classList.add("hidden");
  document.getElementById("auth-screen").classList.remove("hidden");
}

function wireAppEvents() {
  document.getElementById("sidebar-nav").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-view]");
    if (btn) switchView(btn.dataset.view);
  });

  document.body.addEventListener("click", async (e) => {
    const gotoBtn = e.target.closest("[data-goto]");
    if (gotoBtn) {
      switchView(gotoBtn.dataset.goto);
      return;
    }

    const facCard = e.target.closest("[data-facility-card]");
    if (facCard) {
      const clicked = facCard.dataset.facilityCard;
      state.selectedFacilityId = state.selectedFacilityId === clicked ? "" : clicked;
      await refreshDashboard();
      return;
    }

    const challanBtn = e.target.closest("[data-download-challan]");
    if (challanBtn) {
      const tid = Number(challanBtn.dataset.downloadChallan);
      try {
        const res = await apiRequest(`/api/transfers/${tid}/challan`);
        const ch = res.challan;
        const text = [
          "MEDPULSE AI — DIGITAL TRANSFER CHALLAN",
          `Challan No: ${ch.challan_number || `CHLN-${ch.id}`}`,
          `Medicine: ${ch.medicine_name} (${ch.medicine_code})`,
          `Batch: ${ch.batch_code} | Exp: ${ch.expiry_date} | Qty: ${ch.quantity} ${ch.unit}`,
          `From: ${ch.source_facility_name} (${ch.source_staff})`,
          `To: ${ch.target_facility_name} (${ch.target_staff})`,
          `Approved By: ${ch.approved_by_name} (${ch.approved_by_role})`,
          `Coordinator Sign-Off: ${ch.coordinator_name || "Pending"}`,
        ].join("\n");
        const blob = new Blob([text], { type: "text/plain" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `${ch.challan_number || `challan-${tid}`}.txt`;
        a.click();
        showToast(`Downloaded ${a.download}`);
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const coordBtn = e.target.closest("[data-coord-signoff]");
    if (coordBtn) {
      const tid = Number(coordBtn.dataset.coordSignoff);
      try {
        const res = await apiRequest(`/api/transfers/${tid}/coordinator-signoff`, { method: "POST" });
        showToast(`Dual-tier sign-off recorded by ${res.coordinator_approved_by}.`);
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    if (e.target.id === "sd-apply-btn") {
      try {
        await apiRequest(`/api/medicines/${Number(document.getElementById("sd-med").value)}/delay`, {
          method: "PATCH",
          body: JSON.stringify({ supplier_delay_days: Number(document.getElementById("sd-days").value) }),
        });
        showToast("Supplier delay shift applied to ROP.");
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const toggleRouteBtn = e.target.closest("[data-toggle-route]");
    if (toggleRouteBtn) {
      const [routeId, nextState] = toggleRouteBtn.dataset.toggleRoute.split(":");
      try {
        await apiRequest(`/api/routes/${routeId}/disruption`, {
          method: "PATCH",
          body: JSON.stringify({ is_disrupted: nextState === "1", disruption_reason: "Monsoon Highway Flooding" }),
        });
        showToast(nextState === "1" ? "Route marked disrupted — rerouter active." : "Route restored.");
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const thermalBtn = e.target.closest("[data-thermal]");
    if (thermalBtn) {
      const [facId, fStatus, fTemp, aTemp, hw] = thermalBtn.dataset.thermal.split(":");
      try {
        await apiRequest(`/api/facilities/${facId}/thermal`, {
          method: "PATCH",
          body: JSON.stringify({
            fridge_status: fStatus,
            fridge_temp_c: Number(fTemp),
            ambient_temp_c: Number(aTemp),
            heatwave_alert: hw === "1",
          }),
        });
        showToast(`Updated facility thermal status to ${fStatus}.`);
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const surgeBtn = e.target.closest("[data-toggle-surge]");
    if (surgeBtn) {
      const [surgeId, nextActive] = surgeBtn.dataset.toggleSurge.split(":");
      try {
        await apiRequest(`/api/surges/${surgeId}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: nextActive === "1" }),
        });
        showToast("Outbreak surge forecast updated.");
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    const approveSwapBtn = e.target.closest("[data-approve-swap]");
    if (approveSwapBtn) {
      const idx = Number(approveSwapBtn.dataset.approveSwap);
      const sw = state.dashboard.substitutions[idx];
      if (!sw) return;
      const notes = document.getElementById(`swap-notes-${idx}`)?.value?.trim() || sw.pharmacist_signoff_notes;
      approveSwapBtn.disabled = true;
      try {
        const res = await apiRequest("/api/substitutions/approve", {
          method: "POST",
          body: JSON.stringify({
            facility_id: sw.facility_id,
            primary_medicine_id: sw.primary_medicine_id,
            substitute_medicine_id: sw.substitute_medicine_id,
            primary_quantity_equivalent: sw.recommended_primary_equivalent,
            pharmacist_notes: notes,
          }),
        });
        showToast(
          `Clinical Swap #${res.swap_id} approved: ${res.substitute_quantity_allocated} ${sw.substitute_unit} ${res.substitute_medicine_name} for ${res.primary_medicine_name}.`
        );
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
        approveSwapBtn.disabled = false;
      }
      return;
    }

    const approveRecBtn = e.target.closest("[data-approve-rec]");
    if (approveRecBtn) {
      const rec = state.dashboard.transfer_recommendations[Number(approveRecBtn.dataset.approveRec)];
      if (!rec) return;
      approveRecBtn.disabled = true;
      try {
        const res = await apiRequest("/api/transfers/approve", {
          method: "POST",
          body: JSON.stringify({
            source_facility_id: rec.source_facility_id,
            target_facility_id: rec.target_facility_id,
            medicine_id: rec.medicine_id,
            source_batch_id: rec.source_batch_id,
            quantity: rec.recommended_quantity,
            rationale: rec.rationale,
          }),
        });
        showToast(
          `Dispatched ${res.quantity} ${rec.unit} of ${res.medicine_name} to ${res.target_facility_name} (Approved by ${res.approved_by})`
        );
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
        approveRecBtn.disabled = false;
      }
      return;
    }

    const approvePoBtn = e.target.closest("[data-approve-po]");
    if (approvePoBtn) {
      const p = state.dashboard.procurement_plan[Number(approvePoBtn.dataset.approvePo)];
      if (!p) return;
      approvePoBtn.disabled = true;
      try {
        const res = await apiRequest("/api/procurement/order", {
          method: "POST",
          body: JSON.stringify({
            facility_id: p.facility_id,
            medicine_id: p.medicine_id,
            quantity: p.recommended_order_qty,
            rationale: `ROP replenishment: ${p.current_stock} <= ${p.reorder_point}`,
          }),
        });
        showToast(`PO #${res.order_id} approved for ${res.quantity} units at ${res.facility_name}.`);
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
        approvePoBtn.disabled = false;
      }
      return;
    }

    const receivePoBtn = e.target.closest("[data-receive-po]");
    if (receivePoBtn) {
      const orderId = Number(receivePoBtn.dataset.receivePo);
      receivePoBtn.disabled = true;
      try {
        const res = await apiRequest(`/api/procurement/${orderId}/receive`, { method: "POST" });
        showToast(`PO #${res.order_id} received into batch ${res.batch_code}.`);
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
        receivePoBtn.disabled = false;
      }
      return;
    }

    const aiActionBtn = e.target.closest("[data-ai-action]");
    if (aiActionBtn) {
      const kind = aiActionBtn.dataset.aiAction;
      const payload = JSON.parse(aiActionBtn.dataset.payload);
      aiActionBtn.disabled = true;
      try {
        if (kind === "TRANSFER") {
          const res = await apiRequest("/api/transfers/approve", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast(`AI Transfer Dispatched: ${res.quantity} units of ${res.medicine_name} -> ${res.target_facility_name}`);
        } else if (kind === "PROCURE") {
          const res = await apiRequest("/api/procurement/order", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast(`AI Purchase Order #${res.order_id} approved for ${res.facility_name}.`);
        }
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
        aiActionBtn.disabled = false;
      }
      return;
    }

    const editRateBtn = e.target.closest("[data-edit-rate]");
    if (editRateBtn) {
      const [facId, medId, currRate] = editRateBtn.dataset.editRate.split(":");
      openModal(
        "Update Daily Consumption Rate",
        `<form id="modal-rate-form" class="modal-form">
          <div class="field"><label>New Daily Consumption Rate (units/day)</label>
            <input id="mr-val" type="number" step="0.05" min="0" required value="${currRate}" />
          </div>
          <button type="submit" class="btn btn-primary">Save Rate &amp; Recalculate</button>
        </form>`
      );
      document.getElementById("modal-rate-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        try {
          await apiRequest("/api/inventory/consumption-rate", {
            method: "PATCH",
            body: JSON.stringify({
              facility_id: Number(facId),
              medicine_id: Number(medId),
              daily_consumption_rate: Number(document.getElementById("mr-val").value),
            }),
          });
          closeModal();
          showToast("Consumption rate updated in SQLite.");
          await refreshDashboard();
        } catch (err) {
          showToast(err.message, true);
        }
      });
    }
  });

  document.getElementById("facility-filter").addEventListener("change", async (e) => {
    state.selectedFacilityId = e.target.value;
    await refreshDashboard();
  });

  document.getElementById("stockout-search").addEventListener(
    "input",
    debounce((e) => {
      state.stockoutSearch = e.target.value;
      renderStockoutsTable();
    }, 150)
  );

  document.addEventListener("keydown", (e) => {
    const overlay = document.getElementById("modal-overlay");
    if (!overlay.classList.contains("hidden")) {
      if (e.key === "Escape") {
        closeModal();
        return;
      }
      if (e.key === "Tab") {
        const focusables = Array.from(
          overlay.querySelectorAll("button, input, select, textarea, [href], [tabindex]:not([tabindex='-1'])")
        ).filter((el) => !el.disabled && el.offsetParent !== null);
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
      return;
    }

    if ((e.key === "Enter" || e.key === " ") && e.target.closest("[data-facility-card]")) {
      e.preventDefault();
      e.target.closest("[data-facility-card]").click();
    }
  });

  document.getElementById("stockout-severity-filter").addEventListener("change", (e) => {
    state.stockoutSeverity = e.target.value;
    renderStockoutsTable();
  });

  document.getElementById("stockout-ven-filter").addEventListener("change", (e) => {
    state.stockoutVen = e.target.value;
    renderStockoutsTable();
  });

  document.getElementById("refresh-btn").addEventListener("click", refreshDashboard);
  document.getElementById("logout-btn").addEventListener("click", handleSignOut);
  document.getElementById("open-batch-btn").addEventListener("click", openReceiveBatchModal);
  document.getElementById("open-dispense-btn").addEventListener("click", openDispenseModal);
  document.getElementById("open-custom-transfer-btn").addEventListener("click", openCustomTransferModal);
  document.getElementById("open-admission-btn").addEventListener("click", () => {
    const d = state.dashboard;
    openModal(
      "Schedule Surgery / Ward Admission",
      `<form id="modal-adm-form" class="modal-form">
        <div class="field"><label>Facility</label><select id="ma-fac">${d.facilities.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("")}</select></div>
        <div class="field"><label>Medicine</label><select id="ma-med">${d.medicines.map((m) => `<option value="${m.id}">${esc(m.name)}</option>`).join("")}</select></div>
        <div class="field-row">
          <div class="field"><label>Event Type</label><select id="ma-type"><option value="SURGERY">SURGERY</option><option value="MATERNITY">MATERNITY</option><option value="CHRONIC_CYCLE">CHRONIC_CYCLE</option></select></div>
          <div class="field"><label>Patients</label><input id="ma-pts" type="number" min="1" required value="10" /></div>
        </div>
        <div class="field-row">
          <div class="field"><label>Extra Units / Patient</label><input id="ma-units" type="number" step="0.5" min="0.5" required value="2" /></div>
          <div class="field"><label>Days Ahead</label><input id="ma-days" type="number" min="1" required value="4" /></div>
        </div>
        <button type="submit" class="btn btn-primary">Save Scheduled Demand</button>
      </form>`
    );
    document.getElementById("modal-adm-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      try {
        await apiRequest("/api/admissions", {
          method: "POST",
          body: JSON.stringify({
            facility_id: Number(document.getElementById("ma-fac").value),
            medicine_id: Number(document.getElementById("ma-med").value),
            event_type: document.getElementById("ma-type").value,
            patient_count: Number(document.getElementById("ma-pts").value),
            extra_units_per_patient: Number(document.getElementById("ma-units").value),
            scheduled_days_ahead: Number(document.getElementById("ma-days").value),
          }),
        });
        closeModal();
        showToast("Scheduled clinical demand added.");
        await refreshDashboard();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
  document.getElementById("modal-close-btn").addEventListener("click", closeModal);

  document.getElementById("preferences-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const updated = await apiRequest("/api/auth/preferences", {
        method: "PATCH",
        body: JSON.stringify({
          critical_days: Number(document.getElementById("pref-critical-days").value),
          warning_days: Number(document.getElementById("pref-warning-days").value),
          expiry_window_days: Number(document.getElementById("pref-expiry-window").value),
          compact_view: document.getElementById("pref-compact-view").checked,
        }),
      });
      state.user = updated;
      renderUserChrome();
      await refreshDashboard();
      showToast("User preferences saved to SQLite.");
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

async function bootstrap() {
  initAuthHandlers(handleEnterApp);
  wireAppEvents();
  await loadAuthMetadata();
  const existingUser = await restoreSession();
  if (existingUser) {
    await handleEnterApp(existingUser);
  }
}

bootstrap();
