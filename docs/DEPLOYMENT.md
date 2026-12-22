# WardSense Deployment & Environment Guide

This document defines the separated deployment procedures for **Local Development**, **Isolated MongoDB Staging**, and **Production** for C2-16 WardSense (`ward-asset-sentinel/`).

---

## 1. Environment Separation Rules

| Environment | `WARD_ENV` | `STORAGE_BACKEND` | Target Database | Purpose |
|---|---|---|---|---|
| **Local Prototype** | `development` | `sqlite` | `ward-asset-sentinel/data/ward.db` | Offline dev & SQLite end-to-end tests |
| **Isolated Staging** | `staging` | `mongodb` | `c2_16_wardsense_staging` | Normalized synthetic staging verification (`4,820` records) |
| **Production** | `production` | `mongodb` | `c2_16_wardsense` | Live operational cluster database (protected from staging tools) |

Code-level isolation in `ward/mongo.py`:
- Setting `WARD_ENV=staging` (or `APP_ENV=staging`) forces `MongoConfig.from_env()` and `get_database()` to reject `c2_16_wardsense`, `admin`, `local`, `config`, placeholder credentials, or mismatched URI database paths before constructing any `MongoClient`.
- `scripts/migrate_to_mongodb.py --sync-schema` and `scripts/import_staging_normalized.py` both invoke `mongo.resolve_staging_only_config()`, which refuses execution unless `WARD_ENV=staging` and the resolved database is strictly `c2_16_wardsense_staging`.

---

## 2. Environment Variable Checklist

Set secrets only via gitignored `ward-asset-sentinel/.env` locally or your host platform's secret manager (Render / container env). Never commit real credentials.

| Variable | Local SQLite | Staging (`Render` / Docker) | Production | Notes |
|---|---|---|---|---|
| `WARD_ENV` | `development` | `staging` | `production` | Controls strict staging isolation guards |
| `APP_ENV` | `development` | `staging` | `production` | Must match `WARD_ENV` if both are set |
| `STORAGE_BACKEND` | `sqlite` | `mongodb` | `mongodb` | No silent SQLite fallback when `mongodb` fails |
| `ENABLE_SCHEDULER` | `1` *(default)* | `0` | `0` | Prevents duplicate background threads across web workers |
| `MONGO_DB_NAME` | *(unused)* | `c2_16_wardsense_staging` | `c2_16_wardsense` | Explicit target database name |
| `MONGO_URI` | *(unused)* | Atlas SRV (`wardsense_staging_app`) | Atlas SRV (`<prod_user>`) | Least-privilege user scoped only to its target DB |
| `MONGO_SERVER_SELECTION_TIMEOUT_MS` | `5000` | `5000` | `5000` | Positive integer timeout in ms |
| `MONGO_MAX_POOL_SIZE` | `20` | `20` | `20` | Bounded PyMongo connection pool size |
| `DATA_DIR` | `./data` | `/tmp/ward-data` | Persistent volume path | Holds temporary uploads and local fallback `secret.key` when `SECRET_KEY` is unset |
| `SECRET_KEY` | *(auto `secret.key` in dev)* | **Required** secret env (`>=16` chars, non-placeholder) | **Required** secret env (`>=16` chars, non-placeholder) | Shared Flask session key across workers and restarts (`RuntimeError` if missing/weak in `staging` or `production`) |
| `HTTPS` | `0` | `1` | `1` | Enables `Secure` flag on session cookies |
| `GEMINI_API_KEY` | *(optional)* | *(secret)* | *(secret)* | Deterministic rule fallbacks remain active when unset |
| `GOOGLE_MAPS_API_KEY` | *(optional)* | *(optional)* | *(optional)* | Empty falls back cleanly to built-in SVG/OSM widget |
| `AI_MODEL` | `gemini-3.5-flash-lite` | `gemini-3.5-flash-lite` | `gemini-3.5-flash-lite` | Configured Gemini model identifier |

Example staging URI format (placeholders only):
```env
MONGO_URI=mongodb+srv://USERNAME:PASSWORD@YOUR-CLUSTER.example.mongodb.net/c2_16_wardsense_staging?retryWrites=true&w=majority
```

---

## 3. Build, Startup & Health Verification

### Frontend Static Bundle
Flask serves the pre-built React + Leaflet SPA directly from `ward-asset-sentinel/static/` (`static/index.html`, `static/app.js`, `static/app.css`, `static/style.css`):
```bash
cd ward-asset-sentinel
npm ci --include=dev
npm run build
npm test
```

