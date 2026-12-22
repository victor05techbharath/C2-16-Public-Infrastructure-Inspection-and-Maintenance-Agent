# Consolidated 8-Stage Work Order Lifecycle

All work-order inspection, team assignment, interim progress tracking, technician evidence upload, officer verification, rejection/rework loops, resolution closure, and full audit history live inside one consolidated UI component: **`<WorkOrderDetailsModal />`** (`frontend/src/WorkOrderDetails.jsx`), mounted cleanly on `Work Orders` (`admin.jsx`), `Verify Work` (`staff.jsx`), and Technician `Work Orders` (`staff.jsx`).

## 1. The Connected 8-Stage Visual Chain

`computeStageStates(d)` derives stage states directly from persisted MongoDB/SQLite records (`status`, `team`/`assignee_id`, `progress_updates`, `completion_evidence`/`photo`, `rejection_history`, `verification`, `timeline`):

1. **Created (`1. Created`)** — Asset summary, 100-point risk score at creation (`risk_score_at_creation`), priority, safety/escalation badges, linked citizen complaints, and creation metadata (`created_on`, `source`).
2. **Assigned (`2. Assigned`)** — Assigned team & assignee resolution; Admins can assign/reassign inline (`POST /api/orders/<id>/assign`) with skill and distributed capacity checks (`CAP::<team>`).
3. **In Progress (`3. In Progress` / `3. Rework (#N)`)** — Technicians and staff log interim progress notes (`POST /api/orders/<id>/progress`). In MongoDB mode, status transitions to `in_progress`; in SQLite mode, progress events accumulate cleanly under `events(kind='progress')`.
4. **Evidence Submitted (`4. Evidence`)** — Technicians attach required proof photos + work notes (`POST /api/orders/<id>/submit`). MongoDB stores binary images in GridFS (`attachments` `ATT-*`); SQLite stores verified JPEG re-encoded uploads under `DATA_DIR/uploads/`.
5. **Officer Review (`5. Officer Review`)** — Displays the completion note and proof photo (`/api/photos/<name>`). (Legacy `"Ask AI to check photo"` stays disabled in MongoDB mode where `photo_check_supported=false`.)
6. **Decision / Rejection & Rework (`6. Decision` / `6. Rejected (×N)`)** — Officers/Admins decide via `POST /api/orders/<id>/verify`:
   - **Send Back (`approved=false`):** Appends an entry to `rejection_history` preserving `rejected_at`, `rejected_by`, `comment`, **and `prior_evidence` (`notes` + `photo` / `photo_url` in MongoDB; `events` note in SQLite)**; transitions status back to `assigned`/`queued`; activates the Amber Rework Banner (`Rework Loop Active (×N rejected)`) while maintaining the **same work-order record** (`work_order_id` / `id`).
   - **Approve (`approved=true`):** Resolves open complaints on the asset, optionally marks asset replacement (`replaced=true`), sets `status="closed"`, and logs closure timestamp & verifier.
7. **Resolved (`7. Resolved`)** — Read-only closed summary showing verification decision (`approved`), `closed_on`, and full rework history summary (`Rework History: Returned N× during review...`).
8. **Audit Trail (`8. Audit Trail`)** — Chronological timeline merging `asset_events` and immutable `audit_logs` (MongoDB) or `events` (SQLite).

## 2. API Endpoints & DTO Parity

| Endpoint | Methods | Roles | Purpose |
|---|---|---|---|
| `/api/orders` | `GET` | Technician (own jobs), Officer, Admin, Super Admin | List work orders enriched with `progress_count`, `rejection_count`, `latest_progress`, `verification_decision` |
| `/api/orders/<order_id>` | `GET` | Technician (assigned check), Officer, Admin, Super Admin | Complete 8-stage consolidated DTO (`progress_updates`, `completion_evidence`, `verification`, `rejection_history`, `photo_url`, `timeline`, `audit_trail`, `available_teams`) |
| `/api/orders/<order_id>/progress` | `POST` | Technician (assigned check), Officer, Admin, Super Admin | Record interim in-progress execution note and append audit/asset event |
| `/api/orders/<order_id>/submit` | `POST` | Technician (assigned check) | Submit completion note + mandatory image proof (`review` stage) |
| `/api/orders/<order_id>/verify` | `POST` | Officer, Admin, Super Admin | Approve closure (`closed`) or reject with preserved evidence (`assigned`/`queued` rework loop) |
| `/api/orders/<order_id>/assign` | `POST` | Admin, Super Admin | Assign or reassign crew subject to skill & capacity checks |
