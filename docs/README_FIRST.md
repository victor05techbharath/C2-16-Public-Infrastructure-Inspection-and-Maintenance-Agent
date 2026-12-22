# README FIRST — C2-16 WardSense Release Candidate (2026-12-22)

Welcome to the integrated C2-16 WardSense release candidate (`ward-asset-sentinel/`), combining work from Vincent, Shanmukh, and Victor.

## Reading Order

1. **[SHARED_MONGODB_SETUP.md](SHARED_MONGODB_SETUP.md)** — How Vincent, Shanmukh, Victor, and Render connect safely to `c2_16_wardsense_staging` via `.env.staging.local` without touching protected `c2_16_wardsense` or local SQLite `data/ward.db`.
2. **[FEATURE_ACCEPTANCE_MATRIX.md](FEATURE_ACCEPTANCE_MATRIX.md)** — Line-by-line status of every mentor feedback item (clearly separating verified offline/simulated checks from external live Atlas/Render gates).
3. **[AI_ASSISTANT_CAPABILITIES.md](AI_ASSISTANT_CAPABILITIES.md)** — Single unified role-aware assistant architecture, user-scoped conversation history, and all server-enforced tools.
4. **[WORK_ORDER_LIFECYCLE.md](WORK_ORDER_LIFECYCLE.md)** — Consolidated 8-stage Work Order Details modal (`Created -> Assigned -> In Progress -> Evidence Submitted -> Officer Review -> Decision/Rework -> Resolved -> Audit Trail`).
5. **[MENTOR_DEMO_GUIDE.md](MENTOR_DEMO_GUIDE.md)** — Step-by-step live mentor demonstration script across Citizen, Technician, Officer, Admin, and Super Admin.
6. **[SECURITY_STATUS.md](SECURITY_STATUS.md)** — Secret-scan status of source, release ZIP, and historical Git commits, plus least-privilege & upload protections.
7. **[RELEASE_VERIFICATION_REPORT.md](RELEASE_VERIFICATION_REPORT.md)** — Exact backend, frontend, build, Chromium E2E, and fresh-ZIP extraction verification results.
8. **[TEAM_HANDOVER.md](TEAM_HANDOVER.md)** — Actionable setup and verification checklist for Shanmukh and Victor (including Render deployment gate).

## Quick Verification Status Snapshot

- **Frontend Unit Tests (`npm test`):** `13 passed, 0 failed`
- **Production Bundle (`npm run build`):** Built cleanly (`static/app.js` `476.5kb`, `static/app.css` `15.2kb`)
- **Offline Backend Pytest Suite (`pytest -q -rs`):** `156 passed, 6 skipped, 0 failed` (`6` skipped require `MONGO_TEST_URI` / `MONGO_TEST_DB_NAME`)
- **Chromium Multi-Role E2E (Simulated MongoDB):** Passed across all `5` profiles and all `8` work-order stages including rejection/rework loop (`0` console errors, `0` HTTP `>=400`, `0` `/api/null`)
- **Live External Gates Still Pending:** Live cross-machine Atlas `c2_16_wardsense_staging` sync (`wardsense_staging_app` / `wardsense_staging_init` credentials not present on local dev machine) and live Render staging deployment.
