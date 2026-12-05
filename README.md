# MedPulse AI — Last-Mile Medicine Supply Intelligence Platform

**MedPulse AI** is an AI-powered, SQLite-backed Last-Mile Medicine Supply Intelligence Platform built with **FastAPI**, **SQLite**, and a modern zero-build **HTML5/CSS/ES-Module** dashboard for Bengaluru's public hospital network.

---

## 1. Problem Alignment & Core Pillars
1. **Predictive Stockout Prevention**: Live `Days to Stockout` telemetry across 4 Bengaluru hospitals and 13 essential clinical medicines.
2. **FEFO Expiry Elimination**: Sequential First-Expired-First-Out batch simulation calculating exact `at_risk_expiry_units` and financial waste exposure.
3. **Smart Inter-Hospital Redistribution**: Atomic SQLite transfers with shelf-life viability, 14-day donor safety shields, cold-chain thermal guardrails, and 1-van milk-run bundling.
4. **Transfer-Aware Procurement Planning**: Dynamic Reorder Points (ROP) adjusted for supplier lead times, delays, and incoming/outgoing transfers.
5. **Causal AI Decision Intelligence**: Plain-English **WHY / WHICH / HOW** explainers grounded 100% in live SQLite metrics.

---

## 2. Complete 20-Feature Architecture & Formulas

### Batch 1 — Core Intelligence & Auth (Features 1–5)
1. **Predictive Stockout Intelligence**: `Days to Stockout = Usable Batch Stock / Effective Daily Consumption Rate` (`CRITICAL <= 7d`, `WARNING <= 14d`).
2. **FEFO Expiry Intelligence**: Sorts active batches by `expiry_date ASC` and simulates sequential local consumption (`days_until_expiry * daily_rate`) to compute `at_risk_expiry_units`.
3. **Smart Resource Redistribution**: Matches near-expiry/surplus batches to deficit hospitals with atomic `POST /api/transfers/approve` execution and immutable `audit_logs`.
4. **Intelligent Procurement Planning**: `ROP = (Daily Rate × (Lead Time + Supplier Delay)) + Safety Stock`; deducts net incoming transfers and open POs to prevent over-ordering.
5. **AI Decision Intelligence**: Plain-English **WHY / WHICH / HOW** causal cards with 1-click execution.

### Batch 2 — Clinical & Logistics Guardrails (Features 6–10)
6. **Shelf-Life vs. Travel-Time Viability**: `usable_units = min(transfer_qty, (days_to_expiry - transit_days) * receiver_daily_rate)`; blocks in-transit expiry and warns on partial waste.
7. **Donor Safety Shield**: Enforces a minimum **14-day** local safety buffer at every donor hospital.
8. **Safe Medicine Swap (Therapeutic Substitution)**: Recommends INN/dose-split substitutes (e.g., `Two 250 mg tablets = one 500 mg tablet`) when `< 5d` stockouts have no valid transfer, with pharmacist sign-off persistence.
9. **VEN Clinical Priority Ranking**: Ranks alerts, transfers, procurement, and AI insights by **Vital (`V`) → Essential (`E`) → Non-Essential (`N`)** first.
10. **Fridge-Safe Delivery & Thermal Guardrail**: Verifies `2°C–8°C` cold-chain transport capability and `transit_hours <= insulated_box_holdover_hours` for `Insulin Glargine` and `Oxytocin`.

### Batch 3 — Dynamic Forecasting & Routing (Features 11–15)
11. **Broken-Fridge & Heatwave Spoilage Early Warning**: Tracks facility fridge temperature/status and ambient heatwaves to flag at-risk `2°C–8°C` stock.
12. **One-Van Multi-Stop Delivery (Milk-Run Optimizer)**: Bundles `>= 2` outbound transfers from one donor into a single tour, computing distance & `₹28/km` cost savings.
13. **Disease Outbreak & Seasonal Surge Forecaster**: Dynamic multipliers (`Dengue Spike`, `Respiratory Surge`, `Monsoon Sepsis`) scaling daily burn rates.
14. **Flood & Roadblock Rerouter**: Automatically reroutes disrupted corridors via 2-hop alternate hospitals.
15. **Upcoming Surgery & Ward Admission Planner**: Factors scheduled surgeries, maternity admissions, and chronic cycles into short-term demand.

### Batch 4 — Governance & Crisis Sandbox (Features 16–20)
16. **Crash-Cart & Emergency Reserve Lock**: Protects vital emergency reserves from outbound transfers.
17. **Bad-Batch Quarantine & Recall Block**: Excludes quarantined batches from stockout runway and blocks dispatch.
18. **Supplier Delay Shift & Diversion Anomaly Detection**: Shifts ROP lead times and flags abnormal burn-rate spikes (`>= 1.8x` peer average).
19. **Dual-Tier Coordinator Sign-Off & Digital Transfer Challan**: Generates `CHLN-YYYY-XXXX` challans with Regional Coordinator sign-off.
20. **Counterfactual "What-If" Crisis Sandbox**: Compares **With MedPulse AI** vs **Without MedPulse AI** (stockout days protected, expiry & transport savings in ₹).

---

## 3. Project Structure
```text
Heath-Care/
├── backend/
│   ├── main.py                 # FastAPI app, lifespan seeding, static SPA serving
│   ├── config.py               # Settings & default user preferences
│   ├── database.py             # SQLite schema, migrations, audit helper
│   ├── seed.py                 # Idempotent Bengaluru hospital & clinical seed data
│   ├── security.py             # Salted scrypt hashing & HS256 JWT tokens
│   ├── schemas.py              # Pydantic request/response models
│   ├── services/               # auth_service.py, intelligence.py, redistribution.py
│   └── routers/                # auth.py, inventory.py, intelligence.py, transfers.py, operations.py, audit.py
├── frontend/                   # index.html, css/styles.css, js/{api,auth,charts,app}.js
├── tests/                      # test_auth.py, test_intelligence.py, test_redistribution.py, test_e2e_api.py, test_batch2_features.py, test_batch3_features.py, test_batch4_governance.py
├── requirements.txt
└── .gitignore
```

---

## 4. Live Deployment & One-Command Quickstart
- **Live Deployment**: https://medpulse-ai-psg4.onrender.com/
- **API Docs**: https://medpulse-ai-psg4.onrender.com/docs

```powershell
pip install -r requirements.txt
uvicorn backend.main:app --reload
```
Open **http://127.0.0.1:8000** and click **⚡ One-Click Demo Login** (logs in immediately as **Dr. Ananya Deshmukh**, Regional Coordinator), or sign in with password `MedPulse@2026`:
- `ananya.deshmukh@medpulse.in` — Bowring & Lady Curzon Hospital (Regional Coordinator)
- `ramesh.kulkarni@medpulse.in` — Victoria Hospital, Bengaluru (Pharmacist)
- `kavitha.nair@medpulse.in` — K.C. General Hospital, Malleswaram (Pharmacist)
- `karthik.s@medpulse.in` — Jayanagar General Hospital (Supply Officer)

Interactive API documentation is available at **http://127.0.0.1:8000/docs**.

## 5. Running Tests
```powershell
pytest -v
```
