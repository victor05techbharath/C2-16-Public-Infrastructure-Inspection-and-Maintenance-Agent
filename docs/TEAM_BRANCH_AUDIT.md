# C2-16 WardSense — Team Branch Audit, Staging Preflight & Compatibility Report

**Original Audit Date:** 2026-12-17
**Reconciliation Update:** 2026-12-21 (`integration/staging-release-candidate`, branched from `origin/feature/staging-db-and-deployment` @ `02aa54b`)
**Scope:** Historical Dec 17 multi-branch audit (`main`, `feature/staging-db-and-deployment`, `origin/feature/mongodb-migration`, `origin/feature/unified-authentication`) plus reconciliation status of `integration/staging-release-candidate`. Zero merges into `main`, history rewrites, or live `c2_16_wardsense` mutations were performed.

---

## 0. Release Candidate Reconciliation Addendum (`integration/staging-release-candidate`, 2026-12-21)

Since the initial Dec 17 audit:
- `origin/feature/staging-db-and-deployment` (`02aa54b`) integrated `origin/feature/mongodb-migration` (`a16c8b6` + Shanmukh's `b2359e9` frontend/Settings/Top-5 work) alongside Victor's Visakhapatnam compatibility, deployment, and AI reliability work.
- `integration/staging-release-candidate` closes the remaining pre-release gaps without discarding any contributor workstream:
  1. **Unified Authentication Reconciled Across SQLite & MongoDB:** Ported `email`/`phone`/`must_change_password`/`session_version` columns/fields (`users`), sparse unique email index (`uidx_users_email`, bringing total non-`_id` indexes to `58` across `14` collections), `identifier` (username or email) login, validated citizen registration, strong password rules (min 8 chars + letter + digit), `POST /api/change-password` enforcement (`403 PASSWORD_CHANGE_REQUIRED`), admin `PATCH /api/users/<id>` & `POST /api/users/<id>/reset-password`, session invalidation via `session_version`, `ForcePasswordChange` screen, and Admin `Users` management table.
  2. **Visakhapatnam Work-Order Capacity & Multi-Skill Fix:** `WorkOrderRepo` (`list_work_order_teams`, `ensure_capacity_counter_synced`, `assign_work_order`, `_dispatch_queued_orders`, `verify_work_order`, `_prune_provably_dead_slots`) resolves active imported orders lacking `legacy_team_name` via `assignee_id` + asset required skill (`_SKILL_SYNONYMS`), preventing multi-skill technician double-counting and ensuring capacity parity.
  3. **Scheduled MongoDB Planning Runner:** Added `scripts/run_planning_cycle.py` with lease lock `LOCK::planning_cycle` in `counters` and Render cron `wardsense-staging-planner` in `render.yaml` (`ENABLE_SCHEDULER=0` preserved on web workers).
  4. **MongoDB Complaint Triage & Security Hardening:** Added `MongoWorkflowService.triage_complaint` (Gemini/OpenRouter call outside MongoDB transactions with safe deterministic fallback) wired into `POST /api/complaints` and chat `submit_complaint`; neutralized CSV formula injection (`sanitize_csv_cell`); enforced explicit `SECRET_KEY` (non-placeholder, `>=16` chars) in `staging`/`production`; fixed Settings & Profile `useAction`/`api()` runtime bug in `frontend/src/admin.jsx` and `frontend/src/public.jsx`; replaced cluster-like test literals with RFC `.example.mongodb.net` names.
- **Unresolved Live Gates:** No GitHub Actions CI workflows exist in `.github/workflows/`; live Atlas `c2_16_wardsense_staging` `collMod` for the `58`th index/updated schemas (`users`, `risk_policies`) and live hosted Render/provider checks remain unexecuted on this workstation (local `.env` points to `c2_16_wardsense` and was left untouched). See Section 16 of the final release-readiness summary and `docs/DEPLOYMENT.md`.

---

## 1. Executive Summary

- **MongoDB Staging Preflight:** **READY WITH CONDITIONS** for live initialization approval. Local `ward-asset-sentinel/.env` is Git-ignored and targets `c2_16_wardsense_staging` using runtime user `wardsense_staging_app`. Read-only live audit confirms Atlas authentication, ping, replica set (`atlas-z29b8g-shard-0`), transaction support (`true`), zero access to protected `c2_16_wardsense`, and `14` expected collections / `57` non-`_id` indexes ready. However, `MONGO_INIT_URI` is **not** implemented in any codebase script (all scripts read `MONGO_URI`), so `wardsense_staging_init` has not yet been tested live in this environment. Schema init (`--sync-schema --dry-run`) and dataset importer dry-run (`4,820` docs across `11` collections, `0` schema errors, `0` rejected) passed offline.
- **Branch Integration & Deployment Readiness:** Each branch passes its own isolated backend test suite, but **the repository is NOT yet ready for combined deployment** because three parallel development streams have diverged significantly:
  1. `origin/feature/mongodb-migration` (`b2359e9`, PR #3, shared by Vincent & Shanmukh) completed end-to-end MongoDB workflow services (`workflow_mongo.py`, `work_order_mongo.py`, `agent_mongo.py`, `policy.py`, `provision.py`) and `super_admin` policy/settings UI, **but lacks** `SECRET_KEY` env loading (`app.py` hardcodes reading `DATA_DIR/secret.key`), `ProxyFix`, Render/Docker deployment config, `WARD_ENV` staging isolation, AI OpenRouter fallback, and header-based Gemini auth; its `npm test` script also fails on Windows Node 22 (`MODULE_NOT_FOUND` on directory path `tests/frontend`).
  2. `origin/feature/unified-authentication` (`dd170cd`, PR #2, Victor Komal) implements 4-role unified login (`email`/`username`), customer registration, mandatory temp-password change, and admin user CRUD, **but is SQLite-only** (`con()`) with no `UserRepo`/MongoDB support or `super_admin` role awareness.
  3. `feature/staging-db-and-deployment` (`3a4eb56` + uncommitted staging/AI/backup/deployment deliverables) is **7 commits behind `b2359e9`**, so its runtime MongoDB routes only cover auth, areas, assets, and health checks until combined with `b2359e9`'s workflow services.

---

## 2. Branch Inventory & Verified Authorship

| Branch / Ref | Commit SHA | Last Commit Date | Verified Commit Authors (History Inspection) | PR Status | Base Relationship |
|---|---|---|---|---|---|
| `main` (`origin/main`) | `cbe8661c2c4e33b16de5c45da0cd2deebe9b4234` | 2026-12-10 | Vincent John Mark Dondapati (`10ed328`, `cbe8661`), Shanmukh (`60adfb8`, `6dff373`), Victor (`5d2e787`) | PR #1 Merged | Baseline |
| `feature/staging-db-and-deployment` (local HEAD + uncommitted work) | `3a4eb5648a450fed7b75318d3851e3f0f1e23715` | 2026-12-15 | Branched from Vincent's `3a4eb56`; uncommitted staging/dataset/backup/AI/deploy work by Victor | None (uncommitted local) | Behind `b2359e9` by 7 commits |
| `origin/feature/mongodb-migration` | `b2359e93657a781b268adaa2c3f289d4004c3d9f` | 2026-12-16 | **Shared branch:** Vincent John Mark Dondapati (`548e8f1`..`131d6ca`, `6d741be`, `a16c8b6`) + `shanmukh-art` (`e8b292c`, `789e807`, `b2359e9`) | PR #3 Open (`MERGEABLE`) | Ahead of `main` by 16 commits |
| `origin/feature/unified-authentication` | `dd170cdddb3278b842e36964bca0bba8bf438d17` | 2026-12-10 | Victor Komal (`16c8813`, `dd170cd`) | PR #2 Open (`MERGEABLE`) | Ahead of `main` by 2 commits |

> **Ownership Note:** Contrary to naming assumptions, `origin/feature/mongodb-migration` is actively co-authored by **both** Vincent (MongoDB runtime, GIS Leaflet migration, complaints/inspections/work-orders/planning backend, risk policy core) and Shanmukh (Super Admin UI/risk-policy integration, AI draft approval, Top 5 settings, password controls), while `origin/feature/unified-authentication` was authored by Victor Komal on Dec 10 and awaits reconciliation with `b2359e9`.

---

## 3. Individual Branch Test Results (Isolated Environments)

Tested in clean detached temporary worktrees (`wt_main`, `wt_mongo`, `wt_auth`) and the local `feature/staging-db-and-deployment` workspace using offline/mocked backends and fresh temp directories (zero production/staging mutations):

| Branch | Backend Pytest Result | Skipped Tests Explanation | Frontend Build (`npm run build`) | Frontend Tests (`npm test`) | Startup / Smoke Check |
|---|---|---|---|---|---|
| **`main` (`cbe8661`)** | **`25 passed, 1 skipped, 0 failed`** (`10.91s`) | 1 skipped (`test_mongo.py:316` — `MONGO_TEST_URI` unset) | **Passed** (`static/app.js` `269.3kb`) | *Not defined in `package.json`* | Tested via `test_app.py` |
| **`origin/feature/unified-authentication` (`dd170cd`)** | **`30 passed, 1 skipped, 0 failed`** (`18.55s`) | 1 skipped (`test_mongo.py:320` — `MONGO_TEST_URI` unset) | **Passed** (`static/app.js` `288.5kb`) | *Not defined in `package.json`* | `create_app` `/api/me`, `/`, `/static/app.js` -> `200` |
| **`origin/feature/mongodb-migration` (`b2359e9`)** | **`97 passed, 6 skipped, 0 failed`** (`89.35s`) | 6 skipped (`MONGO_TEST_URI` / `MONGO_TEST_DB_NAME` unset in `test_mongo.py`, `test_phase3b1_mongo.py`, `test_phase3b2_mongo.py`, `test_phase3b3_mongo.py`, `test_phase3b4a_mongo.py`, `test_runtime_mongo.py`) | **Passed** (`static/app.js` `451.9kb`, `static/app.css` `15.2kb`) | **`npm test` FAILED** on Windows Node 22 (`MODULE_NOT_FOUND` on directory `tests/frontend`); direct `node --test tests/frontend/*.test.mjs` **Passed (`13 passed, 0 failed`)** | `create_app` `/api/health`, `/api/me`, `/`, `/static/app.js` -> `200` |
| **`feature/staging-db-and-deployment` (`3a4eb56` + local)** | **`92 passed, 3 skipped, 0 failed`** (`36.67s`) | 3 skipped (`MONGO_TEST_URI` unset in `test_mongo.py`, `test_phase3b1_mongo.py`, `test_runtime_mongo.py`) | **Passed** (`static/app.js` `429.3kb`, `static/app.css` `15.2kb`) | **`5 passed, 0 failed`** (`119.30ms`, explicit `geo.test.mjs` target) | `wsgi.py` `/api/health`, `/live`, `/ready`, `/`, `app.js`, `app.css` -> `200` |

---

## 4. MongoDB Staging Preflight & Initialization Audit

### Env Var & Connection Configuration Findings
- **`MONGO_INIT_URI` Not Supported Yet:** Code inspection of `ward/mongo.py` (`MongoConfig.from_env`, `resolve_staging_only_config`), `scripts/audit_mongo_staging.py`, `scripts/migrate_to_mongodb.py`, and `scripts/import_staging_normalized.py` confirms all tools read **only** `MONGO_URI` (or `MONGO_TEST_URI` in test mode) plus `MONGO_DB_NAME`, `WARD_ENV`, `APP_ENV`, and pool/timeout settings.
- **`MONGO_DB_NAME` Behavior:** `MONGO_DB_NAME` does **not** silently override a different DB path in `MONGO_URI`; in staging mode, `MongoConfig.from_env()` strictly enforces equality (`c2_16_wardsense_staging`) and aborts before client construction on mismatch, placeholder `<...>` tokens, `c2_16_wardsense`, or system DBs (`admin`, `local`, `config`).
- **`.env` Integrity:** `ward-asset-sentinel/.env` was preserved untouched, remains Git-ignored (`git check-ignore` verified), and targets `c2_16_wardsense_staging` as `wardsense_staging_app`.

### Read-Only Live Audit (`scripts/audit_mongo_staging.py --live` with `wardsense_staging_app`)
- **Connection & Ping:** `ok: true`, `ping: 1`, `is_replica_set: true` (`atlas-z29b8g-shard-0`), **`transactions_supported: true`**.
- **Effective Database & Isolation:** `c2_16_wardsense_staging`; `isolated_to_staging_only: true`, `overbroad_or_production_roles: []`, `protected_resource_privileges: []`.
- **Authenticated User & Roles:** `wardsense_staging_app` (`db: "admin"`) holds `readWrite` strictly on `c2_16_wardsense_staging`, intentionally missing `collMod`.
- **Live Schema Readiness:** `existing_collections: []`, `missing_collections`: all `14` expected collections, `init_database_safe_to_run: true`.
- **`wardsense_staging_init` Status:** **UNVERIFIED live** in this automated session because `MONGO_INIT_URI` is unsupported by the scripts and the initialization password must be supplied safely via local terminal prompt (never in chat) without overwriting `.env`.

### Dry-Run Outputs
- **`migrate_to_mongodb.py --sync-schema --dry-run`:** `{"action": "sync_schema", "dry_run": true, "collections": 14, "expected_non_id_indexes": 57}` (zero DB writes).
- **`import_staging_normalized.py` (default dry-run):** Validated **`4,820`** hydrated BSON UTC documents across `11` collections for target `c2_16_wardsense_staging` (`dry_run: true`, zero DB writes).

---

## 5. Dataset Validation Summary (`C2_16_Synthetic_Dataset/` -> Staging Normalized)

- **Source CSV Rows Verified (`4,797` total):** `users.csv` (`53`), `assets.csv` (`150` across 15 Visakhapatnam test wards `Ward 1`–`Ward 15`), `inspections.csv` (`652`), `complaints.csv` (`900`), `work_orders.csv` (`520`), `risk_scores.csv` (`150`), `asset_history.csv` (`2,072`), `audit_log.csv` (`300`). Source `README.txt` marks coordinates as fictionalized Visakhapatnam test data.
- **Normalized Output (`data/staging_normalized/`, `4,820` docs across `11` collections):** Derived `15` `areas` (`AREA-W01`..`AREA-W15`), `1` `risk_policies` (`POLICY-DEFAULT`), and `7` `counters`; **0 rejected records**, **0 `$jsonSchema` validation errors**.
- **512 Preserved Warnings:** `268` `work_orders/wo_created_before_source_complaint`, `216` `work_orders/superseded_open_standard_order` (resolved deterministically by keeping 134 active standard orders + 72 open make-safe tasks), `28` `complaints/dup_reported_before_parent`.

---

## 6. Authentication Review (PR #2 vs Shared `b2359e9`)

| Capability | `unified-authentication` (`dd170cd`, PR #2) | `mongodb-migration` (`b2359e9`, PR #3) | Gap / Conflict |
|---|---|---|---|
| **Unified Login** | `identifier` (email or username), `remember`, `is_active` check, `/login` & `/register` SPA routes | `username`-only login (`MONGO_URI` `UserRepo` + SQLite) | `dd170cd` lacks MongoDB `UserRepo`; `b2359e9` lacks email login/UI routes |
| **Customer Self-Registration** | `POST /api/register` validates email, phone, password strength, confirm password; blocks privileged roles with `403` | `POST /api/register` accepts `username`, `name`, `password` only | API contract divergence |
| **Mandatory Temp Password Change** | `must_change_password` DB flag + `POST /api/change-password` enforcement (`403 PASSWORD_CHANGE_REQUIRED`) | Voluntary `POST /api/account/password` only | Different endpoint paths & rules |
| **Admin User Management** | `POST /api/users` (generates temp password, blocks admin creation `403`), `PATCH /api/users/<int:user_id>`, `POST /api/users/<int:user_id>/reset-password` | `POST /api/users` supports 5 roles including `super_admin` (`403` if non-`super_admin`), returns `id` | `dd170cd` uses SQLite integer IDs and excludes `super_admin`; MongoDB `users` schema lacks `email`/`phone`/`must_change_password` fields & email index |
| **Demo Accounts & Security** | All 4 SQLite demo accounts verified (`test_auth.py`); zero passwords in `app.js` / `/api/me` | Demo accounts preserved + CLI `provision.py` for `super_admin` | Compatible once reconciled in `UserRepo` + `app.py` |

---

## 7. MongoDB Migration & Dataset Compatibility Review

- **Completed in `b2359e9` (not present on `3a4eb56`):** `MongoWorkflowService` (`workflow_mongo.py`), `WorkOrderRepo` (`work_order_mongo.py`), `MongoAgentCoordinator` (`agent_mongo.py`), `RiskPolicyRepo` (`policy.py`), and `GridFS` attachment storage (`attachments`).
- **Critical Compatibility Gap with Visakhapatnam Normalized Dataset:** `WorkOrderRepo._resolve_team_catalog()` (`ward/work_order_mongo.py:80-97`) discovers maintenance teams strictly from `legacy_teams` arrays embedded in `risk_policies` (`POLICY-DEFAULT`) or active `areas` documents. Our Phase 3 normalized Visakhapatnam dataset (`data/staging_normalized/`) seeds technician `skills` on `users` without `legacy_teams` catalogs on `areas`/`POLICY-DEFAULT` — causing `_resolve_team_catalog()` to return `{}` during manual assignment or auto-dispatch until bridged.
- **`risk_policies` Convention Variance:** `b2359e9` writes `bands` as `{"Low": [0, 24], ...}`, `inspection_intervals_days` using snake_case keys, and adds optional `complaint_criticality_threshold`, `updated_by_role`, `policy_reason`. Staging CSV normalization writes `bands` as `{"Critical": 75, ...}` with display asset keys. `policy_to_dto()` handles missing `complaint_criticality_threshold` gracefully via default `70`, making them **COMPATIBLE WITH CHANGES**.
- **Compensating Rollback Defect Fix:** Our local `feature/staging-db-and-deployment` fixed `AreaAssetRepo.update_asset` to `$unset` newly added fields on compensating rollback; `b2359e9` still has only `prior_snapshot` `$set`.

---

## 8. Deployment & Security Review

- **Local Workspace vs Upstream Branches:** Neither `main`, `dd170cd`, nor `b2359e9` includes `Dockerfile`, `render.yaml`, `gunicorn.conf.py`, `wsgi.py`, `ProxyFix`, `/api/health/live`, `/api/health/ready`, `backup_staging_mongo.py`, or `WARD_ENV=staging` DB isolation guards — these exist only on `feature/staging-db-and-deployment`.
- **`SECRET_KEY` Bug in `b2359e9`:** `wt_mongo/ward/app.py:90` always reads `DATA_DIR/secret.key` and ignores `os.environ.get("SECRET_KEY")`, which breaks sessions across Render restarts and multi-worker restarts.
- **Error Detail Exposure in `b2359e9`:** `POST /api/settings/test-mongo` (`app.py:1243`) returns raw `str(exc)` in JSON error responses on connection errors.
- **Secret Scan Across Commits:** Zero real API keys or MongoDB passwords detected across tracked commits of `main`, `b2359e9`, `dd170cd`, or local candidate files.
- **Live Hosting Limitations:** Ephemeral `/tmp/ward-data` on Render (documented), live Render container execution, live HTTPS proxy termination, and multi-restart persistence have **not** been tested live in a hosted Render deployment yet.

---

## 9. AI Reliability & Gemini Quota Review

| Aspect | `b2359e9` (`mongodb-migration`) | `feature/staging-db-and-deployment` (local) |
|---|---|---|
| **Primary Gemini Endpoint** | `v1beta/models/{model}:generateContent` (`gemini-3.5-flash-lite`) — **valid** | `v1beta/models/{model}:generateContent` (`gemini-3.5-flash-lite`) — **valid** |
| **Credential Transport** | **Risk:** Passes `GEMINI_API_KEY` via URL query string `params={"key": ...}` | Fixed: sends `x-goog-api-key` header + regex token redaction |
| **Retries, Backoff & `429`/`404`/`503`** | No retry/backoff in `agent.py`; fixed `timeout=120`; `MongoAgentCoordinator` trips an in-memory 30s cooldown on failures | Bounded exponential backoff + jitter, `Retry-After` support, typed `AIAuthError` (`401`/`403`), `AIModelNotFoundError` (`404`), `AIQuotaError` (`429`), `AITransientError` (`5xx`/timeout), prompt char cap |
| **OpenRouter Fallback** | **Not implemented** | Implemented (`OPENROUTER_API_KEY` + OpenAI message/image/tool translation); **12 mocked unit tests pass** |
| **Live Verification Scope** | Mocked/offline tests only | Mocked/offline tests only (`.env` `GEMINI_API_KEY` unset; live OpenRouter/Gemini API calls unexecuted) |

---

## 10. Cross-Branch Compatibility Matrix

| Component | Compatibility Classification | Assessment & Notes |
|---|---|---|
| **Database Schema (`ward/mongo.py` 14 collections / 57 indexes)** | **COMPATIBLE WITH CHANGES** | `b2359e9` adds 3 optional `risk_policies` fields cleanly; integrating `dd170cd` needs optional `email`/`phone`/`must_change_password` fields + sparse email unique index on `users`. |
| **MongoDB Repositories (`repositories.py` + `workflow_mongo.py` + `work_order_mongo.py`)** | **COMPATIBLE WITH CHANGES** | `3a4eb56` Staging branch is cleanly behind `b2359e9` by 7 commits; must preserve Staging's `$unset` rollback fix and wire `legacy_teams` / `users` lookup compatibility. |
| **Unified Auth (`dd170cd`) vs `b2359e9` Auth/Settings** | **CONFLICTING** | Heavy overlapping edits in `ward/app.py`, `frontend/src/main.jsx`, `admin.jsx`, `api.js`, `schema.sql`, `db.py`, `seed.py`; differing password endpoints (`/api/change-password` vs `/api/account/password`), role sets (`4` vs `5` w/ `super_admin`), and `dd170cd` lacks MongoDB `UserRepo`. |
| **Visakhapatnam Normalized Dataset vs `b2359e9` Dispatch** | **COMPATIBLE WITH CHANGES** | All `4,820` docs validate cleanly against strict schemas, **but** `areas`/`POLICY-DEFAULT` in normalized JSON omit `legacy_teams` required by `WorkOrderRepo._resolve_team_catalog()`. |
| **Staging Isolation, Backup (`backup_staging_mongo.py`) & Deployment (`render.yaml`, `Dockerfile`, `ProxyFix`)** | **COMPATIBLE** | Cleanly layers onto `ward/mongo.py` & `ward/app.py` once `app.py` merges `SECRET_KEY` env loading and `ProxyFix`. |
| **AI Reliability (`agent.py` OpenRouter fallback) vs `agent_mongo.py`** | **COMPATIBLE** | `MongoAgentCoordinator` delegates to `agent.call_model()`, so header auth, retries, and OpenRouter fallback enhance both SQLite and MongoDB AI flows cleanly. |
| **Frontend Build & Tests (`package.json`)** | **COMPATIBLE WITH CHANGES** | Fix `b2359e9` `"test": "node --test tests/frontend/*.test.mjs"` and reconcile unified auth UI views with Super Admin / Top 5 Settings UI. |

---

## 11. Defect Register

| Severity | Branch(es) | Affected File | Description | Impact | Recommended Fix | Owner |
|---|---|---|---|---|---|---|
| **High** | `feature/unified-authentication` | `ward/app.py`, `ward/repositories.py` | `/api/register`, `/api/login`, `/api/change-password`, `/api/users*` only call SQLite `con()`; no `UserRepo` MongoDB path or `super_admin` support | Fails (`503`) or blocks PR #2 merge when `STORAGE_BACKEND=mongodb` | Reconcile PR #2 routes onto `UserRepo` (`b2359e9`) with `email`/`phone`/`must_change_password` support | Victor + Vincent |
| **High** | `feature/mongodb-migration`, `feature/staging-db-and-deployment` | `ward/work_order_mongo.py`, `scripts/seed_staging_csv.py` | Normalized dataset lacks `legacy_teams` on `areas`/`POLICY-DEFAULT`, returning `{}` from `_resolve_team_catalog()` | Auto-dispatch and manual team assignment fail on imported Visakhapatnam data | Support technician-user/skill fallback or include `legacy_teams` mapping in staging seed | Vincent + Victor |
| **High** | `feature/mongodb-migration` | `ward/app.py:90` | `SECRET_KEY` reads only `DATA_DIR/secret.key`, ignoring `os.environ["SECRET_KEY"]` | Random session invalidation across Gunicorn workers / container restarts | Port `SECRET_KEY` env precedence + `ProxyFix` + health probes from staging branch | Victor / Vincent |
| **Medium** | `feature/mongodb-migration` | `ward/agent.py:94` | Sends `GEMINI_API_KEY` in URL query string (`params={"key": ...}`), lacks retries/backoff and OpenRouter fallback | Credential exposure risk in HTTP logs/errors and hard failures on `429`/`503`/`404` | Port hardened `agent.py` + `test_ai_reliability.py` from staging branch | Victor + Shanmukh |
| **Medium** | `feature/mongodb-migration` | `ward-asset-sentinel/package.json` | `"test": "node --test tests/frontend"` fails on Windows Node 22 with `MODULE_NOT_FOUND` | CI / developer `npm test` fails despite all 13 JS assertions passing | Change script to `node --test tests/frontend/*.test.mjs` | Shanmukh |
| **Medium** | `feature/staging-db-and-deployment` | `ward/mongo.py`, `scripts/*.py` | `MONGO_INIT_URI` is not parsed separately; all scripts use `MONGO_URI` | Requires shell override or separate env file when switching between `wardsense_staging_init` and `wardsense_staging_app` | Optionally support `MONGO_INIT_URI` precedence for `--sync-schema` / importer CLI (or keep documented shell override) | Victor |
| **Medium** | `feature/mongodb-migration` | `ward/app.py:1243` | `/api/settings/test-mongo` returns raw `str(exc)` in JSON error | Potential host/connection diagnostic leak to admin UI | Return sanitized error type/message matching `/api/health` | Vincent / Shanmukh |
| **Low** | `feature/mongodb-migration` vs staging | `ward/repositories.py`, `ward/policy.py` | `b2359e9` `AreaAssetRepo` lacks `$unset` rollback fix; `bands` schema style differs (`[0,24]` vs threshold int) | Stale `retired_on` on rollback failure; minor schema convention variance | Port `$unset` rollback fix and align `bands` format across docs/seeds | Vincent + Victor |

---

## 12. Responsibilities Review & Final Readiness Classification

| Item | Workstream / Responsibility | Classification | Local vs Live Evidence |
|---|---|---|---|
| 1 | MongoDB schema & repository audit | **Complete (Local Branch)** | Complete (`docs/MONGODB_AUDIT.md`, `$unset` fix, 14 collections/57 indexes); `b2359e9` diff audited separately |
| 2 | Risk-policy schema coordination with Vincent | **Incomplete (Proposal Ready)** | Proposal & tests exist (`docs/RISK_POLICY_SCHEMA_REVIEW.md`); `b2359e9` implemented `policy.py` independently — awaiting reconciliation |
| 3 | Asset, inspection & maintenance relationship validation | **Complete (Offline Tested)** | 8 tests in `test_lifecycle_validation.py` + SQLite & Mongo repo checks |
| 4–6 | Visakhapatnam dataset validation, convention conflicts & deployment dataset prep | **Ready With Conditions** | `4,820` docs (`0` errors, `512` preserved warnings) validated offline; needs `legacy_teams` bridge before `b2359e9` dispatch |
| 7 | Dedicated non-production MongoDB staging database (`c2_16_wardsense_staging`) | **Ready With Conditions** | Runtime `wardsense_staging_app` live read-only audit passed (`transactions_supported: true`, isolated); `wardsense_staging_init` unverified live |
| 8–13 | Deployment config, persistent storage doc, env secrets, HTTPS/`ProxyFix`, DB connectivity, health checks (`/live`, `/ready`) | **Complete Locally / Unverified Live** | Tested via `wsgi.py` & Flask test client; `/tmp/ward-data` documented ephemeral; live Render HTTPS/restart unverified |
| 14–15 | Backup & rollback procedures | **Complete Locally (Unit Tested)** | `scripts/backup_staging_mongo.py` + 3 tests pass offline; live staging backup pending populated DB |
| 16–18 | Integration testing, deployment smoke tests & restart persistence | **Incomplete / Unverified** | Combined 3-branch runtime integration **not** built (forbidden without approval); live Render restart persistence unverified |
| 19–21 | Gemini reliability, OpenRouter fallback & API quota/error handling | **Complete Locally (Mocked)** | 12 mocked unit tests pass cleanly; zero live Gemini/OpenRouter calls executed |

### Overall Readiness Gates
- **Staging Database Live Initialization:** **READY WITH CONDITIONS** (awaiting user local read-only verification of `wardsense_staging_init` via `MONGO_URI` + explicit approval for `--sync-schema`).
- **Team Integration Review:** **READY FOR REVIEW** (exact conflict map and integration proposal documented below; do **not** merge without coordinating `b2359e9` + `dd170cd` + `staging` fixes).
- **Combined Production/Staging Deployment:** **NOT READY** until branches are reconciled (including `SECRET_KEY`, `ProxyFix`, `legacy_teams` compatibility, `package.json` test fix, and live staging init/import).

---

## 13. Recommended Next Steps & Safe Integration Proposal

### Stage 1: Verify `wardsense_staging_init` & Execute Controlled Staging Setup (Requires Your Approval)
1. **Verify `wardsense_staging_init` read-only without modifying `.env`** (enter URI securely via masked prompt in local PowerShell inside `ward-asset-sentinel/`):
   ```powershell
   $sec = Read-Host "Enter staging init MONGO_URI (masked)" -AsSecureString
   $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
   $env:MONGO_URI = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
   python scripts/audit_mongo_staging.py --live
   ```
2. **Initialize schema (`14` collections, `57` indexes) after verifying `collMod` privilege & approving:**
   `python scripts/migrate_to_mongodb.py --sync-schema`
3. **Clear `MONGO_URI` back to `.env` runtime user and import `4,820` docs after approval:**
   `Remove-Item Env:MONGO_URI; python scripts/import_staging_normalized.py --apply`

### Stage 2: Proposed Combined Integration Worktree (Requires Your Approval Before Creation)
Because testing `b2359e9`, `dd170cd`, and `feature/staging-db-and-deployment` independently cannot validate combined runtime behavior:
- **Proposal:** After committing or checkpointing `feature/staging-db-and-deployment`, create a **separate disposable integration test worktree** branched from `origin/feature/mongodb-migration` (`b2359e9`) solely to test combining:
  1. `b2359e9` full MongoDB operational workflows + risk policy + Super Admin UI
  2. Staging branch's `agent.py` OpenRouter/retry/header security + `app.py` `SECRET_KEY`/`ProxyFix`/health probes + `repositories.py` `$unset` rollback fix + deployment/backup scripts + `package.json` `npm test` glob fix
  3. Selective reconciliation of `dd170cd` unified authentication (`email`/`phone`, customer registration, `must_change_password`, admin user CRUD) ported to support `UserRepo` + `super_admin` cleanly.
  - **Risks if uncoordinated:** Overwriting `b2359e9`'s `super_admin` settings/policy UI (`frontend/src/main.jsx`, `ward/app.py`) or breaking `WorkOrderRepo` team lookup on Visakhapatnam CSV data. Zero merges will be run until you approve this plan.
