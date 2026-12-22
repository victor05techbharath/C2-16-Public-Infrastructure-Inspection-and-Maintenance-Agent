# C2-16 WardSense — Complete Staging Integration Gap Analysis & Implementation Plan

**Generated:** 2026-12-17  
**Branch Audited:** `feature/staging-db-and-deployment` (branched from `3a4eb5648a450fed7b75318d3851e3f0f1e23715`)  
**Upstream Migration Reference:** `origin/feature/mongodb-migration` (`b2359e9`)  
**Target Staging Database:** `c2_16_wardsense_staging` (isolated from protected `c2_16_wardsense`)  
**Audit Scope:** Investigation-only gap analysis across backend, MongoDB repositories/schemas, WorkOrder/Visakhapatnam dataset compatibility, AI agent, frontend, security, and testing. Zero source files, schemas, indexes, branches, or database documents were modified.

---

## 1. Executive Summary & Deployment Readiness Verdict

**Verdict: NOT READY FOR FULL APPLICATION DEPLOYMENT ON `c2_16_wardsense_staging` WITHOUT TARGETED INTEGRATION & COMPATIBILITY FIXES**

While the staging infrastructure, database isolation (`c2_16_wardsense_staging`), schema initialization (`14` collections, `57` non-`_id` indexes, `0` conflicts), dataset import (`4,820` validated documents across `11` collections), containerization (`Dockerfile`, `gunicorn.conf.py`, `wsgi.py`, `render.yaml`), and baseline tests (`96 passed, 3 skipped, 0 failed` backend; `5 passed, 0 failed` frontend) are verified and healthy on `feature/staging-db-and-deployment`, the application layer cannot yet run all user workflows end-to-end against MongoDB staging for two fundamental reasons:

1. **Unintegrated Phase 3B MongoDB Modules (`b2359e9` vs `3a4eb56`):** On the current `feature/staging-db-and-deployment` branch (`3a4eb56` base + staging/deployment hardening), `ward/app.py` still raises `NotImplementedError` (`503`) for complaints, inspections, failures, work orders, overview, analytics, and `/api/agent/chat`, and returns empty/partial responses on `/api/agent/run` and `/api/log`. Those handlers live on `origin/feature/mongodb-migration` (`b2359e9`) inside `ward/workflow_mongo.py`, `ward/work_order_mongo.py`, `ward/agent_mongo.py`, `ward/policy.py`, and `ward/provision.py`.
2. **Critical Visakhapatnam Staging Dataset Incompatibilities & Regressions in `b2359e9`:** Even if `b2359e9` were merged as-is, key workflows would fail against the imported `4,820` staging records and regress staging/production security:
   - **Numeric `<int:order_id>` Route & `int(raw_oid)` Coercion:** `app.py` uses `/api/orders/<int:order_id>/{submit,verify,assign,check-photo}`, and `workflow_mongo.py` / `agent_mongo.py` coerce `order_id` with `int(raw_oid)`. All `520` imported Visakhapatnam work orders have string `work_order_id` (`"WO-00001"`) and `legacy_order_id: null`, causing `404` / `service.Refused`.
   - **`legacy_teams` / `legacy_team_name` Coupling:** `WorkOrderRepo` (`work_order_mongo.py`), `UserRepo.resolve_team()` (`repositories.py`), and `MongoWorkflowService.submit_work_order()` (`workflow_mongo.py`) require `POLICY-DEFAULT.legacy_teams` or `areas.legacy_teams` and `users.legacy_team_name` / `work_orders.legacy_team_name`. Live staging records instead use `skills` + `assigned_area_ids` on technicians, `assignee_id` on work orders, and contain zero `legacy_teams` / `legacy_team_name` fields.
   - **Security, Deployment & AI Reliability Regressions in `b2359e9`:** `b2359e9` reverts `SECRET_KEY` env loading, `ProxyFix`, `SESSION_COOKIE_HTTPONLY`, `/api/health/live` & `/api/health/ready`, `AreaAssetRepo` `$unset` rollback, staging isolation guards/scripts, Gemini `x-goog-api-key` header auth + 429 retry/backoff + OpenRouter fallback in `ward/agent.py`, and breaks Windows Node 22 `npm test` via directory-argument invocation in `package.json`.

---

## 2. Current Branch, Working Tree & Staging Baseline Status

| Dimension | Verified State |
| :--- | :--- |
| Current branch | `feature/staging-db-and-deployment` (branched from `3a4eb5648a450fed7b75318d3851e3f0f1e23715`) |
| Protected branches untouched | `main`, `origin/feature/mongodb-migration` (`b2359e9`), PR #2 (`feature/unified-authentication` @ `dd170cd`), PR #3 |
| Staging database | `c2_16_wardsense_staging` (`4,820` documents across `11` populated collections; `maintenance_history`, `attachments`, `agent_logs` empty; `14` total collections; `57` non-`_id` indexes; `0` index conflicts) |
| Production protection | `c2_16_wardsense` isolated and untouched; `WARD_ENV=staging` runtime guards active |
| Latest baseline test run | Backend pytest: `96 passed, 3 skipped, 0 failed` (`45.04s`); Frontend node tests: `5 passed, 0 failed`; `npm run build` succeeds |
| Reports present | `staging_complete_integration_report.md`, `staging_import_execution_report.md`, `staging_schema_dry_run.json`, `staging_schema_init.json`, `staging_validation_report.md` |

---

## 3. Authentication Verification (Vincent's Unified Auth vs PR #2 Clarification)

Vincent has already implemented unified authentication across `ward/app.py`, `ward/repositories.py`, `frontend/src/main.jsx`, and `frontend/src/admin.jsx` (shared across `3a4eb56` and `b2359e9`). **PR #2 (`feature/unified-authentication`) was intentionally left unmerged and is NOT a requirement, dependency, or blocker.**

### Verified Unified Auth Capabilities on Current Branch
- **Unified Credential-Only Login (`POST /api/login`, `frontend/src/main.jsx` `Login`):** Single login form (`username` + `password`) with no role selector; authenticates against `UserRepo` in MongoDB mode, checks password hash and `status == "active"`, sets `session["user"]` (`SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SAMESITE="Lax"`), and dispatches to role dashboards (`overview` for `employee`/`admin`/`super_admin`, `orders` for `technician`, `complaints` for `public`).
- **Customer-Only Self-Registration (`POST /api/register`):** Always invokes `create_user(..., role="public")`, ignoring client-supplied role tampering.
- **Admin-Only Staff Provisioning (`POST /api/users` `@need("admin")` on `3a4eb56`, `@need(*ADMINS)` on `b2359e9`):** Supports `employee` and `technician` creation by admin (`b2359e9` additionally restricts `super_admin` provisioning in `UserRepo.create_user()` to `actor_role in ("super_admin", "system_cli")`).
- **DTO Hygiene:** `UserRepo._user_dto()` / `list_users()` omits `password_hash` from API responses.

