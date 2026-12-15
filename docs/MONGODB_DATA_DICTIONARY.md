# MongoDB Data Dictionary — C2-16

**Target Database:** MongoDB (via PyMongo)  
**Related Specifications:** [MONGODB_MIGRATION_PLAN.md](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/docs/MONGODB_MIGRATION_PLAN.md) · [CURRENT_STATE_AUDIT.md](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/docs/CURRENT_STATE_AUDIT.md) · [C2-16_Updated_End-to-End_Workflow.png](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/C2-16-Workflow-Deliverables/C2-16_Updated_End-to-End_Workflow.png)

> **Conventions Across All Collections:**
> - **Primary Key:** Every document uses MongoDB `_id` (`BSON ObjectId`) alongside an explicit unique string business identifier (`user_id`, `asset_id`, `complaint_id`, etc.).
> - **Timestamps:** Stored as UTC `BSON date` (`datetime` with `tzinfo=timezone.utc`).
> - **Coordinates:** GeoJSON `Point` (`[longitude, latitude]`) and `Polygon`/`MultiPolygon` in WGS84 (`EPSG:4326`).
> - **Condition Rating Scale (Recommended, Pending Team Confirmation):** `1 = best` (no defect) to `5 = worst` (critical/unsafe), matching `C2_16_Synthetic_Dataset.zip`.
> - **No DB Foreign Keys:** Cross-collection references listed under **Reference** are enforced at the application/service layer and via multi-document transactions.

---

## 1. Core Operational Collections

### 1.1 `users` — Users and Role Hierarchy
**Purpose:** Authentication, RBAC enforcement, Employee-to-Technician supervision hierarchy, geographical area scoping, and technician skills/capacity.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `user_id` | `string` | Yes | Unique, pattern `^USR-[0-9]+$` | — | Business identifier |
| `username` | `string` | Yes | Unique, lowercase, 3–40 chars | — | Login identifier |
| `full_name` | `string` | Yes | 1–100 chars | — | Display name |
| `password_hash` | `string` | Yes | Werkzeug scrypt/pbkdf2 hash | — | Salted password digest |
| `role` | `string` | Yes | `super_admin`, `admin`, `employee`, `technician`, `citizen` | — | Canonical RBAC role |
| `source_role` | `string \| null` | No | `citizen`, `inspector`, `supervisor`, `technician`, `employee`, `admin`, `super_admin`, `public` | — | Preserved original role label from CSV/prototype |
| `status` | `string` | Yes | `active`, `disabled` | — | Account access state |
| `supervisor_id` | `string \| null` | No | Nullable; required when `role == "technician"` (target PoC) | `users.user_id` | Responsible Employee supervising this technician |
| `assigned_area_ids` | `array<string>` | Yes | Area IDs or `["ALL"]` for admin/super_admin | `areas.area_id` | Authorised geographical areas/wards |
| `skills` | `array<string>` | Yes | Lowercase tokens (`electrical`, `civil`, `mechanical`, `sanitation`, `fire_safety`, `inspection`, etc.) | — | Skill tags matched during work-order dispatch |
| `availability_status` | `string` | Yes | `available`, `busy`, `off_duty` | — | Current dispatch availability |
| `workload_capacity` | `int` | Yes | `>= 0` (default `3` for technicians) | — | Max concurrent active standard orders |
| `active_order_count` | `int` | Yes | `>= 0` | — | Atomically maintained active assigned WO count |
| `created_by` | `string \| null` | No | User ID or `"SEED"` | `users.user_id` | Admin who provisioned account |
| `created_at` | `date` | Yes | UTC `date` | — | Creation timestamp |
| `updated_at` | `date` | Yes | UTC `date` | — | Last update timestamp |

- **Indexes:**
  - `unique`: `{ "user_id": 1 }`, `{ "username": 1 }`
  - `compound`: `{ "role": 1, "status": 1, "assigned_area_ids": 1 }`, `{ "role": 1, "skills": 1, "availability_status": 1, "active_order_count": 1 }`, `{ "supervisor_id": 1 }`
- **Lifecycle Rules:** Citizens may self-register (`role="citizen"`). Employee and technician provisioning is admin-controlled (`created_by` logged in `audit_logs`). Disabling a user preserves historical references (`inspector_id`, `assignee_id`, `verified_by`).

---

