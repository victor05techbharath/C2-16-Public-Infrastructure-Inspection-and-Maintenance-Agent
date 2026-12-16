# MongoDB Architecture & Migration Plan — C2-16 (Finalised Pre-Implementation Spec)

**Confirmed Stack:** React (Frontend) · Python + Flask (Backend API) · **MongoDB** (Database) · **PyMongo** (Driver) · Pytest (Testing)  
**Scope:** Finalised technical architecture, data conventions, explicit failure-event model, dataset migration validation rules, and transaction boundaries prior to application implementation. No application code, SQLite files, or CSV files are modified in this phase.

---

## 1. Architectural Corrections & Core Data Modelling Principles

1. **Corrected Partial Unique Index on `work_orders` (No `$ne` Operator):**
   - MongoDB partial indexes do **not** support `$ne` in `partialFilterExpression` (supported expressions are equality `{field: value}`, `$exists`, `$gt`/`$gte`/`$lt`/`$lte`, `$type`, and `$and`).
   - Instead of `{"status": {"$ne": "closed"}, "work_order_type": {"$ne": "make_safe"}}`, `work_orders` uses an explicit boolean field **`is_active_standard_order`** (`bool`), indexed as:
     ```text
     Index: { "asset_id": 1 }
     Options: unique=True, partialFilterExpression={"is_active_standard_order": True}
     ```
   - **Lifecycle of `is_active_standard_order`:**
     - Set to **`True`** when creating or keeping open any **standard** work order (`work_order_type` in `["preventive_maintenance", "inspection", "complaint_check", "repair", "detailed_inspection", "replacement_assessment"]` and `status != "closed"`).
     - Set to **`False`** immediately when `status` transitions to `"closed"`, **and always `False`** for `work_order_type == "make_safe"`.
     - **Make-Safe Coexistence Confirmed:** Because `make_safe` tasks always have `is_active_standard_order: False`, they are excluded from the partial unique index and **can coexist concurrently** with an ordinary active work order (`is_active_standard_order: True`) on the same asset—fulfilling the mandatory Safety Exception even when an asset already has an open repair, inspection, or recurring-asset replacement work order.
2. **Application-Enforced Referential Integrity:** MongoDB enforces no foreign-key constraints. Relationships store canonical string business keys (`asset_id`, `user_id`, `complaint_id`, etc.) validated in the service layer and coordinated across multi-document ACID transactions.
3. **Bounded Documents vs. Top-Level Collections:** Unbounded histories (`inspections`, `complaints`, `work_orders`, `risk_assessments`, `maintenance_history`, `asset_events`, `attachments`, `audit_logs`) are top-level collections. `assets` embeds only bounded read snapshots (`latest_risk`, `active_standard_order`, `open_make_safe_count`).
4. **Atomic Business ID Counters:** Human-readable IDs (`USR-0001`, `CMP-000001`, `WO-00001`, `INSP-00001`, `FAIL-00001`) are generated via an atomic `counters` collection using `find_one_and_update(..., {"$inc": {"seq": 1}}, upsert=True)` alongside MongoDB `_id: ObjectId`.

---

## 2. Finalised Data Conventions

### 2.1 Condition Rating Convention *(Pending Team Confirmation)*
- **Recommended PoC Standard:** **`1 = best` (no visible defect / operating normally) to `5 = worst` (unsafe / critical failure)**, matching `C2_16_Synthetic_Dataset.zip` (`README.txt`, `inspections.csv`, and `risk_scores.csv` where `INSP-00003` `"No visible defect"` has `condition_rating = 1` and `INSP-00001` `"Major defect; repair required"` has `condition_rating = 4`).
- **Observed Codebase Conflict:** The SQLite prototype (`ward/risk.py:27`, `ward/agent.py:151`, `frontend/src/staff.jsx:171`) uses `1 = Unsafe .. 5 = Good`.
- **Policy:** Never silently invert or alter the meaning of existing dataset values during migration. Keep raw dataset semantics explicit (`condition_rating_scale: "1_best_to_5_worst"`), and align `ward/risk.py`, `ward/agent.py`, and React UI selectors upon team confirmation before seeding live MongoDB data.

