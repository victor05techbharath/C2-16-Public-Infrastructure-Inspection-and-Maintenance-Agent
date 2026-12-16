# Staging MongoDB Validation & Readiness Report

**Date:** 2026-12-17  
**Branch:** `feature/staging-db-and-deployment` (`3a4eb56` + uncommitted work preserved)  
**Target Database:** `c2_16_wardsense_staging` (`c2_16_wardsense` protected and untouched)

---

## 1. Script & Workflow Verification

Inspection of `ward-asset-sentinel/scripts/` and `ward-asset-sentinel/ward/mongo.py` confirms the exact command responsibilities:
- `scripts/audit_mongo_staging.py` — Read-only Atlas connectivity, privilege, isolation, and schema-readiness check (`MONGO_URI` from shell env or `.env`).
- `scripts/migrate_to_mongodb.py --sync-schema` — Creates/updates all `14` collections, strict `$jsonSchema` validators (`createCollection` / `collMod`), and `57` non-`_id` indexes strictly on `c2_16_wardsense_staging` (`WARD_ENV=staging` enforced). **Not** the CSV dataset importer (`--source csv` is intentionally blocked).
- `scripts/seed_staging_csv.py` — Normalizes `../C2_16_Synthetic_Dataset/` (8 CSVs) into `data/staging_normalized/` (`11` JSON collections + validation/reconciliation reports).
- `scripts/import_staging_normalized.py` — Correct controlled staging dataset importer for normalized Visakhapatnam JSON (`--dry-run` default; `--apply` executes idempotent `replace_one` upserts and monotonic `$max` counters after `verify_target_schema_ready(db)`).
- `scripts/backup_staging_mongo.py` — Staging-only BSON Extended JSON snapshot, SHA-256 verification, and rollback restore utility.

> **Credential Routing Finding:** None of the scripts read `MONGO_INIT_URI`; all read `MONGO_URI` (shell environment overrides `.env` when `load_env_file()` runs). Local `ward-asset-sentinel/.env` currently stores only `wardsense_staging_app`.

---

## 2. Schema Initialization Status (Stopped Before Live Write)

- **Dry-Run (`reports/staging_schema_dry_run.json`):** `{"action": "sync_schema", "dry_run": true, "collections": 14, "expected_non_id_indexes": 57}`.
- **Live Read-Only Audit (`scripts/audit_mongo_staging.py --live`):**
  - Authenticated user: `wardsense_staging_app` (`role: readWrite` strictly on `c2_16_wardsense_staging`).
  - Connection & Topology: `ok: true`, `ping: 1`, `is_replica_set: true` (`atlas-z29b8g-shard-0`), `transactions_supported: true`.
  - Schema State: `existing_collections: []` (`0` of `14` created yet), `init_database_safe_to_run: true`.
  - **Missing Privilege:** `missing_staging_actions: ["collMod"]`.
- **Execution Stop Reason:** Running `migrate_to_mongodb.py --sync-schema` with `wardsense_staging_app` (`readWrite` only) would fail on `createCollection` validator / `collMod` / `createIndexes`, and no `wardsense_staging_init` URI is configured in the active shell environment. Live schema initialization was therefore **not executed**.

---

## 3. Collection & Index Readiness Counts

Defined in `ward/mongo.py`:
- **Expected Collections:** **`14`** (`users`, `areas`, `assets`, `inspections`, `complaints`, `work_orders`, `risk_assessments`, `maintenance_history`, `asset_events`, `attachments`, `audit_logs`, `risk_policies`, `agent_logs`, `counters`).
- **Expected Non-`_id` Indexes:** **`57`** (including partial unique active-standard-order index `uidx_work_orders_active_standard_per_asset` and `2dsphere` geospatial indexes).
- **Live Staging Collections Presently Created:** **`0`** (pending `wardsense_staging_init` execution).

---

## 4. Import Summary & Offline Dataset Validation Results

