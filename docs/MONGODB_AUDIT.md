# MongoDB Schema & Repository Audit (`feature/staging-db-and-deployment`)

## 1. Scope & Branch Context

- **Audited Branch:** `feature/staging-db-and-deployment` (based on `3a4eb56`)
- **Primary Files Audited:**
  - `ward-asset-sentinel/ward/mongo.py`
  - `ward-asset-sentinel/ward/repositories.py`
  - `ward-asset-sentinel/ward/app.py`
  - `ward-asset-sentinel/ward/risk.py`
  - `ward-asset-sentinel/scripts/migrate_to_mongodb.py`
  - `ward-asset-sentinel/scripts/audit_mongo_staging.py`
- **Database Environment Boundary:**
  - Protected existing database: `c2_16_wardsense` (untouched, never queried or modified).
  - Isolated staging database: `c2_16_wardsense_staging` (read-only audit executed using `wardsense_staging_app`).

---

## 2. MongoDB Collections, Schemas, Indexes & Relationships

`ward/mongo.py` defines **14 collections** (`11` core collections + `3` supporting collections) and **57 non-`_id` indexes**, enforced by JSON Schema validators (`validationLevel="strict"`, `validationAction="error"`).

| Collection | Primary Business Key(s) | Key Relationships | Non-`_id` Indexes | Validator Highlights |
|---|---|---|---|---|
| `users` | `user_id`, `username` | `assigned_area_ids -> areas.area_id`; `supervisor_id -> users.user_id` | 5 (`uidx_users_user_id`, `uidx_users_username`, role/status/areas, dispatch, supervisor) | Requires `user_id`, `username`, `password_hash`, `full_name`, `role`, `status`, `created_at` |
| `areas` | `area_id`, `ward_code` | `supervisor_ids`, `technician_ids -> users.user_id` | 6 (2 unique, `2dsphere` on `center` & sparse `boundary`, 2 array indexes) | GeoJSON `Point` required on `center` |
| `assets` | `asset_id` | `area_id -> areas.area_id`; embedded `latest_risk` | 6 (`uidx_assets_asset_id`, `2dsphere` `location`, area+risk, type+status+band, due+status, text search) | Requires `condition_rating` (1–5), `condition_scale`, `location` GeoJSON `Point`, `status` |
| `inspections` | `inspection_id` | `asset_id -> assets.asset_id`, `area_id -> areas.area_id`, `inspector_id -> users.user_id` | 4 | Requires `inspection_id`, `asset_id`, `area_id`, `inspector_id`, `inspection_date`, `condition_rating` (1–5) |
| `complaints` | `complaint_id` | `asset_id -> assets`, `citizen_id -> users`, `duplicate_of_complaint_id`, `canonical_complaint_id`, `work_order_id` | 7 (`uidx_complaints_id`, sparse `2dsphere`, citizen/asset/area/dup/canonical) | Validates status enum and dedup references |
| `work_orders` | `work_order_id`, optional `legacy_order_id` | `asset_id -> assets`, `area_id -> areas`, `assignee_id -> users`, `linked_complaint_ids -> complaints` | 6 (incl. `uidx_work_orders_active_standard_per_asset` partial unique on `is_active_standard_order: true`) | Distinguishes standard work orders vs separate make-safe tasks; tracks `legacy_status` |
| `risk_assessments` | `risk_score_id` | `asset_id -> assets.asset_id`, `policy_id -> risk_policies.policy_id` | 3 | Stores score, band, recurrence, factor breakdown, and UTC `calculated_at` |
| `maintenance_history` | `maintenance_id` | `asset_id -> assets.asset_id`, `area_id -> areas.area_id` | 5 (incl. sparse unique `failure_id`) | Tracks failures and corrective/preventive maintenance |
| `asset_events` | `history_id` | `asset_id -> assets.asset_id`, `area_id -> areas.area_id` | 4 | Chronological event timeline |
| `attachments` | `attachment_id`, `storage_key` | `entity_type` + `entity_id`, `asset_id -> assets.asset_id` | 4 | Media & GridFS metadata |
| `audit_logs` | `audit_id` | `actor_id -> users.user_id`, `target_type` + `target_id` | 5 | Immutable action trail with UTC `timestamp` |
| `risk_policies` | `policy_id` | Referenced by `risk_assessments` | 1 (`uidx_risk_policies_id`) | Requires `policy_id`, `version`, `weights`, `bands`, `updated_at` |
| `agent_logs` | `_id` (optional `agent_log_id`) | Optional operational `context` | 1 (`idx_agent_logs_at`) | Requires `at` (UTC date) and `message` |
| `counters` | `_id` | Monotonic sequence tracker | 0 | Requires `_id` and non-negative integer `seq` |