### 1.2 `areas` — Areas and Geographical Assignments
**Purpose:** Ward/zone definitions, GeoJSON geofence boundaries, configurable dispatch radius, and staff area mappings.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `area_id` | `string` | Yes | Unique, e.g. `AREA-WARD-08` | — | Business identifier |
| `ward_code` | `string` | Yes | Unique, e.g. `Ward 8` | — | Municipal ward label |
| `name` | `string` | Yes | Non-empty | — | Locality / area name (e.g., `Madhurawada`) |
| `center` | `object` | Yes | GeoJSON `Point` `[lng, lat]` | — | Area centroid |
| `boundary` | `object \| null` | No | GeoJSON `Polygon` or `MultiPolygon` | — | Geofence polygon when polygon geometry is available |
| `dispatch_radius_meters` | `int` | Yes | `> 0` (e.g., `3000`) | — | Configurable radius for proximity assignment |
| `supervisor_ids` | `array<string>` | Yes | Employee user IDs | `users.user_id` | Employees supervising this area |
| `technician_ids` | `array<string>` | Yes | Technician user IDs | `users.user_id` | Technicians assigned to this area |
| `active` | `bool` | Yes | `true \| false` | — | Operational status |
| `updated_at` | `date` | Yes | UTC `date` | — | Last modified timestamp |

- **Indexes:**
  - `unique`: `{ "area_id": 1 }`, `{ "ward_code": 1 }`
  - `2dsphere`: `{ "center": "2dsphere" }`, `{ "boundary": "2dsphere" }` (sparse)
  - `multikey`: `{ "supervisor_ids": 1 }`, `{ "technician_ids": 1 }`
- **Lifecycle Rules:** Admin updates to geofence radius or `supervisor_ids`/`technician_ids` write an `audit_logs` record (`config_updated`).

---

### 1.3 `assets` — Public Infrastructure Assets
**Purpose:** Master registry of the 8 supported asset categories (highlighting 3 PoC focus types) with GeoJSON coordinates and bounded latest risk/order snapshots.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `asset_id` | `string` | Yes | Unique, e.g. `SL-0001` | — | Business identifier |
| `asset_type` | `string` | Yes | `streetlight`, `water_pump`, `drainage`, `road`, `public_toilet`, `cctv`, `park_equipment`, `fire_safety` | — | Canonical infrastructure category |
| `poc_deep_focus` | `bool` | Yes | `true` for `streetlight`, `water_pump`, `drainage` | — | Distinguishes 3 deep PoC categories |
| `asset_name` | `string` | Yes | 1–120 chars | — | Human-readable asset label |
| `location_name` | `string` | Yes | Non-empty | — | Locality / landmark description |
| `ward` | `string` | Yes | Ward label | `areas.ward_code` | Ward label |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Area FK reference |
| `location` | `object` | Yes | GeoJSON `Point` `[lng, lat]` | — | WGS84 coordinates |
| `installed_on` | `date` | Yes | UTC `date` | — | Original installation date |
| `replaced_on` | `date \| null` | No | UTC `date` or `null` | — | Latest full-replacement date (resets failure recurrence window) |
| `expected_life_years` | `int` | Yes | `>= 1` | — | Design useful life in years |
| `criticality` | `int` | Yes | `1..5` | — | Asset criticality rating |
| `exposed_location` | `bool` | Yes | `true \| false` | — | Flood-prone / school / hospital / high-footfall flag |
| `location_risk_factor` | `double` | Yes | `0.0..1.0` | — | Normalized location exposure score |
| `status` | `string` | Yes | `active`, `under_maintenance`, `inactive`, `retired` | — | Operational lifecycle status |
| `condition_rating` | `int` | Yes | `1..5` (`1 = best .. 5 = worst` recommended) | — | Latest confirmed condition rating |
| `condition_rating_scale` | `string` | Yes | `"1_best_to_5_worst"` (or confirmed value) | — | Explicit scale metadata |
| `last_inspected_at` | `date \| null` | No | UTC `date` or `null` | — | Most recent completed inspection date |
| `next_inspection_due` | `date` | Yes | UTC `date` | — | Next scheduled preventive inspection date |
| `latest_risk` | `object` | Yes | `{ score: int(0..100), band: enum, recurring_failure: bool, criticality_floor_applied: bool, calculated_at: date, explanation: string }` | `risk_assessments.risk_score_id` | Bounded latest risk snapshot for fast dashboards |
| `active_standard_order` | `object \| null` | No | `{ work_order_id: string, work_order_type: string, status: string, due_date: date, escalated: bool }` | `work_orders.work_order_id` | Bounded pointer to the single active standard WO |
| `open_make_safe_count` | `int` | Yes | `>= 0` | — | Count of open coexisting `make_safe` WOs |
| `created_at` | `date` | Yes | UTC `date` | — | Registration timestamp |
| `updated_at` | `date` | Yes | UTC `date` | — | Last modified timestamp |

