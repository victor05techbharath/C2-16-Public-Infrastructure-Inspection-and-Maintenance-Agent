import atexit
import os
import secrets
import threading
import time
import weakref
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, abort, current_app, g, jsonify, request, send_file, send_from_directory, session
from PIL import Image, ImageOps, UnidentifiedImageError
from pymongo.errors import PyMongoError
from werkzeug.security import check_password_hash, generate_password_hash

from . import agent, db, mongo, risk, service
from .repositories import AreaAssetRepo, CounterRepo, UserRepo

ROOT = Path(__file__).resolve().parent.parent
STAFF = ("employee", "admin")
ADMINS = ("admin",)
_ACTIVE_MONGO_MANAGERS: weakref.WeakSet = weakref.WeakSet()


def _shutdown_mongo_managers():
    for mgr in list(_ACTIVE_MONGO_MANAGERS):
        mgr.close()


atexit.register(_shutdown_mongo_managers)


def get_mongo_manager(app=None):
    """Returns the MongoManager attached to the active Flask app instance (one per app instance)."""
    target = app or current_app
    mgr = target.extensions.get("mongo")
    if mgr is None:
        raise RuntimeError("MongoDB runtime manager is not active for this Flask application.")
    return mgr


def get_mongo_db(app=None):
    """Returns the configured MongoDB Database handle from the active Flask app's MongoManager."""
    return get_mongo_manager(app).db


def close_app_storage(app):
    """Explicitly shuts down app-scoped storage resources (e.g., MongoClient) on app exit."""
    if not hasattr(app, "extensions"):
        return
    mgr = app.extensions.get("mongo")
    if mgr is not None:
        _ACTIVE_MONGO_MANAGERS.discard(mgr)
        mgr.close()


