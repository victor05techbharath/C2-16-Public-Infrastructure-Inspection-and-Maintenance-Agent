# WardSense (`ward-asset-sentinel`)

Risk-based inspection, citizen reporting, OpenStreetMap GIS mapping, and consolidated work-order lifecycle platform for public infrastructure (`Asset -> Inspection -> Condition -> Risk -> Maintenance -> Resolution -> History`).

## Prerequisites & Setup (Python 3.10+, Node 18+ for frontend builds)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Mac or Linux
pip install -r requirements.txt
```

Pre-built static assets (`static/app.js`, `static/app.css`) are already bundled, so Node.js is only needed when editing `frontend/src/`.

## Startup Modes

1. **Local SQLite Development Mode:**
   ```bash
   python run.py --host 127.0.0.1 --port 5000
   ```
   Open `http://127.0.0.1:5000`. Existing SQLite records under `data/ward.db` and files in `data/uploads/` are preserved across restarts—do **not** delete `data/` blindly if existing local records must be kept.

2. **Shared Staging MongoDB Mode (`c2_16_wardsense_staging`):**
   ```bash
   cp .env.staging.local.example .env.staging.local
   # Configure least-privilege wardsense_staging_app MONGO_URI + strong SECRET_KEY
   python run.py --staging --host 127.0.0.1 --port 5000
   ```
   `--staging` enforces `resolve_staging_only_config()` so `run.py` refuses production (`c2_16_wardsense`) or system databases and leaves `.env` and `data/ward.db` untouched.

## Authentication & Account Provisioning

- Sign-in uses the unified username/email + password login endpoint (`POST /api/login`).
- Citizens can self-register (`POST /api/register`). Staff (`employee`, `technician`, `admin`, `super_admin`) are provisioned via Admin User Management or `python -m ward.provision`, which issues temporary credentials requiring a forced password change (`must_change_password=True`) on first sign-in.
- Do not rely on weak hardcoded passwords in networked or staging deployments.

## Optional AI Provider Configuration

Set `GEMINI_API_KEY` (and optionally `OPENROUTER_API_KEY` as fallback) in your gitignored env file. Authentication uses HTTP headers (`x-goog-api-key`, never query strings). When no external LLM key is active, WardSense runs the deterministic 100-point risk engine, rule-based planning cycle, and structured assistant wizards cleanly.

## Architecture Layout

- `ward/risk.py` — Deterministic 100-point scoring (`25/20/15/15/10/10/5`), Rule A/B, Safety Exception, Criticality Floor
- `ward/service.py` — SQLite workflow & consolidated work-order service
- `ward/workflow_mongo.py` & `ward/work_order_mongo.py` — Transactional MongoDB services, GridFS attachments, 8-stage lifecycle
- `ward/agent.py` & `ward/agent_mongo.py` — Role-scoped unified AI assistant orchestrators
- `ward/app.py` — Flask REST API, CSRF (`X-Ward`), RBAC, CSP headers
- `frontend/src/` — React 19 + Leaflet OpenStreetMap SPA (`WorkOrderDetails.jsx`, `common.jsx`, `admin.jsx`, `staff.jsx`, `public.jsx`, `main.jsx`)
- `tests/` — Pytest backend suites + `tests/frontend/` Node unit suites

After editing `frontend/src/`, run:
```bash
npm test
npm run build
```