- **Indexes:**
  - `unique`: `{ "asset_id": 1 }`
  - `2dsphere`: `{ "location": "2dsphere" }`
  - `compound`: `{ "area_id": 1, "latest_risk.score": -1 }`, `{ "asset_type": 1, "status": 1, "latest_risk.band": 1 }`, `{ "next_inspection_due": 1, "status": 1 }`
  - `text`: `{ "asset_id": "text", "asset_name": "text", "location_name": "text" }`
- **Lifecycle Rules:** Registered as `active`. Transitions to `under_maintenance` during active repair/make-safe if offline, back to `active` upon closure, or `retired` upon authorised human retirement approval. Full replacement sets `replaced_on = now`, resets `condition_rating = 1` (best), and resets recurrence lookback window to `> replaced_on`.

---

### 1.4 `inspections` — Field Inspections
**Purpose:** Structured and raw inspection records logged by field staff / technicians, triggering risk recalculation.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `inspection_id` | `string` | Yes | Unique, e.g. `INSP-00001` | — | Business identifier |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Inspected asset |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Asset's geographical area |
| `inspector_id` | `string` | Yes | Valid staff/tech user ID | `users.user_id` | Inspector / technician |
| `work_order_id` | `string \| null` | No | Nullable | `work_orders.work_order_id` | Linked preventive/detailed inspection WO |
| `inspection_date` | `date` | Yes | UTC `date` | — | Date inspection occurred |
| `raw_notes` | `string` | Yes | Free-text field notes | — | Original findings text |
| `structured_findings` | `object \| null` | No | `{ category: string, severity: string, components: array<string>, safety_hazard: bool, schema_validated: bool }` | — | Schema-validated LLM extraction from `raw_notes` |
| `condition_rating` | `int` | Yes | `1..5` (`1 = best .. 5 = worst` recommended) | — | Assigned condition score |
| `inspection_status` | `string` | Yes | `completed`, `follow_up_required` | — | Inspection outcome state |
| `next_inspection_due` | `date` | Yes | UTC `date` | — | Computed next preventive due date |
| `photo_attachment_ids` | `array<string>` | Yes | Attachment IDs | `attachments.attachment_id` | Inspection photos |
| `created_at` | `date` | Yes | UTC `date` | — | Record creation timestamp |

- **Indexes:**
  - `unique`: `{ "inspection_id": 1 }`
  - `compound`: `{ "asset_id": 1, "inspection_date": -1 }`, `{ "area_id": 1, "inspection_date": -1 }`, `{ "inspector_id": 1, "inspection_date": -1 }`
- **Lifecycle Rules:** Immutable after submission (corrections logged as new inspections or audit entries). Updates `assets.condition_rating`, `assets.last_inspected_at`, and `assets.next_inspection_due`, and triggers Stage 4 Risk Engine.

---

### 1.5 `complaints` — Citizen Complaints & De-duplication
**Purpose:** Citizen-reported issues, AI classification & geo/ID asset matching, uncertain-match escalation, and canonical duplicate linking.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `complaint_id` | `string` | Yes | Unique, e.g. `CMP-000001` | — | Business identifier |
| `citizen_id` | `string` | Yes | Valid user ID | `users.user_id` | Reporting citizen |
| `asset_id` | `string \| null` | No | `null` when `status == "pending_asset_match"` | `assets.asset_id` | Matched asset |
| `area_id` | `string \| null` | No | Valid area ID | `areas.area_id` | Ward / area derived from GPS or asset |
| `location_name` | `string` | No | Locality string | — | Reported place text |
| `ward` | `string` | No | Ward string | `areas.ward_code` | Ward label |
| `location` | `object \| null` | No | GeoJSON `Point` `[lng, lat]` | — | Citizen GPS coordinates |
| `description` | `string` | Yes | 1–1000 chars | — | Complaint text (multilingual input supported) |
| `category` | `string \| null` | No | AI-classified fault category | — | Triage fault class |
| `ai_urgency` | `string \| null` | No | `low`, `medium`, `high` | — | AI urgency hint (does not override Risk Engine) |
| `matching_confidence` | `double \| null` | No | `0.0..1.0` | — | Asset-matching confidence score |
| `match_review_required` | `bool` | Yes | `true \| false` | — | `true` if uncertain match escalated to Employee |
| `safety_hazard` | `bool` | Yes | `true \| false` | — | Immediate public-safety hazard flag |
| `duplicate_of_complaint_id` | `string \| null` | No | Direct parent complaint ID | `complaints.complaint_id` | Immediate duplicate target |
| `canonical_complaint_id` | `string \| null` | No | Root non-duplicate complaint ID | `complaints.complaint_id` | Flattened root issue ID for multi-hop duplicate chains |
| `linked_work_order_id` | `string \| null` | No | Work order handling this issue | `work_orders.work_order_id` | Linked repair/inspection WO |
| `photo_attachment_ids` | `array<string>` | Yes | Attachment IDs | `attachments.attachment_id` | Citizen-uploaded before-photos |
| `status` | `string` | Yes | `pending_asset_match`, `open`, `duplicate`, `in_progress`, `under_review`, `resolved` | — | Complaint lifecycle status |
| `migration_warnings` | `array<string>` | No | Diagnostic flags (e.g., `dup_reported_before_parent`) | — | Non-destructive CSV import anomaly flags |
| `reported_at` | `date` | Yes | UTC `date` | — | Submission timestamp |
| `resolved_at` | `date \| null` | No | UTC `date` or `null` | — | Resolution timestamp |

