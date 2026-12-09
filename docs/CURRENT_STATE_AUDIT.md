# Current State Audit — C2-16 Repository, Dataset & PoC Gap Analysis

**Inspected Codebase Baseline:** `ward-asset-sentinel/` (from `C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent-main_(1).zip`, read-only inspection)  
**Inspected Dataset Baseline:** `C2_16_Synthetic_Dataset.zip` + [c2_16_entity_relationship_diagram.png](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/c2_16_entity_relationship_diagram.png)  
**Target Reference:** Solution Design Document, December 9, 2026 Mentor Meeting Transcript, and [C2-16_Updated_End-to-End_Workflow.png](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/C2-16-Workflow-Deliverables/C2-16_Updated_End-to-End_Workflow.png)

---

## 1. Repository & Module Map

| File | LOC | Responsibility | Key Symbols |
|---|---:|---|---|
| `run.py` | 37 | CLI bootstrapper: loads `.env`, initializes DB, runs demo seed, starts background scheduler, launches Flask | `_load_env()` |
| `seed.py` | 60 | Inserts 5 teams, 8 demo users, and 10 fictional ward assets with seeded events & complaints | `TEAMS`, `USERS`, `ASSETS`, `seed(con)` |
| `ward/schema.sql` | 23 | SQLite DDL defining 7 tables and 1 partial unique index (`one_open_order_per_asset`) | `teams`, `users`, `assets`, `events`, `complaints`, `orders`, `agent_log` |
| `ward/db.py` | 19 | SQLite connection & initialization helper (`WAL` mode, `foreign_keys = ON`, `sqlite3.Row`) | `connect(path)`, `init(path)` |
| `ward/risk.py` | 53 | Pure deterministic risk scoring & maintenance planning rules (zero DB/network imports) | `TYPES`, `KINDS`, `due_date()`, `score()`, `plan()` |
| `ward/service.py` | 207 | Core workflow engine & SQLite persistence for assets, complaints, orders, dispatch, verification | `Refused`, `assess()`, `describe()`, `upsert_order()`, `dispatch()`, `cycle()`, `add_complaint()`, `report_failure()`, `record_inspection()`, `submit_work()`, `verify()` |
| `ward/agent.py` | 456 | Dual LLM client (Gemini / Anthropic), tool-calling loop, background triage, role-scoped interactive chatbot (`v2`) | `available()`, `call_model()`, `TOOLS`, `ROLE_TOOLS`, `run_tool()`, `run_chat_tool()`, `triage()`, `plan_all()`, `chat_for_user()`, `check_photo()` |
| `ward/app.py` | 480 | Flask factory, CSRF guard, CSP headers, auth/session/RBAC, photo upload/serving, REST API, daily scheduler | `create_app()`, `need()`, `save_photo()`, `run_ai()`, `start_scheduler()` |
| `frontend/src/api.js` | 40 | `fetch` wrapper with `X-Ward: 1` header, 8s polling hook, `ward-refresh` event listener | `api()`, `useData()` |
| `frontend/src/main.jsx` | 366 | Login/Register page, role-filtered `NAV`, `NotificationBell`, workspace shell & Assistant dock toggle | `Login`, `NotificationBell`, `App`, `NAV` |
| `frontend/src/public.jsx` | 220 | Citizen dashboard, map-pinned complaint submission (routed through `/api/agent/chat`), complaint tracker, profile | `CitizenDashboard`, `Report`, `Complaints`, `Profile` |
| `frontend/src/staff.jsx` | 486 | Employee/Officer dashboard, asset detail & history, inspection/failure forms, Google/SVG map, verification, schedule export, Technician `Jobs` | `OfficerDashboard`, `Assets`, `Detail`, `MapView`, `Verify`, `Schedule`, `Jobs` |
| `frontend/src/admin.jsx` | 335 | Admin analytics & trend chart, work-order assignment & team load meters, user management, AI Agent console, integration settings | `AdminAnalytics`, `Orders`, `Users`, `AgentLog`, `Settings` |
| `frontend/src/common.jsx` | 1114 | Shared UI primitives, Google Maps + SVG schematic map fallback, and `AssistantPanel` (conversational + multi-step deterministic wizards) | `GoogleMapWidget`, `AssistantPanel`, `Photo`, `useAction` |
| `tests/test_app.py` | 183 | 8 pytest suites covering risk math, RBAC, login throttling, full WO lifecycle, bad photo rejection, AI rule guardrails, AI failure fallback, analytics & role chatbots | `test_risk_score_matches_the_published_weights`, `test_full_lifecycle`, `test_chatbot_actions_and_complaints_for_all_roles`, etc. |

