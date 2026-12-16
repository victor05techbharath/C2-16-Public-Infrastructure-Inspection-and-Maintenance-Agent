# Visakhapatnam Synthetic Dataset Validation & Normalization Report

## 1. Source Dataset Identity & Verification

- **Source Directory:** `C2_16_Synthetic_Dataset/` (8 CSV files)
- **Operational Scope Note (`C2_16_Synthetic_Dataset/README.txt` line 25):**  
  > *"Location names and coordinates are fictionalized test data around Visakhapatnam; do not use for real dispatch."*
- **Geographic Extent Verified:** Visakhapatnam test corridor across **15 wards** (`Ward 1` through `Ward 15`, normalized to `AREA-W01` .. `AREA-W15`).
- **Source Immutability:** Original files in `C2_16_Synthetic_Dataset/` remain untouched (`git status` confirms clean source CSVs).

---

## 2. Record Count Reconciliation (CSV -> Normalized Staging JSON)

Executed via `ward-asset-sentinel/scripts/seed_staging_csv.py --write` into gitignored `ward-asset-sentinel/data/staging_normalized/` (`reference_date = 2026-12-09`):

| Source CSV | Source Rows | Target MongoDB Collection | Normalized Docs | Notes |
|---|---|---|---|---|
| `users.csv` | `53` | `users` | `53` | `18` citizen, `17` employee, `16` technician, `2` admin |
| *(derived from `assets.csv` wards)* | — | `areas` | `15` | `AREA-W01` .. `AREA-W15` with GeoJSON centroids |
| `assets.csv` | `150` | `assets` | `150` | Canonical asset types (`cctv`, etc.) & GeoJSON Points |
| `inspections.csv` | `652` | `inspections` | `652` | Validated condition ratings & inspector references |
| `complaints.csv` | `900` | `complaints` | `900` | Preserves duplicate/canonical parent relationships |
| `work_orders.csv` | `520` | `work_orders` | `520` | `134` active standard orders, `72` open make-safe tasks, `216` superseded open standard orders marked `is_active_standard_order: false`, `98` closed (`verified`) |
| `risk_scores.csv` | `150` | `risk_assessments` | `150` | Computed via `ward/risk.py` weights (`sum = 100`) |
| `asset_history.csv` | `2,072` | `asset_events` | `2,072` | Chronological asset history linked by `asset_id` |
| `audit_log.csv` | `300` | `audit_logs` | `300` | Preserves `actor_id` references to `users.user_id` |
| *(supporting default)* | — | `risk_policies` | `1` | `POLICY-DEFAULT-V1` |
| *(supporting counters)* | — | `counters` | `7` | Initialized above max existing suffixes |
| **Total** | **`4,797` CSV rows** | **11 Collections** | **`4,820` docs** | **0 rejected records, 0 schema errors** |

---

## 3. Exact Investigation of the 512 Validation Warnings

Every one of the **512 warnings** in `validation_report.json` represents preserved historical anomalies in the synthetic dataset rather than schema failures (`0` schema errors, `0` rejected records):

1. **`work_orders / wo_created_before_source_complaint` — `268` warnings:**  
   Work orders whose synthetic `created_at` precedes the linked complaint's `reported_at`. Records are preserved intact with the timestamp anomaly flagged rather than modifying source dates.
2. **`work_orders / superseded_open_standard_order` — `216` warnings:**  
   Historical CSV data contains multiple open standard work orders for the same asset. Because MongoDB enforces partial unique index `uidx_work_orders_active_standard_per_asset` (`is_active_standard_order: true`), the normalizer deterministically selects the single active standard order per asset (`134` assets) and sets `is_active_standard_order: false` on the `216` older/superseded open standard orders (`superseded_by_work_order_id` preserved, `legacy_status` retained). Make-safe orders (`72` open) remain separate and permitted.
3. **`complaints / dup_reported_before_parent` — `28` warnings:**  
   Duplicate complaints whose synthetic timestamp precedes `duplicate_of_complaint_id`'s `reported_at`. Preserved cleanly without dropping duplicate links.

---

## 4. Risk Recalculation vs `risk_scores.csv`

Comparing deterministic `ward/risk.py` outputs against `risk_scores.csv` (`reconciliation_report.json`):
- **Assets compared:** `150`
- **Band matches:** `58` | **Exact score matches:** `2` | **Score differences:** `148`
- **Root Cause:** `risk_scores.csv` contains pre-computed synthetic `previous_failures_norm` and `location_risk_norm` columns derived without underlying failure-event rows or `exposed_to_weather` booleans in `assets.csv`. Normalization uses canonical `ward/risk.py` calculations rather than copying ungrounded scores or inventing synthetic failure history.

---

## 5. Importer Readiness Summary (`scripts/import_staging_normalized.py`)

- Offline validation & BSON UTC hydration verified via `scripts/import_staging_normalized.py` (default `--dry-run`): **4,820 / 4,820** documents pass `$jsonSchema` checks cleanly with zero broken references.
- **Status of Live Import:** **Pending execution** (requires `wardsense_staging_init` schema initialization + explicit approval before running `--apply` against `c2_16_wardsense_staging`).
