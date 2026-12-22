# Shared MongoDB Staging Setup (`c2_16_wardsense_staging`)

## 1. Architecture & Isolation Rules

All three developers (Vincent, Shanmukh, Victor) and the Render staging deployment target one common non-production MongoDB Atlas database:

- **Cluster:** `c2-16-cluster.v1jlvso.mongodb.net`
- **Shared Staging Database:** `c2_16_wardsense_staging`
- **Protected Database (NEVER target for staging/dev):** `c2_16_wardsense`

### Least-Privilege Credential Separation
- **`wardsense_staging_app` (Application Runtime):** Scoped ONLY to `readWrite` on `c2_16_wardsense_staging`. Never use `vincentd_db_user` (`atlasAdmin`) as the application runtime user.
- **`wardsense_staging_init` (Schema Init / Migrations Only):** Scoped to `dbAdmin` + `readWrite` on `c2_16_wardsense_staging`. Used only temporarily in shell env when running `python scripts/migrate_to_mongodb.py --sync-schema` or `python scripts/import_staging_normalized.py --apply`, then unset immediately.
- **No Secrets in Git or ZIP:** Every developer configures a local, gitignored `ward-asset-sentinel/.env.staging.local` from `ward-asset-sentinel/.env.staging.local.example`.

## 2. Launching Local Staging Safely

1. Copy the template:
   ```bash
   cd ward-asset-sentinel
   cp .env.staging.local.example .env.staging.local
   ```
2. Set `MONGO_URI` (`wardsense_staging_app`), `MONGO_DB_NAME=c2_16_wardsense_staging`, and a 64-char random `SECRET_KEY` (`python -c "import secrets; print(secrets.token_hex(32))"`).
3. Start with `--staging`:
   ```bash
   python run.py --staging --host 127.0.0.1 --port 5000
   ```
   `run.py --staging` loads `.env.staging.local` with `override=True` and invokes `mongo.resolve_staging_only_config()`, which aborts immediately if `WARD_ENV != "staging"` or `MONGO_DB_NAME != "c2_16_wardsense_staging"`. Your existing `.env` and `data/ward.db` stay completely untouched.

## 3. Schema, Index Count (57 vs 58), Validator Fields, and Existing Data Preservation

- **57 vs 58 Non-`_id` Index Reconciliation:**
  - Historical audit docs (`docs/MONGODB_AUDIT.md`, `docs/STAGING_DATABASE_RUNBOOK.md`) recorded **57** non-`_id` indexes (`71` total including `_id`) across `14` collections before unified email login.
  - Integrated `ward/mongo.py` defines **58** non-`_id` indexes (`72` total): the original `57` plus `uidx_users_email` (sparse partial unique index on `users.email`).
- **`risk_policies` Validator Fields Verified (`ward/mongo.py` lines `908–924`):**
  - `complaint_criticality_threshold`: `int|long`, `1..100`
  - `updated_by_role`: `string|null`
  - `policy_reason`: `string|null`
- **Existing Staging Data Preservation:**
  - Never drop, truncate, or reseed `c2_16_wardsense_staging`.
  - Keep all `53` synthetic Visakhapatnam CSV user accounts **`disabled`**; provision active operator accounts explicitly via `python -m ward.provision` or Admin UI.
  - **512 Dataset Warnings Preserved Without Deletion:** `268` `wo_created_before_source_complaint`, `216` `superseded_open_standard_order` (`is_active_standard_order: false`), and `28` `dup_reported_before_parent`.
- **Live Integration Testing Isolation:** Live Pytest MongoDB integration tests require `MONGO_TEST_URI` + a separate `MONGO_TEST_DB_NAME` (never `c2_16_wardsense_staging` and never `c2_16_wardsense`).

## 4. Current Live Staging Status

- **Offline Multi-Instance Sync:** Verified cleanly in `tests/test_release_candidate_integration.py::test_milestone1_shared_db_cross_instance_sync_and_staging_env_helper` (shared `StrictInMemoryDatabase` across 3 independent `create_app` handles).
- **Live Atlas Cross-Machine Sync:** **Blocked / Pending** on `wardsense_staging_app` & `wardsense_staging_init` credentials (not stored locally on this machine) and running `migrate_to_mongodb.py --sync-schema` for the `58`th index + `risk_policies` validator updates on `c2_16_wardsense_staging`.