---

## 3. Repository & Application Integration Audit

### Implemented MongoDB Repositories (`ward/repositories.py`)
1. **`CounterRepo`:** Allocates sequential IDs via atomic `find_one_and_update({"_id": name}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)`.
2. **`UserRepo`:** Supports login lookup, password verification metadata, user listing, and admin user creation/updates with `audit_logs` writes and transactional or compensating rollback handling.
3. **`AreaAssetRepo`:** Supports area listing/geo mapping, asset registration, asset update/retirement, risk calculation, and asset detail DTO projection.

### Application Integration Boundary on `3a4eb56`
In `ward/app.py`, `STORAGE_BACKEND=mongodb` uses:
- `UserRepo` for authentication (`/api/login`) and `/api/users` administration.
- `AreaAssetRepo` for `/api/areas`, `/api/places`, `/api/assets`, `/api/assets/<asset_id>`, `/api/assets/<asset_id>` (`PATCH`).
- `MongoManager.health_check()` for `/api/health` and `/api/health/ready`.

All other operational routes in `ward/app.py` (`/api/complaints`, `/api/assets/<id>/inspections`, `/api/assets/<id>/failures`, `/api/orders*`, `/api/overview`, `/api/analytics`, `/api/agent/*`, `/api/log`, and `/api/photos/<name>`) still call `con()`, which explicitly raises `NotImplementedError` -> HTTP `503` when `STORAGE_BACKEND=mongodb` on this branch (`3a4eb56`).
> Note: Subsequent commits on teammate branch `origin/feature/mongodb-migration` (`e8a89ce..b2359e9`) address those remaining operational routes. Per strict Git collaboration rules, `origin/feature/mongodb-migration` was **not** merged into `feature/staging-db-and-deployment`.

---

## 4. Defects Identified & Corrections Applied

| ID | Component & File | Finding | Status / Resolution |
|---|---|---|---|
| **M-01** | `ward/repositories.py` (`AreaAssetRepo.update_asset`) | When non-transactional compensating rollback executed after a multi-collection failure, `prior_snapshot` only tracked keys originally present in `doc`. Newly added keys in `patch` (such as `retired_on` during asset retirement) were left behind on `assets` after rollback. | **Fixed:** Split rollback restoration into `$set` for prior existing keys and `$unset` for keys added by `patch`. Verified in `tests/test_lifecycle_validation.py::test_mongo_area_asset_repo_retire_and_compensating_unset_rollback`. |
| **M-02** | `ward/mongo.py` & `tests/test_mongo.py` | Earlier test-isolation bug where module reload captured monkeypatched `MongoClient` as default argument in `MongoManager.__init__` (fixed prior to current checkpoint; confirmed by passing offline tests). | **Verified fixed.** |
| **M-03** | `scripts/migrate_to_mongodb.py` (`--sync-schema`) | Staging schema initialization needed strict defense against `WARD_ENV=production`, system DBs, or accidental overrides targeting `c2_16_wardsense`. | **Hardened** via `mongo.resolve_staging_only_mongo_config()` guards and verified offline by `tests/test_staging_config.py`. |
| **M-04** | `ward/app.py` (`con()`, `start_scheduler`) | When `STORAGE_BACKEND=mongodb` on `3a4eb56`, unmigrated routes cleanly fail with HTTP `503` instead of falling back to SQLite; `start_scheduler()` disables SQLite scheduler loop when running against MongoDB. | **Verified behavior** — no silent SQLite fallback. |
| **M-05** | `ward/mongo.py` (`agent_logs`) | `agent_logs` validator requires `["at", "message"]` without requiring `"agent_log_id"`, whereas `migrate_to_mongodb.py` includes `"agent_log_id"` as upsert key. | **Handed safely** in `scripts/backup_staging_mongo.py` by supporting business upsert keys when present and `_id` fallback otherwise. |

---

## 5. Outstanding Limitations

1. **Staging Atlas Initialization (`MONGO_INIT_URI`):** The runtime user `wardsense_staging_app` has `readWrite` on `c2_16_wardsense_staging` (`listCollections` and `find_one` verified), and intentionally lacks `collMod` / `dbAdmin`. Initial schema/index creation awaits the manual `wardsense_staging_init` Atlas account and approval.
2. **Branch Dependency:** Operational endpoints beyond assets, areas, users, and health checks depend on Vincent's later commits on `origin/feature/mongodb-migration`.
3. **Standalone vs Replica Set Transactions:** PyMongo transactions are supported by MongoDB Atlas (`transactions_supported: true` observed in live staging audit); standalone local MongoDB without replica set falls back cleanly to compensating rollback when `tx_factory` is absent.