### 2.2 Canonical Asset Types (8 Supported, 3 Deep PoC)
| Canonical `asset_type` | PoC Deep Focus | Prototype Label (`ward/risk.py`) | Dataset Label (`assets.csv`) | Default Skill |
|---|---:|---|---|---|
| `streetlight` | **Yes** | `Streetlight` | `streetlight` | `electrical` |
| `water_pump` | **Yes** | `Water pump` | `water_pump` | `mechanical` |
| `drainage` | **Yes** | `Drain` | `drainage` | `civil` |
| `road` | No | `Road segment` | `road` | `civil` |
| `public_toilet` | No | `Public toilet` | `public_toilet` | `sanitation` |
| `cctv` | No | `CCTV camera` | `cctv` (note: `"CCTV"` in `assets.csv` normalized to lowercase) | `electrical` |
| `park_equipment` | No | `Park equipment` | `park_equipment` | `civil` |
| `fire_safety` | No | `Fire extinguisher` | `fire_safety` | `fire_safety` |

### 2.3 Canonical User Roles & Unresolved Role Mappings
- **Target Canonical Roles:** `"super_admin"`, `"admin"`, `"employee"`, `"technician"`, `"citizen"`.
- **Explicit Mappings & Unresolved Items (Do Not Invent Decisions):**
  - Prototype `"public"` (`ward/schema.sql`) → canonical `"citizen"`.
  - Dataset `users.csv` has `"inspector"` and `"supervisor"` instead of `"employee"`:
    - **Unresolved Mapping:** Whether `"inspector"` and `"supervisor"` both map to canonical `"employee"` (with an optional `job_title` attribute) or whether `"inspector"` maps to `"technician"` (for field inspection execution) requires mentor/team confirmation. During migration, preserve `source_role` alongside mapped `role`.
  - **Unresolved Hierarchy:** Whether `"super_admin"` and `"admin"` share permissions or split configuration/admin-creation rights requires mentor confirmation.

### 2.4 Canonical Status Enums
- **Asset `status`:** `"active" | "under_maintenance" | "inactive" | "retired"`
- **Complaint `status`:** `"pending_asset_match" | "open" | "duplicate" | "in_progress" | "under_review" | "resolved"`
- **Inspection `inspection_status`:** `"completed" | "follow_up_required"`
- **Work Order `status`:** `"queued" | "assigned" | "in_progress" | "partial_blocked" | "review" | "closed"`
- **Work Order `work_order_type`:** `"preventive_maintenance" | "inspection" | "complaint_check" | "repair" | "make_safe" | "detailed_inspection" | "replacement_assessment"`

