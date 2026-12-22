# Isolated MongoDB Staging Database Runbook

## 1. Environment & Database Isolation Guarantees

| Database | Purpose | Protected Status |
|---|---|---|
| `c2_16_wardsense` | Existing cluster database | **PROTECTED — READ/WRITE FORBIDDEN** by all staging scripts and `WARD_ENV=staging` |
| `c2_16_wardsense_staging` | Isolated staging database (`14` collections, `58` non-`_id` indexes, `4,820` Visakhapatnam test records) | **TARGET STAGING DB ONLY** |

### Hardcoded Code Guards (`ward/mongo.py`)
- `MongoConfig.from_env()` and `resolve_staging_only_mongo_config()` fail before constructing a `MongoClient` if:
  - `WARD_ENV` or `APP_ENV` is `production`, or not `staging` for staging-only utilities.
  - `MONGO_DB_NAME` resolves to `c2_16_wardsense`, `admin`, `local`, `config`, or any value other than `c2_16_wardsense_staging` during staging commands.
  - `MONGO_URI` contains an explicit database path mismatch or placeholder brackets (`<...>`).
- `scripts/audit_mongo_staging.py`, `scripts/migrate_to_mongodb.py --sync-schema`, `scripts/import_staging_normalized.py`, and `scripts/backup_staging_mongo.py` all invoke these guards before connecting.

---

## 2. Atlas Least-Privilege Account Architecture

1. **Runtime Account (`wardsense_staging_app`)** *(currently configured in local gitignored `ward-asset-sentinel/.env`)*
   - **Built-in Role:** `readWrite` scoped strictly to database `c2_16_wardsense_staging` (Collection field left blank `""`).
   - **Verified Live State (`audit_mongo_staging.py --live`):**
     - Authentication & `ping`: **OK**
     - Transactions supported: **`true`**
     - `users.find_one()`: **OK**
     - `listCollections`: **OK**
     - Access to `c2_16_wardsense` or overbroad cluster roles: **None (`[]`)**
     - Schema initialization (`collMod`): Missing by design (`dbAdmin` not granted to runtime user).
2. **Temporary Initialization Account (`wardsense_staging_init`)** *(manual Atlas step pending)*
   - **Roles:** `dbAdmin` + `readWrite` scoped strictly to `c2_16_wardsense_staging` only.
   - **Usage:** Supply temporarily via shell environment only during schema/index creation and initial import; never store `wardsense_staging_init` in `.env` or deployment host env vars.

---

## 3. Step-by-Step Controlled Staging Execution Plan

All write operations default to `--dry-run` and require explicit approval + `--apply`:

### Step 1: Verify Read-Only Isolation Baseline
```powershell
cd ward-asset-sentinel
python scripts/audit_mongo_staging.py --live
```

### Step 2: Initialize Schema Validators & Indexes (Using `wardsense_staging_init`)
```powershell
# Preview offline first (zero DB writes)
python scripts/migrate_to_mongodb.py --sync-schema --dry-run

# Temporarily set $env:MONGO_URI for wardsense_staging_init only, then execute:
python scripts/migrate_to_mongodb.py --sync-schema
```
Expected outcome: **14 collections**, **14 strict `$jsonSchema` validators**, **58 non-`_id` indexes** (including sparse `uidx_users_email` plus unified auth fields on `users` and policy fields on `risk_policies`).

> **Pending Live `collMod` Note:** Existing `c2_16_wardsense_staging` collections created with `57` indexes require an explicit `wardsense_staging_init` run of `python scripts/migrate_to_mongodb.py --sync-schema` to apply `uidx_users_email` (`58`th index) and updated `users`/`risk_policies` validators before enabling unified email registration/login against Atlas staging.

### Step 3: Execute Normalized Dataset Import (Using `c2_16_wardsense_staging` only)
```powershell
# Dry-run verification (4,820 documents, 0 rejected)
python scripts/import_staging_normalized.py

# Controlled live import (after explicit approval)
python scripts/import_staging_normalized.py --apply
```

### Step 4: Verify Post-Import Counts & Clear Init Credentials
```powershell
Remove-Item Env:MONGO_URI -ErrorAction SilentlyContinue
python scripts/audit_mongo_staging.py --live
```
Confirm runtime `wardsense_staging_app` sees `14` collections, `58` non-`_id` indexes, and `4,820` total records, and create an initial snapshot with `scripts/backup_staging_mongo.py backup`.

### Step 5: Scheduled Preventive-Maintenance Planning Runner (Optional / Staging Cron)
```powershell
# Safe default dry-run (reads staging DB cleanly via lease-locked runner)
python scripts/run_planning_cycle.py --dry-run

# Live scheduled write mode (invoked by Render cron `wardsense-staging-planner`)
python scripts/run_planning_cycle.py --apply
```
