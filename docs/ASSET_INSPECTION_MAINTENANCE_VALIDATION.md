# Asset, Inspection & Maintenance Lifecycle Relationship Validation

## 1. End-to-End Entity Relationship Chain

```text
areas (area_id)
  └── assets (asset_id, area_id, condition_rating, status)
        ├── inspections (inspection_id -> asset_id, area_id, inspector_id)
        ├── complaints (complaint_id -> asset_id, citizen_id, duplicate_of_complaint_id)
        ├── work_orders (work_order_id -> asset_id, area_id, assignee_id, linked_complaint_ids)
        │      └── partial unique rule: at most 1 active standard work order per asset
        │      └── separate track: is_make_safe=true tasks allowed alongside standard WO
        ├── risk_assessments (risk_score_id -> asset_id, policy_id)
        ├── maintenance_history (maintenance_id -> asset_id, area_id)
        ├── asset_events (history_id -> asset_id, area_id)
        └── audit_logs (audit_id -> actor_id, target_type, target_id)
```

---

## 2. Validated Workflow Rules & Invariants

### A. Asset Registration & Condition Scale Integrity
- Coordinates are validated against WGS84 bounds (`lat` in `[-90, 90]`, `lng` in `[-180, 180]`), rejecting `(0, 0)` sentinels, booleans, and non-finite floats.
- Condition scale drift is prevented via `ward/risk.py::convert_condition_rating()`, mapping legacy UI scale (`1_unsafe_to_5_good`) cleanly to canonical MongoDB scale (`1_best_to_5_worst`) via `6 - value`, rejecting booleans, `0`, or values `> 5`.

### B. Parent Reference & Orphan Prevention
- `service.add_complaint()`, `service.record_inspection()`, `service.report_failure()`, and `service.upsert_order()` verify parent asset existence via `service.get_asset()`, rejecting unknown asset IDs cleanly (`Refused` -> HTTP `400`).
- `AreaAssetRepo` verifies target `area_id` existence before registering/updating assets.

### C. Single Active Standard Work-Order Rule
- **SQLite (`ward/service.py`):** Enforced by `upsert_order()` + partial unique index; calling `upsert_order()` when an order is already `queued` or `assigned` tightens severity (`Corrective repair` / `Detailed inspection / replacement`) and deadline (`min(due, existing_due)`) without inserting duplicate open orders. Recurring assets (`>= 3` failures / recurrence trigger) automatically escalate to `Detailed inspection / replacement`.
- **MongoDB (`ward/mongo.py`):** Enforced by partial unique index `uidx_work_orders_active_standard_per_asset` (`unique=True`, `partialFilterExpression={"is_active_standard_order": True}`). Historical/superseded orders and `make_safe` orders keep `is_active_standard_order: false`.

### D. Status Transitions, Proof-of-Work & Verification
- `queued -> assigned`: `service.assign()` enforces team skill match (`Electrical`, `Civil`, `Mechanical`, `Sanitation`, `Fire safety`) and checks available team capacity (`load < capacity`).
- `assigned -> review`: `service.submit_work()` permits **only** the assigned technician team and **requires** a verified proof photo (`"Attach a photo of the finished work."`).
- `review -> closed` or reopen (`assigned`/`queued`): `service.verify()` is restricted to staff (`employee`, `admin`); approval closes the work order, resolves all open complaints on the asset, records maintenance/inspection history, and updates asset condition/replacement dates. Rejection reopens the order (`+2` day due date), clears `photo` and `ai_check`, and logs the rejection comment.

### E. Role-Based Authorization Boundaries
- `public` (Customer): Blocked (`403`) from `/api/assets` creation, inspections, `/api/orders`, and `/api/users`.
- `technician`: Blocked (`403`) from `/api/orders/<id>/verify`, inspections, and admin endpoints; restricted to assigned team's work orders and attachments.
- `employee`: Can record inspections, failures, and verify orders; blocked (`403`) from admin-only user provisioning and asset creation/retirement.
- `admin`: Full access across assets, dispatch, verification, agent planning, and user management.

---

## 3. Automated Test Evidence

All 8 lifecycle tests in `ward-asset-sentinel/tests/test_lifecycle_validation.py` executed and passed offline:
1. `test_missing_parent_asset_rejected_across_lifecycle` — PASSED
2. `test_single_open_standard_order_tightens_instead_of_duplicating` — PASSED
3. `test_invalid_status_transitions_team_skills_and_photo_guard` — PASSED
4. `test_role_authorization_boundaries_across_endpoints` — PASSED
5. `test_condition_scale_conversion_rejects_invalid_values` — PASSED
6. `test_mongo_area_asset_repo_retire_and_compensating_unset_rollback` — PASSED
7. `test_mongo_schema_and_partial_unique_index_contract` — PASSED
8. `test_health_endpoints_and_proxy_security_headers` — PASSED