---

## 2. End-to-End Workflow Trace in Existing Code (`v2`)

1. **Authentication, Registration & RBAC (`ward/app.py:78-94, 155-196, 442-455`)**
   - `POST /api/login`: Checks per-`(remote_addr, username)` failed-login throttle (5 attempts per 300s → HTTP `429`), verifies `werkzeug.security.check_password_hash`, resets session (`session["uid"] = row["id"]`).
   - `POST /api/register`: Public self-registration creates only `role="public"` accounts; minimum 8-char password.
   - `POST /api/users`: `@need("admin")` creates `"public"`, `"employee"`, `"technician"`, or `"admin"`; requires valid `team` from `teams` table if `role == "technician"`.
   - `need(*roles)` decorator checks session `uid` (`401` if absent) and `g.user["role"] in roles` (`403` if unauthorized). `STAFF = ("employee", "admin")`.
   - Frontend (`frontend/src/main.jsx:9-41`) renders tabs per `NAV[user.role]`.

2. **Complaints (`ward/app.py:203-227`, `ward/service.py:146-153`, `ward/agent.py:228-235, 333-338`)**
   - Two paths exist in `v2`:
     - Direct REST `POST /api/complaints` (`@need("public", *STAFF)`): validates `asset_id` and `text`, saves optional JPEG photo via `save_photo()`, extracts `lat`/`lng`, inserts into `complaints`, logs `"complaint"` event in `events`, calls `service.evaluate()` and `service.dispatch()`, and spawns background `agent.triage(cid)` if an LLM key is configured.
     - Chatbot / Wizard `POST /api/agent/chat` (used by `Report` and `AssistantPanel` in `v2`): invokes `submit_complaint` tool (or deterministic wizard `action`), which calls `service.add_complaint()` and `service.dispatch()`.
   - `GET /api/complaints`: Citizens see only `WHERE c.user_id=?`; `STAFF` see all complaints across the ward. Status label is derived dynamically from `resolved_on` and the open order's `status` (`Received`, `Team assigned`, `Work done, being checked`, `Resolved`).
   - **Gaps vs. Target PoC:** Requires pre-selected `asset_id` (or `_resolve_asset_id` name/place substring match in chat); no GPS radius matching, no uncertain-match escalation queue to Employee, and no explicit `duplicate_of_complaint_id` relationship.

3. **Inspections (`ward/app.py:258-262`, `ward/service.py:164-173`, `ward/agent.py:262-267`)**
   - `POST /api/assets/<asset_id>/inspections` (`@need(*STAFF)`) or chat tool `record_inspection` (`OFFICER_CHAT_TOOLS` / `ADMIN_CHAT_TOOLS`) updates `assets.condition` (`1..5`) and `last_inspected`, appends an `"inspection"` event, and if an open `"Preventive inspection"` order exists with `condition >= 3`, moves it directly to `"review"`; otherwise runs `service.evaluate()` + `service.dispatch()`.
   - **Gaps vs. Target PoC:** Only `STAFF` (`employee`, `admin`) can record inspections (technicians cannot submit field inspection findings via `/api/assets/<id>/inspections`), there is no inspection photo upload or separate `inspections` collection, and free-text notes are not LLM-parsed into structured schema fields.

4. **Risk Calculation & Planning (`ward/risk.py:15-53`, `ward/service.py:48-72, 101-104`)**
   - `service.assess(con, asset)` queries failure dates since `replaced_on` and unresolved complaint dates, then calls pure `risk.score(asset, failure_dates, complaint_dates, today)`.
   - `risk.score()` computes a 0–100 score and returns `band`, `recurring` (`failures >= 3`), and `factors`.
   - `risk.plan()` chooses one of `KINDS` (`Preventive inspection`, `Complaint check`, `Corrective repair`, `Detailed inspection / replacement`) or `None`.
   - **Critical Discrepancies vs. Solution Design Document (SDD):**
     - Weights in `risk.py` are `24, 21, 15, 20, 10, 5, 5` instead of SDD's `25, 20, 15, 15, 10, 10, 5`.
     - Thresholds in `risk.py:36` are `Low <35, Medium 35-49, High 50-69, Critical >=70` instead of SDD's `Low 0-24, Medium 25-49, High 50-74, Critical 75-100`.
     - Recurring-failure rule in `risk.py:37` only checks `failures >= 3` in 183 days — missing Rule B (`>= 2 complaints + >= 1 failure within 30 days`), the **Safety Exception** (make-safe task on immediate hazard even if recurring), and the **Criticality Floor** (fire-safety & water pumps `>= Medium` while a failure is open).