### 2.5 Timestamp & GeoJSON Coordinate Conventions
- **Timestamps:** All operational timestamps stored as UTC BSON `date` (`datetime` with `tzinfo=timezone.utc`); serialized in REST JSON as ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`). Naive date-only CSV fields (`installed_on`, `inspection_date`, `due_date`) are parsed as `00:00:00Z` UTC BSON `date`.
- **GeoJSON (WGS84 / EPSG:4326):** All point coordinates stored as `{"type": "Point", "coordinates": [longitude, latitude]}` (**longitude first, latitude second**), validated `longitude in [-180, 180]`, `latitude in [-90, 90]`, and indexed with `2dsphere`. Geofence boundaries on `areas` use GeoJSON `Polygon` / `MultiPolygon`.

### 2.6 Deterministic Risk Engine, Recurrence Rules & Exceptions
- **7 Factors & Exact Weights (Each Normalized `[0.0 .. 1.0]` before Weighting, Total = `100`):**
  1. `inspection_findings`: **25**
  2. `previous_failures`: **20**
  3. `citizen_complaints`: **15**
  4. `usage_criticality`: **15**
  5. `asset_age`: **10**
  6. `maintenance_history`: **10**
  7. `location_risk`: **5**
- **4 Risk Bands:** `Low` (`0–24`), `Medium` (`25–49`), `High` (`50–74`), `Critical` (`75–100`).
- **Recurring-Failure Rules (Deterministic; LLM Cannot Override):**
  - **Rule A:** `>= 3` **confirmed failures** within the last 6 months (183 days), since latest `replaced_on`.
  - **OR Rule B:** `>= 2` **complaints** `+` `>= 1` **confirmed failure** within the last 30 days, since latest `replaced_on`.
- **Safety Exception:** Any immediate hazard (`safety_hazard == True`) **always** generates a `make_safe` work order (`is_active_standard_order: False`) immediately, even when the asset is already flagged as recurring or has an active standard work order.
- **Criticality Floor:** `fire_safety` and `water_pump` assets **never drop below `Medium` (`risk_score >= 25`)** while any confirmed failure or safety hazard remains open.

---

## 3. Explicit Confirmed Failure-Event Design

### 3.1 Clear Distinction Between Event Classes
1. **Confirmed Failures (`maintenance_history` with `record_type = "confirmed_failure"`):** Verified breakdown or loss-of-function events that directly drive `previous_failures` risk scoring and Recurring-Failure Rules A & B.
2. **Citizen Complaints (`complaints`):** Unverified/triaged public reports (`duplicate_of_complaint_id` links merged duplicates). Complaints contribute to `citizen_complaints` (weight 15) and Rule B (`>= 2 complaints + >= 1 confirmed failure in 30d`), **not** Rule A failure counts.
3. **Inspections (`inspections`):** Scheduled or ad-hoc condition evaluations producing `condition_rating` and `structured_findings` (weight 25). An inspection defect may trigger a repair WO or, if confirmed as an asset failure by staff, explicitly log a separate failure record.
4. **Repair Work Orders (`work_orders` with `work_order_type = "repair"`):** Maintenance execution tasks. A repair work order does **not** automatically equal a new confirmed failure (multiple repairs or preventive repairs may exist for one failure or inspection finding).

### 3.2 Prohibition on Manufacturing Failures
- `risk_scores.csv` contains synthetic `recurring_failure_flag` values (120/150 `True`), and `asset_history.csv` contains 2,072 rows consisting exclusively of `inspection` (652), `complaint` (900), and `work_order` (520) — **zero explicit failure events**.
- **Strict Migration Rule:** Do **not** manufacture `confirmed_failure` documents from `risk_scores.csv.recurring_failure_flag` or from `work_orders.csv` `repair` rows.
- For PoC testing of Rule A and Rule B, provide a **separate, explicitly tagged recurrence-scenario fixture** (e.g., `seed_recurrence_scenarios`) that inserts real `confirmed_failure` documents for designated demo assets (with `source_type: "seeded_test_scenario"`) so recurrence evaluation is 100% deterministic, auditable, and reproducible.

### 3.3 Explicit Failure Record Schema (`maintenance_history` where `record_type == "confirmed_failure"`)
Required fields for every confirmed failure record:
- `failure_id` (`string`, unique business key e.g. `"FAIL-00001"` alongside `maintenance_id`)
- `asset_id` (`string` ref → `assets`), `area_id` (`string` ref → `areas`)
- `occurred_at` (`date`), `reported_at` (`date`)
- `reported_by` (`string` ref → `users`), `confirmed_by` (`string` ref → `users`)
- `source_type` (`string`: `"field_report" | "inspection_escalation" | "work_order_discovery" | "seeded_test_scenario"`)
- `source_ref_id` (`string | null` — optional link to `inspection_id`, `complaint_id`, or `work_order_id`)
- `failure_category` (`string`, e.g., `"power_loss"`, `"motor_burnout"`, `"pipe_blockage"`, `"structural_damage"`)
- `severity` (`string`: `"minor" | "major" | "critical"`)
- `safety_hazard` (`bool`)
- `description` (`string`)
- `counts_toward_recurrence` (`bool` — default `True`; becomes `False` or excluded by timestamp check `occurred_at > assets.replaced_on` after full asset replacement)
- `failure_status` (`string`: `"open" | "resolved"` — used by the **Criticality Floor** check for `fire_safety` & `water_pump`)
- `resolved_by_work_order_id` (`string | null`), `resolved_at` (`date | null`)

---

## 4. Proposed Collections & Indexes Summary

Full field-level BSON schemas, enums, validation rules, and lifecycle state machines are documented in [MONGODB_DATA_DICTIONARY.md](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/docs/MONGODB_DATA_DICTIONARY.md).

| # | Collection | Primary Key / Unique Business IDs | Key Indexes |
|---:|---|---|---|
| 1 | `users` | `_id`, `user_id`, `username` | Unique(`user_id`, `username`); Compound(`role, status, assigned_area_ids`), (`role, skills, availability_status, active_order_count`), (`supervisor_id`) |
| 2 | `areas` | `_id`, `area_id`, `ward_code` | Unique(`area_id`, `ward_code`); `2dsphere`(`boundary`, `center`); Multikey(`supervisor_ids`, `technician_ids`) |
| 3 | `assets` | `_id`, `asset_id` | Unique(`asset_id`); `2dsphere`(`location`); Compound(`area_id, latest_risk.score desc`), (`asset_type, status, latest_risk.band`), (`next_inspection_due, status`) |
| 4 | `inspections` | `_id`, `inspection_id` | Unique(`inspection_id`); Compound(`asset_id, inspection_date desc`), (`area_id, inspection_date desc`), (`inspector_id, inspection_date desc`) |
| 5 | `complaints` | `_id`, `complaint_id` | Unique(`complaint_id`); `2dsphere` sparse(`location`); Compound(`citizen_id, reported_at desc`), (`asset_id, status, reported_at desc`), (`area_id, match_review_required, status`), (`duplicate_of_complaint_id`) |
| 6 | `work_orders` | `_id`, `work_order_id` | Unique(`work_order_id`); **Partial Unique**(`asset_id`, `partialFilterExpression: {"is_active_standard_order": True}`); Compound(`assignee_id, status, due_date`), (`area_id, status, priority`), (`status, escalated desc, due_date`) |
| 7 | `risk_assessments` | `_id`, `risk_score_id` | Unique(`risk_score_id`); Compound(`asset_id, calculated_at desc`), (`risk_band, calculated_at desc`) |
| 8 | `maintenance_history` | `_id`, `maintenance_id`, sparse `failure_id` | Unique(`maintenance_id`), Unique sparse(`failure_id`); Compound(`asset_id, record_type, occurred_at desc`), (`asset_id, failure_status`) |
| 9 | `asset_events` | `_id`, `history_id` | Unique(`history_id`); Compound(`asset_id, timestamp desc`), (`event_type, timestamp desc`), (`area_id, timestamp desc`) |
| 10 | `attachments` | `_id`, `attachment_id`, `storage_key` | Unique(`attachment_id`, `storage_key`); Compound(`entity_type, entity_id`), (`asset_id, uploaded_at desc`) |
| 11 | `audit_logs` | `_id`, `audit_id` | Unique(`audit_id`); Compound(`timestamp desc`), (`target_type, target_id, timestamp desc`), (`actor_id, timestamp desc`), (`action, timestamp desc`) |
| — | `risk_policies`, `agent_logs`, `counters` | `policy_id`, `_id`, `_id` (seq name) | Supporting configuration, AI diagnostic logging, and atomic sequence generation |

---

## 5. Dataset Migration Rules & Validation Gates (All 8 CSVs)

### 5.1 Source-to-Target CSV Mapping
| Source CSV (Rows) | Target MongoDB Collection(s) | Deterministic Mapping Rules |
|---|---|---|
| `users.csv` (53) | `users`, `areas` | Import `user_id`, `full_name`, split `skills` CSV into lowercase `array<string>`, map `availability_status`, extract distinct `Ward 1..Ward 15` into `areas`. Preserve `source_role` (`inspector`/`supervisor`/`technician`/`citizen`/`admin`); apply role mapping confirmed by team/mentor. |
| `assets.csv` (150) | `assets` | Normalize `asset_type` (e.g., `"CCTV"` → `"cctv"`), set `poc_deep_focus = asset_type in {"streetlight","water_pump","drainage"}`, build GeoJSON `Point [longitude, latitude]`, link `area_id` from `ward`, parse `installed_on`, store `condition_rating` without inverting scale (`1=best..5=worst` preserved). |
| `inspections.csv` (652) | `inspections` | Parse `inspection_date` & `next_inspection_due` to UTC `date`, preserve `condition_rating` (`1..5`), map `findings` → `raw_notes`, wrap `structured_findings` string into validated subdocument `{ "category": <value> }`. |
| `complaints.csv` (900) | `complaints` | Build GeoJSON `Point [longitude, latitude]`, parse `reported_at` to UTC `date`, convert `safety_hazard` to `bool`, preserve `matching_confidence`, `duplicate_of_complaint_id`, and compute `canonical_complaint_id`. |
| `work_orders.csv` (520) | `work_orders` | Map statuses: `open` → `queued` (or `assigned` if `assignee_id` present), `assigned` → `assigned`, `in_progress` → `in_progress`, `overdue` → `assigned` (with `is_overdue: True`), `completed` → `review`, `verified` → `closed`. Set `is_active_standard_order` carefully (see validation 5.2.8). |
| `risk_scores.csv` (150) | `risk_assessments`, `assets.latest_risk` | Store historical baseline snapshot (`snapshot_source: "synthetic_csv"`) with all 7 `*_norm` fields, `risk_score`, `risk_band`, `explanation`; keep `imported_recurring_flag` distinct from live engine recalculation. |
| `asset_history.csv` (2,072) | `asset_events` | Map `inspection` (652), `complaint` (900), `work_order` (520) directly to `asset_events`. Do **not** fabricate `confirmed_failure` events from this file. |
| `audit_log.csv` (300) | `audit_logs` | Import `audit_id`, `actor_id`, `action`, `target_id`, `timestamp` (UTC `date`), `reason`; infer `target_type` from `target_id` prefix (`WO-`, `CMP-`, `AS-`, etc.). |

### 5.2 Mandatory Pre-Commit & Post-Import Validations (With Observed CSV Baseline)

Every migration run must execute and emit a structured validation report covering these 8 checks (baseline metrics below were measured directly on `C2_16_Synthetic_Dataset.zip`):

1. **Foreign References:** Verify 100% referential existence across `asset_id`, `citizen_id`, `inspector_id`, `assignee_id`, `verified_by`, `actor_id`, `source_complaint_id`, and `duplicate_of_complaint_id`. *(Observed baseline: **0 missing references** across all 8 CSVs.)* Abort import if any hard reference is missing.
2. **Complaint / Work-Order Chronology:** Verify `resolved_at >= created_at` (`0` violations observed) and check `work_orders.created_at >= source_complaint.reported_at`. *(Observed baseline: **268 of 518** complaint-linked WOs have `created_at < source_complaint.reported_at`.)* **Rule:** Do not rewrite historical timestamps; attach `migration_warnings: ["wo_created_before_source_complaint"]` and log a summary entry in `audit_logs`.
3. **Canonical Duplicate Complaint Relationships:** Walk `duplicate_of_complaint_id` pointers to resolve `canonical_complaint_id` (root non-duplicate complaint), reject cycles or cross-asset duplicates (`0` asset mismatches observed), and flatten multi-hop chains (`1` multi-hop chain observed). Also check duplicate chronology *(28 of 55 duplicates have `reported_at < parent.reported_at`)* and flag in `migration_warnings`.
4. **Risk-Score Recalculation:** Verify the 7-factor weighted sum (`round(25*f1 + 20*f2 + 15*f3 + 15*f4 + 10*f5 + 10*f6 + 5*f7)`) against `risk_scores.csv` (`0` formula mismatches `>1 pt` observed across 150 rows), and store a post-import recalculation audit comparing CSV snapshot vs. live Risk Engine output (deltas expected while explicit `confirmed_failure` records are absent).
5. **Recurrence-Rule Calculations:** Independently compute Rule A (`>=3` confirmed failures in 6 months) and Rule B (`>=2` complaints + `>=1` confirmed failure in 30 days) from `maintenance_history` (`record_type == "confirmed_failure"`) and `complaints`. Never copy `risk_scores.csv.recurring_failure_flag` (120/150 `True`) as live confirmed-failure state.
6. **Supervisor Approval Validation:** Verify `High` and `Critical` work orders enforce `verification.supervisor_approval_required == True`, and any non-empty `verified_by` belongs to a supervisor/employee/admin role. *(Observed baseline: 183 `High` + 97 `Critical` all `True`; 155 `Medium` + 85 `Low` all `False`; all 98 `verified_by` IDs have role `supervisor`.)*
7. **Geographic Assignment Validation:** Cross-check `work_orders.assignee_id` ward against `assets.ward` and `complaints.ward` against `assets.ward`. *(Observed baseline: `0` complaint-to-asset ward mismatches, **499 of 520** WO assignee-to-asset ward mismatches.)* **Rule:** Preserve raw `assignee_id` during historical CSV import and record `geo_assignment_mismatch: True` + audit report warning; enforce strict area/geofence/radius rules on all **new** assignments created by the application.
8. **Work-Order Lifecycle & Partial Index Validation:** Enforce at most **one** `is_active_standard_order: True` per `asset_id`. *(Observed baseline: **97 assets** have >1 open WO and **117 assets** have >1 non-verified WO in `work_orders.csv`.)* **Rule:** During CSV import, group non-`make_safe`, non-`closed` orders per `asset_id`, set `is_active_standard_order: True` **only on the single newest active standard order** (by `created_at` / `work_order_id`), set `is_active_standard_order: False` + `legacy_superseded_open: True` on older synthetic open rows, and populate `assets.active_standard_order` from that single active document.

---

## 6. Multi-Document Transaction Boundaries & Implementation Sequence

### Transaction Boundaries (`client.start_session()` / `session.start_transaction()`)
1. **Complaint Intake / Duplicate Link / Auto-Dispatch:** `complaints` + `attachments` + `risk_assessments` + `assets` (`latest_risk`, `active_standard_order`) + `work_orders` (`is_active_standard_order` guard) + `asset_events` + `audit_logs`.
2. **Work-Order Assignment & Override:** `work_orders` + `users` (`active_order_count` delta on old/new technician) + `asset_events` + `audit_logs`.
3. **Work-Order Verification, Closure & Replacement:** `work_orders` (`status="closed"`, `is_active_standard_order=False`) + `complaints` (resolve linked open complaints) + `users` (decrement `active_order_count`) + `assets` (`active_standard_order=None`, `condition_rating`, `replaced_on`, `latest_risk`) + `maintenance_history` + `risk_assessments` + `asset_events` + `audit_logs`.
4. **Confirmed Failure & Safety Exception:** `maintenance_history` (`record_type="confirmed_failure"`) + `risk_assessments` + `assets` (criticality floor & `latest_risk`) + `work_orders` (coexisting `make_safe` if `safety_hazard=True`, or recurring `replacement_assessment`) + `asset_events` + `audit_logs`.
5. **Uncertain Complaint Manual Linking:** `complaints` (`asset_id`, `match_review_required=False`, duplicate check) + `work_orders` + `assets` + `audit_logs`.

### Implementation Sequence (After Mentor/Team Sign-Off)
1. Confirm unresolved decisions (Section 5 of [MONGODB_DATA_DICTIONARY.md](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/docs/MONGODB_DATA_DICTIONARY.md)).
2. Extract `ward-asset-sentinel/` into active workspace and update pure `ward/risk.py` (SDD weights, bands, Rule A + B, Safety Exception, Criticality Floor, confirmed `condition_rating` polarity).
3. Implement PyMongo `ward/db.py` (`MongoClient`, `$jsonSchema` validators, indexes including `is_active_standard_order` partial unique index, transaction helper).
4. Refactor `ward/service.py`, `ward/app.py`, `ward/agent.py`, and `run.py` from SQLite to PyMongo repositories + area/geofence RBAC + HITL approval gates.
5. Build idempotent CSV importer + validation report + explicit recurrence-scenario fixture; migrate and expand `tests/test_app.py`.

---

## 7. Phase 3A Runtime Storage Configuration & Limitations

### 7.1 Selecting the Storage Backend (`STORAGE_BACKEND`)
- Configure `STORAGE_BACKEND=sqlite` *(default)* or `STORAGE_BACKEND=mongodb` in [`ward-asset-sentinel/.env`](file:///c:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/.env) (see safe placeholders in [`.env.example`](file:///c:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/.env.example)).
- Any unsupported value raises `MongoConfigError` at startup.
- When `STORAGE_BACKEND=mongodb`, required settings `MONGO_URI` and `MONGO_DB_NAME` (e.g., `c2_16_wardsense`) are validated strictly—startup fails loudly if missing or unreachable and **never** falls back silently to SQLite.

### 7.2 Required Environment Variables (MongoDB Mode)
| Variable | Default | Purpose |
|---|---|---|
| `STORAGE_BACKEND` | `sqlite` | Selects runtime storage backend (`sqlite` or `mongodb`). |
| `ENABLE_SCHEDULER` | `1` (sqlite) / `0` (mongodb) | Controls background inspection/risk cycle thread (`0` = disabled, `1` = opt-in). |
| `MONGO_URI` | *(required in mongodb)* | MongoDB Atlas SRV or local replica-set URI (stored only in gitignored `.env`, never logged). |
| `MONGO_DB_NAME` | `c2_16_wardsense` | Target database name (`c2_16_wardsense`). |
| `MONGO_SERVER_SELECTION_TIMEOUT_MS` | `5000` | Bounded PyMongo server selection timeout. |
| `MONGO_MAX_POOL_SIZE` | `20` | Connection pool limit per `MongoClient` (`MongoManager`). |
| `MONGO_CONNECT_TIMEOUT_MS` / `MONGO_SOCKET_TIMEOUT_MS` | `5000` / `10000` | Bounded network connect and socket timeouts. |

### 7.3 App-Scoped Client Lifecycle & Startup Safety
- `create_app()` initializes **one** `MongoManager` (`MongoClient` with pooled connections) **per Flask app instance** (attached at `app.extensions["mongo"]`), and `run.py` creates one Flask app instance per process (note: instantiating multiple Flask apps—such as isolated test fixtures—creates one manager per app instance rather than a process-global singleton). Helpers `get_mongo_manager()` / `get_mongo_db()` and minimal read-only `GET /api/health` (`ok`, `storage_backend`, `scheduler_active`, `scheduler_status`) reuse the app's client pool without exposing credentials, URIs, hostnames, replica-set/database names, or raw exception internals publicly.
- Requests reuse the app's client pool instead of opening new `MongoClient` connections per request. `close_app_storage(app)` and a single module-level `WeakSet` `atexit` shutdown hook close active clients cleanly without retaining dead app references.
- **Zero Mutation on Startup:** In `STORAGE_BACKEND=mongodb` mode, neither `create_app()` nor `run.py` initializes `data/ward.db`, executes `seed()`, calls `init_database()`, modifies validators/indexes, runs the SQLite importer, or modifies the 169 migrated Atlas documents.

### 7.4 Background Scheduler Safety (`ENABLE_SCHEDULER`)
- Because multiple developer workstations share Atlas, running independent uncoordinated daily scheduler threads (`start_scheduler()`) risks duplicate work-order generation races.
- `ENABLE_SCHEDULER` defaults to **`0` (disabled)** whenever `STORAGE_BACKEND=mongodb` (while preserving `1` default for SQLite). Even if `ENABLE_SCHEDULER=1` is set in MongoDB mode during Phase 3A, `start_scheduler()` stays inactive (`scheduler_active: false`, `scheduler_status: "unsupported_in_phase_3a"`) until distributed lease locking is built in Phase 3B/3C.

### 7.5 Explicit Phase 3A Limitation
- **Important:** Phase 3A establishes app-scoped MongoDB connectivity, health checking, configuration guards, and startup safety **only**.
- Operational Flask routes, `ward/service.py`, `ward/agent.py`, and photo/GridFS endpoints have **not yet been migrated** to MongoDB (unmigrated routes return HTTP `503` in `mongodb` mode rather than falling back to SQLite). Runtime MongoDB connectivity does **not** mean the full WardSense application is MongoDB-backed yet.