- **Indexes:**
  - `unique`: `{ "complaint_id": 1 }`
  - `2dsphere` (sparse): `{ "location": "2dsphere" }`
  - `compound`: `{ "citizen_id": 1, "reported_at": -1 }`, `{ "asset_id": 1, "status": 1, "reported_at": -1 }`, `{ "area_id": 1, "match_review_required": 1, "status": 1 }`, `{ "duplicate_of_complaint_id": 1 }`, `{ "canonical_complaint_id": 1 }`
- **Lifecycle Rules:**
  - Low-confidence asset match → `status = "pending_asset_match"`, `match_review_required = True` until Employee manually links `asset_id`.
  - Duplicate of open complaint → `status = "duplicate"`, `duplicate_of_complaint_id` & `canonical_complaint_id` set, attaches to parent's `linked_work_order_id` instead of creating a new ticket.
  - Resolved atomically (`status = "resolved"`, `resolved_at = now`) when linked work order closes.

---

### 1.6 `work_orders` — Maintenance & Inspection Work Orders
**Purpose:** Tracks scheduled inspections, complaint checks, repairs, coexisting emergency make-safe tasks, detailed inspections, and replacement assessments through assignment, field execution, and HITL verification.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `work_order_id` | `string` | Yes | Unique, e.g. `WO-00001` | — | Business identifier |
| `legacy_order_id` | `int \| null` | No | Unique positive integer (`$gt: 0` partial filter) | — | Preserved SQLite integer `orders.id` for `/api/orders/<int:order_id>/...` compatibility |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Target asset |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Asset's area |
| `work_order_type` | `string` | Yes | `preventive_maintenance`, `inspection`, `complaint_check`, `repair`, `make_safe`, `detailed_inspection`, `replacement_assessment` | — | Action type |
| `is_active_standard_order` | `bool` | Yes | `true \| false` | — | **Partial unique index key:** `true` iff `status != "closed"` AND `work_order_type != "make_safe"` (and not superseded legacy CSV row) |
| `source` | `string` | Yes | `scheduler`, `complaint`, `inspection`, `failure`, `ai_agent`, `safety_exception` | — | Originating trigger |
| `source_complaint_ids` | `array<string>` | Yes | Complaint IDs | `complaints.complaint_id` | Primary + merged duplicate complaints |
| `priority` | `string` | Yes | `Low`, `Medium`, `High`, `Critical` | — | Work priority |
| `risk_score_at_creation` | `int` | Yes | `0..100` | — | Asset score when WO created |
| `risk_band_at_creation` | `string` | Yes | `Low`, `Medium`, `High`, `Critical` | — | Asset band when WO created |
| `reason` | `string` | Yes | Non-empty | — | Rule/AI explanation |
| `safety_hazard` | `bool` | Yes | `true \| false` | — | Immediate safety hazard indicator |
| `escalated` | `bool` | Yes | `true \| false` | — | Escalation flag |
| `is_overdue` | `bool` | Yes | `true \| false` | — | Derived/import overdue flag |
| `status` | `string` | Yes | `queued`, `assigned`, `in_progress`, `partial_blocked`, `review`, `closed` | — | Lifecycle state |
| `assignee_id` | `string \| null` | No | Technician user ID | `users.user_id` | Assigned field technician |
| `supervisor_id` | `string \| null` | No | Employee user ID | `users.user_id` | Responsible area supervisor |
| `assignment_override` | `object \| null` | No | `{ overridden_by: string, previous_assignee_id: string\|null, previous_priority: string, reason: string, at: date }` | `users.user_id` | Mandatory audit record when Employee overrides assignment/priority |
| `progress_updates` | `array<object>` | Yes | `[{ actor_id: string, status: string, note: string, attachment_ids: array<string>, blocked_reason: string\|null, at: date }]` | `users.user_id`, `attachments.attachment_id` | Field progress, partial completion, or blocked-work escalations |
| `completion_evidence` | `object \| null` | No | `{ notes: string, after_photo_ids: array<string>, submitted_by: string, submitted_at: date }` | `attachments.attachment_id` | Technician final completion evidence |
| `verification` | `object` | Yes | `{ supervisor_approval_required: bool, decision: "approved"\|"rejected"\|null, verified_by: string\|null, verified_at: date\|null, comment: string\|null, asset_replaced: bool, asset_retired: bool, legacy_resolution_evidence_type: string\|null }` | `users.user_id` | HITL verification & mandatory approval tracking |
| `rejection_history` | `array<object>` | Yes | `[{ rejected_by: string, reason: string, previous_completion_evidence: object\|null, rejected_at: date }]` | `users.user_id` | Preserves prior evidence when WO is reopened |
| `legacy_superseded_open` | `bool` | No | `true` only on older non-closed rows from CSV import | — | Prevents partial unique index collision on historical CSV data |
| `geo_assignment_mismatch` | `bool` | No | `true` if imported CSV assignee ward != asset ward | — | Historical CSV geo anomaly flag |
| `migration_warnings` | `array<string>` | No | Diagnostic flags (e.g., `wo_created_before_source_complaint`) | — | Non-destructive CSV import anomaly flags |
| `created_at` | `date` | Yes | UTC `date` | — | Creation timestamp |
| `due_date` | `date` | Yes | UTC `date` | — | Target due date |
| `resolved_at` | `date \| null` | No | UTC `date` or `null` | — | Closure timestamp |