### Remaining Auth-Adjacent Integration Gaps Identified
1. **Technician Team Dropdown Dependency in Admin UI (`admin.jsx:185` & `UserRepo.resolve_team`):**
   - **Current Behavior:** On `3a4eb56`, `admin.jsx` `Users` fetches team choices from `/api/overview` (which returns `503`), and `UserRepo.resolve_team()` (`repositories.py:235-255`) resolves technician teams from `POLICY-DEFAULT.legacy_teams` / `areas.legacy_teams`—neither of which exists in `c2_16_wardsense_staging`.
   - **Required Correction:** Adopt `b2359e9`'s dedicated `/api/work-order-teams` endpoint and update team resolution (see Section 6) to synthesize/fallback cleanly from `skills` / `assigned_area_ids` when `legacy_teams` is absent.
2. **`super_admin` Role & Password Change Route Missing on `3a4eb56`:**
   - **Current Behavior:** `3a4eb56` does not include `ADMINS = ("admin", "super_admin")`, `POST /api/account/password`, or `super_admin` guard in `UserRepo.create_user()`.
   - **Required Correction:** Port `ADMINS`, `POST /api/account/password`, and `UserRepo.create_user()` `super_admin` guard from `b2359e9`, while verifying `admin` vs `super_admin` RBAC tests pass.

---

## 4. `origin/feature/mongodb-migration` (`b2359e9`) Comparison & Divergence Matrix

Inspecting `git diff 3a4eb56..b2359e9` shows **28 modified/added files** delivering Phase 3B MongoDB workflow parity and Super Admin risk-policy features, alongside **staging/deployment files on `feature/staging-db-and-deployment`** that `b2359e9` lacks.

### New Backend & Frontend Modules Introduced in `b2359e9`
| Module (`b2359e9`) | Scope & Responsibility | Staging Integration Status |
| :--- | :--- | :--- |
| `ward/workflow_mongo.py` (`3,767` lines) | `AttachmentRepo` (GridFS + local fallback), `ComplaintRepo`, `InspectionFailureRepo`, `MongoWorkflowService` (complaints, duplicate clustering, risk recalc, inspections, failures, work order submit/verify/assign, overview, analytics, `run_structured_chat_action`) | **Missing on current branch**; requires `work_order_id` string support + `legacy_team_name` decoupling |
| `ward/work_order_mongo.py` (`539` lines) | `WorkOrderRepo` (team catalog, skill matching, dispatch queue, technician/officer filtering, escalation, `_order_dto`) | **Missing on current branch**; requires skill/area-based assignment fallback for Visakhapatnam dataset |
| `ward/agent_mongo.py` (`1,224` lines) | `ProviderCircuitState`, `MongoAgentCoordinator` (`execute_read_only_tool`, `chat_for_user`, `plan_all_for_user`) | **Missing on current branch**; requires `order_id` string handling in `assign_team` (`line 1051`) + AI transport preservation |
| `ward/policy.py` (`441` lines) | `RiskPolicyRepo` (MongoDB + SQLite dynamic policy versioning, `complaint_criticality_threshold`, audit trail) | **Missing on current branch**; adds 3 new fields to `risk_policies` / `risk_assessments` |
| `ward/provision.py` (`179` lines) | `provision_super_admin_sqlite`, `provision_super_admin_mongo` | **Missing on current branch** |
| `frontend/src/http.js`, `policyContract.js`, `complaintPayload.js` | HTTP wrapper supporting `method` (`PATCH`, etc.), risk-policy validation contract, complaint multipart/JSON builder | **Missing on current branch** |
| `tests/test_phase3b1_mongo.py`..`test_runtime_mongo.py`, `test_dynamic_complaint_policy.py`, `tests/frontend/*.test.mjs` | `11+8+11+5+5+8+8+9 = 65` backend tests + 3 new frontend test files | **Missing on current branch** |

---

## 5. Regressions in `b2359e9` That Must Be Preserved/Fixed During Integration

Blindly merging `b2359e9` into `feature/staging-db-and-deployment` would overwrite critical staging, security, deployment, and AI reliability hardening. Every item below **must be preserved** from `feature/staging-db-and-deployment`:

### Issue 5.1 — Hardcoded File-Based `SECRET_KEY`, Missing `ProxyFix`, and Missing `SESSION_COOKIE_HTTPONLY`
- **File Path:** `ward-asset-sentinel/ward/app.py` (compare `b2359e9:L88-100` vs current branch `ward/app.py`)
- **Class / Function:** `create_app()`
- **Current Behavior (`b2359e9`):** Reads `SECRET_KEY=key_file.read_text()` unconditionally (`app.py:90`), omits `ProxyFix`, and omits explicit `SESSION_COOKIE_HTTPONLY=True`. In multi-worker/container deployments without shared `key_file`, workers could diverge or fail; behind Render/reverse proxy, `request.scheme` / `remote_addr` lack proxy headers.
- **Expected Behavior:** Preserve current branch env-driven `SECRET_KEY` resolution (`SECRET_KEY` env var required/validated in production/staging with Gunicorn consistency), `ProxyFix`, and `SESSION_COOKIE_HTTPONLY=True`.
- **Required Correction:** When merging `ward/app.py` routes from `b2359e9`, keep the current branch's `create_app()` security/config header block intact.
- **Tests Needed:** Deployment & cookie/security header pytest suite (`SECRET_KEY` consistency, `HttpOnly` cookie flag, `ProxyFix` headers).

### Issue 5.2 — Loss of Kubernetes/Render Liveness & Readiness Probes
- **File Path:** `ward-asset-sentinel/ward/app.py` (`b2359e9:L1317-1358` vs current branch `L746-795`)
- **Class / Function:** `health_live()`, `health()` (`/api/health/live`, `/api/health/ready`, `/api/health`)
- **Current Behavior (`b2359e9`):** Only defines `/api/health`. Removes `/api/health/live` and `/api/health/ready`.
- **Expected Behavior:** Keep `/api/health/live`, `/api/health/ready`, and `/api/health` matching `Dockerfile` `HEALTHCHECK` and `render.yaml` health check paths.
- **Required Correction:** Retain current branch health endpoints when adopting `b2359e9` routes.
- **Tests Needed:** Health check tests for `/api/health/live`, `/api/health/ready`, `/api/health` in MongoDB staging mode.

