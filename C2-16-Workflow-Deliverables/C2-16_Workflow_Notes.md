# C2-16 — Updated End-to-End System Workflow Notes

**Project:** Agentic AI-Powered Public Infrastructure Inspection and Maintenance Agent (TechBharat AI CoE Cohort #2)  
**Deliverables:**
- [C2-16_Updated_End-to-End_Workflow.png](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/C2-16-Workflow-Deliverables/C2-16_Updated_End-to-End_Workflow.png) (`2880×1620` 16:9 high-resolution raster)
- [C2-16_Updated_End-to-End_Workflow.svg](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/C2-16-Workflow-Deliverables/C2-16_Updated_End-to-End_Workflow.svg) (editable vector)
- [C2-16_Workflow_Notes.md](file:///c:/Users/Vincent%20John%20Mark/Desktop/C2-16/C2-16-Workflow-Deliverables/C2-16_Workflow_Notes.md) (this document)

> **Scope Notice:** The updated workflow diagram represents the **intended target C2-16 PoC architecture** aligned with the Solution Design Document and the December 9, 2026 mentor review, rather than only what is currently implemented in the supplied ZIP (`ward-asset-sentinel`).

---

## 1. Workflow Stage Summary

1. **Stage 1 — System Setup, RBAC & Asset Registry:**
   - **Admin / Super Admin** provisions employee accounts, grants RBAC access, maps employees and technicians to geographical areas/wards/geofences/radii, links technicians to responsible employees, and configures asset types, risk weights, and policies.
   - Public infrastructure assets are registered with unique `Asset ID`, type, GPS coordinates (`lat`/`lng`), ward/area, installation date, expected useful life, criticality, and operational status.
   - Supports **8 infrastructure categories** (`Streetlights`, `Water Pumps`, `Drainage Systems`, `Roads`, `Public Toilets`, `CCTV Cameras`, `Park Equipment`, `Fire-Safety Equipment`), with **3 demonstrated in depth for the PoC** (`Streetlights`, `Water Pumps`, `Drainage Systems`).

2. **Stage 2 — Four Independent Triggers (Converging into Stage 3):**
   - **Trigger A (Scheduled Preventive Maintenance):** Periodic scheduler evaluates inspection due dates, flags overdue and due-soon assets, and sends candidates with asset history for risk scoring.
   - **Trigger B (Citizen Complaint Intake):** Logged-in citizen submits description, GPS location, and optional photograph (stored and linked directly; no CV model). AI classifies the complaint and assists geo/ID asset matching. Uncertain matches escalate to the **Employee/Supervisor** for manual linking (`NO` branch); confirmed duplicate open issues merge/link to the existing open ticket (`YES` branch) instead of creating duplicate repair orders.
   - **Trigger C (Field Inspection Finding):** Technician visits an asset, records condition and notes, and uploads photos; AI converts free-text notes into structured findings via schema validation before entering the Risk Engine.
   - **Trigger D (Reported Failure):** Reported or detected failure identifies the asset, pulls prior failures and maintenance records, and triggers central evaluation including recurring-failure rules.

3. **Stage 3 — Central AI Agent Orchestration & Guardrails:**
   - All four triggers converge into an 8-step orchestrator: (1) receive event, (2) identify asset, (3) retrieve asset metadata, (4) retrieve inspection history, (5) retrieve complaint history, (6) retrieve maintenance/work-order history, (7) retrieve staff availability & geo-assignments, (8) determine next operation.
   - AI handles unstructured language tasks (triage, extraction, asset-match assistance, context synthesis, plain-language explanations).
   - **Guardrails:** Output schema validation, prompt-injection filtering, and backend RBAC checks. **The LLM never computes or overrides deterministic risk scores or rules.**

4. **Stage 4 — Deterministic Risk Engine (0–100):**
   - Computes a transparent weighted score from 7 normalised `[0..1]` factors:
     - Inspection findings (**25**), Previous failures (**20**), Citizen complaints (**15**), Usage / criticality (**15**), Asset age (**10**), Maintenance history (**10**), Location & risk factors (**5**) → **Total = 100**.
   - Risk bands: **Low (0–24)**, **Medium (25–49)**, **High (50–74)**, **Critical (75–100)**.
   - **Criticality Floor:** Fire-safety equipment and water pumps never drop below **Medium** risk while a failure remains open.
   - Every assessment persists its factor breakdown and explanation.

5. **Stage 5 — Recurring-Failure Detection (Deterministic):**
   - Triggered if **Rule A** (`≥ 3` failures in 6 months) **OR Rule B** (`≥ 2` complaints `+` `≥ 1` failure in 30 days) is met.
   - Flags asset as recurring-failure, suppresses ordinary repair tickets, links to one open inspection/replacement recommendation (or creates one), and routes to Supervisor approval.
   - **Safety Exception:** An immediate safety hazard always generates an instant **Make-Safe Task**, even for a recurring-failure asset.

6. **Stage 6 — Action Planning & Work-Order Assignment:**
   - Determines action (`Monitor`, `Schedule Inspection`, `Repair`, `Make-Safe Task`, `Detailed Inspection`, `Replacement Recommendation` — replacement requires human approval).
   - Work orders are prioritised by risk and criticality, linked to the asset and responsible Employee, and assigned by **geographical area / geofence / configurable radius**, **technician skills**, and **workload/availability**.
   - **HITL Override:** Employees can review or override priority/assignment with a mandatory reason recorded in the Audit Log.

7. **Stage 7 — Technician Execution (Role-Specific Dashboard):**
   - Technician views only assigned tasks, asset metadata, GPS location, original citizen photographs, and prior inspection info.
   - Updates status, submits notes/photos, and can report **partial completion, blocked work, or missing resources** (`NO` branch → escalates to Employee for review/reassignment back to Stage 6).
   - Completed tasks (`YES` branch) attach completion notes and after-photographs and advance to Stage 8.

8. **Stage 8 — Human-in-the-Loop (HITL) Verification & Approvals:**
   - Employee/Supervisor visually compares original complaint + before-photos, original issue, work-order instructions, technician completion notes, and after-photos (no CV model).
   - **Unsatisfactory (`NO`):** Evidence rejected with mandatory reason; work order reopened and returned to Technician for rework.
   - **Satisfactory (`YES`):** High (50–74) and Critical (75–100) closures, plus replacement and asset-retirement decisions, require mandatory authorised human approval. Low/Medium closures follow configured policy.

9. **Stage 9 — Asset History, Audit Trail, Notifications & RBAC AI Assistants:**
   - Full lifecycle events, score breakdowns, flags, overrides, evidence, and closures are recorded to the **Asset Timeline** and **Audit Log**, triggering continuous re-evaluation.
   - Status notifications are sent to Citizens, Employees, and Technicians.
   - **Role-Specific UI & AI Assistants:** Modules appear/disappear by role, and AI assistants operate strictly inside backend RBAC boundaries (Citizen = own complaints only; Technician = assigned tasks & related assets only; Employee = authorised geographical areas only; Admin/Super Admin = system-wide analytics & config without needing field GPS).

10. **Connected Data Layer (10 Principal Collections):**
    - `Users & Roles`, `Areas & Geo Assignments`, `Assets`, `Inspections`, `Complaints`, `Work Orders`, `Risk Assessments`, `Maintenance History`, `Attachments (Photos)`, and `Audit Logs`.

---

## 2. Decisions Incorporated from Mentor Meeting (Dec 9, 2026)

| Topic | Mentor Decision (Shyam Kumar Kamasani) | How Incorporated in Workflow |
|---|---|---|
| **User & Org Hierarchy** | Admin creates employee accounts and grants access; employees and technicians are users with distinct roles and responsibilities; technicians map to respective employees. | Stage 1A/1B explicitly shows Admin provisioning, distinct Employee vs. Technician roles, and Employee–Technician linkage. |
| **Geographical Boundaries** | Assignment uses geographical areas, geofences, or configurable radius so area-assigned technicians handle local work. | Stage 1B configures wards/geofences/radii; Stage 6B assigns work orders by area/geofence/radius + skill + workload. |
| **Role-Specific UI & GPS Scope** | UI modules appear/disappear per role; Employee and Technician dashboards differ; Admin/Super Admin primarily need analytics/auditing rather than field-level GPS. | RBAC UI panel (Column 5) separates all 4 dashboards and notes Admin analytics focus without field GPS. |
| **Role-Specific AI Chatbots** | Every role has a chatbot, strictly enforced by RBAC (e.g., Technician cannot retrieve Employee/Admin data; Citizen sees only own complaints). | Column 5 RBAC panel + Stage 3 guardrails enforce backend RBAC on all AI assistant queries. |
| **Photos vs. Computer Vision** | With HITL verification, trained CV defect detection is **not** needed for the PoC; store photos in storage/DB and display them for technician and supervisor review. | Trigger B, Stage 7, Stage 8, and Data Layer store and surface photos directly for HITL visual review without any CV model. |

---

## 3. Current Codebase (`ward-asset-sentinel` ZIP) vs. Intended PoC Workflow

For transparency during mentor review, the table below records key differences observed between the inspected ZIP code and the target PoC workflow:

| Area | Current State in Supplied ZIP | Target PoC Workflow (Diagram) |
|---|---|---|
| **Risk Weights & Bands** | `ward/risk.py` uses weights `24, 21, 15, 20, 10, 5, 5` and thresholds `35 / 50 / 70`, with `failures >= 3` only. | SDD weights `25, 20, 15, 15, 10, 10, 5`, bands `0–24 / 25–49 / 50–74 / 75–100`, both recurring rules (`3 in 6 mo` OR `2 complaints + 1 failure in 30d`), Safety Exception, and Criticality Floor. |
| **Geo / Geofence Scoping** | Teams are global (`teams` table) without ward/geofence/employee linkage (`schema.sql`). | Employees and Technicians mapped to geographical areas/geofences/radii and linked hierarchically. |
| **Complaint De-duplication & Matching** | `add_complaint` requires an explicit `asset_id`; no AI uncertain-match escalation or duplicate complaint linking flow. | AI classifies + geo/ID matches asset; uncertain matches escalate to Employee; duplicates link to existing open issue. |
| **Role-Specific AI Chatbots** | `/api/agent/chat` is restricted to `employee`/`admin` (`STAFF`) only and returns full ward snapshot. | All 4 roles have RBAC-scoped AI assistants strictly filtered by backend permissions. |
| **HITL Photo Verification** | `ward/agent.py` includes an optional `check_photo` LLM call alongside human verification. | PoC explicitly uses HITL visual verification (before/after photos stored & displayed; no separate CV model). |
| **High-Risk Closure & Partial Progress** | `verify` allows any `STAFF` to close any order without a separate High/Critical supervisor gate; `submit_work` only supports marking done with a photo. | Explicit High/Critical mandatory supervisor approval gate; Technician partial/blocked progress reporting & escalation loop. |

---

## 4. Unresolved Assumptions Requiring Mentor Confirmation

1. **Technician Account Provisioning:** Admin creates Employee accounts, and Technician self-registration is not assumed. Should **only** Admin create Technician accounts, or may Employees create/onboard Technicians within their own assigned geographical areas (with Admin approval/audit)?
2. **Low / Medium Risk Closure Policy:** High and Critical closures strictly require Employee/Supervisor approval. For Low (0–24) and Medium (25–49) work orders, should closure also go through Employee verification (as a standard queue review) or allow configurable auto-closure when completion notes and after-photos are attached?
3. **Employee–Area Cardinality & Geofence Rules:** Can one Employee supervise multiple wards/geofences, and if no technician is available within the configured radius, should the system auto-expand the radius or escalate immediately to the Employee?
4. **Notification Channels for PoC:** Should PoC notifications be in-app dashboard status feeds/badges only, or are email/SMS/WhatsApp hooks expected during the PoC?
5. **LLM Provider & Photo Storage Choice:** The Solution Design leaves LLM provider "to be decided", while the ZIP supports Gemini and Anthropic APIs and local JPEG uploads (`data/uploads`), and the Dec 9 meeting mentioned Gemini API keys and storage accounts/DB. Please confirm the standard LLM API and attachment storage target for the Cohort #2 PoC evaluation.
6. **Super Admin vs. Admin Split:** Should Super Admin and Admin be separate permission tiers (e.g., Super Admin manages Admins and global risk weights, while Admin manages Employees and day-to-day operations), or a single combined administrative role for the PoC?