- **Indexes:**
  - `unique`: `{ "work_order_id": 1 }`
  - **Partial Unique Index:** `{ "asset_id": 1 }` with `unique=True`, `partialFilterExpression={"is_active_standard_order": True}` *(uses only equality `True`—zero `$ne` operators)*
  - **Partial Unique Index (Legacy Compatibility):** `{ "legacy_order_id": 1 }` with `unique=True`, `partialFilterExpression={"legacy_order_id": {"$gt": 0}}` *(guarantees integer API compatibility while permitting multiple native orders with `legacy_order_id: null`/absent)*
  - `compound`: `{ "assignee_id": 1, "status": 1, "due_date": 1 }`, `{ "area_id": 1, "status": 1, "priority": 1 }`, `{ "status": 1, "escalated": -1, "due_date": 1 }`
- **`is_active_standard_order` & Coexistence Lifecycle Rules:**
  - **Standard WO Creation:** `is_active_standard_order = True`. Only one may exist open per `asset_id`; subsequent standard triggers update/tighten the existing open order.
  - **Make-Safe Task (`work_order_type == "make_safe"`):** Always created with **`is_active_standard_order = False`**. It is never blocked by an existing open standard WO and does not block standard WOs—guaranteeing immediate hazard response even on recurring-failure assets.
  - **Technician Partial / Blocked:** Sets `status = "partial_blocked"`, appends to `progress_updates`, escalates to `supervisor_id`; `is_active_standard_order` remains `True` (if standard).
  - **Technician Completion:** Sets `status = "review"` and populates `completion_evidence` (`notes` + `after_photo_ids`).
  - **HITL Rejection:** Moves `completion_evidence` into `rejection_history[]`, sets `status = "assigned"` (or `"queued"`), logs `audit_logs`, keeps `is_active_standard_order = True` (if standard).
  - **HITL Approval & Closure:** If `risk_band_at_creation` (or current asset band) is `High`/`Critical`, or `work_order_type == "replacement_assessment"`, or `asset_replaced == True` / `asset_retired == True`, `verification.supervisor_approval_required` MUST be `True` and `verified_by` must be an authorised Employee/Admin. Upon closure, sets `status = "closed"`, `resolved_at = now`, and **`is_active_standard_order = False`** atomically in a transaction.

---