### Issue 5.3 — `AreaAssetRepo.update_asset()` `$unset` Rollback Regression
- **File Path:** `ward-asset-sentinel/ward/repositories.py`
- **Class / Function:** `AreaAssetRepo.update_asset()`
- **Current Behavior (`feature/staging-db-and-deployment`):** Includes hardened `$unset` rollback handling for partial failures.
- **Expected Behavior:** Do not overwrite `AreaAssetRepo.update_asset()` rollback safety when porting `b2359e9`'s risk-policy snapshot hooks (`_build_persisted_risk_snapshot`).
- **Required Correction:** Merge only `_build_persisted_risk_snapshot`, `RiskPolicyRepo` threshold lookup, and `UserRepo.create_user()` `super_admin` guard cleanly onto current `ward/repositories.py`.
- **Tests Needed:** Asset update rollback unit test + dynamic policy snapshot test.

### Issue 5.4 — Staging Isolation Guards, Scripts, and Deployment Artifacts Not in `b2359e9`
- **File Paths:** `ward/mongo.py` (staging readiness & isolation guards, `_fts`/`_ftsx` text index audit comparison fix), `scripts/audit_mongo_staging.py`, `scripts/seed_staging_csv.py`, `scripts/import_staging_normalized.py`, `scripts/backup_staging_mongo.py`, `scripts/migrate_to_mongodb.py`, `Dockerfile`, `render.yaml`, `gunicorn.conf.py`, `wsgi.py`, `tests/test_staging_config.py`, `tests/test_deployment_config.py`
- **Current Behavior:** Exist exclusively on `feature/staging-db-and-deployment`.
- **Expected Behavior:** Preserve all staging isolation guards (`WARD_ENV=staging` enforcing `c2_16_wardsense_staging` and blocking `c2_16_wardsense`) and deployment artifacts untouched; only selectively fold `b2359e9`'s `risk_policies` schema additions into `ward/mongo.py` (see Section 8).
- **Tests Needed:** Re-run full `test_staging_config.py`, `test_deployment_config.py`, and read-only `scripts/audit_mongo_staging.py --live`.

### Issue 5.5 — AI Transport Hardening Lost in `b2359e9` (`ward/agent.py`)
- **File Path:** `ward-asset-sentinel/ward/agent.py` (current branch `L1-118, 515-620, 680-815` vs `b2359e9:L1-155`)
- **Class / Function:** `_call_gemini()`, `_call_openrouter()`, `call_model()`, `with_ai_runtime()`
- **Current Behavior (`b2359e9`):** Adds `with_ai_runtime(model, sim_mode)` for admin testing, **but lacks** `x-goog-api-key` header auth, Gemini `429` retry/backoff, and OpenRouter fallback (`_call_openrouter()`) present on the current branch.
- **Expected Behavior:** Both capabilities must coexist: retain current branch `_call_gemini()` (`x-goog-api-key`, retry/backoff), `_call_openrouter()`, and log redaction, while adding `with_ai_runtime()` override support from `b2359e9` into `call_model()` / `_call_gemini()`.
- **Tests Needed:** Unit tests with mocked Gemini `429`/`503` verifying retry, OpenRouter fallback, and `with_ai_runtime(sim_mode=...)` fault injection.

---

## 6. WorkOrderRepo, UserRepo & Visakhapatnam Dataset Compatibility Analysis

**Root Cause Summary:** The `4,820` imported Visakhapatnam staging records (`c2_16_wardsense_staging`) follow the **skill + area + assignee_id + string business-ID (`WO-00001`)** data model, whereas `b2359e9` (`WorkOrderRepo`, `UserRepo`, `MongoWorkflowService`, `MongoAgentCoordinator`, and Flask `/api/orders/<int:order_id>` routes) was built against the **legacy SQLite demo seed (`legacy_teams` / `legacy_team_name` / integer `legacy_order_id`)** model. **Imported staging records must NOT be altered; all compatibility fixes belong in the repository, service, and route layers.**

### Live `c2_16_wardsense_staging` Facts Verified
- **Technicians (`users` with `role: "technician"`):** Have `skills` (observed across fleet: `['cctv', 'civil', 'drainage', 'electrical', 'electronics', 'general', 'inspection', 'lighting', 'mechanical', 'pumps', 'roads']`), `assigned_area_ids` (`["AREA-WARD-01"]`), `supervisor_id`, `availability_status`, `workload_capacity`, `active_order_count`, and **`status: "disabled"`** for synthetic CSV accounts. They have **NO `legacy_team_name`**.
- **Work Orders (`work_orders`, 520 imported records):** Have string `work_order_id` (`"WO-00001"`), `legacy_order_id: null`, `asset_id`, `area_id`, `work_order_type`, `is_active_standard_order`, `status`, `assignee_id` (`"USR-0033"`), `supervisor_id`. `legacy_team_name` is `None` across all `520` records.
- **Policies & Areas (`risk_policies`, `areas`):** `POLICY-DEFAULT` has keys `['bands', 'criticality_floor_types', 'inspection_intervals_days', 'policy_id', 'updated_at', 'updated_by', 'version', 'weights']`; `areas` have keys `['active', 'area_id', 'boundary', 'center', 'dispatch_radius_meters', 'name', 'supervisor_ids', 'technician_ids', 'updated_at', 'ward_code']`. **Neither has `legacy_teams`.**

### Concrete Compatibility Blockers & Required Corrections

#### Issue 6.1 — Flask `<int:order_id>` Path Converter & `int(raw_oid)` Rejection of `"WO-00001"`
- **File Paths:**
  - `ward-asset-sentinel/ward/app.py` (`b2359e9:L747, 761, 777, 790`)
  - `ward-asset-sentinel/ward/workflow_mongo.py` (`b2359e9:L3589-3636` in `run_structured_chat_action`)
  - `ward-asset-sentinel/ward/agent_mongo.py` (`b2359e9:L1051` in `assign_team`)
- **Current Behavior:** Flask routes use `<int:order_id>`. `b2359e9`'s `WorkOrderRepo._order_dto` (`work_order_mongo.py:513`) returns `"id": o.get("legacy_order_id") if o.get("legacy_order_id") is not None else o["work_order_id"]`, so imported orders emit `"id": "WO-00001"`. When the frontend calls `POST /api/orders/WO-00001/submit` (or `/verify`, `/assign`, `/check-photo`), Flask returns **404 Not Found** because `"WO-00001"` is not an integer. Similarly, `run_structured_chat_action` (`complete_work_order`, `verify_work_order`, `assign_team`) and `agent_mongo.py:1051` force `int(raw_oid)` and raise `service.Refused("order_id must be a number.")`.
- **Expected Behavior:** Accept both integer legacy IDs (`"12"`) and string canonical IDs (`"WO-00001"`) across Flask routes, structured chat actions, and `MongoAgentCoordinator`.
- **Required Correction:**
  1. Change Flask routes in `ward/app.py` from `<int:order_id>` to `<order_id>` for `/submit`, `/verify`, `/assign`, and `/check-photo` (keeping SQLite compatibility by parsing/coercing `int` only inside the SQLite branch and rejecting non-numeric IDs cleanly with `400`/`Refused`).
  2. In `workflow_mongo.py` (`run_structured_chat_action`) and `agent_mongo.py:1051`, pass `str(raw_oid).strip()` directly to `WorkOrderRepo.get_by_legacy_or_business_id()` (supporting `"12"`, `"WO-12"`, and `"WO-00001"`).
