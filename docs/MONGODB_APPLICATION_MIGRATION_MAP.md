# C2-16 WardSense — Application Data-Access Migration Architecture Map (Phase 3B-0)

**Repository:** `victor05techbharath/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent` (`feature/mongodb-migration` at `8493de138d11c501cb791f8898c187a216da0d83`)
**Target Atlas Database:** `c2_16_wardsense` (`14` collections, `169` migrated documents, `71` indexes, `validationLevel="strict"`, `validationAction="error"`)
**Scope:** Read-only architecture audit & dependency map preparing the incremental SQLite-to-MongoDB cutover (Phase 3B). Zero operational application logic, schemas, Atlas documents, or SQLite files were altered.

---

## 1. Current Architecture

### 1.1 Runtime Baseline (Post-Phase 3A)
- **Entry & Lifecycle:** [`ward/app.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/app.py) (`create_app()`) supports `STORAGE_BACKEND=sqlite|mongodb` via [`ward/mongo.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/mongo.py).
  - In `sqlite` mode *(active operational backend)*: opens per-request connections via `g.con = db.connect(app.config["DB"])` ([`ward/db.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/db.py)), commits/rolls back inside `@app.teardown_appcontext` / `@app.errorhandler(service.Refused)`, spawns `run_ai` background SQLite connections, and runs [`seed.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/seed.py) + daily `start_scheduler()` from [`run.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/run.py).
  - In `mongodb` mode *(Phase 3A foundation only)*: creates one `MongoManager` per Flask app instance (`app.extensions["mongo"]`), verifies connectivity read-only, exposes `GET /api/health`, keeps scheduler inactive (`scheduler_status: "unsupported_in_phase_3a"`), and returns HTTP `503` whenever an unmigrated route invokes `con()`.
- **Domain & Orchestration Modules:**
  - [`ward/risk.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/risk.py): Pure deterministic scoring, recurrence rules (Rule A + Rule B), criticality floor, safety exception, and `convert_condition_rating()` (already scale-aware for both `1_unsafe_to_5_good` and `1_best_to_5_worst`).
  - [`ward/service.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/service.py): Directly coupled to `sqlite3` `con` (`?` placeholders, `dict(row)`, `cur.lastrowid`, `MAX(condition, 4)` SQLite scalar).
  - [`ward/agent.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/agent.py): Role-scoped LLM loops (`ROLE_TOOLS`), deterministic fallback responses, SQLite queries, and local disk photo reads (`check_photo()`).
  - **Frontend (`frontend/src/*`):** Compiled to [`static/app.js`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/static/app.js) via `esbuild`; consumes 26 `/api/...` routes expecting exact JSON shapes and `X-Ward: 1` CSRF header (`frontend/src/api.js`).

---

## 2. Exhaustive SQLite Operation Inventory

Determined via deterministic Python `ast` traversal across all 6 backend runtime/seed files ([`ward/app.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/app.py), [`ward/service.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/service.py), [`ward/agent.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/agent.py), [`ward/db.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/db.py), [`run.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/run.py), [`seed.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/seed.py)):

- **Total AST Database & Transaction Operations:** **`95`**
  - **SQL Query / DML / DDL Execution Calls (`execute` + `executemany` + `executescript`):** **`75`**
  - **Connection / Commit / Rollback Lifecycle Calls (`connect` + `commit` + `rollback`):** **`20`**
  - *(Wait: `tests/test_app.py` also contains direct test fixture SQL calls for setup/assertions, kept SQLite-scoped during transition.)*

| File | `execute` | `executemany` | `executescript` | `connect` | `commit` | `rollback` | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| `ward/app.py` | 21 | 0 | 0 | 3 | 5 | 5 | **34** |
| `ward/service.py` | 25 | 0 | 0 | 0 | 0 | 0 | **25** |
| `ward/agent.py` | 20 | 0 | 0 | 0 | 1 | 0 | **21** |
| `ward/db.py` | 2 | 0 | 1 | 1 | 1 | 0 | **5** |
| `seed.py` | 5 | 1 | 0 | 1 | 1 | 0 | **8** |
| `run.py` | 0 | 0 | 0 | 1 | 1 | 0 | **2** |
| **Total** | **73** | **1** | **1** | **6** | **9** | **5** | **95** |

### 2.1 Lifecycle & Transaction Operations (`ward/app.py`, `ward/db.py`, `run.py`, `seed.py` — 20 Calls)
- `ward/db.py:8,10,11` (`connect`): `sqlite3.connect`, `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`. Replaced in MongoDB mode by process-level `MongoManager` + application-layer reference checks.
- `ward/db.py:17,18` (`init`): `con.executescript(SCHEMA)` + `commit()`. Replaced cleanly by explicit `migrate_to_mongodb.py --sync-schema` (never auto-mutated at app startup).
- `ward/app.py:115,122,122,150` (`con`, `close`, `refused`): Per-request SQLite connection + `commit()`/`rollback()`. In MongoDB mode, read routes run without a session and multi-collection mutations wrap `mongo.transaction()`.
- `ward/app.py:220,223,227,230` (`run_ai`): Explicit `commit()` before spawning worker + fresh connection in `job()` with `rollback()`/`commit()`. MongoDB reuses the app's `MongoManager` thread-safely.
- `ward/app.py:501,509,515` (`agent_chat`, `agent_run`): Explicit `rollback()` on LLM failure, `commit()` after deterministic `service.cycle()`.
- `ward/app.py:608,611` (`start_scheduler.loop`): Daily `db.connect()` + `service.cycle(c)` + `commit()`. Disabled in MongoDB until distributed lock is built.
- `ward/agent.py:322` (`_run_loop`): `con.commit()` after each LLM tool call.
- `run.py:32,34` & `seed.py:57,59`: CLI SQLite startup seeding (`seed.py` unused against live Atlas `c2_16_wardsense`).

### 2.2 Complete Query-by-Query SQL Execution Inventory (`ward/app.py` — 21 Queries)

| # | Location & Function | Route / Caller | SQLite Table(s) & Op | Target MongoDB Collection(s) | MongoDB Op / Notes | Int ID / Order / Lock / RBAC / API Contract |
|---:|---|---|---|---|---|---|
| 1 | `app.py:163` `current_user` | All `@need` / `/api/me` | `users` `SELECT id,username,name,role,team` | `users` | `find_one` by `legacy_user_id` or `user_id` + `status == "active"` check | Int `id` in cookie; returns `{id,username,name,role,team}` (`citizen`->`public`) |
| 2 | `app.py:245` `login` | `POST /api/login` | `users` `SELECT * WHERE username=?` | `users` | `find_one({"username": lower})` + enforce `status == "active"` | Rate-limit `(ip, username)`; checks `password_hash`; returns `current_user()` |
| 3 | `app.py:258` `create_user` | `register`, `add_user` | `users` `SELECT 1 WHERE username=?` | `users` | Unique index `uidx_users_username` (`DuplicateKeyError` -> `Refused`) | Atomic duplicate check |
| 4 | `app.py:260` `create_user` | `register`, `add_user` | `users` `INSERT` (uses `.lastrowid`) | `users`, `counters`, `audit_logs` | Atomic `counters["USR"]` + `insert_one` + `audit_logs` (`tx`) | Needs integer `legacy_user_id` for `session["uid"]` & API `id` (`public` -> `citizen`) |
| 5 | `app.py:284` `places` | `GET /api/places` | `assets` `SELECT id,type,name,place ORDER BY name` | `assets` | `find({}, projection).sort("asset_name", 1)` | Any `@need()` role; returns `[{id,type,name,place}]` |
| 6 | `app.py:299` `complaints` | `GET /api/complaints` | `complaints JOIN assets` + correlated subquery `orders` `WHERE user_id=?` (if `public`) | `complaints`, `assets`, `work_orders`, `attachments` | Fetch scoped `complaints` sorted `reported_at desc`, lookup asset names + open standard WO + photo `storage_key` | Citizens (`mine=True`) see **only own**; `STAFF` (`employee`/`admin`) sees ward/all; keeps exact keys (`id,asset_id,asset_name,place,text,created_on,lat,lng,ai_category,ai_urgency,status,photo`) |
| 7 | `app.py:322` `asset_detail` | `GET /api/assets/<id>` | `events` `SELECT on_date,kind,text,actor ORDER BY on_date DESC,id DESC` | `asset_events` | `find({"asset_id": id}).sort("timestamp", -1)` | `@need("employee", "admin")`; returns array inside `item["history"]` |
| 8 | `app.py:332` `add_asset` | `POST /api/assets` | `assets` `SELECT COUNT(*)` | `counters` | Atomic `next_seq("AS")` or count check (`tx`) | `@need("admin")`; currently builds `AS-###` (fix race via counter) |
| 9 | `app.py:334` `add_asset` | `POST /api/assets` | `assets` `INSERT` | `assets`, `areas`, `risk_assessments`, `asset_events`, `audit_logs` | Convert `map_x`/`map_y` -> GeoJSON Point + default `AREA-WARD-DEMO` + initial `latest_risk` (`tx`) | Needs `condition_rating=1` (`1=best` == SQLite `5`), returns `{id: asset_id}` |
| 10 | `app.py:363` `orders` | `GET /api/orders` | `orders JOIN assets` (tech filtered by `o.team=?`, optional closed) | `work_orders`, `assets`, `users` | Query `work_orders` sorted `closed last, escalated desc, due_date asc` + batch load assets | Tech restricted to own `team`/`assignee_id`; keeps `lat,lng,risk,complaints` keys + numeric `id` (`legacy_order_id`) |
| 11 | `app.py:367` `orders` | `GET /api/orders` | `complaints` `SELECT text WHERE asset_id=? AND resolved_on IS NULL` | `complaints` | Batch query unresolved complaints per `asset_id` ($in) | Appends `o["complaints"] = list[str]` |
| 12 | `app.py:405` `photo` | `GET /api/photos/<name>` | `complaints` `SELECT 1 WHERE photo=? AND user_id=?` | `attachments`, `complaints`, GridFS | Lookup `attachments` by `storage_key`, verify `uploaded_by` / complaint `citizen_id` | Strict `public` RBAC; streams bytes from GridFS (`image/jpeg`) |
| 13 | `app.py:407` `photo` | `GET /api/photos/<name>` | `orders LEFT JOIN complaints WHERE o.team=? AND (o.photo=? OR c.photo=?)` | `attachments`, `work_orders`, `complaints`, GridFS | Verify `storage_key` belongs to asset with team-assigned WO or completion photo | Strict `technician` RBAC (`404` on unauthorized) |
| 14 | `app.py:424` `overview` | `GET /api/overview` | `orders` `SELECT COUNT(*) WHERE status<>'closed'` | `work_orders` | `count_documents({"status": {"$ne": "closed"}})` | `@need("employee", "admin")`; returns exact keys (`high_risk,recurring,overdue,open_orders,teams`) |
| 15 | `app.py:437` `analytics` | `GET /api/analytics` | `complaints` `SELECT created_on, resolved_on` | `complaints` | Projection find `{reported_at, resolved_at}` | Returns `complaints.{total,resolved,pending}` + `avg_resolution_days` |
| 16 | `app.py:442` `analytics` | `GET /api/analytics` | `events` `SELECT on_date, kind WHERE kind IN ('inspection','complaint')` | `asset_events` | Aggregation/filter on `event_type in ["inspection","complaint"]` | Builds 6-month `trend` buckets `[{label,inspections,complaints}]` |
| 17 | `app.py:462` `analytics` | `GET /api/analytics` | `orders` `SELECT COUNT(*) WHERE status<>'closed'` | `work_orders` | `count_documents({"status": {"$ne": "closed"}})` | Exact key `open_orders` |
| 18 | `app.py:523` `agent_log` | `GET /api/log` | `agent_log` `SELECT at,message ORDER BY id DESC LIMIT 200` | `agent_logs` | `find().sort("at", -1).limit(200)` | `@need("admin")`; format `at` ISO string |
| 19 | `app.py:528` `users` | `GET /api/users` | `users` `SELECT id,username,name,role,team ORDER BY role,username` | `users` | `find().sort([("role", 1), ("username", 1)])` | `@need("admin")`; never return `password_hash` |
| 20 | `app.py:536` `add_user` | `POST /api/users` | `teams` `SELECT 1 WHERE name=?` | `risk_policies` / `areas` | Lookup allowed team catalog (`legacy_teams`) | Validates technician team |
| 21 | `app.py:554` `health` | `GET /api/health` | `SELECT 1` (SQLite mode only) | *(kept dual-mode)* | Uses `mgr.health_check()` in MongoDB mode | Unauthenticated minimal JSON |

### 2.3 Complete Query-by-Query SQL Execution Inventory (`ward/service.py` — 25 Queries)

| # | Line & Function | Workflow / Caller | SQLite Op & Table | Target MongoDB Collection(s) | Notes & Transaction / Key Requirements |
|---:|---|---|---|---|---|
| 22 | `service.py:16` `log` | `upsert_order`, `assign`, `run_ai`, `agent.py` | `INSERT INTO agent_log` | `agent_logs`, `counters` | Append UTC doc (`AGL-*`) |
| 23 | `service.py:20` `event` | Asset lifecycle mutations | `INSERT INTO events` | `asset_events`, `counters` | Map `kind` (`note`/`maintenance`/etc.) -> valid enum (`work_order`/`closure`/`inspection`/`complaint`/`failure`) |
| 24 | `service.py:25` `get_asset` | Inspect, failure, describe, `agent.py` | `SELECT * FROM assets WHERE id=?` | `assets` | Raises `Refused` if missing; converts `condition_rating` -> DTO `condition` + `lat`/`lng` |
| 25 | `service.py:32` `get_order` | `assign`, `submit_work`, `verify`, `check_photo` | `SELECT * FROM orders WHERE id=?` | `work_orders` | Lookup by `legacy_order_id` (int) or `work_order_id` (`WO-*`); raises `Refused` |
| 26 | `service.py:39` `open_order` | `describe`, `upsert_order`, `record_inspection`, `agent.escalate` | `SELECT * FROM orders WHERE asset_id=? AND status<>'closed'` | `work_orders` | Query `{asset_id, is_active_standard_order: True}` *(coexisting `make_safe` checked separately)* |
| 27 | `service.py:44` `_complaint_dates` | `assess`, `evaluate`, `describe` | `SELECT created_on FROM complaints WHERE asset_id=? AND resolved_on IS NULL` | `complaints` | Include `status`, `canonical_complaint_id`, `duplicate_of_complaint_id`, `safety_hazard`, `reported_at` for Rule B & dedup |
| 28 | `service.py:50` `assess` | `describe`, `upsert_order`, `evaluate`, `dispatch`, `/api/orders` | `SELECT on_date FROM events WHERE asset_id=? AND kind='failure' AND on_date>?` | `maintenance_history` | Filter `record_type == "confirmed_failure"`, `occurred_at > replaced_on`, pass dicts (`counts_toward_recurrence`, `failure_status`, `safety_hazard`) to `risk.score` |
| 29 | `service.py:71` `all_assets` | `GET /api/assets`, `overview`, `analytics`, `cycle`, `agent` | `SELECT * FROM assets` | `assets` + batch queries (`complaints`, `maintenance_history`, `work_orders`) | **Avoid N+1 Atlas roundtrips**: batch-fetch open orders/failures/complaints (`3` queries total instead of `1 + 4N`)! |
| 30 | `service.py:85` `upsert_order` | `evaluate`, `agent` | `INSERT INTO orders` (`.lastrowid`) | `work_orders`, `assets`, `counters`, `asset_events`, `agent_logs` | Requires `counters["WO"]` (`WO-#####` + `legacy_order_id`), partial-unique guard (`DuplicateKeyError`), `tx` boundary |
| 31 | `service.py:95` `upsert_order` | `evaluate`, `agent` | `UPDATE orders SET kind=?,reason=?,source=?,due_on=? WHERE id=?` | `work_orders`, `assets` (`active_standard_order`), `agent_logs` | Atomic update within `tx` unless `status == 'review'` |
| 32 | `service.py:108` `team_load` | `assign`, `dispatch`, `overview`, `agent` | `SELECT teams LEFT JOIN orders GROUP BY t.name` | `risk_policies` / `users` + `work_orders` | Derive crew counts against `work_orders` (`status in ["assigned","in_progress"]`) grouped by `legacy_team_name` |
| 33 | `service.py:123` `assign` | `POST /api/orders/<id>/assign`, `dispatch`, `agent` | `UPDATE orders SET team=?, status='assigned' WHERE id=?` | `work_orders`, `users` (`active_order_count`), `asset_events`, `agent_logs`, `audit_logs` | Check skill + capacity atomically in `tx` to avoid over-allocating a technician team under concurrency |
| 34 | `service.py:129` `dispatch` | `cycle`, `add_complaint`, `report_failure`, `record_inspection`, `verify`, `agent` | `SELECT * FROM orders WHERE status='queued'` | `work_orders` | Query `{status: "queued"}`, sort by `(-escalated, -risk_score)`, assign atomically |
| 35 | `service.py:139` `cycle` | `start_scheduler`, `agent_run`, `run_planning_cycle` | `SELECT COUNT(*) FROM orders` | `work_orders` | Count delta across all assets |
| 36 | `service.py:143` `cycle` | `cycle` | `SELECT COUNT(*) FROM orders` | `work_orders` | Post-cycle delta |
| 37 | `service.py:148` `add_complaint` | `POST /api/complaints`, `agent.submit_complaint` | `INSERT INTO complaints` (`.lastrowid`) | `complaints`, `attachments` (if photo), `counters`, `asset_events`, `work_orders`, `risk_assessments`, `assets` | Uses `counters["CMP"]`, converts GPS `[lng, lat]`, persists GridFS `ATT-*`, re-scores & evaluates inside `tx` |
| 38 | `service.py:159` `report_failure` | `POST /api/assets/<id>/failures`, `agent` | `UPDATE assets SET condition=? WHERE id=?` | `assets`, `maintenance_history`, `risk_assessments`, `asset_events`, `work_orders` | Logs `confirmed_failure` (`FAIL-*`, `failure_status="open"`), degrades `condition_rating = max(condition_rating, 4)` (`1=best..5=worst` equiv of `min(cond,2)`), re-scores & evaluates (`tx`) |
| 39 | `service.py:166` `record_inspection` | `POST /api/assets/<id>/inspections`, `agent` | `UPDATE assets SET condition=?, last_inspected=?` | `assets`, `inspections`, `risk_assessments`, `asset_events` | Converts incoming `1=Unsafe..5=Good` rating via `convert_condition_rating()`, writes `inspections` doc (`INSP-*`) (`tx`) |
| 40 | `service.py:170` `record_inspection` | `record_inspection` (`kind==Preventive` & `cond>=3`) | `UPDATE orders SET status='review', note=?` | `work_orders`, `assets` | Moves open preventive order to `review` (`tx`) |
| 41 | `service.py:182` `submit_work` | `POST /api/orders/<id>/submit`, `agent.complete_work_order` | `UPDATE orders SET status='review', note=?, photo=?, ai_check=NULL` | `work_orders`, `attachments`, `assets`, `asset_events` | Validates `status=="assigned"` + matching team/`assignee_id`, requires GridFS photo `ATT-*` |
| 42 | `service.py:193` `verify` | `POST /api/orders/<id>/verify` (rejected) | `UPDATE orders SET status=?, due_on=?, photo=NULL, ai_check=NULL` | `work_orders`, `assets`, `asset_events`, `audit_logs` | Push prior `completion_evidence` into `rejection_history[]` (preserve attachment record; do NOT delete GridFS binary!) |
| 43 | `service.py:199` `verify` | `verify` (approved) | `UPDATE orders SET status='closed', closed_on=?` | `work_orders`, `users` | Set `status="closed"`, **`is_active_standard_order=False`**, clear `assets.active_standard_order=None`, decrement assignee `active_order_count` (`tx`) |
| 44 | `service.py:200` `verify` | `verify` (approved) | `UPDATE complaints SET resolved_on=? WHERE asset_id=? AND resolved_on IS NULL` | `complaints` | `update_many` resolving open complaints on asset (`status="resolved", resolved_at=now`) |
| 45 | `service.py:202` `verify` | `verify` (approved + `replaced=True`) | `UPDATE assets SET installed_on=?, replaced_on=?, condition=5, last_inspected=?` | `assets`, `maintenance_history` | Set `replaced_on=now`, canonical `condition_rating=1` (Best), log `replacement` (`tx`) |
| 46 | `service.py:204` `verify` | `verify` (approved standard repair) | `UPDATE assets SET condition=MAX(condition,4), last_inspected=?` | `assets`, `maintenance_history` | Canonical `condition_rating = min(condition_rating, 2)` (`2 = minor defect` in `1=best..5=worst` equiv of SQLite `MAX(cond, 4)`!) (`tx`) |

### 2.4 Complete Query-by-Query SQL Execution Inventory (`ward/agent.py`, `ward/db.py`, `seed.py` — 29 Queries)

- **`ward/agent.py` (20 queries):**
  - `_resolve_asset_id`: `agent.py:180` (case-insensitive exact `id`), `agent.py:183` (`LIKE` substring match on `name`/`place` -> `$regex` escaped safe query).
  - `run_tool`: `agent.py:193` (latest `25` events), `agent.py:209` (`UPDATE orders SET escalated=1`), `agent.py:213` (`UPDATE complaints SET ai_category, ai_urgency`).
  - `run_chat_tool`: `agent.py:226` (`assets ORDER BY name`), `agent.py:239` (citizen own complaints `LIMIT 20`), `agent.py:243` (staff complaints `LIMIT 25`), `agent.py:248` (`orders JOIN assets WHERE team=?`), `agent.py:287` (`SELECT COUNT(*) FROM assets`), `agent.py:291` (`INSERT INTO assets`).
  - `triage`: `agent.py:334` (`SELECT id,asset_id,text FROM complaints WHERE id=?`).
  - `chat_for_user`: `agent.py:372` (`assets ORDER BY name`), `agent.py:377` (citizen fallback counts), `agent.py:380` (technician fallback assigned count), `agent.py:389` (citizen snapshot complaints + order status subquery), `agent.py:403` (technician snapshot `LIMIT 25`), `agent.py:416` (staff snapshot complaints `LIMIT 25`), `agent.py:419` (staff snapshot orders `LIMIT 25`).
  - `check_photo`: `agent.py:455` (`UPDATE orders SET ai_check=?`). *(Also `agent.py:448` reads photo from local filesystem -> must read bytes from GridFS!)*
- **`ward/db.py` (3 SQL executions):** `db.py:10` (`PRAGMA foreign_keys`), `db.py:11` (`PRAGMA journal_mode`), `db.py:17` (`executescript(SCHEMA)`).
- **`seed.py` (6 SQL executions):** `seed.py:34` (`COUNT(*) FROM assets`), `seed.py:36` (`executemany` `teams`), `seed.py:38` (`INSERT users`), `seed.py:40` (`SELECT id WHERE username='citizen'`), `seed.py:43` (`INSERT assets`), `seed.py:49` (`INSERT complaints`). *(Must NOT run against shared MongoDB Atlas.)*

---

## 3. SQLite-to-MongoDB Mapping & Schema Gap Analysis

### 3.1 Migrated Collection State (`ward/mongo.py` & Atlas `c2_16_wardsense`)
All 14 target collections exist with `strict`/`error` validators and 71 indexes:
- **Core (11):** `users` (10), `areas` (1), `assets` (10), `inspections` (10), `complaints` (15), `work_orders` (8), `risk_assessments` (10), `maintenance_history` (16), `asset_events` (57), `attachments` (2), `audit_logs` (1).
- **Supporting (3):** `risk_policies` (1, holds `legacy_teams`), `agent_logs` (16), `counters` (12).

### 3.2 Concrete Mismatches Identified Against `ward/mongo.py` & `c2_16_wardsense`
1. **Condition Rating Polarity Inversion:** Atlas `assets` & `inspections` store canonical `1 = best .. 5 = worst` (`condition_rating_scale: "1_best_to_5_worst"`), while React (`staff.jsx`), `agent.py` prompts, `test_app.py`, and SQLite expect `1 = Unsafe .. 5 = Good`. Repositories/DTO adapters **must convert at the boundary** (`6 - val`) while feeding canonical `1_best_to_5_worst` docs + `condition_scale="1_best_to_5_worst"` into `risk.score()` & `risk.plan()`.
2. **Legacy Integer Keys & Uniqueness:** `work_orders` has `uidx_work_orders_legacy_order_id` (`legacy_order_id > 0`), whereas `users.legacy_user_id` and `complaints.legacy_complaint_id` have no unique index in `ward/mongo.py` yet (queryable efficiently if indexed later, or guarded atomically via `counters["USR"]` / `counters["CMP"]`).
3. **User `role` (`citizen` vs `public`) & `status` (`active` vs `disabled`):** Migrated Atlas accounts map SQLite `"public"` -> `"citizen"` (with `source_role: "public"`). Existing frontend `NAV` (`main.jsx`), `@need("public")`, and `test_app.py` check `role == "public"`. Furthermore, SQLite had no account-disable flag, whereas Atlas stores `USR-00009` & `USR-00010` as `status: "disabled"`.
4. **Teams Table Absence:** MongoDB has no `teams` collection; crew capacities & skills (`Electrical crew`, `Civil crew`, etc.) live in `risk_policies.legacy_teams` + technician `users` documents (`legacy_team_name`, `skills`, `workload_capacity`, `active_order_count`).
5. **`work_orders` Partial Unique Index vs `one_open_order_per_asset`:** Atlas enforces `{asset_id: 1}` uniqueness ONLY when `is_active_standard_order: True`, allowing concurrent `make_safe` tasks. SQLite `upsert_order` currently blocks ALL second open orders on an asset. Also, `work_orders.status` in Atlas adds `in_progress` and `partial_blocked`.
6. **Photos on Local Disk vs GridFS (`attachments`):** Atlas stores the 2 migrated JPEGs in GridFS (`fs.files` + `fs.chunks`) indexed by `ATT-*` and `storage_key` (`<32-hex>.jpg`). Routes `save_photo()`, `/api/photos/<name>`, and `agent.check_photo()` currently hit local filesystem (`app.config["UPLOADS"]`), which fails across multi-laptop instances!
7. **Sparse Unique Index Rule (`failure_id`):** Already proven live in Phase 2C — non-failure `maintenance_history` documents must **omit** `failure_id` (and omitted `"location"` when complaint GPS is missing), never write `None` on sparse-indexed unique/geospatial keys.
8. **`assets` Required Fields on Creation:** `ward/app.py:334` and `ward/agent.py:291` register minimal assets with `(id, type, name, place, map_x, map_y, criticality, exposed)`. Atlas `assets` strict validator **also requires** `asset_type`, `poc_deep_focus`, `ward`, `area_id`, `location` (GeoJSON), `expected_life_years`, `location_risk_factor`, `status`, `condition_rating`, `next_inspection_due`, `latest_risk`, `open_make_safe_count`, `created_at`, `updated_at`.
9. **Work Order Rejection Evidence Semantics:** SQLite `verify(..., approved=False)` wipes `orders.photo = NULL`; Atlas validator expects pushing `completion_evidence` into `rejection_history[]` while keeping GridFS binaries immutable in `attachments`.

---

## 4. Recommended Repository / Data-Access Architecture

Avoid scattering raw `db[coll].find(...)` across Flask routes AND avoid building a brittle SQL-emulator wrapper. Instead, introduce a cohesive **Domain Store / Repository Layer (`ward/stores/` or `ward/repositories.py`)** injected with `db` + `client` (`MongoManager`), translating MongoDB BSON documents <-> stable API/service DTOs at the boundary:

```text
ward/app.py (HTTP / Auth / Session / CSRF / DTO formatting)
     │
     ▼
ward/service.py & ward/agent.py (Workflows, RBAC & LLM Tools — storage-agnostic Store calls)
     │
     ├── STORAGE_BACKEND=sqlite    ──► SQLiteStore (thin wrapper around existing SQLite queries during transition)
     └── STORAGE_BACKEND=mongodb   ──► MongoStore (PyMongo + GridFSBucket + Transactions + Counters)
                                         ├── UserRepo        (users, counters["USR"], disabled check, role DTO)
                                         ├── AreaAssetRepo   (areas, assets, GeoJSON<->lat/lng, latest_risk)
                                         ├── ComplaintRepo   (complaints, attachments link, counters["CMP"])
                                         ├── WorkOrderRepo   (work_orders, partial-unique std vs make_safe, teams load, counters["WO"])
                                         ├── RiskHistoryRepo (inspections, maintenance_history, risk_assessments, asset_events)
                                         ├── AttachmentRepo  (GridFSBucket + attachments metadata, RBAC photo lookup)
                                         └── AuditLogRepo    (audit_logs, agent_logs, risk_policies, counters)
```

### Design Rules
- **Consolidation over Bloat:** Grouping the 14 collections cleanly into 7 cohesive repositories sharing one `MongoUnitOfWork` (wrapping `db`, `client`, `mongo.transaction()`, and `counters` helper) avoids 14 boilerplate files while matching natural transaction boundaries.
- **Explicit DTO Mappers (`to_api_asset`, `to_api_complaint`, `to_api_order`, `to_api_user`):** Centralizes `1_best_to_5_worst <-> 1_unsafe_to_5_good` conversion, UTC `datetime` <-> `YYYY-MM-DD` ISO date serialization, `GeoJSON [lng, lat]` <-> `(lat, lng)`, `"citizen"` <-> `"public"`, and `legacy_*_id` integer projection.
- **Dependency Injection:** Pass `store` (backed by `MongoManager.db` or in-memory/mongomock fake) into service/route helpers so every workflow is unit-testable offline and integration-testable against `MONGO_TEST_URI`.

---

## 5. API & RBAC Compatibility Requirements (Audit Findings)

1. **Preserve Routes & Response Schemas:** All 26 Flask endpoints in `ward/app.py`, multipart `/api/complaints` & `/api/orders/<id>/submit` uploads, `/api/agent/chat` tool payloads, integer path params (`/api/orders/<int:order_id>/...`), and `/api/me` fields (`user`, `ai`, `types`, `maps_key`) must retain exact JSON shapes.
2. **Enforce Active-User Auth & Role Mapping:** Reject `status == "disabled"` on `login()` and `current_user()`. Keep citizen role serialized cleanly for `NAV` / `@need("public")` compatibility unless frontend `NAV` & RBAC decorators are explicitly updated together.
3. **Existing RBAC Uncertainties Requiring Explicit Product Decision (Do Not Guess):**
   - **Area-Scoping for `employee` (`Ward officer`):** Current SQLite endpoints (`GET /api/assets`, `GET /api/complaints`, `GET /api/orders`, `GET /api/overview`, `GET /api/analytics`, `GET /api/photos/<name>`) grant `employee` unrestricted ward-wide access without filtering by `users.assigned_area_ids`, and `POST /api/orders/<id>/assign` + `POST /api/assets` are `admin`-only. Confirm whether Phase 3B enforces `assigned_area_ids` filtering on `employee` immediately (note migrated Atlas assigns all 10 assets to `AREA-WARD-DEMO`, which `officer` `USR-00002` already owns!).
   - **High/Critical HITL Approval Rule (`verify`):** SQLite `STAFF = ("employee", "admin")` allows both to verify; SDD states `High`/`Critical` & `replacement_assessment` closures require Employee/Supervisor approval (`supervisor_approval_required: true`).

---

## 6. Critical Workflow Dependency Diagrams

```mermaid
flowchart LR
    subgraph W1["1. Citizen Complaint & Photo Intake"]
        A1["POST /api/login -> UserRepo"] --> A2["save_photo -> GridFS + AttachmentRepo ATT-*"]
        A2 --> A3["service.add_complaint -> ComplaintRepo CMP-*"]
        A3 --> A4["assess() -> risk.score (MaintenanceHistoryRepo + ComplaintRepo)"]
        A4 --> A5["upsert_order -> WorkOrderRepo WO-* + AssetRepo.latest_risk"]
        A5 --> A6["optional run_ai(agent.triage) -> AgentRepo"]
    end

    subgraph W2["2. Officer Review & Dispatch"]
        B1["GET /api/complaints & /api/assets"] --> B2["record_inspection / report_failure"]
        B2 --> B3["InspectionRepo / MaintenanceHistoryRepo (confirmed_failure)"]
        B3 --> B4["risk.score + risk.plan -> WorkOrderRepo + assign_team"]
    end

    subgraph W3["3. Technician Execution & 4. HITL Verification"]
        C1["GET /api/orders (scoped team/assignee)"] --> C2["POST /api/orders/<id>/submit + GridFS after-photo"]
        C2 --> C3["POST /api/orders/<id>/check-photo (reads GridFS bytes)"]
        C3 --> C4["POST /api/orders/<id>/verify (approved or rejected)"]
        C4 -->|"Approved"| C5["Tx: close WO (is_active_standard_order=false), resolve complaints, update asset condition/replaced_on, log MaintenanceHistory + AssetEvents + AuditLogs"]
        C4 -->|"Rejected"| C6["Tx: archive completion_evidence to rejection_history, reopen WO"]
    end
```

---

## 7. Concurrency, Consistency & Operational Analysis

1. **Multi-Document Transactions (`mongo.transaction()`):**
   - Verified Atlas topology is replica set `atlas-z29b8g-shard-0` (`is_replica_set: true`), which **supports ACID multi-document transactions**.
   - **Rule:** Use `mongo.transaction()` around cross-collection state mutations (`verify`, `add_complaint` + `upsert_order`, `report_failure` + `evaluate`, `record_inspection`, `assign`), **NOT** around GridFS binary uploads or external LLM HTTP calls (`agent.call_model()` can take 10–30s; holding Mongo locks during LLM HTTP requests causes `WriteConflict`/transaction timeout errors!). Upload photos to GridFS *before* opening the DB transaction (cleaning up orphaned GridFS file on tx abort or tagging `status="pending"`), and run LLM inference *outside* DB transactions!
2. **Atomic Sequential Counters (`counters`):**
   - Initialize/advance via `counters.find_one_and_update({"_id": seq_name}, {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)` **outside** long transactions (or accept monotonic gaps if a subsequent transaction aborts) so `CMP-*`/`WO-*`/`USR-*` never suffer counter write-lock contention across Vincent, Shanmukh, and Victor's instances!
3. **Duplicate Standard Work Orders & Make-Safe Coexistence:**
   - Guarded at **DB level** by partial unique index `uidx_work_orders_active_standard_per_asset` (`{asset_id: 1}` on `is_active_standard_order: True`). Handle `DuplicateKeyError` gracefully inside `upsert_order()` by re-reading and updating the concurrent active standard order (or tightening its `kind`/`due_date`). `make_safe` orders carry `is_active_standard_order: False` so they coexist freely.
4. **Concurrent Verification & Technician Submission:**
   - Guard status transitions cleanly with **conditional atomic filter** (`find_one_and_update({"legacy_order_id": oid, "status": "assigned"}, ...)` for `submit_work`, and `status == "review"` for `verify`) so two simultaneous clicks cannot double-close or submit-after-verify!
5. **GridFS Consistency Across 3 Laptops:**
   - Upload via `GridFSBucket.upload_from_stream` with SHA-256 metadata + readback length verification; stream `/api/photos/<name>` via `open_download_stream_by_name(storage_key)` (after RBAC check against `attachments` + `complaints`/`work_orders`), eliminating local disk state dependency across Vincent, Shanmukh, and Victor!
6. **Multi-Instance Background Scheduler (`start_scheduler`):**
   - Atlas guarantees no built-in scheduler lock today. Keep `ENABLE_SCHEDULER=0` by default in MongoDB mode until Phase 3C adds an atomic lease document (`scheduler_locks` / `counters` TTL lock using `find_one_and_update` conditional on `expires_at < now`).
7. **Transient Atlas Network Failures & No Silent Fallback:**
   - Catch `PyMongoError` at boundary cleanly (return `503 Service Unavailable` JSON on transient Atlas timeouts without exposing URIs/credentials or falling back to local SQLite).

---

## 8. Incremental Implementation Roadmap (Small, Testable Phases)

| Phase | Target Modules / Repositories | Migrated Scope & Routes | Required Tests & Acceptance Criteria | Rollback |
|---|---|---|---|---|
| **3B-1: Store Abstraction, Counters, User Auth & Read Catalog** | `ward/stores.py` (`CounterRepo`, `UserRepo`, `AreaAssetRepo`) | `login`, `register`, `logout`, `me`, `places`, `users` (`GET`/`POST`), `add_asset`, `GET /api/assets`, `GET /api/assets/<id>` | Login with all 8 Atlas demo creds (`citizen`..`fire`), reject disabled `cit_verify_*`/`reg_demo_*`, asset list & `SL-014` risk parity (`score=79`, `Critical`), SQLite tests still 100% green | Revert/set `STORAGE_BACKEND=sqlite` (zero Atlas schema mutations required) |
| **3B-2: GridFS Attachments + Citizen Complaint Intake** | `AttachmentRepo` (`GridFSBucket`), `ComplaintRepo`, `RiskHistoryRepo` | `POST /api/complaints`, `GET /api/complaints`, `GET /api/photos/<name>` (strict citizen/staff/tech photo RBAC) | Citizen photo upload on Instance A visible via `/api/photos/<name>` on Instance B; missing GPS leaves `location` omitted; citizen cannot read other citizen's complaint/photo | Toggle `STORAGE_BACKEND=sqlite`; clean test docs by batch/test marker |
| **3B-3: Work-Order Dispatch, Tech Submit & HITL Verification** | `WorkOrderRepo` (with `legacy_order_id` + `is_active_standard_order` + `tx`) | `GET /api/orders`, `/api/orders/<id>/submit|verify|assign`, `/api/assets/<id>/inspections|failures`, `service.*` | **Full E2E Citizen -> Officer -> Tech -> HITL Verify** live across Vincent/Shanmukh/Victor laptops; partial-unique guard + concurrent submit/verify conflict tests; `make_safe` coexistence | Revert or toggle `STORAGE_BACKEND=sqlite`; test against `MONGO_TEST_URI` clone |
| **3B-4: AI Agent Tools, Photo Check & Analytics/Overview** | `AuditLogRepo`, migrate `ward/agent.py` queries + GridFS read in `check_photo` | `/api/overview`, `/api/analytics`, `/api/log`, `/api/agent/chat`, `/api/agent/run`, `/api/orders/<id>/check-photo` | Mocked LLM role-tool tests for all 4 roles (`ROLE_TOOLS`), offline fallback counts, GridFS byte read in `check_photo`, 6-month `analytics` trend parity | Keep `ward/agent.py` behind `Store` protocol; toggle backend flag cleanly |
| **3B-5: Distributed Scheduler Lease & Multi-Instance Sign-Off** | Lease lock helper in `ward/mongo.py` / `start_scheduler()` | Opt-in `ENABLE_SCHEDULER=1` multi-instance lease, final integration suite & SQLite deprecation review | Two concurrent app processes contend for scheduler lease—only 1 runs `cycle()`; full cross-laptop E2E sign-off | Disable scheduler (`ENABLE_SCHEDULER=0`) or rollback code commit |

---

## 9. Testing & Rollback Strategy

- **Unit & Contract Testing:** Introduce storage-contract tests running identically against **both** `SQLiteStore` and `InMemoryMongoStore`/mongomock fakes so API keys, condition polarity, sorting, error codes (`400`, `401`, `403`, `404`, `503`), and RBAC rules match 1:1.
- **Gated Atlas/Replica Integration Testing (`MONGO_TEST_URI`):** Test real ACID `mongo.transaction()` aborts, GridFS roundtrip streaming, `$jsonSchema` validation errors, and `DuplicateKeyError` partial-unique handling against a temporary `c2_16_int_*` DB (never mutating production `c2_16_wardsense` `169` baseline during CI).
- **Safe Rollback:** Maintain `STORAGE_BACKEND=sqlite` intact throughout Phases 3B-1..3B-4 so instant rollback requires zero DB surgery; protect live Atlas `c2_16_wardsense` with pre-phase `mongodump` / Atlas snapshots before Phase 3B-3 live testing.

---

## 10. Explicit Unresolved Questions & Risks Before Phase 3B Coding

1. **Role Label Strategy (`public` vs `citizen`):** Should Phase 3B API DTOs continue returning `role: "public"` to keep [`frontend/src/main.jsx`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/frontend/src/main.jsx) & existing tests unchanged while storing `role: "citizen"` in Atlas, or migrate frontend `NAV` & RBAC decorators to `"citizen"`?
2. **`employee` Area-Scoping Scope in Phase 3B:** Confirm whether `employee` (`officer`) immediately filters complaints/assets/orders by `users.assigned_area_ids` (using `AREA-WARD-DEMO` for migrated records) and whether `employee` gains `assign` permissions inside assigned areas (per Dec 9 mentor guidance).
3. **`counters` Sequence Initialization Gap Check:** Verify whether new MongoDB-native users (`USR-00011`, `legacy_user_id=11`), complaints (`CMP-000016`, `legacy_complaint_id=16`), and orders (`WO-00009`, `legacy_order_id=9`) require unique sparse/partial indexes added cleanly for `legacy_user_id` and `legacy_complaint_id` alongside `uidx_work_orders_legacy_order_id`.
4. **In-Memory Login Throttling Scope:** `failed_logins` in [`ward/app.py`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/ward/app.py#L101) is process-local RAM (`dict`), not shared across 3 developer laptops. Confirm whether keeping local rate-limiting is acceptable for the PoC or requires a MongoDB TTL collection.
5. **Dual-Condition Inspection UI vs Backend:** Confirm whether [`frontend/src/staff.jsx`](file:///C:/Users/Vincent%20John%20Mark/Desktop/Repo/C2-16-Public-Infrastructure-Inspection-and-Maintenance-Agent/ward-asset-sentinel/frontend/src/staff.jsx) retains `1 = Unsafe .. 5 = Good` during Phase 3B (handled at the MongoDB DTO boundary) or migrates UI labels to `1 = Best .. 5 = Worst`.
