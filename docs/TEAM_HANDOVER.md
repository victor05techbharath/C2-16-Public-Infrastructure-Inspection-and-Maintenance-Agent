# Team Handover Checklist — Vincent, Shanmukh & Victor (2026-12-22)

## 1. Local Shared Staging Setup (Vincent, Shanmukh, Victor)

1. Pull the approved release branch (once Phase 2 push is authorized) or extract `C2-16-WardSense-Mentor-Release-20261222.zip`.
2. Inside `ward-asset-sentinel/`:
   ```bash
   pip install -r requirements.txt
   cp .env.staging.local.example .env.staging.local
   ```
3. Populate `.env.staging.local` (never commit!) with:
   - `WARD_ENV=staging`
   - `APP_ENV=staging`
   - `STORAGE_BACKEND=mongodb`
   - `MONGO_DB_NAME=c2_16_wardsense_staging`
   - `MONGO_URI` using the least-privilege `wardsense_staging_app` user (`readWrite` on `c2_16_wardsense_staging` only; never `vincentd_db_user`)
   - `SECRET_KEY` (64-hex random string)
4. Launch locally via:
   ```bash
   python run.py --staging --host 127.0.0.1 --port 5000
   ```

## 2. Database Owner Action Item (Before Multi-Machine Atlas Sync & Render Smoke Test)

1. Run schema synchronization **once** using temporary `wardsense_staging_init` shell credentials (preserving all `4,820` documents and keeping all `53` synthetic users `disabled`):
   ```bash
   cd ward-asset-sentinel
   set WARD_ENV=staging
   set MONGO_URI=<wardsense_staging_init_srv_uri>
   python scripts/migrate_to_mongodb.py --sync-schema
   ```
   This applies the `58`th index (`uidx_users_email`) and updates `risk_policies` validator properties (`complaint_criticality_threshold`, `updated_by_role`, `policy_reason`).
2. Provision dedicated active demo/operator credentials (without activating the 53 synthetic CSV accounts) via `python -m ward.provision` (`super_admin`, `admin`, `employee`, `technician`, `public`).
3. Verify the 10-step live cross-machine acceptance test across Vincent, Shanmukh, and Victor laptops pointing at `c2_16_wardsense_staging`.

## 3. Shanmukh — Render Staging Deployment Handoff

After Phase 2 commits are pushed:
1. Deploy the approved branch/commit via `render.yaml` (`wardsense-staging` web service + `wardsense-staging-planner` cron job).
2. Configure Render environment secrets cleanly (`MONGO_URI` with `wardsense_staging_app`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` if used, `SECRET_KEY`, `WARD_ENV=staging`, `APP_ENV=staging`, `STORAGE_BACKEND=mongodb`, `ENABLE_SCHEDULER=0`, `HTTPS=1`, `TRUST_PROXY=1`).
3. Smoke-test `GET /api/health`, `/api/health/live`, `/api/health/ready`, login, complaint creation, GridFS photo retrieval, unified assistant actions, and the 8-stage `WorkOrderDetailsModal` workflow on the live Render URL.