- **Tests Needed:** Integration tests calling `/api/orders/WO-00001/{submit,verify,assign}` against seeded Visakhapatnam `work_orders` + SQLite regression test verifying invalid string IDs still fail cleanly in SQLite mode.

#### Issue 6.2 — `WorkOrderRepo` & `UserRepo` Hard Dependency on `legacy_teams` / `legacy_team_name`
- **File Paths:**
  - `ward-asset-sentinel/ward/work_order_mongo.py` (`b2359e9:L80-97` team catalog, `L396-405` `assign_work_order`, `L414-418` `list_orders`)
  - `ward-asset-sentinel/ward/repositories.py` (`UserRepo.resolve_team` at `L235-255`)
  - `ward-asset-sentinel/ward/workflow_mongo.py` (`b2359e9:L2045-2051` `submit_work_order`)
- **Current Behavior:**
  - Team catalog lookup checks only `POLICY-DEFAULT.legacy_teams` and `areas.legacy_teams` -> returns `[]` on staging (`work_order_mongo.py:82-86`, `repositories.py:235-255`).
  - `assign_work_order()` queries `{"role": "technician", "status": "active", "legacy_team_name": team_name}` -> finds zero imported Visakhapatnam technicians (who lack `legacy_team_name` and have `skills` / `assigned_area_ids`).
  - `list_orders()` for `technician` checks `actor.get("team")` -> `query["legacy_team_name"] = team` -> returns `[]` even if orders are assigned via `assignee_id == actor["user_id"]`.
  - `submit_work_order()` checks `wo_pre.get("legacy_team_name") != actor_team` -> raises `Refused("This job is not assigned to your team.")` even when `wo_pre.get("assignee_id") == actor["user_id"]`.
  - Additionally, imported synthetic technicians have `status: "disabled"` (by design in Phase 3 for security, so synthetic accounts cannot log in), meaning **active technician assignment in staging tests requires either newly admin-created active technicians or an explicit fallback rule for inactive/synthetic assignees**.
- **Expected Behavior:** Preserve `legacy_team_name` compatibility for demo/SQLite-migrated accounts while supporting Visakhapatnam skill/area-based teams and direct `assignee_id` ownership without editing imported DB records.
- **Required Correction:**
  1. **Team Catalog Fallback (`WorkOrderRepo.list_team_catalog` & `UserRepo.resolve_team`):** When `legacy_teams` is absent on `POLICY-DEFAULT` / `areas`, derive available team/specialty choices cleanly from active/distinct technician `skills` (mapped to canonical team labels or skill tokens) + support skill/team selection during admin user creation.
  2. **Technician Filtering & Ownership (`list_orders` & `submit_work_order`):** Match technician orders via `$or: [{"assignee_id": actor["user_id"]}, ...({"legacy_team_name": actor_team} if actor_team else {})]`. Authorize `submit_work_order()` if `wo_pre.get("assignee_id") == actor["user_id"]` **or** `(actor_team and wo_pre.get("legacy_team_name") == actor_team)`.
  3. **Assignment Resolution (`assign_work_order`):** Accept either `assignee_id` (user ID) or `team` name; when resolving by `team`, look up `status: "active"` technicians by `legacy_team_name == team` **or** `skills == normalized_team` (preferring matching `assigned_area_ids` and lowest `active_order_count`), and document clearly that synthetic imported technicians with `status: "disabled"` cannot execute live logins unless an active technician exists in that skill/area.
  4. **`_order_dto` (`work_order_mongo.py:513`):** Populate `"team"` cleanly from `o.get("legacy_team_name") or assignee_display_or_skill` so frontend tables (`Orders`) never render blank/null team badges on `"WO-00001"`.
- **Tests Needed:** Staging integration tests creating an active technician via `POST /api/users` with skill `"electrical"`, listing Visakhapatnam `"WO-00001"`-style orders, assigning via `team` and `assignee_id`, submitting completion as the assigned technician, and verifying ownership denial for another technician.

---

## 7. Complete Flask API Endpoint Classification Matrix

Classification reflects **Current Branch (`feature/staging-db-and-deployment`)** vs **Migration Branch (`b2359e9`)** vs **Live Staging (`c2_16_wardsense_staging`) Compatibility**:

| Endpoint | Method(s) | Current Branch Status | `b2359e9` Status | Live Staging Compatibility Verdict |
| :--- | :--- | :--- | :--- | :--- |
| `/api/login`, `/api/register`, `/api/logout`, `/api/me` | POST / GET | Fully implemented | Fully implemented (`super_admin` guard added) | **Working**; needs `super_admin` guard synced |
| `/api/account/password` | POST | Not implemented | Fully implemented | **Missing on current branch**; port from `b2359e9` |
| `/api/users` | GET, POST | Partially implemented (`resolve_team` fails on staging) | Partially implemented (`resolve_team` fails on staging) | **Failing compatibility** for technician `team` validation on staging |
| `/api/areas`, `/api/places` | GET | Fully implemented | Fully implemented | **Working** |
| `/api/assets`, `/api/assets/<asset_id>` | GET, POST, PATCH | Fully implemented (current branch has `$unset` fix) | Fully implemented (adds policy snapshot) | **Working**; merge policy snapshot without losing `$unset` fix |
| `/api/complaints` | GET, POST | **503 NotImplementedError** | Fully implemented (`ComplaintRepo`, GeoJSON, photos) | **Missing on current branch**; port `ComplaintRepo` + `MongoWorkflowService` |
| `/api/assets/<asset_id>/inspections` | POST | **503 NotImplementedError** | Fully implemented (`InspectionFailureRepo`) | **Missing on current branch** |
| `/api/assets/<asset_id>/failures` | POST | **503 NotImplementedError** | Fully implemented (`InspectionFailureRepo`) | **Missing on current branch** |
| `/api/work-order-teams` | GET | Not implemented (`404`) | Partially implemented (`legacy_teams` missing in staging) | **Failing compatibility** on staging (`[]` returned) |
| `/api/orders` | GET | **503 NotImplementedError** | Partially implemented (`technician` role returns `[]` without `team`) | **Failing compatibility** on staging without `assignee_id` fallback |
| `/api/orders/<order_id>/submit`, `/verify`, `/assign` | POST | **503 NotImplementedError** + `<int:order_id>` | Partially implemented (`<int:order_id>` + `legacy_team_name`) | **Failing compatibility** (`404` on `"WO-00001"` + team check) |
| `/api/orders/<order_id>/check-photo` | POST | **503 NotImplementedError** | **503 NotImplementedError** (`app.py:793`) | **Not implemented in MongoDB on either branch** |
| `/api/photos/<name>` | GET | **503 NotImplementedError** | Implemented (`AttachmentRepo` GridFS + local FS) | **Missing on current branch**; review auth before serving |
| `/api/overview`, `/api/analytics` | GET | **503 NotImplementedError** | Fully implemented | **Missing on current branch**; port from `b2359e9` |
| `/api/agent/chat` | POST | **503 NotImplementedError** | Partially implemented (`run_structured_chat_action` + `chat_for_user` fail on `"WO-*"` int cast; `record_triage`/`register_asset` `503`) | **Failing compatibility** + AI transport regression |
| `/api/agent/run` | POST | Stub (`handled=0` / no Mongo planning) | Implemented (`MongoAgentCoordinator.plan_all_for_user`) | **Missing on current branch** |
| `/api/log` | GET | Partial/empty in Mongo mode | Implemented (`agent_logs` query) | **Missing on current branch** |
| `/api/admin/risk-policy`, `/api/admin/risk-policy/audit` | GET, PATCH | Not implemented | Implemented (`RiskPolicyRepo`) | **Missing on current branch**; check staging validator `collMod` |
| `/api/settings`, `/settings/teams`, `/test-mongo`, `/export/<kind>`, `/reset-demo` | GET, POST | Not implemented | Implemented (`test-mongo` leaks `str(exc)` at `L1243`) | **Security fix needed** (`str(exc)` leak + confirm `reset-demo` blocks staging/prod) |
| `/api/health`, `/api/health/live`, `/api/health/ready` | GET | **Fully implemented** (current branch) | Only `/api/health` | **Preserve current branch probes** |

