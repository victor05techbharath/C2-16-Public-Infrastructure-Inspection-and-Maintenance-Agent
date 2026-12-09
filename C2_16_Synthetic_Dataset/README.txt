PROJECT C2-16 — SYNTHETIC DATASET
All records are fictional and intended for development/testing, not real municipal operations.

FILES
- assets.csv: 150 rows, 14 columns\n- inspections.csv: 652 rows, 9 columns\n- complaints.csv: 900 rows, 14 columns\n- work_orders.csv: 520 rows, 15 columns\n- risk_scores.csv: 150 rows, 14 columns\n- users.csv: 53 rows, 6 columns\n- asset_history.csv: 2072 rows, 6 columns\n- audit_log.csv: 300 rows, 6 columns\n
COVERAGE
- 150 assets across all eight asset classes in the design document; streetlights, water pumps and drainage are represented for the PoC focus.
- 900 citizen complaints, with duplicate links and repeated-issue test cases.
- Inspections, work orders, risk scores, users/roles, asset history and audit log.

RELATIONSHIPS
- assets.asset_id is the parent key for inspections, complaints, work_orders, risk_scores and asset_history.
- users.user_id is referenced by citizen_id, inspector_id, assignee_id, verified_by and actor_id.
- complaints.duplicate_of_complaint_id links a duplicate to an earlier complaint.
- work_orders.source_complaint_id links a work order to a complaint when populated.

RISK MODEL
Weights from the Solution Design Document: inspection findings 25; previous failures 20; citizen complaints 15; usage/criticality 15; asset age 10; maintenance history 10; location risk 5.
Bands: 0–24 Low; 25–49 Medium; 50–74 High; 75–100 Critical.
Recalculate scores in your application using the final agreed formula. The recurring_failure_flag is a synthetic test label; independently implement the document's exact rule (3+ failures in 6 months, OR 2+ complaints plus a failure within 30 days).

NOTES
- Dates are generated relative to 9 December 2026.
- condition_rating: 1 (best) to 5 (worst); criticality: 1 (low) to 5 (high).
- Location names and coordinates are fictionalized test data around Visakhapatnam; do not use for real dispatch.