5. **Work Orders & Technician Assignment (`ward/service.py:75-143`, `ward/app.py:270-286, 300-304`)**
   - `service.upsert_order()` enforces SQLite's unique partial index (`one_open_order_per_asset`) — keeping at most **one** non-closed order per asset. Severity (`KINDS` index) and `due_on` can only become stricter; recurring assets force `KINDS[3]` and `days <= 3`.
   - `service.dispatch()` sorts queued orders by `(-escalated, -risk_score)` and assigns to the matching-skill team (`risk.TYPES[type][2]`) with lowest current `assigned` load below `capacity`.
   - `POST /api/orders/<id>/assign` (`@need("admin")` only!) allows manual team assignment via `service.assign()`.
   - **Gaps vs. Target PoC:** Assignment is team-based (`teams`) rather than individual technician-based with **geographical boundary / ward / geofence / radius** filtering; `employee` (Supervisor) cannot manually override assignment via `/api/orders/<id>/assign` (locked to `admin`); no override reason audit field; no `Monitor` or `Make-Safe Task` action kinds; no separate replacement-approval gate.

6. **Technician Execution (`ward/app.py:288-292`, `ward/service.py:176-183`, `frontend/src/staff.jsx:376-486`)**
   - Technician (`Jobs` view or `complete_work_order` chat tool) sees open/closed orders filtered by `o.team = user["team"]`, views asset location, reason, and open complaint texts (note: `GET /api/orders` returns complaint texts but **does not return original citizen complaint photo filenames** to the `Jobs` modal!).
   - Submitting work (`POST /api/orders/<id>/submit`) requires a note and a photo (`save_photo()`), setting `status = 'review'`.
   - **Gaps vs. Target PoC:** Cannot submit partial completion, blocked-work status, missing-resource reports, or escalate a blocked task back to the responsible Employee.

7. **Verification & Closure (`ward/app.py:294-298, 306-315`, `ward/service.py:186-207`, `frontend/src/staff.jsx:293-334`)**
   - `POST /api/orders/<id>/verify` (`@need(*STAFF)`) accepts `approved`, `replaced`, `comment`.
   - If `approved=False`: reopens order (`assigned` or `queued`), clears `photo` and `ai_check`, sets `due_on = today + 2d`, logs note event.
   - If `approved=True`: marks order `closed`, resolves all open complaints on the asset, sets `replaced_on=now, condition=5` (if `replaced=True`) or `condition=MAX(condition, 4)` (if non-inspection), and logs `"inspection"` or `"maintenance"` event.
   - **Note on AI Photo Check:** `POST /api/orders/<id>/check-photo` (`agent.check_photo`) sends the work-proof photo to the LLM for a 2-sentence check. Per mentor Shyam's Dec 9 decision, HITL visual comparison (before/after photos + notes) suffices for the PoC without requiring CV defect detection.
   - **Gaps vs. Target PoC:** Any `STAFF` can close a High/Critical order without an explicit High/Critical supervisor-approval gate; before/after photos are not shown side-by-side in `Verify`; rejecting an order deletes the previous proof `photo = NULL` rather than preserving evidence history.

8. **Asset History & Role-Scoped AI Chatbot (`ward/app.py:235-241, 383-420`, `ward/agent.py:136-305, 358-442`)**
   - `events` table stores chronological per-asset `on_date, kind, text, actor` strings (used by `Detail` view and `risk.score` failure lookup).
   - `agent_log` table stores timestamped agent/error messages visible only to `admin` (`GET /api/log`).
   - `v2` added `chat_for_user()` + `ROLE_TOOLS`: `public` gets `COMMON_CHAT_TOOLS`, `technician` gets `TECH_CHAT_TOOLS`, `employee` gets `OFFICER_CHAT_TOOLS`, `admin` gets `ADMIN_CHAT_TOOLS`.
   - **Gaps vs. Target PoC:** `employee` snapshot in `chat_for_user()` (`ward/agent.py:415-430`) loads **all** ward assets/complaints/orders without geographical/ward scoping; no `audit_logs` collection recording actor, target, action, and override/rejection reasons structurally.