---

## 8. MongoDB Schema, Validator & Index Compatibility

- **Existing Staging State (`ward/mongo.py` on current branch):** `14` collections and `57` non-`_id` indexes initialized and verified with `0` index conflicts (including `_fts`/`_ftsx` text index check fix for `assets.txt_assets_search`). `additionalProperties` is **not set** (defaults to `true` across `build_collection_schemas()`).
- **Schema Diff in `b2359e9` (`ward/mongo.py:737-748`):** Adds 3 optional properties to `risk_policies`: `complaint_criticality_threshold`, `updated_by_role`, `policy_reason`.
- **Compatibility Impact:** Because `additionalProperties` is not `false`, `RiskPolicyRepo` writes in `b2359e9` (including `policy_id`, `policy_version`, `complaint_criticality_threshold` on `risk_assessments` and `assets.latest_risk`) will not fail validation immediately; however, keeping `ward/mongo.py` schemas aligned requires running a controlled `collMod` pass on `c2_16_wardsense_staging` using `wardsense_staging_init` (never `wardsense_staging_app`) after merging `b2359e9`'s `risk_policies` schema properties, while keeping the current branch's `_inspect_staging_schema_readiness_readonly()` fix.
- **Background Scheduler (`ward/app.py:1371-1395`):** Even in `b2359e9`, `start_scheduler()` remains explicitly disabled (`unsupported_in_phase_3a`) when `STORAGE_BACKEND != "sqlite"`. In Render (`ENABLE_SCHEDULER=0`), this is expected for non-leader HTTP workers, though scheduled periodic cycles require an explicit trigger (`/api/agent/run`) or dedicated worker job later.

---

## 9. AI Agent, Chatbot & Provider Reliability Findings

1. **Dual AI Implementation Gap (`ward/agent.py` vs `ward/agent_mongo.py`):**
   - `feature/staging-db-and-deployment`'s `ward/agent.py` has hardened provider transport (`x-goog-api-key` header, retry/backoff on `429`, `_call_openrouter()` fallback, redacted error logging), whereas `b2359e9`'s `ward/agent.py` lacks retry/OpenRouter fallback and adds `with_ai_runtime(model, sim_mode)`. Both must be merged cleanly.
2. **Structured Chat Actions vs Free-Text AI Chat (`workflow_mongo.py:3440-3767` & `agent_mongo.py`):**
   - `_KNOWN_CHAT_TOOLS` in `workflow_mongo.py` declares `"record_triage"` and `"register_asset"`, but `_SUPPORTED_STRUCTURED_ACTIONS` omits both, causing `NotImplementedError` (`503`) if triggered via `action.tool`.
   - `complete_work_order`, `verify_work_order`, and `assign_team` inside `run_structured_chat_action` (`workflow_mongo.py:3585-3644`) and `MongoAgentCoordinator.assign_team` (`agent_mongo.py:1051`) coerce `int(raw_oid)`, failing on Visakhapatnam `"WO-00001"` IDs.
   - `MongoAgentCoordinator` (`chat_for_user`) intentionally restricts free-text LLM tool calling in MongoDB mode to `READ_ONLY_TOOL_NAMES` (`list_ward_assets`, `list_complaints`, `list_my_work_orders`, `get_asset_history`), delegating write operations to deterministic structured wizard actions (`run_structured_chat_action`). Frontend (`AssistantPanel` in `common.jsx`) must remain aligned with this contract.
3. **Live LLM Verification Pending:** Neither branch has executed live Gemini/OpenRouter smoke tests against `c2_16_wardsense_staging` yet (pending key presence and merged `agent_mongo.py` + hardened `agent.py`).

---

## 10. Frontend Compatibility Findings

Inspecting `git diff 3a4eb56..b2359e9` across `frontend/src/` and `package.json` reveals:

| Component / File | Finding & Required Adjustment |
| :--- | :--- |
| `frontend/src/api.js` & `http.js` | `b2359e9` extends `api(path, body, method)` to support `PATCH` (needed for `/api/assets/<id>` and `/api/admin/risk-policy`). Current branch lacks `http.js`, `policyContract.js`, `complaintPayload.js`. |
| `frontend/src/main.jsx` | `b2359e9` updates `NAV`, `isStaff` (`super_admin`), and `NotificationBell`. Safe to merge once `/api/overview` & `/api/orders` work in MongoDB mode. |
| `frontend/src/admin.jsx` | `b2359e9` updates `Orders` to consume `/api/work-order-teams`, `Users` to support `super_admin` creation, and `Settings` for AI runtime + Mongo connection testing (`test-mongo`) + CSV export. Must guard UI for `check-photo` `503` or keep fallback clear, and fix `work-order-teams` staging emptiness. |
| `frontend/src/staff.jsx`, `public.jsx`, `common.jsx` | `b2359e9` wires `OfficerDashboard`, asset detail inspection/failure forms, `Report` (`complaintPayload.js`), `Complaints`, and `AssistantPanel` structured actions. Must ensure `Orders` / `AssistantPanel` pass string IDs (`"WO-00001"`) without `Number()` stripping/breaking them. |
| `package.json` (`npm test` Windows Node 22 bug) | **CRITICAL:** `b2359e9` sets `"test": "node --test tests/frontend"`. On Windows Node 22, passing a directory to `node --test` fails instead of executing `tests/frontend/*.test.mjs`. Current branch restricted `"test"` to `tests/frontend/geo.test.mjs`. **Fix:** List all 4 `.test.mjs` files explicitly in `package.json` (`geo.test.mjs`, `complaintPayload.test.mjs`, `riskPolicyContract.test.mjs`, `workOrderTeams.test.mjs`) or use a cross-platform test runner script, and rebuild `static/app.js` with `npm run build` (`npm ci --include=dev`). |