Both `python .\scripts\seed_staging_csv.py` (dry-run) and `python .\scripts\import_staging_normalized.py` (dry-run) succeeded:
- **Target Database Verified:** `c2_16_wardsense_staging` (isolated from protected `c2_16_wardsense`).
- **Source CSV Rows (`../C2_16_Synthetic_Dataset/`):** `4,797` rows (`users`: 53, `assets`: 150 across 15 wards, `inspections`: 652, `complaints`: 900, `work_orders`: 520, `risk_scores`: 150, `asset_history`: 2,072, `audit_log`: 300).
- **Validated Normalized Staging Documents:** **`4,820`** documents across **`11`** collections (`users`: 53, `areas`: 15, `assets`: 150, `inspections`: 652, `complaints`: 900, `work_orders`: 520, `risk_assessments`: 150, `asset_events`: 2,072, `audit_logs`: 300, `risk_policies`: 1, `counters`: 7), all hydrated to timezone-aware UTC BSON dates.
- **Validation Counts:**
  - Schema errors (`$jsonSchema`): **`0`** (`mongo_validator_compatible: true`)
  - Rejected records: **`0`**
  - Primary key / username / ward-code duplicates: **`0`**
  - Active standard work-order collisions: **`0`** (`134` active standard orders, `72` open make-safe tasks, `216` superseded open standard orders)
  - Documented warnings preserved: **`512`** (`268` `work_orders/wo_created_before_source_complaint`, `216` `work_orders/superseded_open_standard_order`, `28` `complaints/dup_reported_before_parent`)
- **Live Data Import Status:** **Not executed** (requires live schema initialization first + approval).

---

## 5. Automated Test Results

Executed cleanly from `ward-asset-sentinel/` without connecting to production:
- **Backend Pytest Suite (`pytest tests -v -rs`):** **`92 passed, 3 skipped, 0 failed`** in `37.32s`
  - Skipped: `test_mongo.py:316`, `test_phase3b1_mongo.py:855`, `test_runtime_mongo.py:360` (`MONGO_TEST_URI` / `MONGO_TEST_DB_NAME` unset).
  - Covered modules: `test_ai_reliability.py` (12), `test_app.py` (10), `test_backup_restore.py` (3), `test_import_staging.py` (5), `test_lifecycle_validation.py` (8), `test_migration.py`, `test_mongo.py`, `test_phase3b1_mongo.py`, `test_risk.py` (10), `test_runtime_mongo.py`, `test_staging_config.py` (11), `test_staging_csv.py` (5).
- **Frontend Tests (`npm test`):** **`5 passed, 0 failed`** in `149.16ms` (`tests/frontend/geo.test.mjs`).

---

## 6. Staging Isolation & Remaining Issues

- **Staging Isolation Verification (`audit_mongo_staging.py --live`):**
  - `isolated_to_staging_only: true`
  - `overbroad_or_production_roles: []`
  - `protected_resource_privileges: []` (`c2_16_wardsense` inaccessible)
  - `.env` ignored by Git; `reports/` currently untracked.
- **Remaining Issues / Blockers Before Live Execution & Deployment:**
  1. **`wardsense_staging_init` Credentials Required Locally:** Supply `wardsense_staging_init` temporarily via `$env:MONGO_URI` in an interactive terminal session to execute `--sync-schema` (and `--apply` import if desired) without overwriting `.env`.
  2. **Cross-Branch Team Integration Pending (`docs/TEAM_BRANCH_AUDIT.md`):** On `feature/staging-db-and-deployment` (`3a4eb56`), MongoDB runtime routes beyond users/areas/assets return `503` until reconciled with `origin/feature/mongodb-migration` (`b2359e9`), `WorkOrderRepo` `legacy_teams` team-catalog expectations, and PR #2 authentication updates.
  3. **Live Post-Import & Hosted Render Smoke Checks Pending:** Live Render deployment, HTTPS proxy termination, and container restart persistence remain unverified.

---

## 7. Deployment Readiness Assessment

- **Staging Schema & Dataset Import Preflight:** **READY WITH CONDITIONS** (blocked solely on supplying `wardsense_staging_init` via temporary `$env:MONGO_URI` and approving live writes).
- **End-to-End Application Deployment:** **NOT READY** until live staging initialization/import complete and team branches (`b2359e9`, `dd170cd`, `feature/staging-db-and-deployment`) are reconciled cleanly.