### 1.7 `risk_assessments` — Deterministic Risk Score Snapshots
**Purpose:** Immutable audit history of every 0–100 score calculation, normalized 7-factor breakdown, recurring-failure evaluation, and criticality-floor application.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `risk_score_id` | `string` | Yes | Unique, e.g. `RS-00001` | — | Business identifier |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Scored asset |
| `trigger_type` | `string` | Yes | `scheduled`, `complaint`, `inspection`, `confirmed_failure`, `closure`, `synthetic_csv`, `manual` | — | What triggered recalculation |
| `calculated_at` | `date` | Yes | UTC `date` | — | Calculation timestamp |
| `risk_score` | `int` | Yes | `0..100` | — | Final deterministic score (after criticality floor if applied) |
| `raw_weighted_score` | `int` | No | `0..100` | — | Pre-floor weighted sum |
| `risk_band` | `string` | Yes | `Low` (0–24), `Medium` (25–49), `High` (50–74), `Critical` (75–100) | — | Resulting risk band |
| `weights_used` | `object` | Yes | `{ inspection_findings: 25, previous_failures: 20, citizen_complaints: 15, usage_criticality: 15, asset_age: 10, maintenance_history: 10, location_risk: 5 }` | — | Exact factor weights summing to 100 |
| `factors_norm` | `object` | Yes | 7 fields in `[0.0..1.0]`: `inspection_findings`, `previous_failures`, `citizen_complaints`, `usage_criticality`, `asset_age`, `maintenance_history`, `location_risk` | — | Normalized factor inputs |
| `recurring_failure_flag` | `bool` | Yes | `true \| false` | — | Engine recurrence output (or synthetic snapshot label when `trigger_type == "synthetic_csv"`) |
| `recurring_rule_matched` | `string \| null` | No | `rule_a_3_in_6m`, `rule_b_2c_1f_30d`, `both`, `synthetic_label`, `null` | — | Which deterministic rule triggered |
| `criticality_floor_applied` | `bool` | Yes | `true \| false` | — | `true` if `fire_safety` or `water_pump` with open failure was floored to `>= 25` (`Medium`) |
| `explanation` | `string` | Yes | Non-empty | — | Human-readable factor explanation |

- **Indexes:**
  - `unique`: `{ "risk_score_id": 1 }`
  - `compound`: `{ "asset_id": 1, "calculated_at": -1 }`, `{ "risk_band": 1, "calculated_at": -1 }`
- **Lifecycle Rules:** Append-only; latest document is mirrored to `assets.latest_risk`.

---

### 1.8 `maintenance_history` — Confirmed Failures, Repairs & Replacements
**Purpose:** Authoritative record of **confirmed failures** (explicitly distinct from complaints, inspections, and repairs) as well as completed repairs, preventive maintenance, make-safe actions, replacements, and retirements.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `maintenance_id` | `string` | Yes | Unique, e.g. `MNT-00001` | — | Business identifier |
| `failure_id` | `string \| null` | No | Unique sparse (`^FAIL-[0-9]+$`) when `record_type == "confirmed_failure"` | — | Explicit failure record ID |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Target asset |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Asset's area |
| `record_type` | `string` | Yes | `confirmed_failure`, `repair`, `preventive_maintenance`, `make_safe`, `replacement`, `retirement` | — | Explicit event class |
| `work_order_id` | `string \| null` | No | Nullable | `work_orders.work_order_id` | Associated WO (for maintenance/repair/closure) |
| `occurred_at` | `date` | Yes | UTC `date` | — | When failure or work occurred |
| `reported_by` | `string \| null` | No | User ID | `users.user_id` | Who reported the event |
| `confirmed_by` | `string \| null` | No | Staff/tech user ID | `users.user_id` | Who confirmed failure / verified maintenance |
| `source_type` | `string \| null` | No | `field_report`, `inspection_escalation`, `work_order_discovery`, `work_order_closure`, `seeded_test_scenario` | — | Origin of record |
| `source_ref_id` | `string \| null` | No | `INSP-*`, `CMP-*`, or `WO-*` | — | Optional source artifact |
| `failure_category` | `string \| null` | No | Present when `record_type == "confirmed_failure"` | — | Fault mode (e.g. `motor_burnout`, `cable_fault`) |
| `severity` | `string \| null` | No | `minor`, `major`, `critical` | — | Failure severity |
| `safety_hazard` | `bool` | Yes | `true \| false` | — | Hazard indicator |
| `failure_status` | `string \| null` | No | `open`, `resolved`, `null` (null for non-failure rows) | — | Used by Criticality Floor check |
| `counts_toward_recurrence` | `bool` | Yes | `true` for `confirmed_failure` (until `occurred_at <= assets.replaced_on`); `false` for repairs/PM | — | Prevents repairs from inflating failure counts |
| `resolved_by_work_order_id` | `string \| null` | No | Closing WO ID | `work_orders.work_order_id` | WO that resolved an open failure |
| `resolved_at` | `date \| null` | No | UTC `date` or `null` | — | Failure resolution timestamp |
| `summary` | `string` | Yes | Non-empty | — | Event summary |