---

## 11. Security, Session & Data Integrity Audit

1. **Error Information Disclosure (`ward/app.py:1243` on `b2359e9`):** `POST /api/settings/test-mongo` returns `jsonify(ok=False, configured=True, error=str(exc))` — PyMongo exceptions can include hostnames, replica-set details, or URI metadata. **Must sanitize to a generic error code/message + server-side redacted log.**
2. **Attachment Photo Authorization (`ward/app.py:807` & `workflow_mongo.py` `AttachmentRepo`):** Verify `/api/photos/<name>` enforces authenticated access (`@need()`), path-traversal guards (`local_fs`), and strict lookup in GridFS without exposing raw internal exceptions.
3. **Ephemeral `/tmp/ward-data` on Render (`Dockerfile` / `render.yaml`):** Already documented in current branch deployment verification: local filesystem photo uploads outside GridFS do not survive container restarts. In MongoDB mode, ensure `AttachmentRepo` uses GridFS cleanly for uploaded inspection/complaint/work-order photos.
4. **Demo Reset Guard (`POST /api/settings/reset-demo` at `b2359e9:L1301`):** Must be **explicitly blocked** when `WARD_ENV` / `APP_ENV` is `staging` or `production`, or when connected to `c2_16_wardsense_staging` / `c2_16_wardsense`, so no admin click can wipe staging or production data.
5. **Session & CSRF Hardening:** Preserve `SECRET_KEY` env loading, `ProxyFix`, `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SAMESITE="Lax"`, `SESSION_COOKIE_SECURE` in HTTPS, and `X-Ward: 1` CSRF header checks.
6. **Staging/Production Isolation:** Preserve `WARD_ENV=staging` hard-locking to `c2_16_wardsense_staging` and explicit rejection of `c2_16_wardsense` across startup, `audit_mongo_staging.py`, `import_staging_normalized.py`, and `migrate_to_mongodb.py --sync-schema`.

---

## 12. Concrete Ordered Integration Plan

| Step | Action | Target Branch / Scope | Dependency / Safety Gate |
| :--- | :--- | :--- | :--- |
| **1** | Merge/cherry-pick Phase 3B backend modules **into a new integration branch or `feature/staging-db-and-deployment` after explicit team sign-off** (`workflow_mongo.py`, `work_order_mongo.py`, `agent_mongo.py`, `policy.py`, `provision.py`, `risk.py` updates) | Backend core | Keep `feature/staging-db-and-deployment` `mongo.py` isolation guards, `agent.py` transport, and deployment files intact |
| **2** | Reconcile `ward/mongo.py` (`risk_policies` 3 new optional validator properties) and `ward/repositories.py` (`_build_persisted_risk_snapshot`, `super_admin` guard, `$unset` fix preserved, `UserRepo.resolve_team` skill/area fallback) | Data & schema layer | Do NOT overwrite `_inspect_staging_schema_readiness_readonly()` text-index fix |
| **3** | Fix Visakhapatnam compatibility in `work_order_mongo.py`, `workflow_mongo.py`, `agent_mongo.py`, and `app.py` (`<order_id>` route converter, `str` `order_id` support, `assignee_id` ownership, `skills`/`assigned_area_ids` team catalog & assignment fallback) | Workflow & routes | Must work with `0` edits to existing `4,820` staging records |
| **4** | Reconcile `ward/agent.py` (keep `_call_openrouter`, `x-goog-api-key`, 429 retry/backoff + merge `with_ai_runtime`) and wire `/api/agent/chat` + `/api/agent/run` + `MongoAgentCoordinator` | AI reliability | Verify fallback when provider returns 429/503 |
| **5** | Reconcile `ward/app.py` security & operations: retain `SECRET_KEY`, `ProxyFix`, `SESSION_COOKIE_HTTPONLY`, `/api/health/{live,ready}`; sanitize `test-mongo` `str(exc)`; block `reset-demo` in `staging`/`production` | API & security | Zero secret/hostname leakage |
| **6** | Integrate frontend `b2359e9` modules (`http.js`, `policyContract.js`, `complaintPayload.js`, JSX updates), fix `package.json` `test` script for Node 22 Windows (`4` `.test.mjs` files), and rebuild `static/app.js` | Frontend & build | Run `npm ci --include=dev`, `npm test`, `npm run build` |
| **7** | Update `c2_16_wardsense_staging` `risk_policies` validator via `collMod` using `wardsense_staging_init` (only if schema diff applied), then run `audit_mongo_staging.py --live` | Live Atlas staging | Never touch `c2_16_wardsense`; keep `wardsense_staging_app` readWrite-only |
| **8** | Execute full verification (offline pytest + Windows Node frontend tests + non-destructive live staging API/workflow smoke tests + live Gemini/OpenRouter smoke check) | Full QA gate | Sign-off before staging/Render deployment |

---

## 13. File & Function Change Matrix