---

## 3. Complete SQLite Dependency Inventory

Automated code scan of `ward-asset-sentinel/` found **104 SQLite-coupled statements** across 7 Python files plus `ward/schema.sql`:

| File | Hit Count | Specific SQLite Dependencies |
|---|---:|---|
| `ward/schema.sql` | 7 tables, 1 index | `INTEGER PRIMARY KEY` auto-increment IDs (`users`, `events`, `complaints`, `orders`, `agent_log`), `CHECK(...)` constraints, `REFERENCES` FKs, partial unique index `CREATE UNIQUE INDEX ... ON orders(asset_id) WHERE status <> 'closed'` |
| `ward/db.py` | 9 lines | `import sqlite3`, `sqlite3.connect(path, timeout=15)`, `sqlite3.Row`, `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, `con.executescript(SCHEMA)` |
| `ward/service.py` | 30 hits | Raw SQL `SELECT`/`INSERT`/`UPDATE`, `cur.lastrowid`, `MAX(condition, 4)` SQL scalar function, `status<>'closed'`, `resolved_on IS NULL`, relational `JOIN` in `team_load()` |
| `ward/app.py` | 26 hits | `g.con = db.connect(...)`, `g.con.rollback()`/`commit()`, correlated subquery `(SELECT status FROM orders ...)` in `/api/complaints`, `JOIN` in `/api/orders` and `/api/photos/<name>`, `ORDER BY o.status='closed'` (SQLite boolean-as-integer ordering), `COUNT(*)`, `con().execute(...)` |
| `ward/agent.py` | 21 hits | `UPPER(id)=UPPER(?)`, `LOWER(name) LIKE ?`, `JOIN` queries in `run_chat_tool` and `chat_for_user`, `SUM(resolved_on IS NULL)` SQLite boolean summation, explicit `con.commit()` inside `_run_loop()` to avoid SQLite write lock during LLM HTTP calls |
| `seed.py` | 8 hits | `con.executemany(...)`, `con.execute(...)`, `db.connect(...)` |
| `run.py` | 3 hits | `db.connect(...)`, `con.commit()`, `con.close()` |
| `tests/test_app.py` | 6 hits | Direct `db.connect(app.config["DB"])` setup & tool test assertions |

### SQLite-Specific Behaviors Requiring Careful MongoDB Translation
1. **Concurrency Workaround (`con.commit()` inside `_run_loop`):** `ward/agent.py:322` commits after every tool call specifically *"so the database is not locked while the model thinks"* under SQLite's single-writer lock. MongoDB handles concurrent writers natively without file-level locking.
2. **One-Open-Order Partial Unique Index:** `schema.sql:22` guarantees at most one open work order per asset at the DB level. Because MongoDB partial indexes do not support `$ne` operators, MongoDB replicates this using a boolean flag (`partialFilterExpression: {"is_active_standard_order": True}`), which also allows coexisting `make_safe` tasks.
3. **Integer Auto-Increment Business IDs (`C-1`, `WO-1`):** SQLite `INTEGER PRIMARY KEY` + `cur.lastrowid` produces sequential integers (`C-{id}`, `WO-{id}`). In MongoDB, `_id` should be `ObjectId` while human-readable business IDs (`CMP-000001`, `WO-00001` matching the dataset, or atomic counter sequences via `find_one_and_update(..., $inc)`) should be stored as indexed string fields.
4. **Boolean Expressions in `ORDER BY` / `SUM`:** `ward/app.py:280` (`ORDER BY o.status='closed'`) and `ward/agent.py:377` (`SUM(resolved_on IS NULL)`) rely on SQLite treating booleans as `0`/`1`. In MongoDB, use explicit status rank fields or `$cond` aggregation stages.

---

## 4. Reusable Business Logic vs. Database-Coupled Code

| Layer / Module | Reusability Classification | Assessment |
|---|---|---|
| `ward/risk.py` (`TYPES`, `KINDS`, `due_date`, `score`, `plan`) | **100% Pure / Reusable (requires rule updates)** | Zero DB or network imports; takes plain dicts/dates. Easily updated in place to SDD weights (`25/20/15/15/10/10/5`), bands (`0-24/25-49/50-74/75-100`), Rule B, Safety Exception, and Criticality Floor. |
| `ward/app.py` input & image helpers (`text`, `number`, `coordinate`, `save_photo`, `csrf_guard`, `headers`, `need`) | **Mostly Reusable** | `save_photo()`, `text()`, `number()`, `coordinate()`, and `csrf_guard` are DB-agnostic; only `current_user()` and `photo()` contain SQL queries that need repository abstraction. |
| `ward/agent.py` LLM transport (`_to_gemini_contents`, `_call_gemini`, `_call_anthropic`, `call_model`, `_run_loop` structure) | **Reusable** | API transport, tool schemas, and multi-turn loop logic are DB-independent once `run_tool()`, `run_chat_tool()`, `triage()`, `plan_all()`, and `chat_for_user()` call a persistence/repository layer instead of `con.execute(...)`. |
| `ward/service.py` (all functions except `Refused`, `today`, `to_geo`) | **Tightly Coupled to SQLite** | Business rules (order escalation monotonicity, verification side-effects, failure condition clamping) are interleaved directly with `sqlite3` SQL strings. Must be refactored onto PyMongo repositories + transaction helpers. |
| `ward/db.py` & `ward/schema.sql` | **Replaceable** | Pure SQLite infrastructure; replaced entirely by PyMongo client, collection validators, and indexes. |

---

## 5. Synthetic Dataset Inspection & Compatibility Gaps

Inspected `C2_16_Synthetic_Dataset.zip` (8 CSVs, dates relative to December 9, 2026, Visakhapatnam test coordinates):

| CSV File | Rows | Key Columns | Observations & Compatibility Gaps |
|---|---:|---|---|
| `assets.csv` | 150 | `asset_id`, `asset_type` (8 types), `location_name`, `ward` (15 wards), `latitude`, `longitude`, `installed_on`, `expected_life_years`, `asset_age_years`, `criticality` (2–5), `status`, `current_risk_score`, `current_risk_band` | Uses snake_case types (`streetlight`, `water_pump`, `drainage`, `fire_safety`, etc.) vs. Title Case in `risk.py` (`Streetlight`, `Fire extinguisher`). Stores real lat/lng (`17.7x, 83.2x-83.3x`) rather than `0..800 / 0..480` schematic `map_x, map_y`. Missing `exposed` boolean (represented instead inside `location_risk_norm`). |
| `users.csv` | 53 | `user_id`, `full_name`, `role`, `ward`, `skills`, `availability_status` | **5 roles:** `citizen`, `inspector`, `supervisor`, `technician`, `admin`. Differs from prototype (`public`, `employee`, `technician`, `admin`) and lacks `super_admin`, `username`, `password_hash`, and `supervisor_id` (technician-to-employee linkage). `ward` includes `'All Wards'` for admins/supervisors. |
| `inspections.csv` | 652 | `inspection_id`, `asset_id`, `inspection_date`, `inspector_id`, `findings`, `structured_findings`, `condition_rating`, `inspection_status`, `next_inspection_due` | **CRITICAL POLARITY CONFLICT:** Dataset `README.txt` states `condition_rating: 1 (best) to 5 (worst)` (confirmed by row `INSP-00001`: `"Major defect; repair required."` with `condition_rating=4`, and `INSP-00003`: `"No visible defect; operating normally."` with `condition_rating=1`). Prototype `risk.py` / `staff.jsx` uses `1 (Unsafe) .. 5 (Good)`. Migration must normalize this explicitly! |
| `complaints.csv` | 900 | `complaint_id`, `citizen_id`, `asset_id`, `category`, `description`, `location_name`, `ward`, `latitude`, `longitude`, `reported_at`, `status`, `duplicate_of_complaint_id` (55 non-empty), `matching_confidence`, `safety_hazard` | Matches target workflow (duplicate linking, confidence score, safety hazard flag), but **has no `photo` / attachment field** and all 900 rows have `asset_id` populated (no null/unmatched test rows). |
| `work_orders.csv` | 520 | `work_order_id`, `asset_id`, `source_complaint_id` (2 empty), `work_order_type` (5 types), `priority`, `risk_band_at_creation`, `assignee_id`, `created_at`, `due_date`, `status` (6 values), `resolved_at`, `resolution_notes`, `resolution_evidence`, `verified_by`, `supervisor_approval_required` | **Multiple open WOs per asset:** Need verification against SQLite's `one_open_order_per_asset` constraint (`status` values include `open`, `assigned`, `in_progress`, `overdue`, `completed`, `verified` — note there is no `closed` literal in `work_orders.csv`). `resolution_evidence` is an enum (`pending`, `photo_uploaded`, `inspection_note`, `test_result`), not a file path/URL. |
| `risk_scores.csv` | 150 | `risk_score_id`, `asset_id`, `calculated_at`, `risk_score`, `risk_band` (`Medium`: 39, `High`: 107, `Critical`: 4), 7 `*_norm` fields, `recurring_failure_flag`, `explanation` | Contains 1 snapshot per asset (`2026-12-09T00:00`) rather than historical time-series, and aligns 1:1 with SDD weights & bands. |
| `asset_history.csv` | 2,072 | `history_id`, `asset_id`, `event_type` (`inspection`: 652, `complaint`: 900, `work_order`: 520), `event_ref`, `timestamp`, `summary` | Union of inspections, complaints, and work orders; **contains zero explicit `failure` event records**, which the recurring-failure rule (`3+ failures in 6 months`) needs! Failure history must either be derived from defect inspections/corrective WOs or seeded explicitly. |
| `audit_log.csv` | 300 | `audit_id`, `actor_id`, `action` (8 action types), `target_id`, `timestamp`, `reason` | Covers 8 structured governance actions (`duplicate_linked`, `work_order_assigned`, `risk_recalculated`, `inspection_logged`, `complaint_classified`, `asset_created`, `resolution_verified`, `priority_overridden`), providing a strong base for the MongoDB `audit_logs` collection. |

---

## 6. Alignment Review: Existing Prototype vs. Target Workflow & Mentor Decisions

| Requirement Area | Current Prototype (`v2`) | Target PoC Requirement (SDD + Dec 9 Mentor + Workflow Diagram) |
|---|---|---|
| **User Hierarchy & Provisioning** | `admin`, `employee`, `technician`, `public`; `admin` creates users; `technician` links to global `team`. | `Super Admin / Admin`, `Employee` (Supervisor), `Technician`, `Citizen`; Admin creates Employee accounts; Technicians map to responsible Employees & geographical areas; Admin needs analytics/audit, not field GPS. |
| **Role-Specific UI & AI Chatbots** | `v2` implements `NAV` per role and `ROLE_TOOLS` (`chat_for_user`) per role (`public`, `technician`, `employee`, `admin`). | Must enforce **area/ward scoping** for Employees (`employee` currently sees all ward data in `/api/assets`, `/api/complaints`, and chatbot snapshots) and remove `ai_check` CV dependency in favor of HITL comparison. |
| **8 Categories (3 Deep PoC)** | All 8 types defined in `risk.TYPES`; 10 demo assets seeded. | 150-asset synthetic dataset covers all 8 types, with deep lifecycle demonstration on Streetlights, Water Pumps, and Drainage. |
| **4 Triggers & De-duplication** | Scheduler (`cycle`), Complaint, Inspection, Failure exist; no uncertain-match manual queue or duplicate complaint linking. | Must add AI classification + geo/ID match confidence threshold, manual linking escalation to Employee, and duplicate complaint merging (`duplicate_of_complaint_id`). |
| **Deterministic Risk Engine** | `24/21/15/20/10/5/5` weights; `35/50/70` bands; `failures >= 3` only. | Exact SDD `25/20/15/15/10/10/5` weights; `0-24 / 25-49 / 50-74 / 75-100` bands; Rule A + Rule B; **Safety Exception**; **Criticality Floor** (Fire-safety & Water pumps `>= Medium`). |
| **Assignment & Override** | Skill + team capacity auto-dispatch; `admin`-only manual team dropdown. | Geographical boundary / geofence / radius + skill + workload; linked Employee; Employee priority/assignment **override with mandatory logged reason**. |
| **Technician Execution** | View assigned WOs, submit final note + 1 photo. | View original citizen before-photos & GPS; submit **partial progress / blocked work** & escalate to Employee. |
| **HITL Verification & Closure** | Any `STAFF` verifies with note/replaced toggle; `check_photo` optional LLM call. | Compare before/after photos + notes + WO scope (no CV model); **mandatory Supervisor approval for High/Critical closures**, replacements, and retirements; preserve evidence on rejection. |
| **Database** | Local SQLite (`data/ward.db`). | **MongoDB (PyMongo)** with GeoJSON, structured collections, and multi-document transactions. |