def create_app(
    data_dir=None,
    ai_in_background=True,
    *,
    storage_backend=None,
    enable_scheduler=None,
    mongo_config=None,
    mongo_manager=None,
    mongo_client_factory=None,
    verify_mongo_on_startup=True,
    user_repo=None,
    area_asset_repo=None,
):
    backend = mongo.resolve_storage_backend(storage_backend)
    scheduler_enabled = mongo.resolve_scheduler_enabled(backend, enable_scheduler)

    data = Path(data_dir or os.environ.get("DATA_DIR") or ROOT / "data")
    (data / "uploads").mkdir(parents=True, exist_ok=True)
    key_file = data / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)

    app = Flask(__name__, static_folder=None)
    app.config.update(
        SECRET_KEY=key_file.read_text(),
        DB=str(data / "ward.db"),
        UPLOADS=data / "uploads",
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("HTTPS") == "1",
        STORAGE_BACKEND=backend,
        SCHEDULER_ENABLED=scheduler_enabled,
        SCHEDULER_ACTIVE=False,
    )

    if backend == "sqlite":
        db.init(app.config["DB"])
        app.extensions["mongo"] = None
    else:
        cfg = mongo_config or (mongo_manager.config if mongo_manager is not None else mongo.MongoConfig.from_env())
        mgr = mongo_manager or mongo.MongoManager(
            cfg,
            client_factory=mongo_client_factory,
        )
        if verify_mongo_on_startup:
            try:
                mgr.ping()
                mgr.db.list_collection_names()
            except Exception:
                mgr.close()
                raise
        app.extensions["mongo"] = mgr
        _ACTIVE_MONGO_MANAGERS.add(mgr)

    failed_logins = {}

    def con():
        if app.config["STORAGE_BACKEND"] == "mongodb":
            raise NotImplementedError(
                "Operational route still uses SQLite and has not yet migrated to MongoDB (Phase 3A foundation)."
            )
        if "con" not in g:
            g.con = db.connect(app.config["DB"])
        return g.con

    @app.teardown_appcontext
    def close(exc):
        c = g.pop("con", None)
        if c:
            c.rollback() if exc else c.commit()
            c.close()

    @app.before_request
    def csrf_guard():
        # Browsers cannot add this header cross-site without a CORS preflight, which we never allow.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Ward") != "1":
            abort(403)

    @app.after_request
    def headers(res):
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "worker-src 'self' blob:; "
            "img-src 'self' blob: data: https://tile.openstreetmap.org; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "connect-src 'self'"
        )
        if request.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
        return res

    @app.errorhandler(service.Refused)
    def refused(exc):
        if "con" in g:
            g.con.rollback()
        return jsonify(error=str(exc)), 400

    @app.errorhandler(NotImplementedError)
    def not_migrated(exc):
        return jsonify(error=str(exc)), 503

    @app.errorhandler(PyMongoError)
    @app.errorhandler(mongo.MongoInfraError)
    def mongo_unavailable(exc):
        return jsonify(error="Database service temporarily unavailable."), 503

    def is_mongo():
        return app.config["STORAGE_BACKEND"] == "mongodb"

    def get_user_repo():
        if user_repo is not None:
            return user_repo
        mgr = get_mongo_manager(app)
        mdb = get_mongo_db(app)
        return UserRepo(mdb, CounterRepo(mdb), tx_factory=mgr.transaction if mgr is not None else None)

    def get_asset_repo():
        if area_asset_repo is not None:
            return area_asset_repo
        mgr = get_mongo_manager(app)
        mdb = get_mongo_db(app)
        return AreaAssetRepo(mdb, CounterRepo(mdb), tx_factory=mgr.transaction if mgr is not None else None)

    for code, message in ((401, "Please sign in."), (403, "You do not have access to that."),
                          (404, "Not found."), (413, "The photo is too large (6 MB limit)."), (429, "Too many attempts. Wait a few minutes.")):
        app.register_error_handler(code, lambda e, m=message, c=code: (jsonify(error=m), c))

    def current_user():
        uid = session.get("uid")
        if not uid:
            return None
        if is_mongo():
            return get_user_repo().get_active_session_user(uid)
        row = con().execute("SELECT id,username,name,role,team FROM users WHERE id=?", (uid,)).fetchone()
        return dict(row) if row else None

    def need(*roles):
        def wrap(fn):
            @wraps(fn)
            def inner(*args, **kwargs):
                g.user = current_user()
                if not g.user:
                    abort(401)
                if roles:
                    allowed = set(roles)
                    # In SQLite mode super_admin inherits admin/staff operational views while policy/reset stay super_admin-only.
                    if not is_mongo() and "admin" in allowed:
                        allowed.add("super_admin")
                    if g.user["role"] not in allowed:
                        abort(403)
                return fn(*args, **kwargs)
            return inner
        return wrap

    def body():
        return (request.get_json(silent=True) if request.is_json else request.form) or {}

    def text(name, required=True, limit=500):
        value = str(body().get(name) or "").strip()
        if required and not value:
            raise service.Refused(f"Please fill in: {name.replace('_', ' ')}.")
        return value[:limit]

    def number(name, low, high):
        try:
            value = int(body().get(name))
        except (TypeError, ValueError):
            raise service.Refused(f"{name} must be a number.")
        if not low <= value <= high:
            raise service.Refused(f"{name} must be between {low} and {high}.")
        return value

    def coordinate(name, limit):
        try:
            value = float(body().get(name))
        except (TypeError, ValueError):
            return None
        return value if -limit <= value <= limit else None

    def save_photo():
        """Re-encodes uploads as JPEG, which also strips metadata such as GPS."""
        upload = request.files.get("photo")
        if not upload or not upload.filename:
            return None
        try:
            img = ImageOps.exif_transpose(Image.open(upload.stream)).convert("RGB")
            img.thumbnail((1280, 1280))
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise service.Refused("That file is not a readable photo. Use JPG or PNG.")
        name = secrets.token_hex(16) + ".jpg"
        img.save(app.config["UPLOADS"] / name, "JPEG", quality=80)
        return name

    def run_ai(fn, *args):
        """AI problems never block the workflow: the rules have already been applied."""
        con().commit()  # the agent uses its own connection and must see this request's data

        def job():
            c = db.connect(app.config["DB"])
            try:
                fn(c, *args)
            except Exception as exc:  # logged for the admin
                c.rollback()
                service.log(c, f"AI unavailable, rules kept: {type(exc).__name__}")
            finally:
                c.commit()
                c.close()
        if ai_in_background:
            threading.Thread(target=job, daemon=True).start()
        else:
            job()

    # ---------- accounts ----------
    @app.post("/api/login")
    def login():
        username = text("username").lower()
        who = (request.remote_addr, username)
        recent = [t for t in failed_logins.get(who, []) if t > time.time() - 300]
        if len(recent) >= 5:
            abort(429)
        pw = str(body().get("password") or "")
        if is_mongo():
            user = get_user_repo().authenticate(username, pw)
            if not user:
                failed_logins[who] = recent + [time.time()]
                return jsonify(error="Wrong username or password."), 401
            failed_logins.pop(who, None)
            session.clear()
            session["uid"] = user["id"]
            return jsonify(user=user)
        row = con().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not check_password_hash(row["password_hash"], pw):
            failed_logins[who] = recent + [time.time()]
            return jsonify(error="Wrong username or password."), 401
        failed_logins.pop(who, None)
        session.clear()
        session["uid"] = row["id"]
        return jsonify(user=current_user())

    def create_user(role, team=None):
        username, name, password = text("username", limit=30).lower(), text("name", limit=60), str(body().get("password") or "")
        if is_mongo():
            actor = getattr(g, "user", None)
            created_by = actor["user_id"] if actor and actor.get("user_id") else "SELF_REGISTER"
            created = get_user_repo().create_user(
                username=username,
                name=name,
                password=password,
                role=role,
                team=team,
                created_by=created_by,
                actor_role=actor["role"] if actor else None,
            )
            return created["id"]
        if len(password) < 8:
            raise service.Refused("Use a password of at least 8 characters.")
        if con().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise service.Refused("That username is taken.")
        return con().execute("INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
                             (username, name, generate_password_hash(password), role, team)).lastrowid

    @app.post("/api/register")
    def register():
        uid = create_user("public")
        session.clear()
        session["uid"] = uid
        return jsonify(user=current_user())

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get("/api/me")
    def me():
        cfg = {} if is_mongo() else service.get_settings(con())
        return jsonify(user=current_user(), ai=agent.available(), types=list(risk.TYPES),
                       maps_key=os.environ.get("GOOGLE_MAPS_API_KEY", ""), settings=cfg)

    # ---------- public ----------
    @app.get("/api/areas")
    @need()
    def areas():
        if is_mongo():
            include_inactive = request.args.get("include_inactive") == "1"
            return jsonify(get_asset_repo().list_areas(include_inactive=include_inactive))
        rows = con().execute("SELECT map_x, map_y FROM assets").fetchall()
        if rows:
            coords = [service.to_geo(r["map_x"], r["map_y"]) for r in rows]
            avg_lat = round(sum(c[0] for c in coords) / len(coords), 6)
            avg_lng = round(sum(c[1] for c in coords) / len(coords), 6)
        else:
            avg_lat, avg_lng = 12.9716, 77.5946
        return jsonify([{
            "area_id": "AREA-WARD-DEMO",
            "ward_code": "Ward Demo",
            "name": "WardSense Operational Demo Ward (Synthetic Grid)",
            "lat": avg_lat,
            "lng": avg_lng,
            "dispatch_radius_meters": 5000,
            "supervisor_ids": [],
            "technician_ids": [],
            "active": True,
        }])

    @app.get("/api/places")
    @need()
    def places():
        if is_mongo():
            return jsonify(get_asset_repo().list_places(area_id=request.args.get("area_id") or None))
        return jsonify([dict(r) for r in con().execute("SELECT id,type,name,place FROM assets ORDER BY name")])

    @app.post("/api/complaints")
    @need("public", *STAFF)
    def complain():
        raw_sev = body().get("severity")
        sev = int(raw_sev) if str(raw_sev or "").isdigit() else 5
        cid = service.add_complaint(con(), text("asset_id"), g.user, text("text"), save_photo(),
                                    coordinate("lat", 90), coordinate("lng", 180), severity=sev)
        if agent.available() and service.get_settings(con()).get("ai_auto_triage", "1") == "1":
            run_ai(agent.triage, cid)
        return jsonify(id=cid), 201

    @app.get("/api/complaints")
    @need("public", *STAFF)
    def complaints():
        mine = g.user["role"] == "public"
        rows = con().execute(
            "SELECT c.*, a.name AS asset_name, a.place, "
            "(SELECT status FROM orders o WHERE o.asset_id=c.asset_id AND o.status<>'closed') AS order_status "
            "FROM complaints c JOIN assets a ON a.id=c.asset_id " + ("WHERE c.user_id=? " if mine else "") + "ORDER BY c.id DESC",
            (g.user["id"],) if mine else ()).fetchall()
        labels = {None: "Received", "queued": "Received", "assigned": "Team assigned", "review": "Work done, being checked"}
        out = []
        for r in rows:
            item = {k: r[k] for k in ("id", "asset_id", "asset_name", "place", "text", "created_on", "lat", "lng", "ai_category", "ai_urgency", "severity")}
            item.update(status="Resolved" if r["resolved_on"] else labels[r["order_status"]], photo=r["photo"])
            out.append(item)
        return jsonify(out)

    # ---------- staff ----------
    def _parse_asset_pagination():
        raw_limit = request.args.get("limit")
        raw_offset = request.args.get("offset")
        limit = None
        offset = 0
        if raw_limit is not None and raw_limit != "":
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise service.Refused("limit must be a positive integer.") from exc
            if limit <= 0:
                raise service.Refused("limit must be greater than zero.")
        if raw_offset is not None and raw_offset != "":
            try:
                offset = int(raw_offset)
            except ValueError as exc:
                raise service.Refused("offset must be a non-negative integer.") from exc
            if offset < 0:
                raise service.Refused("offset must be zero or greater.")
        return limit, offset

    @app.get("/api/assets")
    @need(*STAFF)
    def assets():
        limit, offset = _parse_asset_pagination()
        area_id = request.args.get("area_id") or None
        ward = request.args.get("ward") or None
        asset_type = request.args.get("type") or request.args.get("asset_type") or None
        band = request.args.get("band") or None
        status_filter = request.args.get("status") or None
        search_q = request.args.get("q") or None

        if is_mongo():
            return jsonify(
                get_asset_repo().list_assets(
                    area_id=area_id,
                    ward=ward,
                    asset_type=asset_type,
                    band=band,
                    status=status_filter,
                    search=search_q,
                    limit=limit,
                    offset=offset,
                )
            )
        items = service.all_assets(con())
        if asset_type:
            items = [a for a in items if a["type"].lower() == asset_type.strip().lower()]
        if band:
            items = [a for a in items if a["risk"]["band"].lower() == band.strip().lower()]
        if search_q:
            q_low = search_q.strip().lower()
            items = [
                a for a in items
                if q_low in a["id"].lower() or q_low in a["name"].lower() or q_low in a["place"].lower()
            ]
        items = items[offset:]
        if limit is not None:
            items = items[:limit]
        return jsonify(items)

    @app.get("/api/assets/<asset_id>")
    @need(*STAFF)
    def asset_detail(asset_id):
        if is_mongo():
            return jsonify(get_asset_repo().get_asset_detail(asset_id))
        item = service.describe(con(), service.get_asset(con(), asset_id))
        pol = item["policy"]
        item["history"] = [dict(r) for r in con().execute(
            "SELECT on_date,kind,text,actor FROM events WHERE asset_id=? ORDER BY on_date DESC,id DESC", (asset_id,))]
        item["failures"] = [r[0] for r in con().execute(
            "SELECT on_date FROM events WHERE asset_id=? AND kind='failure' ORDER BY on_date DESC,id DESC", (asset_id,))]
        item["complaints_list"] = [
            {**dict(r), "critical": r["severity"] >= pol["threshold"]}
            for r in con().execute(
                "SELECT id,text,created_on,resolved_on,severity FROM complaints WHERE asset_id=? ORDER BY id DESC", (asset_id,))
        ]
        return jsonify(item)

    @app.post("/api/assets/<asset_id>/analyse")
    @need(*STAFF)
    def analyse_asset(asset_id):
        item = service.describe(con(), service.get_asset(con(), asset_id))
        r = item["risk"]
        rec = item["recommendation"] or {"kind": risk.KINDS[0], "reason": "No action needed beyond the routine inspection cycle."}
        prio = "P1" if r["score"] >= 75 or r["recurring"] else "P2" if r["score"] >= 50 else "P3" if item["next_inspection"] < service.today().isoformat() else "P4"
        sla = "within 7 days" if prio == "P1" else "within 14 days" if prio == "P2" else "within 30 days" if prio == "P3" else "next cycle"
        draft = {"asset_id": asset_id, "kind": rec["kind"], "prio": prio, "sla": sla, "reason": rec["reason"],
                 "days": 3 if prio == "P1" else 7 if prio in ("P2", "P3") else 14}
        log_rows = [{"t": "Sending asset, inspection and complaint records (timeout 10s)", "c": ""}]
        sim_mode = service.get_settings(con()).get("ai_sim_mode", "ok")
        if sim_mode in ("429", "503"):
            err_label = "429 quota exceeded" if sim_mode == "429" else "503 service unavailable"
            for attempt in range(1, 4):
                log_rows.append({"t": f"Attempt {attempt}: {err_label} (simulated)", "c": "bad"})
                if attempt < 3:
                    delay = attempt * 0.3
                    log_rows.append({"t": f"Waiting {delay:.1f}s with backoff before retry", "c": ""})
                    time.sleep(delay)
            log_rows.append({"t": "Retries exhausted after 3 attempts. Using rule-based result.", "c": "bad"})
            return jsonify(log=log_rows, fallback=True, draft=draft,
                           out=f"{rec['reason']} Risk score, recurrence check and priority above are unaffected. Try AI analysis again later.")
        if not agent.available():
            log_rows.append({"t": "AI key not configured. Using rule-based result.", "c": "bad"})
            return jsonify(log=log_rows, fallback=True, draft=draft,
                           out=f"{rec['reason']} Risk score, recurrence check and priority above are unaffected.")

        history = [dict(row) for row in con().execute(
            "SELECT on_date,kind,text FROM events WHERE asset_id=? ORDER BY on_date DESC,id DESC LIMIT 12", (asset_id,))]
        complaints_rows = [dict(row) for row in con().execute(
            "SELECT id,text,created_on,severity FROM complaints WHERE asset_id=? AND resolved_on IS NULL ORDER BY severity DESC,id DESC LIMIT 6", (asset_id,))]
        prompt = (
            f"Asset {item['id']} ({item['name']}, {item['type']} at {item['place']}). "
            f"Score {r['score']}/100 ({r['band']}), recurring={r['recurring']}, failures_6m={r['failures']}. "
            f"Rule recommendation: {rec['kind']} ({prio}, {sla}) — {rec['reason']}. "
            f"Open complaints: {complaints_rows}. Recent history: {history}. "
            "In 3 concise bullet lines summarize: (1) failure/complaint pattern, (2) inspection context, "
            "(3) why human approval of the draft work order is recommended. Plain text only."
        )
        for attempt in range(1, 4):
            try:
                reply = agent.call_model([{"role": "user", "content": prompt}])
                text_out = " ".join(b["text"] for b in reply["content"] if b["type"] == "text").strip()
                if text_out:
                    log_rows.append({"t": f"Attempt {attempt}: 200 OK", "c": "ok"})
                    return jsonify(log=log_rows, fallback=False, draft=draft, out=text_out)
            except Exception as exc:
                log_rows.append({"t": f"Attempt {attempt}: {type(exc).__name__}", "c": "bad"})
                if attempt < 3:
                    delay = attempt * 0.3
                    log_rows.append({"t": f"Waiting {delay:.1f}s with backoff before retry", "c": ""})
                    time.sleep(delay)
        log_rows.append({"t": "Retries exhausted after 3 attempts. Using rule-based result.", "c": "bad"})
        return jsonify(log=log_rows, fallback=True, draft=draft,
                       out=f"{rec['reason']} Risk score, recurrence check and priority above are unaffected. Try AI analysis again later.")

    @app.post("/api/assets/<asset_id>/approve-draft")
    @need(*STAFF)
    def approve_draft(asset_id):
        service.get_asset(con(), asset_id)
        kind = text("kind")
        reason = text("reason", limit=600)
        days = int(body().get("days") or 7)
        oid = service.upsert_order(con(), asset_id, kind, days, reason, "ai")
        service.dispatch(con())
        service.audit(con(), g.user["name"], f"Approved draft WO-{oid} for {asset_id} ({kind})")
        return jsonify(id=f"WO-{oid}", order_id=oid, approved_by=g.user["role"])

    @app.post("/api/assets")
    @need(*ADMINS)
    def add_asset():
        kind = text("type")
        if kind not in risk.TYPES:
            raise service.Refused("Choose an asset type.")
        if is_mongo():
            raw = body()
            has_gps = raw.get("lat") is not None and raw.get("lng") is not None
            lat_v = coordinate("lat", 90) if has_gps else None
            lng_v = coordinate("lng", 180) if has_gps else None
            if has_gps and (lat_v is None or lng_v is None):
                raise service.Refused("Coordinates are out of geographic range.")
            mx = number("map_x", 0, 800) if (not has_gps or raw.get("map_x") not in (None, "")) else None
            my = number("map_y", 0, 480) if (not has_gps or raw.get("map_y") not in (None, "")) else None
            aid = get_asset_repo().create_asset(
                asset_type=kind,
                name=text("name", limit=80),
                place=text("place", limit=120),
                criticality=number("criticality", 1, 5),
                exposed=bool(raw.get("exposed")),
                map_x=mx,
                map_y=my,
                lat=lat_v,
                lng=lng_v,
                area_id=text("area_id", required=False) or None,
                actor=g.user,
            )
            return jsonify(id=aid), 201
        count = con().execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        asset_id, now = f"AS-{count + 1:03d}", service.today().isoformat()
        con().execute("INSERT INTO assets(id,type,name,place,map_x,map_y,installed_on,criticality,exposed,condition,last_inspected) "
                      "VALUES(?,?,?,?,?,?,?,?,?,5,?)",
                      (asset_id, kind, text("name", limit=80), text("place", limit=120), number("map_x", 0, 800), number("map_y", 0, 480),
                       now, number("criticality", 1, 5), 1 if body().get("exposed") else 0, now))
        service.event(con(), asset_id, "note", "Asset registered", g.user["name"])
        return jsonify(id=asset_id), 201

    @app.patch("/api/assets/<asset_id>")
    @need(*ADMINS)
    def update_asset(asset_id):
        payload = body()
        if is_mongo():
            return jsonify(get_asset_repo().update_asset(asset_id, payload, actor=g.user))
        asset = service.get_asset(con(), asset_id)
        cols = {}
        if "name" in payload:
            val = text("name", limit=80)
            cols["name"] = val
        if "place" in payload:
            val = text("place", limit=120)
            cols["place"] = val
        if "criticality" in payload and payload["criticality"] is not None:
            cols["criticality"] = number("criticality", 1, 5)
        if "exposed" in payload:
            cols["exposed"] = 1 if payload["exposed"] else 0
        if "condition" in payload and payload["condition"] is not None:
            cols["condition"] = number("condition", 1, 5)
        if not cols:
            raise service.Refused("No valid asset fields supplied for update.")
        set_sql = ", ".join(f"{k}=?" for k in cols)
        con().execute(f"UPDATE assets SET {set_sql} WHERE id=?", (*cols.values(), asset_id))
        service.event(con(), asset_id, "note", "Asset updated", g.user["name"])
        return jsonify(service.describe(con(), service.get_asset(con(), asset_id)))

    @app.post("/api/assets/<asset_id>/inspections")
    @need(*STAFF)
    def inspect(asset_id):
        service.record_inspection(con(), asset_id, number("condition", 1, 5), text("findings", required=False), g.user)
        return jsonify(ok=True)

    @app.post("/api/assets/<asset_id>/failures")
    @need(*STAFF)
    def failure(asset_id):
        service.report_failure(con(), asset_id, text("text"), g.user)
        return jsonify(ok=True)

    @app.get("/api/orders")
    @need("technician", *STAFF)
    def orders():
        sql = "SELECT o.*, a.name AS asset_name, a.place, a.map_x, a.map_y, a.type FROM orders o JOIN assets a ON a.id=o.asset_id "
        args = ()
        if g.user["role"] == "technician":
            if request.args.get("include_closed") == "1":
                sql, args = sql + "WHERE o.team=? ", (g.user["team"],)
            else:
                sql, args = sql + "WHERE o.team=? AND o.status<>'closed' ", (g.user["team"],)
        items = [dict(r) for r in con().execute(sql + "ORDER BY o.status='closed', o.escalated DESC, o.due_on", args)]
        for o in items:
            o["lat"], o["lng"] = service.to_geo(o["map_x"], o["map_y"])
            o["risk"] = service.assess(con(), service.get_asset(con(), o["asset_id"]))
            o["complaints"] = [r[0] for r in con().execute(
                "SELECT text FROM complaints WHERE asset_id=? AND resolved_on IS NULL", (o["asset_id"],))]
        return jsonify(items)

    @app.post("/api/orders/<int:order_id>/submit")
    @need("technician")
    def submit(order_id):
        service.submit_work(con(), order_id, text("note"), save_photo(), g.user)
        return jsonify(ok=True)

    @app.post("/api/orders/<int:order_id>/verify")
    @need(*STAFF)
    def verify(order_id):
        service.verify(con(), order_id, bool(body().get("approved")), bool(body().get("replaced")), text("comment", required=False), g.user)
        return jsonify(ok=True)

    @app.post("/api/orders/<int:order_id>/assign")
    @need(*ADMINS)
    def assign(order_id):
        service.assign(con(), order_id, text("team"))
        return jsonify(ok=True)

    @app.post("/api/orders/<int:order_id>/check-photo")
    @need(*STAFF)
    def check_photo(order_id):
        order = service.get_order(con(), order_id)
        if service.get_settings(con()).get("ai_photo_check", "1") != "1":
            raise service.Refused("AI photo check is turned off in Settings.")
        if not agent.available() or not order["photo"]:
            raise service.Refused("AI photo check needs an API key and a photo.")
        try:
            return jsonify(text=agent.check_photo(con(), order_id, app.config["UPLOADS"] / order["photo"]))
        except requests.RequestException:
            raise service.Refused("The AI service did not respond. Check the photo yourself.")

    @app.get("/api/photos/<name>")
    @need()
    def photo(name):
        u = g.user
        if u["role"] not in STAFF:
            allowed = (con().execute("SELECT 1 FROM complaints WHERE photo=? AND user_id=?", (name, u["id"])).fetchone()
                       if u["role"] == "public" else
                       con().execute("SELECT 1 FROM orders o LEFT JOIN complaints c ON c.asset_id=o.asset_id "
                                     "WHERE o.team=? AND (o.photo=? OR c.photo=?)", (u["team"], name, name)).fetchone())
            if not allowed:
                abort(404)
        path = app.config["UPLOADS"] / Path(name).name
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/jpeg")

    # ---------- admin ----------
    @app.get("/api/overview")
    @need(*STAFF)
    def overview():
        items = service.all_assets(con())
        now = service.today().isoformat()
        return jsonify(high_risk=sum(a["risk"]["score"] >= 50 for a in items), recurring=sum(a["risk"]["recurring"] for a in items),
                       overdue=sum(a["next_inspection"] < now for a in items),
                       open_orders=con().execute("SELECT COUNT(*) FROM orders WHERE status<>'closed'").fetchone()[0],
                       teams=service.team_load(con()))

    @app.get("/api/analytics")
    @need(*STAFF)
    def analytics():
        from datetime import date, timedelta
        items = service.all_assets(con())
        today = service.today()
        now = today.isoformat()
        high = sum(a["risk"]["band"] in ("Critical", "High") for a in items)
        medium = sum(a["risk"]["band"] == "Medium" for a in items)
        low = sum(a["risk"]["band"] == "Low" for a in items)
        c_rows = [dict(r) for r in con().execute("SELECT created_on, resolved_on FROM complaints")]
        resolved = [c for c in c_rows if c["resolved_on"]]
        avg_days = (round(sum(max(0, (date.fromisoformat(c["resolved_on"]) - date.fromisoformat(c["created_on"])).days)
                              for c in resolved) / len(resolved), 1) if resolved else 0.0)
        # Monthly/6-month trend buckets from events
        ev_rows = [dict(r) for r in con().execute("SELECT on_date, kind FROM events WHERE kind IN ('inspection', 'complaint')")]
        trend = []
        for offset in range(5, -1, -1):
            month_date = (today.replace(day=1) - timedelta(days=offset * 28)).replace(day=1)
            ym = month_date.strftime("%Y-%m")
            label = month_date.strftime("%b")
            trend.append({
                "label": label,
                "inspections": sum(1 for e in ev_rows if e["kind"] == "inspection" and e["on_date"].startswith(ym)),
                "complaints": sum(1 for e in ev_rows if e["kind"] == "complaint" and e["on_date"].startswith(ym)),
            })
        return jsonify(
            assets_total=len(items),
            high_risk=high,
            medium_risk=medium,
            low_risk=low,
            recurring=sum(a["risk"]["recurring"] for a in items),
            overdue=sum(a["next_inspection"] < now for a in items),
            complaints={"total": len(c_rows), "resolved": len(resolved), "pending": len(c_rows) - len(resolved)},
            avg_resolution_days=avg_days,
            open_orders=con().execute("SELECT COUNT(*) FROM orders WHERE status<>'closed'").fetchone()[0],
            trend=trend,
        )

    @app.post("/api/agent/chat")
    @need()
    def agent_chat():
        import json
        raw_action = body().get("action")
        if isinstance(raw_action, str):
            try:
                raw_action = json.loads(raw_action)
            except ValueError:
                raw_action = None
        photo_name = save_photo()
        lat = coordinate("lat", 90)
        lng = coordinate("lng", 180)
        if isinstance(raw_action, dict) and raw_action.get("tool"):
            ctx = {"photo": photo_name, "lat": lat, "lng": lng, "actions": []}
            out = agent.run_chat_tool(con(), g.user, raw_action["tool"], raw_action.get("args") or {}, ctx)
            service.dispatch(con())
            summary = "; ".join(ctx["actions"]) or "Action completed."
            if raw_action["tool"] == "submit_complaint":
                summary = (f"Complaint C-{out['complaint_id']} has been officially lodged for {out['asset_id']}. "
                           "Risk score and maintenance dispatch have been updated.")
            return jsonify(reply=summary, actions=ctx["actions"], result=out)

        question = text("message", limit=1000)
        raw_hist = body().get("history")
        if isinstance(raw_hist, str):
            try:
                raw_hist = json.loads(raw_hist)
            except ValueError:
                raw_hist = []
        history = raw_hist if isinstance(raw_hist, list) else []
        try:
            res = agent.chat_for_user(con(), g.user, question, history, photo=photo_name, lat=lat, lng=lng)
            return jsonify(reply=res["reply"], actions=res["actions"])
        except Exception as exc:
            con().rollback()
            service.log(con(), f"AI chat fallback: {type(exc).__name__}")
            return jsonify(reply="The AI service could not complete that request right now. Please try again in a moment.", actions=[])

    @app.get("/api/policy")
    @need(*ADMINS)
    def get_policy():
        pol = service.active_policy(con())
        assets_list = service.all_assets(con())
        return jsonify(
            policy=pol,
            history=service.policy_history(con()),
            audit=service.audit_entries(con()),
            assets=[{"id": a["id"], "name": a["name"], "critical_complaints": a["critical_complaints"],
                     "score": a["risk"]["score"], "band": a["risk"]["band"]} for a in assets_list],
        )

    @app.post("/api/policy")
    @need("super_admin")
    def save_policy():
        threshold = number("threshold", 1, 10)
        note = text("note", required=False, limit=200)
        pol = service.update_policy(con(), threshold, g.user, note)
        assets_list = service.all_assets(con())
        return jsonify(
            policy=pol,
            history=service.policy_history(con()),
            audit=service.audit_entries(con()),
            assets=[{"id": a["id"], "name": a["name"], "critical_complaints": a["critical_complaints"],
                     "score": a["risk"]["score"], "band": a["risk"]["band"]} for a in assets_list],
        )

    @app.post("/api/agent/run")
    @need(*ADMINS)
    def agent_run():
        created = service.cycle(con())
        con().commit()
        summary = f"Rule check raised {created} new work orders."
        if agent.available():
            try:
                summary = agent.plan_all(con())
            except Exception as exc:
                con().rollback()
                service.log(con(), f"AI unavailable, rules kept: {type(exc).__name__}")
                summary += " The AI service did not respond, so rules were used."
        return jsonify(summary=summary)

    @app.get("/api/log")
    @need(*ADMINS)
    def agent_log():
        return jsonify([dict(r) for r in con().execute("SELECT at,message FROM agent_log ORDER BY id DESC LIMIT 200")])

    @app.get("/api/users")
    @need(*ADMINS)
    def users():
        if is_mongo():
            return jsonify(get_user_repo().list_users())
        return jsonify([dict(r) for r in con().execute("SELECT id,username,name,role,team FROM users ORDER BY role,username")])

    @app.post("/api/users")
    @need(*ADMINS)
    def add_user():
        role, team = text("role"), text("team", required=False) or None
        allowed_roles = ("public", "employee", "technician", "admin", "super_admin") if g.user["role"] == "super_admin" else ("public", "employee", "technician", "admin")
        if role not in allowed_roles:
            raise service.Refused("Choose a valid role.")
        if is_mongo():
            if role not in ("public", "employee", "technician", "admin"):
                raise service.Refused("Choose a role.")
            return jsonify(id=create_user(role, team if role == "technician" else None)), 201
        if role == "technician" and not con().execute("SELECT 1 FROM teams WHERE name=?", (team,)).fetchone():
            raise service.Refused("Choose a team for the technician.")
        return jsonify(id=create_user(role, team if role == "technician" else None)), 201

    # ---------- settings & account ----------
    @app.post("/api/account/password")
    @need()
    def change_password():
        cur_pw = str(body().get("current_password") or "")
        new_pw = str(body().get("new_password") or "")
        if len(new_pw) < 8:
            raise service.Refused("Use a new password of at least 8 characters.")
        row = con().execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not row or not check_password_hash(row["password_hash"], cur_pw):
            raise service.Refused("Current password is incorrect.")
        con().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_pw), g.user["id"]))
        service.audit(con(), g.user["name"], f"Changed password for account {g.user['username']}")
        return jsonify(ok=True)

    @app.get("/api/settings")
    @need(*ADMINS)
    def get_settings_view():
        db_path = Path(app.config["DB"])
        uploads_dir = Path(app.config["UPLOADS"])
        files = [f for f in uploads_dir.iterdir() if f.is_file()] if uploads_dir.is_dir() else []
        counts = {
            t: con().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("assets", "complaints", "orders", "users", "audit_log")
        }
        return jsonify(
            settings=service.get_settings(con()),
            teams=service.team_load(con()),
            skills=service.VALID_SKILLS,
            storage={
                "db_file": db_path.name,
                "db_size_kb": round(db_path.stat().st_size / 1024, 1) if db_path.is_file() else 0,
                "uploads_count": len(files),
                "uploads_kb": round(sum(f.stat().st_size for f in files) / 1024, 1),
                "counts": counts,
            },
            security={
                "https": app.config["SESSION_COOKIE_SECURE"],
                "max_upload_mb": 6,
                "login_limit": "5 attempts / 300s",
                "mongo_configured": bool(os.environ.get("MONGO_URI")),
                "ai_configured": agent.available(),
            },
        )

    @app.post("/api/settings")
    @need(*ADMINS)
    def save_settings_view():
        updated = service.save_settings(con(), body(), g.user)
        if "ai_model" in updated:
            os.environ["AI_MODEL"] = updated["ai_model"]
        return jsonify(settings=updated)

    @app.post("/api/settings/teams")
    @need(*ADMINS)
    def manage_teams():
        data = body()
        if data.get("action") == "create":
            service.create_team(con(), data.get("name"), data.get("skill"), data.get("capacity") or 2, g.user)
        else:
            service.update_team_capacity(con(), text("name"), number("capacity", 1, 50), g.user)
        return jsonify(teams=service.team_load(con()))

    @app.post("/api/settings/test-mongo")
    @need(*ADMINS)
    def test_mongo_connection():
        if not os.environ.get("MONGO_URI"):
            return jsonify(configured=False, ok=False, message="MONGO_URI is not configured in .env (running on SQLite).")
        try:
            cfg = mongo.MongoConfig.from_env()
            with mongo.MongoManager(cfg) as mgr:
                res = mgr.health_check()
            return jsonify(configured=True, **res)
        except Exception as exc:
            return jsonify(configured=True, ok=False, error=str(exc))

    @app.get("/api/settings/export/<kind>")
    @need(*ADMINS)
    def export_csv(kind):
        import csv
        import io
        from flask import Response
        queries = {
            "complaints": ("ward-complaints.csv", "SELECT id,asset_id,text,severity,created_on,resolved_on,lat,lng FROM complaints ORDER BY id DESC"),
            "orders": ("ward-work-orders.csv", "SELECT id,asset_id,kind,status,team,due_on,escalated,created_on,closed_on,reason FROM orders ORDER BY id DESC"),
            "audit": ("ward-audit-log.csv", "SELECT id,at,who,what FROM audit_log ORDER BY id DESC"),
        }
        if kind not in queries:
            abort(404)
        filename, sql = queries[kind]
        rows = con().execute(sql).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        if rows:
            writer.writerow(rows[0].keys())
            for r in rows:
                writer.writerow(list(r))
        else:
            writer.writerow(["empty"])
        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    @app.post("/api/settings/reset-demo")
    @need("super_admin")
    def reset_demo():
        from datetime import datetime
        import seed as seeder
        con().executescript(
            "DELETE FROM orders; DELETE FROM complaints; DELETE FROM events; "
            "DELETE FROM agent_log; DELETE FROM assets; "
            "DELETE FROM risk_policies; DELETE FROM audit_log;"
        )
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        con().execute("INSERT INTO risk_policies(version,threshold,changed_by,changed_at,note) VALUES(1,7,'Super Admin',?,'Initial policy')", (now,))
        seeder.seed(con())
        service.audit(con(), g.user["name"], "Reset and re-seeded demo ward dataset")
        return jsonify(ok=True)

    @app.get("/api/health")
    def health():
        backend_name = app.config["STORAGE_BACKEND"]
        sched_active = bool(app.config.get("SCHEDULER_ACTIVE", False))
        sched_configured = bool(app.config.get("SCHEDULER_ENABLED", False))
        if sched_active:
            sched_status = "running"
        elif backend_name == "mongodb" and sched_configured:
            sched_status = "unsupported_in_phase_3a"
        else:
            sched_status = "disabled"

        if backend_name == "sqlite":
            try:
                con().execute("SELECT 1").fetchone()
            except Exception:
                return jsonify(
                    ok=False,
                    storage_backend="sqlite",
                    scheduler_active=sched_active,
                    scheduler_status=sched_status,
                    error="Database connectivity check failed.",
                ), 503
            return jsonify(
                ok=True,
                storage_backend="sqlite",
                scheduler_active=sched_active,
                scheduler_status=sched_status,
            )

        info = get_mongo_manager(app).health_check()
        ok = bool(info.get("ok"))
        payload = {
            "ok": ok,
            "storage_backend": "mongodb",
            "scheduler_active": sched_active,
            "scheduler_status": sched_status,
        }
        if not ok:
            payload["error"] = "Database connectivity check failed."
        return jsonify(payload), (200 if ok else 503)

    # ---------- website ----------
    @app.get("/")
    def index():
        return send_from_directory(ROOT / "static", "index.html")

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(ROOT / "static", name)

    return app


def start_scheduler(app, every=24 * 3600):
    """Finds overdue inspections and re-scores assets, at startup and then daily (SQLite only in Phase 3A)."""
    if not app.config.get("SCHEDULER_ENABLED", True):
        app.config["SCHEDULER_ACTIVE"] = False
        return False
    if app.config.get("STORAGE_BACKEND") != "sqlite":
        # Shared-DB distributed scheduler locking is deferred to Phase 3B/3C; never run SQLite cycle against MongoDB mode.
        app.config["SCHEDULER_ACTIVE"] = False
        return False
    if app.config.get("SCHEDULER_ACTIVE"):
        return True

    def loop():
        while True:
            c = db.connect(app.config["DB"])
            try:
                service.cycle(c)
                c.commit()
            finally:
                c.close()
            time.sleep(every)

    app.config["SCHEDULER_ACTIVE"] = True
    threading.Thread(target=loop, daemon=True).start()
    return True