| File Path | Class / Function(s) | Change Summary |
| :--- | :--- | :--- |
| `ward/app.py` | `create_app()`, order routes, `health_live()`, `health()`, `test_mongo_connection()`, `reset_demo_data()` | Keep current security/health header; port `b2359e9` Mongo routes; change `<int:order_id>` -> `<order_id>`; sanitize `test-mongo` error; block `reset-demo` on staging/prod |
| `ward/work_order_mongo.py` | `WorkOrderRepo.list_team_catalog()`, `assign_work_order()`, `list_orders()`, `_order_dto()` | Add `skills`/`assigned_area_ids` team fallback; match technician via `assignee_id` OR `legacy_team_name`; populate `team` cleanly for `"WO-*"` |
| `ward/workflow_mongo.py` | `MongoWorkflowService.submit_work_order()`, `run_structured_chat_action()`, `verify_work_order()`, `assign_work_order()` | Authorize `submit_work_order` via `assignee_id == actor["user_id"]`; accept `"WO-*"` string IDs in chat actions; support/document `record_triage`/`register_asset` |
| `ward/repositories.py` | `UserRepo.resolve_team()`, `UserRepo.create_user()`, `AreaAssetRepo.update_asset()`, `_build_persisted_risk_snapshot()` | Preserve `$unset` rollback; port `super_admin` guard + risk snapshot; add skill/area fallback in `resolve_team()` |
| `ward/agent.py` | `_call_gemini()`, `_call_openrouter()`, `call_model()`, `with_ai_runtime()` | Merge `with_ai_runtime()` onto current branch retry/header/OpenRouter implementation |
| `ward/agent_mongo.py` | `MongoAgentCoordinator.assign_team()`, `chat_for_user()`, `plan_all_for_user()` | Replace `int(raw_oid)` (`L1051`) with string/legacy ID resolver |
| `ward/mongo.py` | `build_collection_schemas()` | Add `complaint_criticality_threshold`, `updated_by_role`, `policy_reason` to `risk_policies`; preserve all staging isolation & `_fts` fixes |
| `ward/policy.py`, `ward/provision.py`, `ward/risk.py` | `RiskPolicyRepo`, `provision_super_admin_*`, `score()` | Port cleanly from `b2359e9` |
| `frontend/src/*.js(x)` & `package.json` | `api.js`, `http.js`, `policyContract.js`, `complaintPayload.js`, `main.jsx`, `admin.jsx`, `staff.jsx`, `public.jsx`, `common.jsx`, `package.json` | Port UI updates, ensure `"WO-*"` string ID compatibility, fix Windows Node 22 `npm test`, rebuild `static/app.js` |

---

## 14. Comprehensive Test Strategy

1. **Offline Unit & Contract Suite (No Network/Prod):**
   - Retain all existing staging, deployment, risk, and migration tests (`96 passed` baseline).
   - Port & expand `b2359e9`'s `65` tests (`test_phase3b1_mongo.py`..`test_phase3b4c_planning_mongo.py`, `test_runtime_mongo.py`, `test_dynamic_complaint_policy.py`) plus new regression cases for:
     - `"WO-00001"` string `order_id` across `/api/orders/<order_id>/{submit,verify,assign}` and SQLite invalid-ID rejection.
     - `WorkOrderRepo` / `MongoWorkflowService` skill/area fallback and `assignee_id` authorization when `legacy_teams` / `legacy_team_name` are absent.
     - `POST /api/settings/test-mongo` error redaction and `POST /api/settings/reset-demo` staging refusal.
     - `ward/agent.py` `with_ai_runtime` + Gemini `429` retry + OpenRouter fallback.
2. **Frontend Unit & Build Checks:**
   - Run all 4 `.test.mjs` files (`geo.test.mjs`, `complaintPayload.test.mjs`, `riskPolicyContract.test.mjs`, `workOrderTeams.test.mjs`) on Node 22 Windows.
   - Verify `npm ci --include=dev && npm run build` produces `static/app.js` and `static/style.css` / `static/app.css` cleanly.
3. **Non-Destructive Live Staging Integration Verification (`c2_16_wardsense_staging`):**
   - Run `scripts/audit_mongo_staging.py --live` (`14` collections, `57` indexes, `0` conflicts, `4,820` baseline docs).
   - Execute read-only Flask test-client / live server smoke checks for all 4 roles (`public`, `employee`, `technician`, `admin` — plus `super_admin` if provisioned) across `/api/overview`, `/api/analytics`, `/api/work-order-teams`, `/api/orders`, `/api/complaints`, `/api/assets`, `/api/admin/risk-policy`, `/api/agent/chat`, `/api/health/live`, `/api/health/ready`.
   - Execute scoped synthetic write verification only in reversible/dedicated test records (never mutating or dropping imported Visakhapatnam records).

---

## 15. Priority, Dependencies & Effort/Complexity Breakdown

| Priority | Workstream | Dependencies | Complexity |
| :--- | :--- | :--- | :--- |
| **P0 (Critical Blocker)** | Port `workflow_mongo.py`, `work_order_mongo.py`, `agent_mongo.py`, `policy.py`, `provision.py` & resolve merge conflicts in `app.py`, `repositories.py`, `risk.py` | None (branch sync/merge step) | **High** |
| **P0 (Critical Blocker)** | Fix Visakhapatnam compatibility (`<order_id>` string IDs + `legacy_teams`/`assignee_id`/`skills` fallback) | P0 core merge | **Medium-High** |
| **P0 (Security Blocker)** | Preserve `app.py` staging `SECRET_KEY`, `ProxyFix`, `HttpOnly`, health probes; fix `test-mongo` error leak & `reset-demo` guard | P0 `app.py` merge | **Low-Medium** |
| **P1 (High)** | Merge `ward/agent.py` AI transport (`x-goog-api-key`, retry, OpenRouter fallback, `with_ai_runtime`) & verify live AI | P0 `agent_mongo.py` | **Medium** |
| **P1 (High)** | Merge frontend updates, fix Windows Node 22 `package.json` test script, rebuild `static/app.js` | P0 backend API parity | **Medium** |
| **P2 (Medium)** | Sync `risk_policies` optional validator properties on `c2_16_wardsense_staging` via `wardsense_staging_init` + full regression & live smoke verification | P0–P1 complete | **Low-Medium** |
| **P3 (Post-Staging / Optional)** | Migrate `/api/orders/<order_id>/check-photo` (`503` on both branches) and MongoDB distributed background scheduler (`start_scheduler`) | Stable staging app | **Medium** |

---

## 16. Non-Goals & Strict Safety Guardrails Confirmed

- **PR #2 (`feature/unified-authentication`) Excluded:** Confirmed obsolete/superseded by Vincent's unified authentication on `main`/`3a4eb56`; will NOT be merged, cherry-picked, or modified.
- **No Mutating Actions Performed During This Audit:** Zero edits to code, schemas, indexes, `.env`, or Git branches/commits; zero writes to `c2_16_wardsense_staging` (`4,820` docs preserved) or `c2_16_wardsense` (protected production database untouched).
- **Imported Dataset Preserved:** Existing `4,820` Visakhapatnam records will not be altered to fit legacy demo fields; all compatibility fixes target application/repository code.

---

## 17. Implementation & Verification Summary (Completed on `feature/staging-db-and-deployment`)

