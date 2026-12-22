# Mentor Demonstration Guide — C2-16 WardSense (2026-12-22)

## 1. Pre-Demo Preparation

1. Launch the shared staging environment (or local SQLite demo):
   ```bash
   cd ward-asset-sentinel
   # Shared staging (requires gitignored .env.staging.local with wardsense_staging_app credentials):
   python run.py --staging --host 127.0.0.1 --port 5000
   ```
   Open `http://127.0.0.1:5000` in separate browser profiles or incognito windows to demonstrate Citizen, Technician, Officer, Admin, and Super Admin simultaneously.
2. Verify `/api/health` returns HTTP `200` with `"ok": true`.
3. Provision dedicated operator/demo credentials safely ahead of the walkthrough via Admin User Management or `python -m ward.provision` (avoid publishing hardcoded operator passwords in documentation).

## 2. Live 5-Role Consolidated Walkthrough (3 Minutes)

1. **Super Admin — Single Unified Assistant & Dynamic Risk Policy (`30s`):**
   - Open `AI Agent` tab -> highlight that the duplicate inline chat box is gone; only `System Activity Log` + `Open Unified Assistant` exist.
   - Inside `WardSense Super Admin AI`, run **Manage Risk Policy** -> select `75/100` -> click **Confirm: Update Threshold to 75/100**.
   - Switch to `Risk Policy` tab -> show live threshold updated to `75/100` (`v2`) with immutable audit entry recorded.
2. **Citizen & Officer/Admin — Complaint & Assistant Work Order Creation (`30s`):**
   - Citizen signs in -> shows `WardSense AI Assistant` and citizen-only navigation (`Dashboard`, `My Complaints`, `Complaint Map`, `Report Issue`, `Profile`) -> files an issue on `SL-022` via **Report Issue** or assistant wizard.
   - Officer/Admin opens `WardSense AI Assistant` -> runs **Create Work Order** on `SL-022` (`Corrective repair`) -> open `Work Orders` -> click **Details** to show the single **Consolidated Work Order Lifecycle** modal (`1. Created` -> `2. Assigned`).
3. **Technician — Progress Logging & Evidence Submission (`45s`):**
   - Technician signs in -> single `WardSense Crew AI` -> opens `Work Orders` -> **Update**.
   - Enters interim note `"Isolated lamp driver; ordering replacement"` -> clicks **Log Progress** -> Stage `3. In Progress` lights up and `Progress Updates` logs the timestamped entry.
   - Uploads proof photo + completion note `"First repair attempt"` -> clicks **Mark work done** -> Stage `4. Evidence ✓`, Stage `5. Officer Review`.
4. **Officer — Review, Rejection & Rework Loop (`45s`):**
   - Officer opens `Verify Work` -> clicks **Details** on the work order -> shows completion note, proof photo, and progress log together.
   - Enters comment `"Glare shield misaligned; capture daylight photo"` -> clicks **Send back**.
   - Show the **Rework Loop Active (×1 rejected)** stepper state (`↻ 3. Rework (#1)`, `! 4. Evidence`, `! 5. Officer Review`, `! 6. Rejected (×1)`) with the rejected photo and note **preserved** inside *Returned for Correction & Rejected Evidence*.
5. **Technician Resubmission -> Officer Closure & Full Audit History (`30s`):**
   - Technician logs rework note, uploads updated proof photo, and resubmits -> Officer clicks **Verify and close**.
   - Show all 8 green stages (`✓ 1. Created` .. `✓ 8. Audit Trail`), `Verification Decision: approved`, `Rework History`, and the complete chronological audit timeline.
