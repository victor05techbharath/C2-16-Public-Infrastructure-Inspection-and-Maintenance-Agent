# Developer Guide — C2-16 Ward Asset Sentinel

**Project:** C2-16 — Agentic AI-Powered Public Infrastructure Inspection and Maintenance Agent (TechBharat AI CoE Cohort #2)  
**Repository Baseline Inspected:** `ward-asset-sentinel/` (from `C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent-main_(1).zip`, read-only audit prior to repository extraction and MongoDB migration)

---

## 1. Repository & Workspace Structure

### Current Workspace (`C2-16/`)
| Path | Purpose |
|---|---|
| `C2-16-Workflow-Deliverables/` | Mentor-approved target PoC end-to-end workflow diagram (`.png`, `.svg`) and workflow notes (`.md`). |
| `C2_16_Synthetic_Dataset.zip` | Synthetic test dataset (8 CSVs + `README.txt`, 150 assets, 900 complaints, 652 inspections, 520 work orders). |
| `c2_16_entity_relationship_diagram.png` | ER diagram corresponding to the synthetic dataset tables. |
| `requirements.txt` | Python dependencies (`flask`, `pillow`, `requests`, `pymongo`, `dnspython`, `pytest`). |
| `docs/` | Architecture, developer onboarding, current-state audit, MongoDB migration plan, and data dictionary. |

### Application Repository (`ward-asset-sentinel/` inside source ZIP)
```text
ward-asset-sentinel/
├── .env.example          # Sample environment variables (Google Maps, Gemini API key & model)
├── .gitignore            # Git ignore rules for .venv, data/, node_modules/, __pycache__/
├── README.md             # Quickstart, demo credentials, layout summary, known PoC limitations
├── conftest.py           # Pytest path setup (adds project root to sys.path)
├── package.json          # React 19.2.8 + esbuild 0.28.2 build script -> static/app.js
├── package-lock.json     # Locked npm dependencies
├── requirements.txt      # Python dependencies (flask, pillow, requests, pytest)
├── run.py                # CLI entry point: loads .env, creates app, seeds SQLite DB, starts scheduler & Flask server
├── seed.py               # Demo seeder: 5 teams, 8 users, 10 sample assets with historical events & complaints
├── ward/                 # Flask backend & domain logic
│   ├── __init__.py
│   ├── app.py            # create_app(), auth/session/RBAC decorators, REST API routes, photo handling, scheduler
│   ├── agent.py          # LLM agent (Gemini + Anthropic HTTP clients), role-scoped chat tools, triage & planning loops
│   ├── db.py             # SQLite connection factory (WAL mode, FK pragma) & schema initializer (active prototype)
│   ├── mongo.py          # Phase 2 MongoDB infrastructure: MongoClient lifecycle, health check, $jsonSchema validators, indexes & transactions
│   ├── risk.py           # Pure deterministic risk scoring & maintenance planning functions (no DB/network)
│   ├── schema.sql        # SQLite DDL (teams, users, assets, events, complaints, orders, agent_log)
│   └── service.py        # Workflow orchestration & SQLite persistence (complaints, orders, dispatch, verify)
├── frontend/
│   └── src/
│       ├── api.js        # fetch("/api/...") wrapper with X-Ward CSRF header + 8s polling & ward-refresh event hook
│       ├── main.jsx      # App shell, Login/Register screen, role-based NAV router, NotificationBell, Topbar
│       ├── public.jsx    # Citizen views: CitizenDashboard, Report (map + chat complaint), Complaints, Profile
│       ├── staff.jsx     # Employee & Technician views: OfficerDashboard, Assets, MapView, Verify, Schedule, Jobs
│       ├── admin.jsx     # Admin views: AdminAnalytics, Orders, Users, AgentLog, Settings
│       └── common.jsx    # Shared UI: AssistantPanel (chat + interactive wizards), GoogleMapWidget + SVG fallback, Form, Photo
├── static/               # Pre-built production frontend assets served by Flask
│   ├── index.html
│   ├── app.js            # Bundled & minified React output from esbuild
│   ├── app.js.LEGAL.txt
│   ├── style.css
│   └── hero-bg.jpg
└── tests/
    ├── __init__.py
    └── test_app.py       # Pytest suite (risk math, RBAC, rate limiting, lifecycle, mocked AI tools & chat)
```

---

## 2. Technology Stack

### Current Prototype Stack (Inspected Archive)
- **Frontend:** React `19.2.8` + `react-dom` `19.2.8`, bundled via `esbuild` `0.28.2` into `static/app.js`. No Node.js server at runtime; Flask serves `static/index.html`.
- **Backend API:** Python `3.10+` + Flask (`>=3.0,<4`).
- **Database (Current):** SQLite (`sqlite3` stdlib) in `data/ward.db` with `PRAGMA journal_mode = WAL` and `PRAGMA foreign_keys = ON`.
- **File Uploads:** Local disk under `data/uploads/` re-encoded as JPEG via `Pillow` (`>=10`).
- **AI / LLM:** Direct REST calls (`requests>=2.31`) to Google Gemini (`generativelanguage.googleapis.com`) or Anthropic (`api.anthropic.com`).
- **Maps:** Google Maps JavaScript API when `GOOGLE_MAPS_API_KEY` is configured, with a built-in interactive SVG ward map fallback (`GoogleMapWidget` in `frontend/src/common.jsx`).
- **Testing:** `pytest` (`>=8`) using Flask `app.test_client()` and `monkeypatch` for AI mocking.

### Confirmed Target PoC Stack
- **Frontend:** React (retain existing React + esbuild setup).
- **Backend API:** Python + Flask (retain Flask architecture; refactor `ward/db.py` and data access layers).
- **Database (Target Infrastructure Added in Phase 2):** **MongoDB** via **PyMongo** (`pymongo>=4.8,<5` + `dnspython>=2.7,<3`) in `ward/mongo.py` alongside existing SQLite (`ward/db.py` remains active until Phase 3 service migration).
- **Testing:** `pytest` (`>=8`) with isolated unit mocks and optional live integration tests via `MONGO_TEST_URI`.

---

## 3. Environment Variables

### Existing Variables (from `.env.example`, `ward/app.py`, `ward/agent.py`)
`run.py` automatically loads `.env` from the repository root (`_load_env()` in `run.py:10-19`) without overwriting variables already set in the shell.

| Variable | Default / Required | Used In | Description |
|---|---|---|---|
| `GEMINI_API_KEY` | Optional (takes precedence over Anthropic) | `ward/agent.py:22,78,113` | Google Gemini API key. If neither `GEMINI_API_KEY` nor `ANTHROPIC_API_KEY` is set, deterministic rule fallbacks run. |
| `ANTHROPIC_API_KEY` | Optional fallback | `ward/agent.py:22,108` | Anthropic Claude API key if `GEMINI_API_KEY` is unset. |
| `AI_MODEL` | `gemini-3.5-flash-lite` (or `claude-sonnet-5-5` for Anthropic) | `ward/agent.py:62,103` | Model identifier; `claude-*` values are auto-mapped to `gemini-3.5-flash-lite` when `GEMINI_API_KEY` is active. |
| `GOOGLE_MAPS_API_KEY` | `""` (empty → SVG fallback) | `ward/app.py:195` | Passed to frontend `/api/me` (`maps_key`) for Google Maps rendering. |
| `DATA_DIR` | `<repo>/data` | `ward/app.py:20` | Directory for `secret.key`, `uploads/`, and (currently) `ward.db`. |
| `HTTPS` | `"0"` / unset | `ward/app.py:30` | Set to `"1"` in production to enable `SESSION_COOKIE_SECURE`. |

### MongoDB Infrastructure Variables (Configured in `.env.example` & `ward/mongo.py`)
| Variable | Default / Example | Purpose |
|---|---|---|
| `STORAGE_BACKEND` | `sqlite` | Runtime storage selection (`sqlite` or `mongodb`). Never falls back silently to SQLite when `mongodb` fails. |
| `ENABLE_SCHEDULER` | `1` (`sqlite`) / `0` (`mongodb`) | Background scheduler opt-in (`0` disables local scheduler; recommended off when sharing Atlas). |
| `MONGO_URI` | `mongodb+srv://<user>:<password>@<cluster-url>/?retryWrites=true&w=majority` | MongoDB Atlas SRV or local replica-set connection string (placeholders only in `.env.example`; never commit credentials). |
| `MONGO_DB_NAME` | `c2_16_wardsense` | Target database name. |
| `MONGO_SERVER_SELECTION_TIMEOUT_MS` | `5000` | PyMongo server selection timeout in milliseconds (`> 0`). |
| `MONGO_MAX_POOL_SIZE` | `20` | Connection pool size per Flask-app `MongoManager` (`> 0`). |
| `MONGO_TEST_URI` | *(unset / optional)* | Dedicated replica-set or Atlas URI for live MongoDB integration tests (`tests/test_mongo.py`). |
| `STORAGE_DIR` / `ATTACHMENT_STORAGE_BACKEND` | `./data/uploads` / `local` | *(Planned)* Storage configuration for citizen & technician photographs. |

---

## 4. Startup & Build Procedures (Existing Prototype)

### Backend Startup
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py --host 127.0.0.1 --port 5000
```
- `run.py` calls `create_app()` (`ward/app.py:19`), initializes SQLite via `db.init(app.config["DB"])`, invokes `seed(con)` (only inserts demo records if `assets` is empty), starts the background preventive-inspection daemon (`start_scheduler(app, every=24*3600)`), and runs Flask's threaded development server.
- Because `static/app.js` is committed pre-built, Node.js is **not** required just to run the Python server.

### Frontend Rebuild (Only when editing `frontend/src/*`)
```powershell
npm install
npm run build
```
- Runs `esbuild frontend/src/main.jsx --bundle --minify --jsx=automatic --define:process.env.NODE_ENV=\"production\" --outfile=static/app.js`.

---

## 5. Database Setup & Testing

### Current SQLite Setup
- Schema DDL lives in `ward/schema.sql`.
- `ward/db.py` creates `data/ward.db` on first `create_app()` call (`ward/app.py:31`), enables `PRAGMA foreign_keys = ON` and `PRAGMA journal_mode = WAL`, and executes `schema.sql`.
- `python seed.py` (or `run.py`) populates demo teams, demo accounts (`citizen`, `officer`, `admin`, `electric`, `civil`, `pump`, `sanitation`, `fire`), and 10 assets (`SL-014`, `WP-002`, `DR-007`, etc.). Deleting `data/` resets the database cleanly.

### MongoDB Infrastructure Setup (Phase 2 — Alongside SQLite)
- `ward/mongo.py` provides `MongoConfig`, `create_client`, `ping`, `check_health`, `init_database`, `transaction`, and `MongoManager` without modifying SQLite (`ward/db.py`) or inserting synthetic dataset records.
- **Option A — MongoDB Atlas (Recommended for Transactions):**
  1. Create an Atlas cluster and database user; whitelist your IP address.
  2. Set `MONGO_URI="mongodb+srv://<username>:<password>@<cluster-url>/?retryWrites=true&w=majority"` and `MONGO_DB_NAME=c2_16_wardsense` in `.env` (never commit `.env`).
- **Option B — Local Single-Node Replica Set (Required for Local Transactions):**
  1. Start `mongod` with `--replSet rs0 --port 27017 --dbpath <path>`.
  2. Initialize once via `mongosh`: `rs.initiate({ _id: "rs0", members: [{ _id: 0, host: "localhost:27017" }] })`.
  3. Set `MONGO_URI="mongodb://localhost:27017/?replicaSet=rs0"` in `.env`.
- **Verify Connection & Initialize Collections/Indexes (Idempotent):**
  ```powershell
  .\.venv\Scripts\python.exe -c "from ward.mongo import MongoManager; mgr = MongoManager(); print(mgr.ping()); print(mgr.init_database()); mgr.close()"
  ```

### Running Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
- **Unit & Regression Tests:** `tests/test_risk.py` (pure SDD risk engine), `tests/test_mongo.py` (unit tests using in-memory fakes/mocks), and `tests/test_app.py` (SQLite Flask integration; clear `GEMINI_API_KEY` if offline).
- **Live MongoDB Integration Tests:** Set `MONGO_TEST_URI` to a replica-set or Atlas test cluster URI (uses a temporary `c2_16_int_*` database and drops it in teardown), then run:
  ```powershell
  $env:MONGO_TEST_URI="mongodb://localhost:27017/?replicaSet=rs0"
  .\.venv\Scripts\python.exe -m pytest -v tests/test_mongo.py
  ```

---

## 6. Development Conventions

1. **Pure Domain Rules vs. Persistence:** Keep risk scoring and deterministic rule evaluation pure (no DB/network calls) in `ward/risk.py`, and keep all workflow state transitions centralized in `ward/service.py`.
2. **LLM Guardrails:** The LLM (`ward/agent.py`) may only invoke explicitly whitelisted, role-filtered tools (`ROLE_TOOLS`). Deterministic rules in `ward/service.py` and `ward/risk.py` validate inputs and must never allow the LLM to weaken priorities, bypass thresholds, or bypass RBAC.
3. **Custom Exception Pattern:** Workflow rule violations raise `service.Refused(message)`, which `ward/app.py:68-72` converts to HTTP `400 {"error": message}` after rolling back the DB transaction.
4. **CSRF & Session Security:** Every non-GET/HEAD/OPTIONS request requires header `X-Ward: 1` (`ward/app.py:46-50`, automatically added in `frontend/src/api.js:4`). Sessions use Flask signed cookies backed by an auto-generated `data/secret.key`.
5. **Safe Photo Handling:** `save_photo()` (`ward/app.py:121-133`) validates images via Pillow, applies EXIF orientation, strips EXIF/GPS metadata by re-encoding as JPEG (`max 1280×1280`), and stores randomized hex filenames (`secrets.token_hex(16).jpg`).
6. **Codebase & Documentation Hygiene:** Per mentor Shyam Kumar Kamasani's December 9, 2026 instructions, maintain clean repository folders, explicit prompt/instruction markdown files, and up-to-date `docs/` documentation so any incoming developer or teammate can navigate the system without ambiguity.
