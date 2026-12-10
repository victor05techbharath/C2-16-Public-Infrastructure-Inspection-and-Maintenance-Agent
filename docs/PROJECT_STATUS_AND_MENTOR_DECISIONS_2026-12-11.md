# C2-16 WardSense — Project Status & Mentor Decisions

**Status snapshot:** 11 December 2026  
**Project:** C2-16 — Agentic AI-Powered Public Infrastructure Inspection and Maintenance Agent  
**Target collaboration branch:** `feature/mongodb-migration`

This note distinguishes the shared repository baseline from local UI work reported during development that still needs to be synchronized from the developer workspace.

## 1. Shared repository baseline

The published feature branch currently contains commit `10ed328a9f52640ee8ef5975e9538ba69a1db402` (`feat: add MongoDB infrastructure and deterministic risk engine`).

### Implemented and published

- Deterministic risk engine in `ward/risk.py`: transparent factor scoring, configured risk bands, recurrence rules, duplicate-complaint canonicalization, safety exception handling, and criticality floors.
- MongoDB infrastructure in `ward/mongo.py`: configuration, client lifecycle, connectivity/health checks, collection initialization, schema validators, indexes, and transaction helpers.
- MongoDB dependencies and environment placeholders.
- Developer, audit, migration-plan, and data-dictionary documentation.

### Verification reported during development

- Risk-engine tests: 10 passed.
- Offline project tests: 25 passed, 1 skipped.
- Atlas connection/ping and replica-set topology verified; target database initialized with 14 collections.
- These checks validate the risk engine and MongoDB infrastructure, not an application-wide MongoDB migration.

### Outstanding database work

- The running application still uses SQLite through `ward/db.py` and the current service layer.
- MongoDB is infrastructure alongside SQLite, not yet the operational persistence layer.
- Synthetic CSV data has not been imported into Atlas.
- Live Mongo integration-test isolation still needs fixing; do not weaken assertions or skip the live test to hide it.
- Do not describe MongoDB migration as complete until service/API workflows, importer, and end-to-end tests use MongoDB.

## 2. Mentor and Partnerships guidance — 10 December 2026

### Architecture and data model

- Shyam Kumar Kamasani accepted continuing with MongoDB, provided the team maintains clear documentation of the data model, hierarchy, and relationships.
- Keep entity relationships and parent/child structures explicit. Update the data dictionary and migration documentation when the model changes.

### Authentication and user administration

- Maintain one common login flow.
- Citizens can self-register to submit complaints.
- Employee accounts are created by an admin.
- For this phase, the admin shares employee credentials manually. Automated email/SMS delivery is a later enhancement.
- Build a separate **Master Data Management** module accessible to the **Super Admin**, to manage configurable reference data such as roles, designations, districts, and similar values.
- Master-data entries should populate relevant selectors when users are created or edited.
- The transcript does not define every permission boundary between Admin and Super Admin. Confirm those before adding more privilege rules.

### Maps

- The mentor recommended **Leaflet with OpenStreetMap** instead of depending on Google Maps tiles or rendering large static map images.
- Use an embedded, interactive geographic map; static screenshots and schematic placeholders do not meet the intended map experience.
- This is the recommended direction for the next map implementation.

### Gemini API and Google Cloud credits

- TechBharat Partnerships stated that C2-16 has a dedicated Google Cloud project, team members can use their TechBharat email accounts, and the project has **USD 200 in Google Cloud Platform credits**.
- Partnerships explicitly clarified that these are GCP credits, not Gemini-specific credits.
- Partnerships asked the team to explore Gemini API access through Google Cloud without making another purchase and offered to escalate exact access issues to a GCP expert.
- The meeting did **not** confirm that every Gemini API product, model, or billing SKU is covered by the USD 200 credits. Confirm eligibility with Partnerships before assuming Gemini usage is covered.
- Prefer the existing C2-16 project and billing setup. Do not create a personal billing account or use an unapproved organizational billing profile to bypass an access issue.
- Apply application-side rate limits, usage controls, and cost monitoring before enabling broad chatbot usage.

### Delivery sequence

- Complete the end-to-end application use-case flow first.
- Perform full API integration/testing after the core flow is implemented.
- Retain deterministic/rule-based behavior as a fallback when external model/API access is unavailable.

## 3. Local UI work reported but not yet synchronized

The following changes were reported as implemented and browser-checked in the local development workspace after the last published commit. They are **not confirmed to exist in this remote branch snapshot** and must be inspected, committed, and pushed from that workspace:

- Login simplified to username, password, and sign-in; the authenticated role determines dashboard routing.
- Complaint map/list experience with filters, refresh/polling, selection handoff, missing-GPS warning, and external directions links.
- Frontend bundle rebuilt after these UI changes.
- Browser checks reported for citizen, employee, and admin flows.

**Map caveat:** the reported complaint-map UI used the existing Google Maps widget, but a configured Google Maps key and working live map tiles were not verified. The mentor's subsequent recommendation is Leaflet + OpenStreetMap. Do not describe the map as a verified live Google map.

Before importing these local changes, review `git status`, preserve teammate changes, rebuild the frontend bundle from checked-in source, and run regression tests. Do not copy an older archive over the current working tree.

## 4. Recommended next work

1. Synchronize and publish current local application changes after reviewing the diff.
2. Replace the Google Maps-dependent implementation with Leaflet + OpenStreetMap and verify pan/zoom, markers, and complaint/asset selection.
3. Implement the Super Admin Master Data Management module and connect it to user-management forms.
4. Complete the SQLite-to-MongoDB application migration, including service/API workflows, idempotent dataset importer, and referential-integrity validation.
5. Fix live Mongo test isolation and run the full test suite.
6. Confirm Gemini API product/SKU eligibility with TechBharat Partnerships; then integrate with bounded usage, logging, and graceful fallback.

## 5. Collaboration

Fresh clone:

```bash
git clone --branch feature/mongodb-migration https://github.com/victor05techbharath/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent.git
```

For an existing clone, save or commit local work before synchronizing:

```bash
git fetch origin
git switch feature/mongodb-migration
git pull --rebase origin feature/mongodb-migration
```

Do not push directly to `main`. Coordinate work on `feature/mongodb-migration` and review the branch before creating or merging a pull request.

## 6. Secrets and test data

- Never commit `.env`, MongoDB connection strings, API keys, passwords, or service-account credentials.
- Keep real citizen/municipal data out of unapproved external AI services. Use synthetic/demo data unless data sharing is explicitly approved.
- Demo credentials are public test credentials only and must not be reused for deployment.