> **Note on Ephemeral Storage (`/tmp/ward-data`):** On Render and stateless container deployments without a persistent disk mount, `DATA_DIR=/tmp/ward-data` is **ephemeral** — uploaded files under `DATA_DIR/uploads` are not guaranteed to persist across deployments or container restarts. Always configure an explicit `SECRET_KEY` environment variable in staging/production so session cookies remain consistent across restarts and workers.

### Local Development & Shared Staging Startup
```bash
# Local SQLite prototype (.env / default development)
cd ward-asset-sentinel
python run.py --host 127.0.0.1 --port 5000

# Shared Team Staging (loads gitignored .env.staging.local via template .env.staging.local.example)
cp .env.staging.local.example .env.staging.local   # fill in wardsense_staging_app & SECRET_KEY
python run.py --staging --host 127.0.0.1 --port 5000
```
`--staging` enforces `resolve_staging_only_config()` so `run.py` refuses any database other than `c2_16_wardsense_staging` while keeping local `.env` and `data/ward.db` untouched.

### Production / Staging WSGI Startup (Linux / Render / Container)
```bash
cd ward-asset-sentinel
gunicorn -c gunicorn.conf.py wsgi:app
```
Container build & run:
```bash
docker build -t wardsense:staging ./ward-asset-sentinel
docker run --rm -p 5000:5000 --env-file ./ward-asset-sentinel/.env wardsense:staging
```

### Health Check Endpoint
`GET /api/health`
- Returns HTTP `200` with `{"ok": true, "storage_backend": "mongodb", "scheduler_active": false, "scheduler_status": "disabled"}` when healthy.
- Returns HTTP `503` without exposing connection strings, hostnames, or credentials if MongoDB ping fails.

---

## 4. Atlas Least-Privilege Account Separation (Staging)

1. **Runtime Account (`wardsense_staging_app`):**
   - Role: `readWrite` on database **`c2_16_wardsense_staging`** (Collection field left completely blank `""`).
   - Zero roles on `c2_16_wardsense` or cluster-wide databases.
2. **Initialization Account (`wardsense_staging_init`):**
   - Roles: `dbAdmin` (for `collMod`, `createCollection`, `createIndex`) + `readWrite` (if used for controlled seeding) on **`c2_16_wardsense_staging`** only.
   - Supply temporarily via shell env during schema initialization (`--sync-schema`) and controlled import (`import_staging_normalized.py --apply`), then clear from shell env; keep `.env` pointing exclusively to `wardsense_staging_app`.

---

## 5. Google Cloud Platform (GCP) & Secret Manager Readiness

The application container (`ward-asset-sentinel/Dockerfile`) and WSGI entrypoint (`ward-asset-sentinel/wsgi.py` + `gunicorn.conf.py`) are platform-agnostic and read all configuration from environment variables (`MONGO_URI`, `SECRET_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_MAPS_API_KEY`), with zero secrets baked into Python or bundled `static/app.js`.

