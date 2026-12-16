import atexit
import csv
import io
import os
import secrets
import threading
import time
import weakref
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, Response, abort, current_app, g, jsonify, request, send_file, send_from_directory, session
from PIL import Image, ImageOps, UnidentifiedImageError
from pymongo.errors import PyMongoError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from . import agent, db, mongo, policy, risk, service
from .agent_mongo import MongoAgentCoordinator, ProviderCircuitState, reject_spoofed_keys
from .policy import RiskPolicyRepo
from .repositories import AreaAssetRepo, CounterRepo, MongoWorkflowService, UserRepo
from .work_order_mongo import WorkOrderRepo

ROOT = Path(__file__).resolve().parent.parent
STAFF = ("employee", "admin", "super_admin")
ADMINS = ("admin", "super_admin")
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
    workflow_service=None,
    gridfs_bucket_factory=None,
):
    backend = mongo.resolve_storage_backend(storage_backend)
    app_env_name = mongo.resolve_app_env()
    scheduler_enabled = mongo.resolve_scheduler_enabled(backend, enable_scheduler)

    data = Path(data_dir or os.environ.get("DATA_DIR") or ROOT / "data")
    (data / "uploads").mkdir(parents=True, exist_ok=True)
    configured_secret = os.environ.get("SECRET_KEY", "").strip()
    if not configured_secret:
        key_file = data / "secret.key"
        if not key_file.exists():
            try:
                fd = os.open(str(key_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(secrets.token_hex(32))
            except FileExistsError:
                pass
        configured_secret = key_file.read_text(encoding="utf-8").strip()

    app = Flask(__name__, static_folder=None)
    app.config.update(
        SECRET_KEY=configured_secret,
        DB=str(data / "ward.db"),
        UPLOADS=data / "uploads",
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("HTTPS") == "1",
        TRUST_PROXY=os.environ.get("TRUST_PROXY") == "1" or os.environ.get("HTTPS") == "1",
        APP_ENV=app_env_name,
        STORAGE_BACKEND=backend,
        SCHEDULER_ENABLED=scheduler_enabled,
        SCHEDULER_ACTIVE=False,
    )
    if app.config["TRUST_PROXY"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)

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

    @app.errorhandler(PermissionError)
    def forbidden_error(exc):
        if "con" in g:
            g.con.rollback()
        return jsonify(error=str(exc) or "You do not have access to that."), 403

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

    def get_workflow_service():
        if workflow_service is not None:
            return workflow_service
        mgr = get_mongo_manager(app)
        mdb = get_mongo_db(app)
        return MongoWorkflowService(
            mdb,
            CounterRepo(mdb),
            tx_factory=mgr.transaction if mgr is not None else None,
            bucket_factory=gridfs_bucket_factory,
        )

    def get_policy_repo():
        mgr = get_mongo_manager(app)
        mdb = get_mongo_db(app)
        return RiskPolicyRepo(mdb, CounterRepo(mdb), tx_factory=mgr.transaction if mgr is not None else None)

    app.extensions["agent_provider_circuit"] = ProviderCircuitState()

    def get_agent_coordinator():
        mgr = get_mongo_manager(app)
        mdb = get_mongo_db(app)
        return MongoAgentCoordinator(
            mdb,
            CounterRepo(mdb),
            tx_factory=mgr.transaction if mgr is not None else None,
            workflow_service=get_workflow_service(),
            circuit_state=app.extensions["agent_provider_circuit"],
        )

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
                if roles and g.user["role"] not in roles:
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

    def current_settings():
        defaults = service.default_settings(os.environ.get("AI_MODEL", "gemini-3.5-flash-lite"))
        if is_mongo():
            doc = get_mongo_db(app)["risk_policies"].find_one(
                {"policy_id": "SYSTEM-SETTINGS"},
                {"_id": 0, "app_settings": 1},
            )
            saved = (doc or {}).get("app_settings") or {}
            out = dict(defaults)
            for k, v in saved.items():
                if k in out:
                    out[k] = str(v)
            return out
        return service.get_settings(con())

    def append_mongo_audit(reason, *, target_type="system", target_id="SETTINGS"):
        mdb = get_mongo_db(app)
        counter = CounterRepo(mdb)
        audit_id, _ = counter.next_business_id("AUD", 6)
        actor = getattr(g, "user", None) or {}
        actor_id = str(actor.get("user_id") or actor.get("id") or actor.get("username") or "system")
        mdb["audit_logs"].insert_one({
            "audit_id": audit_id,
            "actor_id": actor_id,
            "actor_role": str(actor.get("role") or "admin"),
            "action": "config_updated",
            "target_type": target_type,
            "target_id": str(target_id or "SETTINGS"),
            "reason": str(reason or "Configuration updated.")[:400],
            "timestamp": datetime.now(timezone.utc),
        })

    def save_app_settings(updates, user):
        clean = service.validate_settings_updates(updates)
        if not clean:
            raise service.Refused("No valid settings provided.")
        if "ai_sim_mode" in clean or "ai_model" in clean:
            app.extensions["agent_provider_circuit"] = ProviderCircuitState()
        if is_mongo():
            mdb = get_mongo_db(app)
            merged = dict(current_settings())
            merged.update(clean)
            fields = {
                "version": 1,
                "weights": {},
                "bands": {},
                "updated_at": datetime.now(timezone.utc),
                "updated_by": str((user or {}).get("username") or "admin"),
                "app_settings": merged,
            }
            if mdb["risk_policies"].find_one({"policy_id": "SYSTEM-SETTINGS"}, {"_id": 1}):
                mdb["risk_policies"].update_one({"policy_id": "SYSTEM-SETTINGS"}, {"$set": fields})
            else:
                mdb["risk_policies"].insert_one({"policy_id": "SYSTEM-SETTINGS", **fields})
            append_mongo_audit("Updated settings: " + ", ".join(sorted(clean)))
            return merged
        return service.save_settings(con(), clean, user)

    def run_ai(fn, *args):
        """AI problems never block the workflow: the rules have already been applied."""
        con().commit()  # the agent uses its own connection and must see this request's data
        cfg = current_settings()
        ai_model = cfg.get("ai_model")
        ai_sim = cfg.get("ai_sim_mode")

        def job():
            c = db.connect(app.config["DB"])
            try:
                with agent.with_ai_runtime(model=ai_model, sim_mode=ai_sim):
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
        backend = app.config["STORAGE_BACKEND"]
        ai_available = agent.available()
        user = current_user()
        cfg = (
            service.default_settings(os.environ.get("AI_MODEL", "gemini-3.5-flash-lite"))
            if (is_mongo() and user is None)
            else current_settings()
        )
        return jsonify(
            user=user,
            ai=ai_available,
            storage_backend=backend,
            photo_check_supported=(backend == "sqlite" and ai_available and cfg.get("ai_photo_check", "1") == "1"),
            types=list(risk.TYPES),
            maps_key=os.environ.get("GOOGLE_MAPS_API_KEY", ""),
            settings=cfg,
        )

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
        if is_mongo():
            raw = body()
            raw_haz = raw.get("safety_hazard")
            if raw_haz in (None, "", False, "false", "0", 0):
                haz = False
            elif raw_haz in (True, "true", "1", 1):
                haz = True
            else:
                raise service.Refused("safety_hazard must be a boolean.")
            out = get_workflow_service().submit_complaint(
                asset_id=text("asset_id"),
                description=text("text"),
                actor=g.user,
                photo_upload=request.files.get("photo"),
                raw_lat=raw.get("lat"),
                raw_lng=raw.get("lng"),
                safety_hazard=haz,
            )
            return jsonify(id=out["id"], complaint_id=out["complaint_id"]), 201
        cid = service.add_complaint(con(), text("asset_id"), g.user, text("text"), save_photo(),
                                    coordinate("lat", 90), coordinate("lng", 180))
        if agent.available() and current_settings().get("ai_auto_triage", "1") == "1":
            run_ai(agent.triage, cid)
        return jsonify(id=cid), 201

    @app.get("/api/complaints")
    @need("public", *STAFF)
    def complaints():
        if is_mongo():
            return jsonify(get_workflow_service().list_complaints(actor=g.user))
        mine = g.user["role"] == "public"
        rows = con().execute(
            "SELECT c.*, a.name AS asset_name, a.place, a.type AS asset_type, a.criticality AS asset_criticality, a.exposed AS asset_exposed, "
            "(SELECT status FROM orders o WHERE o.asset_id=c.asset_id AND o.status<>'closed') AS order_status "
            "FROM complaints c JOIN assets a ON a.id=c.asset_id " + ("WHERE c.user_id=? " if mine else "") + "ORDER BY c.id DESC",
            (g.user["id"],) if mine else ()).fetchall()
        pol = policy.get_sqlite_policy(con())
        labels = {None: "Received", "queued": "Received", "assigned": "Team assigned", "review": "Work done, being checked"}
        out = []
        for r in rows:
            item = {k: r[k] for k in ("id", "asset_id", "asset_name", "place", "text", "created_on", "lat", "lng", "ai_category", "ai_urgency")}
            crit_eval = risk.score_complaint(
                dict(r),
                {"type": r["asset_type"], "criticality": r["asset_criticality"], "exposed": r["asset_exposed"]},
                threshold=pol["complaint_criticality_threshold"],
            )
            item.update(
                complaint_criticality=crit_eval,
                status="Resolved" if r["resolved_on"] else labels[r["order_status"]],
                photo=r["photo"],
            )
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
        item["history"] = [dict(r) for r in con().execute(
            "SELECT on_date,kind,text,actor FROM events WHERE asset_id=? ORDER BY on_date DESC,id DESC", (asset_id,))]
        return jsonify(item)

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
        if is_mongo():
            get_workflow_service().record_inspection(
                asset_id=asset_id,
                condition=number("condition", 1, 5),
                findings=text("findings", required=False),
                actor=g.user,
            )
            return jsonify(ok=True)
        service.record_inspection(con(), asset_id, number("condition", 1, 5), text("findings", required=False), g.user)
        return jsonify(ok=True)

    @app.post("/api/assets/<asset_id>/failures")
    @need(*STAFF)
    def failure(asset_id):
        if is_mongo():
            get_workflow_service().report_failure(
                asset_id=asset_id,
                summary=text("text"),
                actor=g.user,
            )
            return jsonify(ok=True)
        service.report_failure(con(), asset_id, text("text"), g.user)
        return jsonify(ok=True)

    @app.get("/api/work-order-teams")
    @need(*ADMINS)
    def work_order_teams():
        if is_mongo():
            return jsonify(get_workflow_service().list_work_order_teams())
        teams = service.team_load(con())
        return jsonify([
            {
                "name": t["name"],
                "skill": t["skill"],
                "capacity": int(t["capacity"]),
                "load": int(t["load"]),
                "available_capacity": max(0, int(t["capacity"]) - int(t["load"])),
            }
            for t in teams
        ])

    @app.get("/api/orders")
    @need("technician", *STAFF)
    def orders():
        if is_mongo():
            include_closed = request.args.get("include_closed") == "1"
            return jsonify(get_workflow_service().list_orders(actor=g.user, include_closed=include_closed))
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

    def _sqlite_order_id(raw_order_id):
        val = str(raw_order_id or "").strip()
        if not val.isdigit():
            raise service.Refused("That work order does not exist.")
        return int(val)

    @app.post("/api/orders/<order_id>/submit")
    @need("technician")
    def submit(order_id):
        if is_mongo():
            get_workflow_service().submit_work_order(
                order_id=order_id,
                note=text("note"),
                photo_upload=request.files.get("photo"),
                actor=g.user,
            )
            return jsonify(ok=True)
        service.submit_work(con(), _sqlite_order_id(order_id), text("note"), save_photo(), g.user)
        return jsonify(ok=True)

    @app.post("/api/orders/<order_id>/verify")
    @need(*STAFF)
    def verify(order_id):
        if is_mongo():
            raw = body()
            get_workflow_service().verify_work_order(
                order_id=order_id,
                approved=raw.get("approved"),
                replaced=raw.get("replaced"),
                comment=text("comment", required=False),
                actor=g.user,
            )
            return jsonify(ok=True)
        service.verify(con(), _sqlite_order_id(order_id), bool(body().get("approved")), bool(body().get("replaced")), text("comment", required=False), g.user)
        return jsonify(ok=True)

    @app.post("/api/orders/<order_id>/assign")
    @need(*ADMINS)
    def assign(order_id):
        if is_mongo():
            get_workflow_service().assign_work_order(
                order_id=order_id,
                team=text("team"),
                actor=g.user,
            )
            return jsonify(ok=True)
        service.assign(con(), _sqlite_order_id(order_id), text("team"))
        return jsonify(ok=True)

    @app.post("/api/orders/<order_id>/check-photo")
    @need(*STAFF)
    def check_photo(order_id):
        if is_mongo():
            raise NotImplementedError("AI photo check is not yet migrated for MongoDB (Phase 3A).")
        oid = _sqlite_order_id(order_id)
        cfg = current_settings()
        if cfg.get("ai_photo_check", "1") != "1":
            raise service.Refused("AI photo check is disabled in System Settings.")
        order = service.get_order(con(), oid)
        if not agent.available() or not order["photo"]:
            raise service.Refused("AI photo check needs an API key and a photo.")
        try:
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                return jsonify(text=agent.check_photo(con(), oid, app.config["UPLOADS"] / order["photo"]))
        except requests.RequestException:
            raise service.Refused("The AI service did not respond. Check the photo yourself.")

    @app.get("/api/photos/<name>")
    @need()
    def photo(name):
        if is_mongo():
            res = get_workflow_service().get_photo(name=name, actor=g.user)
            if res is None:
                abort(404)
            data, mime_type = res
            return Response(data, mimetype=mime_type, headers={"Cache-Control": "no-store"})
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
        if is_mongo():
            return jsonify(get_workflow_service().build_overview(assets=get_asset_repo().list_assets()))
        items = service.all_assets(con())
        now = service.today().isoformat()
        return jsonify(high_risk=sum(a["risk"]["score"] >= 50 for a in items), recurring=sum(a["risk"]["recurring"] for a in items),
                       overdue=sum(a["next_inspection"] < now for a in items),
                       open_orders=con().execute("SELECT COUNT(*) FROM orders WHERE status<>'closed'").fetchone()[0],
                       teams=service.team_load(con()))

    @app.get("/api/analytics")
    @need(*STAFF)
    def analytics():
        if is_mongo():
            return jsonify(get_workflow_service().build_analytics(assets=get_asset_repo().list_assets()))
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
        if is_mongo():
            payload_body = body()
            reject_spoofed_keys(payload_body, allow_team=False)
            if isinstance(raw_action, dict) and raw_action.get("tool"):
                res = get_workflow_service().run_structured_chat_action(
                    tool=str(raw_action["tool"]),
                    args=raw_action.get("args") if isinstance(raw_action.get("args"), dict) else {},
                    actor=g.user,
                    photo_upload=request.files.get("photo"),
                    raw_lat=payload_body.get("lat"),
                    raw_lng=payload_body.get("lng"),
                )
                return jsonify(**res)
            question = text("message", limit=1000)
            raw_hist = payload_body.get("history")
            if isinstance(raw_hist, str):
                try:
                    raw_hist = json.loads(raw_hist)
                except ValueError:
                    raw_hist = []
            history = raw_hist if isinstance(raw_hist, list) else []
            cfg = current_settings()
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                res = get_agent_coordinator().chat_for_user(
                    actor=g.user,
                    question=question,
                    history=history,
                )
            return jsonify(reply=res["reply"], actions=res["actions"])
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
        cfg = current_settings()
        try:
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                res = agent.chat_for_user(con(), g.user, question, history, photo=photo_name, lat=lat, lng=lng)
            return jsonify(reply=res["reply"], actions=res["actions"])
        except Exception as exc:
            con().rollback()
            service.log(con(), f"AI chat fallback: {type(exc).__name__}")
            return jsonify(reply="The AI service could not complete that request right now. Please try again in a moment.", actions=[])

    @app.post("/api/agent/run")
    @need(*ADMINS)
    def agent_run():
        cfg = current_settings()
        if is_mongo():
            payload_body = body()
            reject_spoofed_keys(payload_body, allow_team=False)
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                res = get_agent_coordinator().plan_all_for_user(actor=g.user)
            return jsonify(**res)
        created = service.cycle(con())
        con().commit()
        summary = f"Rule check raised {created} new work orders."
        if agent.available():
            try:
                with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                    summary = agent.plan_all(con())
            except Exception as exc:
                con().rollback()
                service.log(con(), f"AI unavailable, rules kept: {type(exc).__name__}")
                summary += " The AI service did not respond, so rules were used."
        return jsonify(summary=summary)

    @app.get("/api/log")
    @need(*ADMINS)
    def agent_log():
        if is_mongo():
            return jsonify(get_workflow_service().list_agent_logs(limit=200))
        return jsonify([dict(r) for r in con().execute("SELECT at,message FROM agent_log ORDER BY id DESC LIMIT 200")])

    @app.get("/api/admin/risk-policy")
    @need("super_admin")
    def get_risk_policy():
        if is_mongo():
            repo = get_policy_repo()
            dto = repo.get_policy()
            dto["audit_history"] = repo.list_policy_audit()
            return jsonify(dto)
        dto = policy.get_sqlite_policy(con())
        dto["audit_history"] = policy.list_sqlite_policy_audit(con())
        return jsonify(dto)

    @app.patch("/api/admin/risk-policy")
    @need("super_admin")
    def patch_risk_policy():
        raw = request.get_json(silent=True) if request.is_json else None
        if not isinstance(raw, dict):
            raise service.Refused("Request body must be a JSON object.")
        if is_mongo():
            repo = get_policy_repo()
            dto = repo.update_policy(payload=raw, actor=g.user)
            dto["audit_history"] = repo.list_policy_audit()
            return jsonify(dto)
        dto = policy.update_sqlite_policy(con(), payload=raw, actor=g.user)
        dto["audit_history"] = policy.list_sqlite_policy_audit(con())
        return jsonify(dto)

    @app.get("/api/admin/risk-policy/audit")
    @need("super_admin")
    def get_risk_policy_audit():
        if is_mongo():
            return jsonify(get_policy_repo().list_policy_audit())
        return jsonify(policy.list_sqlite_policy_audit(con()))

    @app.get("/api/users")
    @need(*ADMINS)
    def users():
        if is_mongo():
            return jsonify(get_user_repo().list_users())
        return jsonify([dict(r) for r in con().execute("SELECT id,username,name,role,team FROM users ORDER BY role,username")])

    @app.post("/api/users")
    @need(*ADMINS)
    def add_user():
        role, team = text("role").lower(), text("team", required=False) or None
        if role not in ("public", "employee", "technician", "admin", "super_admin"):
            raise service.Refused("Choose a role.")
        if role == "super_admin" and g.user["role"] != "super_admin":
            abort(403)
        if is_mongo():
            return jsonify(id=create_user(role, team if role == "technician" else None)), 201
        if role == "technician" and not con().execute("SELECT 1 FROM teams WHERE name=?", (team,)).fetchone():
            raise service.Refused("Choose a team for the technician.")
        return jsonify(id=create_user(role, team if role == "technician" else None)), 201

    @app.post("/api/account/password")
    @need()
    def change_password():
        cur_pw = str(body().get("current_password") or "")
        new_pw = str(body().get("new_password") or "")
        if not cur_pw:
            raise service.Refused("Please enter your current password.")
        if len(new_pw) < 8:
            raise service.Refused("Use a new password of at least 8 characters.")
        if is_mongo():
            repo = get_user_repo()
            uid = g.user.get("user_id") or g.user.get("id")
            doc = repo._find_by_uid(uid)
            if not doc or not check_password_hash(str(doc.get("password_hash") or ""), cur_pw):
                raise service.Refused("Current password is incorrect.")
            repo.users.update_one(
                {"_id": doc["_id"]},
                {"$set": {"password_hash": generate_password_hash(new_pw), "updated_at": datetime.now(timezone.utc)}},
            )
            append_mongo_audit(
                f"Password changed by {g.user['username']}",
                target_type="user",
                target_id=str(doc.get("user_id") or uid),
            )
            return jsonify(ok=True)
        row = con().execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not row or not check_password_hash(row["password_hash"], cur_pw):
            raise service.Refused("Current password is incorrect.")
        con().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new_pw), g.user["id"]))
        service.audit_setting(con(), g.user["username"], "Changed account password")
        return jsonify(ok=True)

    @app.get("/api/settings")
    @need(*ADMINS)
    def get_app_settings():
        backend = app.config["STORAGE_BACKEND"]
        if is_mongo():
            mdb = get_mongo_db(app)
            teams = get_workflow_service().list_work_order_teams()
            audit_docs = list(mdb["audit_logs"].find({"action": "config_updated"}))
            audit_docs.sort(key=lambda d: str(d.get("timestamp") or ""), reverse=True)
            audit_rows = [
                {
                    "at": str(d.get("timestamp") or "")[:19].replace("T", " "),
                    "who": str(d.get("actor_id") or "admin"),
                    "what": str(d.get("reason") or ""),
                }
                for d in audit_docs[:15]
            ]
            storage = {
                "backend": "mongodb",
                "db_file": os.environ.get("MONGO_DB_NAME", mongo.DEFAULT_DB_NAME),
                "db_size_kb": 0.0,
                "uploads_count": sum(1 for _ in mdb["attachments"].find({}, {"_id": 1})),
                "uploads_kb": 0.0,
                "counts": {
                    "assets": sum(1 for _ in mdb["assets"].find({}, {"_id": 1})),
                    "complaints": sum(1 for _ in mdb["complaints"].find({}, {"_id": 1})),
                    "orders": sum(1 for _ in mdb["work_orders"].find({}, {"_id": 1})),
                    "users": sum(1 for _ in mdb["users"].find({}, {"_id": 1})),
                },
                "mongo_configured": bool(os.environ.get("MONGO_URI")),
            }
        else:
            raw_teams = service.team_load(con())
            teams = [
                {
                    "name": t["name"],
                    "skill": t["skill"],
                    "capacity": int(t["capacity"]),
                    "load": int(t["load"]),
                    "available_capacity": max(0, int(t["capacity"]) - int(t["load"])),
                }
                for t in raw_teams
            ]
            audit_rows = [
                dict(r)
                for r in con().execute("SELECT at, who, what FROM settings_audit ORDER BY id DESC LIMIT 15")
            ]
            db_path = Path(app.config["DB"])
            up_dir = Path(app.config["UPLOADS"])
            up_files = [p for p in up_dir.iterdir() if p.is_file()] if up_dir.exists() else []
            storage = {
                "backend": "sqlite",
                "db_file": db_path.name,
                "db_size_kb": round(db_path.stat().st_size / 1024, 1) if db_path.is_file() else 0.0,
                "uploads_count": len(up_files),
                "uploads_kb": round(sum(p.stat().st_size for p in up_files) / 1024, 1),
                "counts": {
                    "assets": con().execute("SELECT COUNT(*) FROM assets").fetchone()[0],
                    "complaints": con().execute("SELECT COUNT(*) FROM complaints").fetchone()[0],
                    "orders": con().execute("SELECT COUNT(*) FROM orders").fetchone()[0],
                    "users": con().execute("SELECT COUNT(*) FROM users").fetchone()[0],
                },
                "mongo_configured": bool(os.environ.get("MONGO_URI")),
            }
        return jsonify(
            settings=current_settings(),
            teams=teams,
            valid_skills=list(service.VALID_SKILLS),
            available_models=["gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3-flash-preview"],
            audit=audit_rows,
            storage=storage,
            security={
                "https": bool(request.is_secure),
                "max_upload_mb": 6,
                "login_limit": "5 attempts / 300s",
                "storage_backend": backend,
                "ai_configured": agent.available(),
                "maps_configured": bool(os.environ.get("GOOGLE_MAPS_API_KEY")),
            },
        )

    @app.post("/api/settings")
    @need(*ADMINS)
    def update_app_settings():
        payload = body()
        updated = save_app_settings(payload, g.user)
        return jsonify(settings=updated)

    @app.post("/api/settings/teams")
    @need(*ADMINS)
    def update_settings_teams():
        payload = body()
        action = str(payload.get("action") or "update").strip().lower()
        name = text("name", limit=60)
        cap = number("capacity", 1, 50)
        if is_mongo():
            mdb = get_mongo_db(app)
            from .repositories import resolve_legacy_or_skill_teams

            pol_doc = mdb["risk_policies"].find_one({"policy_id": "POLICY-DEFAULT"})
            teams = list((pol_doc or {}).get("legacy_teams") or [])
            if not teams:
                area_doc = mdb["areas"].find_one({"active": True}, {"legacy_teams": 1})
                teams = list((area_doc or {}).get("legacy_teams") or [])
            if not teams:
                teams = [
                    {
                        "legacy_team_name": t["name"],
                        "skill": t["skill"],
                        "canonical_skill": t["canonical_skill"],
                        "capacity": t["capacity"],
                    }
                    for t in resolve_legacy_or_skill_teams(mdb)
                ]
            updated_teams = [dict(t) for t in teams]
            if action == "create":
                skill_map = {s.lower(): s for s in service.VALID_SKILLS}
                raw_skill = str(payload.get("skill") or "").strip().lower()
                if raw_skill not in skill_map:
                    raise service.Refused("Choose a valid team skill.")
                skill = skill_map[raw_skill]
                if any(str(t.get("legacy_team_name") or "").lower() == name.lower() for t in updated_teams):
                    raise service.Refused("A team with that name already exists.")
                updated_teams.append({
                    "legacy_team_name": name,
                    "skill": skill,
                    "canonical_skill": skill.replace(" ", "_"),
                    "capacity": cap,
                })
                reason = f"Created crew {name} ({skill}, capacity {cap})"
            else:
                matched = False
                for t in updated_teams:
                    if t.get("legacy_team_name") == name:
                        t["capacity"] = cap
                        matched = True
                        break
                if not matched:
                    raise service.Refused("That team does not exist.")
                reason = f"Updated team {name} capacity to {cap}"
            default_pol = policy.DEFAULT_POLICY if hasattr(policy, "DEFAULT_POLICY") else {}
            if pol_doc is not None:
                mdb["risk_policies"].update_one(
                    {"policy_id": "POLICY-DEFAULT"},
                    {"$set": {"legacy_teams": updated_teams, "updated_at": datetime.now(timezone.utc)}},
                )
            else:
                mdb["risk_policies"].insert_one({
                    "policy_id": "POLICY-DEFAULT",
                    "version": 1,
                    "complaint_criticality_threshold": 60,
                    "weights": dict(default_pol.get("weights") or {"condition": 45, "overdue": 20, "complaints": 20, "criticality": 15}),
                    "bands": dict(default_pol.get("bands") or {"critical": 75, "high": 50, "medium": 25}),
                    "legacy_teams": updated_teams,
                    "updated_at": datetime.now(timezone.utc),
                })
            WorkOrderRepo(mdb, CounterRepo(mdb)).ensure_capacity_counter_synced(name)
            append_mongo_audit(reason, target_type="system", target_id=name)
            return jsonify(teams=get_workflow_service().list_work_order_teams())
        if action == "create":
            service.create_team(con(), name, text("skill", limit=40), cap, g.user)
        else:
            service.update_team_capacity(con(), name, cap, g.user)
        return jsonify(teams=service.team_load(con()))

    @app.post("/api/settings/test-mongo")
    @need(*ADMINS)
    def test_mongo_connection():
        if is_mongo():
            mgr = get_mongo_manager(app)
            if mgr is not None:
                info = mgr.health_check()
                return jsonify(info)
            return jsonify(ok=True, backend="mongodb", mode="in-memory", db_name=os.environ.get("MONGO_DB_NAME", mongo.DEFAULT_DB_NAME))
        uri = os.environ.get("MONGO_URI", "").strip()
        if not uri:
            return jsonify(ok=False, configured=False, error="MONGO_URI is not configured in .env.")
        client = None
        try:
            cfg = mongo.MongoConfig.from_env(uri=uri, server_selection_timeout_ms=3000)
            client = mongo.create_client(cfg)
            info = mongo.check_health(client, uri=cfg.uri, db_name=cfg.db_name)
            info["configured"] = True
            return jsonify(info)
        except Exception as exc:
            app.logger.warning("MongoDB connection test failed: %s", type(exc).__name__)
            return jsonify(ok=False, configured=True, error="MongoDB connection check failed.")
        finally:
            mongo.close_client(client)

    @app.get("/api/settings/export/<kind>")
    @need(*ADMINS)
    def export_settings_csv(kind):
        if kind not in ("complaints", "orders", "audit"):
            abort(404)
        buf = io.StringIO()
        writer = csv.writer(buf)
        if kind == "complaints":
            writer.writerow(["id", "asset_id", "asset_name", "place", "text", "created_on", "status", "ai_category", "ai_urgency"])
            if is_mongo():
                rows = get_workflow_service().list_complaints(actor=g.user)
                for r in rows:
                    writer.writerow([r.get("id"), r.get("asset_id"), r.get("asset_name"), r.get("place"), r.get("text"),
                                     r.get("created_on"), r.get("status"), r.get("ai_category") or "", r.get("ai_urgency") or ""])
            else:
                rows = con().execute(
                    "SELECT c.id, c.asset_id, a.name AS asset_name, a.place, c.text, c.created_on, "
                    "CASE WHEN c.resolved_on IS NOT NULL THEN 'Resolved' ELSE 'Open' END AS status, c.ai_category, c.ai_urgency "
                    "FROM complaints c JOIN assets a ON a.id=c.asset_id ORDER BY c.id DESC"
                ).fetchall()
                for r in rows:
                    writer.writerow([r["id"], r["asset_id"], r["asset_name"], r["place"], r["text"],
                                     r["created_on"], r["status"], r["ai_category"] or "", r["ai_urgency"] or ""])
        elif kind == "orders":
            writer.writerow(["id", "asset_id", "asset_name", "kind", "status", "team", "due_on", "escalated", "reason"])
            if is_mongo():
                rows = get_workflow_service().list_orders(actor=g.user, include_closed=True)
                for r in rows:
                    writer.writerow([r.get("id"), r.get("asset_id"), r.get("asset_name"), r.get("kind"), r.get("status"),
                                     r.get("team") or "", r.get("due_on"), r.get("escalated"), r.get("reason") or ""])
            else:
                rows = con().execute(
                    "SELECT o.id, o.asset_id, a.name AS asset_name, o.kind, o.status, o.team, o.due_on, o.escalated, o.reason "
                    "FROM orders o JOIN assets a ON a.id=o.asset_id ORDER BY o.id DESC"
                ).fetchall()
                for r in rows:
                    writer.writerow([r["id"], r["asset_id"], r["asset_name"], r["kind"], r["status"],
                                     r["team"] or "", r["due_on"], r["escalated"], r["reason"] or ""])
        else:
            writer.writerow(["at", "who", "what"])
            if is_mongo():
                for d in get_workflow_service().list_agent_logs(limit=500):
                    writer.writerow([d.get("at"), "agent", d.get("message")])
            else:
                for r in con().execute("SELECT at, who, what FROM settings_audit ORDER BY id DESC LIMIT 500"):
                    writer.writerow([r["at"], r["who"], r["what"]])
                for r in con().execute("SELECT at, message FROM agent_log ORDER BY id DESC LIMIT 500"):
                    writer.writerow([r["at"], "agent", r["message"]])
        return Response(
            buf.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename=wardsense-{kind}.csv"},
        )

    @app.post("/api/settings/reset-demo")
    @need("super_admin")
    def reset_demo_data():
        if is_mongo():
            raise service.Refused("Demo data reset is only supported on the local SQLite database.")
        if app.config.get("APP_ENV") in ("staging", "production") or mongo.resolve_app_env() in ("staging", "production"):
            raise service.Refused("Demo data reset is disabled in staging and production environments.")
        from seed import seed as seed_ward
        con().execute("DELETE FROM orders")
        con().execute("DELETE FROM complaints")
        con().execute("DELETE FROM events")
        con().execute("DELETE FROM assets")
        con().execute("DELETE FROM agent_log")
        seed_ward(con())
        service.audit_setting(con(), g.user["username"], "Reset demo ward data")
        con().commit()
        return jsonify(ok=True, message="Demo ward data has been restored.")

    @app.get("/api/health/live")
    def health_live():
        return jsonify(
            ok=True,
            status="live",
            app_env=app.config["APP_ENV"],
            storage_backend=app.config["STORAGE_BACKEND"],
        ), 200

    @app.get("/api/health/ready")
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
