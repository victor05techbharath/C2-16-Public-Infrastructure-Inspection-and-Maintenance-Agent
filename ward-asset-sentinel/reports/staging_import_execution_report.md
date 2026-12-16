# Staging Normalized Dataset Import Execution Report

**Status:** **PASS**  
**Timestamp:** 2026-12-17  
**Target Database:** `c2_16_wardsense_staging` (Protected `c2_16_wardsense` untouched)  
**Runtime User:** `wardsense_staging_app` (`readWrite` scoped strictly to `c2_16_wardsense_staging`)

---

## 1. Pre-Import Safety Checks (`PASS`)

- `scripts/audit_mongo_staging.py --live`:
  - `config_valid_for_staging: true`, `effective_db_name: "c2_16_wardsense_staging"`, `isolated_to_staging_only: true`
  - `overbroad_or_production_roles: []`, `protected_resource_privileges: []`
  - `existing_collections`: all `14` expected (`missing_collections: []`, `validator_mismatches: []`)
  - `missing_indexes: {}`, `index_conflicts: []`, `expected_non_id_indexes_total: 57`
- `scripts/import_staging_normalized.py` (dry-run): Confirmed `4,820` validated, UTC BSON-hydrated documents across `11` collections (`0` rejected, `0` schema errors, `512` preserved warnings).

---

## 2. Import Execution Summary (`PASS`)

**Command:** `python .\scripts\import_staging_normalized.py --apply` (duration: `3m19s`, exit code: `0`)

| Collection | Upserted (Inserted) | Modified | Unchanged | Post-Import Live Count |
|---|---:|---:|---:|---:|
| `risk_policies` | 1 | 0 | 0 | **1** |
| `users` | 53 | 0 | 0 | **53** |
| `areas` | 15 | 0 | 0 | **15** |
| `assets` | 150 | 0 | 0 | **150** |
| `inspections` | 652 | 0 | 0 | **652** |
| `complaints` | 900 | 0 | 0 | **900** |
| `work_orders` | 520 | 0 | 0 | **520** |
| `risk_assessments` | 150 | 0 | 0 | **150** |
| `asset_events` | 2,072 | 0 | 0 | **2,072** |
| `audit_logs` | 300 | 0 | 0 | **300** |
| `counters` | *(7 `$max` updated)* | — | — | **7** |
| `maintenance_history` *(not in dataset)* | — | — | — | **0** |
| `attachments` *(not in dataset)* | — | — | — | **0** |
| `agent_logs` *(not in dataset)* | — | — | — | **0** |
| **Total Across All 14 Collections** | **4,813 + 7 counters** | **0** | **0** | **4,820** |

---

## 3. Post-Import Read-Only Verification (`PASS`)

- **Document & Relationship Integrity:**
  - `duplicate_keys`: `{}` (`0` duplicate business primary keys across all collections)
  - `active_std_wo_count`: `134` across `134` unique assets (`1:1` active standard order invariant preserved)
  - `missing_refs_count`: `0` (verified `assets -> areas`, `inspections -> assets/areas/users`, `complaints -> assets/users/duplicate/canonical`, `work_orders -> assets/areas/users/complaints`, `risk_assessments -> assets`, `asset_events -> assets`, `audit_logs -> users`)
  - `maintenance_history`, `attachments`, and `agent_logs` confirmed empty (`0` documents each).
- **Schema Validators, Indexes & Isolation (`audit_mongo_staging.py --live`):**
  - `connection.ok: true`, `transactions_supported: true`
  - `missing_collections: []`, `validator_mismatches: []`, `missing_indexes: {}`, `index_conflicts: []`
  - `isolated_to_staging_only: true`, `overbroad_or_production_roles: []`, `protected_resource_privileges: []` (`c2_16_wardsense` remains isolated and untouched).
- **Preserved Normalization Warnings (`data/staging_normalized/validation_report.json`):** `512` non-blocking synthetic historical timestamp/superseded warnings (`268` WO-before-complaint, `216` superseded open standard WOs, `28` dup-before-parent), `0` rejected records, `0` schema errors.