When deploying to GCP (e.g., Cloud Run, GKE, App Engine Flexible, or Compute Engine VM):
1. **Secret Manager Integration:** Store `MONGO_URI`, `SECRET_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, and `GOOGLE_MAPS_API_KEY` in **GCP Secret Manager** and mount/inject them as runtime environment variables in the target GCP service revision rather than bundling `.env` into Docker images.
2. **Dedicated Least-Privilege Service Account:** Create a dedicated GCP IAM service account for WardSense runtime with `roles/secretmanager.secretAccessor` scoped strictly to those specific secrets (no broad Editor/Owner roles).
3. **Atlas Network Access & Proxy Headers:** Set `TRUST_PROXY=1` and `HTTPS=1` behind the GCP HTTPS load balancer so `ProxyFix` and `SESSION_COOKIE_SECURE` operate properly.
4. **Static Probes:** Configure GCP liveness/readiness probes to target `GET /api/health/live` (process liveness) and `GET /api/health/ready` (MongoDB connectivity).
5. **Ephemeral Uploads:** GridFS stores MongoDB complaint/work-order attachments durably in Atlas; set `DATA_DIR=/tmp/ward-data` only for local/temp staging scratch.

---

## 6. MongoDB Integration, Auth & Visakhapatnam Data Compatibility

- **Unified Authentication (`ward/app.py`, `ward/repositories.py`, `ward/schema.sql`, `ward/db.py`):**
  - Single unified login page (`POST /api/login`) accepts `identifier` (`username` or normalized lowercase `email`) across `public` (citizen), `employee`, `technician`, `admin`, and `super_admin`.
  - Public self-registration (`POST /api/register`) accepts `name`, `email`, optional `username` & `phone`, enforces password strength (`>=8` chars with letter + number), and locks roles to `public` (`citizen` in MongoDB).
  - Admin staff provisioning (`POST /api/users`) issues temporary passwords (`must_change_password=True`) enforced server-side (`403 PASSWORD_CHANGE_REQUIRED`) until completed via `POST /api/change-password`; `PATCH /api/users/<id>` & `POST /api/users/<id>/reset-password` bump `session_version` to invalidate existing sessions immediately.
  - All `53` imported Visakhapatnam CSV user records in `c2_16_wardsense_staging` remain `status: "disabled"` for safety and cannot authenticate unless active operator accounts are explicitly provisioned.
- **String Work-Order IDs (`WO-00001`), Skill Teams & Capacity Accounting:**
  - Order workflow routes accept both integer legacy IDs and canonical string business IDs (`<order_id>` on `/api/orders/<order_id>/submit`, `/verify`, `/assign`, `/check-photo`) as well as chatbot structured actions (`run_structured_chat_action` & `MongoAgentCoordinator`).
  - When `POLICY-DEFAULT.legacy_teams` and `areas.legacy_teams` are absent (Visakhapatnam staging dataset), `resolve_legacy_or_skill_teams()` synthesizes team capacity catalogs from `risk.TYPES` and technician `skills`.
  - `WorkOrderRepo` resolves active imported orders without `legacy_team_name` via `assignee_id` + asset skill (`_SKILL_SYNONYMS`) so capacity counters avoid double-counting multi-skill technicians.
  - Technician filtering, submission ownership, and verification rejection preserve `assignee_id == actor["user_id"]` ownership alongside `legacy_team_name`, while excluding `status: "disabled"` accounts from automatic assignment.
- **API, AI Triage & Security Hardening:**
  - Integrated MongoDB routes: `/api/complaints` (with out-of-transaction Gemini/OpenRouter triage + deterministic fallback), `/api/assets/<id>/inspections`, `/api/assets/<id>/failures`, `/api/orders`, `/api/orders/<order_id>/{submit,verify,assign}`, `/api/photos/<name>` (GridFS), `/api/overview`, `/api/analytics`, `/api/work-order-teams`, `/api/agent/chat`, `/api/agent/run`, `/api/log`, `/api/admin/risk-policy*`, `/api/account/password`, `/api/change-password`, `/api/users*`, `/api/settings*`.
  - `POST /api/settings/export/<kind>` (`complaints`, `orders`, `audit`) applies `sanitize_csv_cell()` to neutralize spreadsheet formula injection (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`).
  - `POST /api/settings/test-mongo` sanitizes exceptions and never exposes `str(exc)`, URIs, or hostnames.
  - `POST /api/settings/reset-demo` refuses execution in MongoDB mode as well as in `staging` and `production` environments.
  - `ward/mongo.py` enforces `14` collection validators and `58` non-`_id` indexes (including `uidx_users_email`).
- **Scheduled Preventive Maintenance & Known Limitations:**
  - Background thread `start_scheduler()` stays disabled (`ENABLE_SCHEDULER=0`) in MongoDB web workers; periodic preventive-maintenance planning runs via Render Cron Job `wardsense-staging-planner` (`scripts/run_planning_cycle.py --apply`, lease-locked by `LOCK::planning_cycle` in `counters`) or on-demand `POST /api/agent/run`.
  - `POST /api/orders/<order_id>/check-photo` remains `503 NotImplementedError` in MongoDB mode (`me.photo_check_supported == false`), with the corresponding UI button hidden when `photo_check_supported` is false.

---

## 7. Verification Commands

```bash
# Backend unit & mocked integration tests
cd ward-asset-sentinel
.venv\Scripts\python.exe -m pytest -q

# Frontend unit tests (all 4 suites) and bundle build
npm test
npm run build

# Read-only live MongoDB staging audit
.venv\Scripts\python.exe scripts/audit_mongo_staging.py --live
```
