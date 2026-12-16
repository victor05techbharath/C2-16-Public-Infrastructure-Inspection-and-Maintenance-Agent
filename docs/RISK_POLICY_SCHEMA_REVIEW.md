# Risk-Policy Schema Coordination & Review Proposal

> **Coordination Note:** No direct sign-off from Vincent has occurred on branch `feature/staging-db-and-deployment` (`3a4eb56`). This document provides a non-breaking technical change proposal for review and coordination prior to branch integration.

---

## 1. Current State Inspection (`3a4eb56`)

### Scoring Engine (`ward/risk.py`)
`ward/risk.py` enforces deterministic 100-point risk scoring across 7 factors (`WEIGHTS`, total = 100):
- `inspection_findings`: `25`
- `previous_failures`: `20`
- `citizen_complaints`: `15`
- `usage_criticality`: `15`
- `asset_age`: `10`
- `maintenance_history`: `10`
- `location_risk`: `5`

Risk bands (`BANDS`):
- `Critical`: `>= 75`
- `High`: `>= 50`
- `Medium`: `>= 25`
- `Low`: `>= 0`

Fixed operational constants in `ward/risk.py`:
- `CRITICALITY_FLOOR_TYPES = {"fire_safety", "water_pump"}`
- Lookback windows: `FAILURE_WINDOW_DAYS = 183`, `COMPLAINT_WINDOW_DAYS = 90`, `RULE_B_WINDOW_DAYS = 30`, `RECENT_COMPLAINT_PLAN_DAYS = 14`.
- Per-type inspection intervals and design life in `TYPES`.

### Current MongoDB `risk_policies` Schema (`ward/mongo.py`)
Lines `904–917` define:
```json
{
  "bsonType": "object",
  "required": ["policy_id", "version", "weights", "bands", "updated_at"],
  "properties": {
    "policy_id": {"bsonType": "string", "minLength": 1},
    "version": {"bsonType": ["int", "long"], "minimum": 1},
    "weights": {"bsonType": "object"},
    "bands": {"bsonType": "object"},
    "inspection_intervals_days": {"bsonType": "object"},
    "criticality_floor_types": {"bsonType": "array"},
    "updated_by": {"bsonType": ["string", "null"]},
    "updated_at": {"bsonType": "date"}
  }
}
```
Indexed uniquely by `uidx_risk_policies_id` on `policy_id`.

### Current Gaps & Inconsistencies
1. **No Active Flag / Effective Versioning:** `risk_policies` lacks `is_active` (bool) and `effective_from` (UTC date), so querying the active policy cannot rely on an explicit unique active marker or historical timeline without scanning all documents.
2. **Missing Dynamic Rule Parameters:** Policy configuration fields expected for Super Admin governance — such as `complaint_criticality_threshold`, `recurrence_thresholds` (failure window / count), and per-type `design_life_years` — are not explicitly modeled in the schema validator.
3. **Missing Audit Provenance Fields:** Only `updated_by` and `updated_at` exist; `updated_by_role`, `policy_reason`, and `previous_policy_id` are not recorded on policy documents.
4. **Hardcoded Fallback in Repositories:** `AreaAssetRepo` on `3a4eb56` evaluates risk using `ward/risk.py` constants rather than loading an active `risk_policies` document when present.
5. **`weights` Sub-Object Unconstrained:** `"weights": {"bsonType": "object"}` allows arbitrary/missing keys or negative numbers unless application logic validates sum == `100` before database write.

---

## 2. Proposed Backward-Compatible Schema Evolution

To stay 100% compatible with existing normalized records (`POLICY-DEFAULT-V1` in `data/staging_normalized/collections/risk_policies.json`) while enabling Super Admin policy management:

- Keep `required` unchanged: `["policy_id", "version", "weights", "bands", "updated_at"]`.
- Add **optional** validated properties to `risk_policies`:
  - `is_active`: `{"bsonType": "bool"}` (paired with a partial unique index `{"is_active": True}` once Vincent's policy workflow migrates existing docs)
  - `effective_from`: `{"bsonType": "date"}`
  - `previous_policy_id`: `_string_or_null()`
  - `updated_by_role`: `_string_or_null()`
  - `policy_reason`: `_string_or_null()`
  - `complaint_criticality_threshold`: `{"bsonType": ["int", "long", "double"], "minimum": 0, "maximum": 100}`
  - `lookback_windows_days`: object (`failure_window`, `complaint_window`, `recurrence_window`)
  - `design_life_years`: object keyed by canonical asset type
  - Inside `weights`: explicit optional numeric properties for the 7 factors (`minimum: 0, maximum: 100`), while application-level policy service enforces `sum(weights.values()) == 100` and strict monotonic band ordering (`Critical > High > Medium > Low`).

---

## 3. Compatibility & Migration Plan

1. **Zero-Downtime Existing Staging Compatibility:** Because all new fields are added to `properties` (not `required`), existing `POLICY-DEFAULT-V1` passes strict `$jsonSchema` validation without failing existing documents or breaking Phase 3 normalized imports.
2. **Backfill Before Activating Partial Unique Index:** When deploying policy versioning, backfill `is_active: true` onto `POLICY-DEFAULT-V1` (and `is_active: false` on any archived versions) *before* creating a unique partial index on `{"is_active": true}`.
3. **Immutable Versioning Pattern:** Treat `risk_policies` as append-only (`POLICY-V1`, `POLICY-V2`, ...) and store `policy_id` + `policy_version` on every newly created `risk_assessments` document so historical scores remain explainable after threshold changes.

---

## 4. Verification Status & Items Requiring Vincent's Confirmation

- **Tested Now (`tests/test_lifecycle_validation.py::test_mongo_schema_and_partial_unique_index_contract`):** Verified current `risk_policies` required fields (`policy_id`, `version`, `weights`, `bands`, `updated_at`), unique `policy_id` index, and existing weight constants in `ward/risk.py`.
- **Items for Vincent's Confirmation:**
  1. Exact field names used by Super Admin API/UI for `complaint_criticality_threshold` and recurrence thresholds.
  2. Whether weight edits are immutable policy versions (`POLICY-V2`) vs in-place updates on an active policy document.
  3. Whether historical `assets.latest_risk` values should be recomputed asynchronously or on-demand after a policy change.