### Implemented Changes
1. **Selective Phase 3B Integration (`origin/feature/mongodb-migration` @ `b2359e9`):**
   - Ported `ward/workflow_mongo.py`, `ward/work_order_mongo.py`, `ward/agent_mongo.py`, `ward/policy.py`, `ward/provision.py`, `ward/risk.py`, `ward/service.py`, `ward/db.py`, `ward/schema.sql`, `run.py`, `seed.py`, and frontend sources (`frontend/src/http.js`, `policyContract.js`, `complaintPayload.js`, JSX components, `static/style.css`) plus Phase 3B/policy/frontend tests.
   - Preserved current-branch hardening: env `SECRET_KEY`, `ProxyFix`, `SESSION_COOKIE_HTTPONLY=True`, `/api/health/live`, `/api/health/ready`, `AreaAssetRepo.update_asset()` `$unset` rollback, staging isolation guards (`ward/mongo.py`), deployment files, and Gemini `x-goog-api-key` + 429 retry/backoff + OpenRouter fallback (combined with `with_ai_runtime` in `ward/agent.py`).
2. **Visakhapatnam Dataset & String Work-Order Compatibility:**
   - Updated Flask order routes (`ward/app.py`), `run_structured_chat_action` (`ward/workflow_mongo.py`), and `MongoAgentCoordinator._execute_planning_tool` (`ward/agent_mongo.py`) to accept canonical string IDs like `"WO-00001"` while preserving SQLite integer validation.
   - Implemented `resolve_legacy_or_skill_teams()` (`ward/repositories.py`) and skill/assignee fallbacks across `UserRepo.resolve_team()`, `WorkOrderRepo`, `MongoWorkflowService`, and `formatOrderId()` (`frontend/src/common.jsx`, `admin.jsx`, `staff.jsx`) so imported staging work orders and skill-based technicians operate without requiring `legacy_teams` or `legacy_team_name`, while keeping `status: "disabled"` accounts blocked.
3. **Security, Config & Build Hardening:**
   - Sanitized `POST /api/settings/test-mongo` error output (`ward/app.py`) to prevent exception/URI leakage.
   - Blocked `POST /api/settings/reset-demo` in MongoDB mode and in `staging`/`production` environments.
   - Added optional `risk_policies` properties in `ward/mongo.py` code (without modifying live staging validators or indexes).
   - Updated `.gitignore` rules, `.env.example` placeholders, and `package.json` (`test` script explicitly runs all 4 `.test.mjs` files on Windows Node 22) and rebuilt `static/app.js` / `static/app.css`.

### Verification Results (Post-Final Edit)
- **Backend `pytest` (isolated `ward-asset-sentinel/.venv`):** **`149 passed, 6 skipped, 0 failed`** (`108.09s`; 6 gated live `MONGO_TEST_URI`+`MONGO_TEST_DB_NAME` tests skipped by design). Includes new `tests/test_visakhapatnam_staging_compat.py` (`4 passed`).
- **Frontend `npm test` (Windows Node 22):** **`13 passed, 0 failed`** across all 4 `.test.mjs` suites (`geo.test.mjs`, `complaintPayload.test.mjs`, `riskPolicyContract.test.mjs`, `workOrderTeams.test.mjs`).
- **Frontend Build (`npm run build`):** Succeeded (`static/app.js` `452.2kb`, `static/app.css` `15.2kb`).
- **Live Staging Audit (`scripts/audit_mongo_staging.py --live`):** Verified `c2_16_wardsense_staging` isolation (`14` collections, `57` indexes, `0` index conflicts, `4,820` baseline docs untouched, `c2_16_wardsense` protected; expected read-only `validator_mismatches: ["risk_policies"]` reported since live `collMod` was intentionally withheld).
- **Read-Only Live Staging Flask Probes:** Verified `200` on `/api/health/live`, `/api/health/ready`, `/api/health`, `/api/me`, `/api/areas` (`15`), `/api/places` (`150`), `/api/assets` (`150`), `/api/assets/SL-0001`, `/api/complaints` (`900`), `/api/orders` (`520`), `/api/overview`, `/api/analytics`, `/api/work-order-teams` (`13`), `/api/log`, `/api/users` (`53`), `/api/admin/risk-policy`, `/api/admin/risk-policy/audit`, `/api/settings`, `/api/settings/test-mongo`, `/api/agent/chat` read/fallback actions; `401` on unauthenticated protected routes; `400` on `/api/settings/reset-demo`; `503` on `/api/orders/WO-00001/check-photo`.
- **AI Provider Note:** No live `GEMINI_API_KEY` or `OPENROUTER_API_KEY` is configured in `.env`, so live provider calls were not executed; fallback/retry behavior was verified via mocked unit tests (`test_ai_reliability.py`, `test_visakhapatnam_staging_compat.py`) and rule-fallback probes.

---

## 18. Release Candidate Closure (`integration/staging-release-candidate`, 2026-12-21)

Further integration on `integration/staging-release-candidate` (branched from `02aa54b`) closes the remaining application-level items noted in Sections 3, 6, 8, and 11–17:
- **Unified Auth Ported to Both Backends:** Added `email`, `phone`, `must_change_password`, `session_version`, and sparse `uidx_users_email` (`58` non-`_id` indexes across `14` collections in `ward/mongo.py`), SQLite column upgrades (`ward/schema.sql`, `ward/db.py`), strong password validation, `PASSWORD_CHANGE_REQUIRED` gating + `/api/change-password`, `PATCH /api/users/<id>`, `POST /api/users/<id>/reset-password`, and `ForcePasswordChange` / Admin `Users` UI.
- **Visakhapatnam Work-Order Capacity Fixed:** `WorkOrderRepo` resolves active imported orders without `legacy_team_name` via `assignee_id` + asset required skill (`_SKILL_SYNONYMS`), preventing double-counting across multi-skill technicians.
- **Scheduled MongoDB Planning Added:** Implemented `scripts/run_planning_cycle.py` with `LOCK::planning_cycle` lease locking and `wardsense-staging-planner` Render Cron Job in `render.yaml` (`ENABLE_SCHEDULER=0` preserved on web workers).
- **MongoDB Complaint Triage & Security Fixes:** Added out-of-transaction `triage_complaint()` with safe deterministic fallback, `sanitize_csv_cell()` formula neutralization across all CSV exports, strict non-placeholder `SECRET_KEY` (`>=16` chars) enforcement in `staging`/`production`, and runtime `Settings`/`Profile` `api()`/`useAction` call fixes in `frontend/src/admin.jsx` and `frontend/src/public.jsx` (verified with `0` console errors and `0` unexpected HTTP `>=400` responses in Chromium against isolated in-memory MongoDB storage).
- **Remaining Live Operational Gates:** Executing `migrate_to_mongodb.py --sync-schema` (`collMod`) on live `c2_16_wardsense_staging` via `wardsense_staging_init` (for `uidx_users_email` and updated `users`/`risk_policies` validators), verifying `c2_16_wardsense_staging` end-to-end against live Atlas, running live Gemini/OpenRouter smoke tests, and completing live Render deployment/cron validation.