- **Indexes:**
  - `unique`: `{ "maintenance_id": 1 }`, `{ "failure_id": 1 }` (sparse)
  - `compound`: `{ "asset_id": 1, "record_type": 1, "occurred_at": -1 }`, `{ "asset_id": 1, "failure_status": 1 }`, `{ "area_id": 1, "occurred_at": -1 }`
- **Lifecycle Rules:** Repairs NEVER set `record_type = "confirmed_failure"` or `counts_toward_recurrence = True`. When a `confirmed_failure` is logged, `failure_status = "open"`; upon authorised closure of the resolving repair/replacement WO, `failure_status` transitions to `"resolved"`.

---

### 1.9 `asset_events` — Asset Lifecycle Timeline
**Purpose:** Append-only chronological timeline displayed on the Asset Detail screen and used for 6-month analytics trends.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `history_id` | `string` | Yes | Unique, e.g. `HIST-000316` | — | Business identifier |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Target asset |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Asset's area |
| `event_type` | `string` | Yes | `registration`, `inspection`, `complaint`, `duplicate_complaint`, `failure`, `work_order`, `progress`, `escalation`, `verification`, `closure`, `replacement`, `retirement`, `risk_update` | — | Timeline event category |
| `event_ref` | `string` | Yes | Business ID of referenced record | — | `INSP-*`, `CMP-*`, `WO-*`, `FAIL-*`, `RS-*` |
| `actor_id` | `string` | Yes | User ID or `"SYSTEM"` | `users.user_id` | Triggering user or system |
| `actor_name` | `string` | Yes | Display name | — | Denormalized actor label |
| `timestamp` | `date` | Yes | UTC `date` | — | Event timestamp |
| `summary` | `string` | Yes | Non-empty | — | Timeline description |

- **Indexes:**
  - `unique`: `{ "history_id": 1 }`
  - `compound`: `{ "asset_id": 1, "timestamp": -1 }`, `{ "event_type": 1, "timestamp": -1 }`, `{ "area_id": 1, "timestamp": -1 }`

---

### 1.10 `attachments` — Photographs & Evidence Metadata (No CV Model)
**Purpose:** Metadata and RBAC authorization anchor for citizen before-photos and technician progress/after-photos displayed for HITL visual comparison.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `attachment_id` | `string` | Yes | Unique, e.g. `ATT-00001` | — | Business identifier |
| `storage_key` | `string` | Yes | Unique randomized hex `.jpg` key | — | File / GridFS / blob key |
| `storage_backend` | `string` | Yes | `local_fs`, `gridfs`, `object_storage` | — | Storage location type |
| `entity_type` | `string` | Yes | `complaint`, `inspection`, `work_order_progress`, `work_order_completion` | — | Parent entity class |
| `entity_id` | `string` | Yes | Parent business ID | — | Parent document ID |
| `asset_id` | `string` | Yes | Valid asset ID | `assets.asset_id` | Related asset |
| `area_id` | `string` | Yes | Valid area ID | `areas.area_id` | Related geographical area |
| `photo_role` | `string` | Yes | `before_complaint`, `inspection`, `progress_blocked`, `after_completion` | — | Role in HITL comparison |
| `mime_type` | `string` | Yes | `image/jpeg` (EXIF-stripped) | — | Sanitized image MIME type |
| `size_bytes` | `int` | Yes | `> 0`, `<= 6291456` | — | Byte size (6 MB upload limit) |
| `uploaded_by` | `string` | Yes | User ID | `users.user_id` | Uploader |
| `uploaded_at` | `date` | Yes | UTC `date` | — | Upload timestamp |

- **Indexes:**
  - `unique`: `{ "attachment_id": 1 }`, `{ "storage_key": 1 }`
  - `compound`: `{ "entity_type": 1, "entity_id": 1 }`, `{ "asset_id": 1, "uploaded_at": -1 }`
- **Lifecycle Rules:** Never deleted on WO rejection—preserved in `rejection_history` for auditability. Served through `/api/photos/<storage_key>` only after backend RBAC checks (Citizen = own complaint photos; Technician = photos for assigned WOs + linked asset complaints; Employee = authorised `area_id`s; Admin = all).

---

### 1.11 `audit_logs` — Immutable Governance & Decision Audit Log
**Purpose:** Accountability trail for user provisioning, policy/weight changes, AI triage, duplicate merges, manual asset links, priority/assignment overrides, escalations, rejections, approvals, and closures.

| Field | BSON Type | Req | Allowed Values / Constraints | Reference | Description |
|---|---|---|---|---|---|
| `_id` | `objectId` | Yes | Auto-generated | — | Primary document ID |
| `audit_id` | `string` | Yes | Unique, e.g. `AUD-00001` | — | Business identifier |
| `actor_id` | `string` | Yes | User ID or `"SYSTEM"` | `users.user_id` | Acting user/process |
| `actor_role` | `string \| null` | No | Role at time of action | — | Role context |
| `action` | `string` | Yes | `user_created`, `config_updated`, `asset_created`, `complaint_classified`, `duplicate_linked`, `manual_asset_linked`, `inspection_logged`, `failure_confirmed`, `risk_recalculated`, `work_order_assigned`, `priority_overridden`, `assignment_overridden`, `task_escalated`, `resolution_verified`, `resolution_rejected`, `replacement_approved`, `asset_retired` | — | Audited action type |
| `target_type` | `string` | Yes | `user`, `area`, `asset`, `complaint`, `inspection`, `work_order`, `risk_policy`, `system` | — | Target entity class |
| `target_id` | `string` | Yes | Target business ID | — | Target entity key |
| `area_id` | `string \| null` | No | Area ID when area-scoped | `areas.area_id` | Geographical scope |
| `reason` | `string` | Yes | Non-empty (mandatory for overrides/rejections) | — | Rationale / audit explanation |
| `metadata` | `object \| null` | No | Structured before/after values | — | Optional diff payload |
| `timestamp` | `date` | Yes | UTC `date` | — | Event timestamp |

- **Indexes:**
  - `unique`: `{ "audit_id": 1 }`
  - `compound`: `{ "timestamp": -1 }`, `{ "target_type": 1, "target_id": 1, "timestamp": -1 }`, `{ "actor_id": 1, "timestamp": -1 }`, `{ "action": 1, "timestamp": -1 }`

---

## 2. Supporting Operational Collections

- **`risk_policies`:** Stores active Admin-configured risk weights (`25, 20, 15, 15, 10, 10, 5`), band thresholds (`0–24, 25–49, 50–74, 75–100`), per-asset-type inspection intervals, recurrence rule thresholds, criticality-floor asset types (`fire_safety`, `water_pump`), and Low/Medium verification policy.
- **`agent_logs`:** Stores AI agent planning summaries, triage logs, and LLM unavailability/fallback diagnostics (`at: date`, `message: string`, `context: object`).
- **`counters`:** Atomic sequence documents (`_id: "CMP" | "WO" | "INSP" | "FAIL" | "ATT" | "AUD" | "HIST" | "RS" | "USR"`, `seq: int`).

---

## 3. Mentor-Dependent & Team-Pending Decisions

The following items remain explicitly unresolved and **must not be invented** in code until confirmed by the mentor (Shyam Kumar Kamasani) and project team:

1. **Condition Rating Polarity:** Confirm adoption of **`1 = best .. 5 = worst`** (dataset standard) vs. **`1 = unsafe .. 5 = good`** (existing `ward/risk.py` + `staff.jsx` prototype).
2. **Dataset Role Consolidation (`users.csv`):** Confirm whether `inspector` and `supervisor` in `users.csv` both map to canonical `employee` (with `job_title` metadata) or whether `inspector` maps to `technician`.
3. **`super_admin` vs. `admin` Split:** Confirm whether `super_admin` and `admin` are distinct permission tiers (e.g., `super_admin` manages `admin` accounts and `risk_policies`) or a single combined administrative role for the PoC.
4. **Technician Account Provisioning:** Confirm whether **only** Admin creates technician accounts, or whether Employees may onboard technicians within their assigned geographical areas (subject to Admin audit).
5. **Low/Medium Risk Closure Policy:** Confirm whether Low (`0–24`) and Medium (`25–49`) work orders still require Employee click-off in the verification queue or support configurable policy-based closure when completion notes and after-photos are attached.
6. **Geofence Fallback & Out-of-Radius Assignment:** Confirm whether Employee-to-Area is many-to-many, and whether auto-dispatch expands the radius or escalates to the Employee when no matching-skill technician is available inside the configured radius.
7. **Synthetic Dataset Recurrence & Chronology Handling:** Confirm whether the PoC loader should seed a dedicated set of explicit `confirmed_failure` test scenarios (`source_type: "seeded_test_scenario"`) alongside the CSVs so Rule A and Rule B can be demonstrated end-to-end without fabricating failures from `recurring_failure_flag`.
8. **Attachment Storage Backend & LLM Provider:** Confirm local disk (`DATA_DIR/uploads`) vs. MongoDB GridFS / cloud storage for photos, and confirm standard LLM provider (Gemini API vs. Anthropic) and notification channels (in-app vs. email/SMS).
