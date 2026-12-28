import atexit
from collections import deque
from collections.abc import Mapping
import csv
import io
import json as _json
import os
import re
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

from . import agent, db, geocoding, mongo, policy, risk, service
from .agent_mongo import MongoAgentCoordinator, ProviderCircuitState, reject_spoofed_keys
from .policy import RiskPolicyRepo
from .repositories import (
    AreaAssetRepo,
    CounterRepo,
    MongoWorkflowService,
    UserRepo,
    generate_temp_password,
    validate_email_value,
    validate_password_strength,
    validate_phone_value,
)
from .work_order_mongo import WorkOrderRepo

_CSV_FORMULA_RE = re.compile(r"^[ \t\r\n]*[=+\-@]")
_HASHED_STATIC_RE = re.compile(r"^dist/[a-zA-Z0-9._-]+\.[0-9a-f]{12}\.(js|css|jpg|jpeg|png|svg|woff2?)$")


def _compute_mongo_storage_telemetry(mdb):
    """Returns honest MongoDB database and GridFS/attachment byte metrics (None when unavailable)."""
    att_docs = list(mdb["attachments"].find({}, {"_id": 0, "size_bytes": 1, "storage_backend": 1, "gridfs_file_id": 1}))
    uploads_count = len(att_docs)
    total_bytes = 0
    measured = 0
    missing_gridfs_ids = []
    for doc in att_docs:
        raw_sz = doc.get("size_bytes")
        if isinstance(raw_sz, (int, float)) and not isinstance(raw_sz, bool) and raw_sz >= 0:
            total_bytes += int(raw_sz)
            measured += 1
        elif doc.get("storage_backend") == "gridfs" and doc.get("gridfs_file_id") is not None:
            missing_gridfs_ids.append(doc.get("gridfs_file_id"))

    if missing_gridfs_ids:
        try:
            from bson import ObjectId

            oid_candidates = []
            for gid in missing_gridfs_ids:
                oid_candidates.append(gid)
                if isinstance(gid, str):
                    try:
                        oid_candidates.append(ObjectId(gid))
                    except Exception:
                        pass
            for fdoc in mdb["fs.files"].find({"_id": {"$in": oid_candidates}}, {"length": 1}):
                length_val = fdoc.get("length")
                if isinstance(length_val, (int, float)) and not isinstance(length_val, bool) and length_val >= 0:
                    total_bytes += int(length_val)
                    measured += 1
        except Exception:
            pass

    if uploads_count == 0:
        uploads_kb = 0.0
    elif measured > 0:
        uploads_kb = round(total_bytes / 1024, 1)
    else:
        uploads_kb = None

    db_size_kb = None
    try:
        stats = mdb.command("dbStats")
        if isinstance(stats, Mapping):
            raw_data = stats.get("dataSize")
            if isinstance(raw_data, (int, float)) and not isinstance(raw_data, bool) and raw_data >= 0:
                db_size_kb = round(float(raw_data) / 1024, 1)
    except Exception:
        db_size_kb = None

    return {
        "db_size_kb": db_size_kb,
        "uploads_count": uploads_count,
        "uploads_kb": uploads_kb,
    }


def sanitize_csv_cell(value):
    """Neutralizes spreadsheet formula injection without altering legitimate numeric or date fields."""
    if value is None:
        return ""
    if isinstance(value, (int, float, bool)):
        return value
    text_val = str(value)
    if text_val.startswith(("\t", "\r")) or _CSV_FORMULA_RE.match(text_val):
        return "'" + text_val
    return text_val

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
        if app_env_name in ("staging", "production"):
            raise RuntimeError(
                f"SECRET_KEY environment variable must be explicitly configured in {app_env_name} mode."
            )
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
        # Browser CSP violation reports arrive automatically without custom X-Ward headers.
        if request.method == "POST" and request.path == "/api/csp-report":
            return None
        # Browsers cannot add this header cross-site without a CORS preflight, which we never allow.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-Ward") != "1":
            abort(403)

    @app.after_request
    def headers(res):
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["X-Frame-Options"] = "DENY"
        # Origin referrer satisfies OpenStreetMap tile usage policy without leaking full query paths.
        res.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        res.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(self)"
        if request.is_secure or app.config.get("SESSION_COOKIE_SECURE"):
            res.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # style-src keeps 'unsafe-inline' intentionally because Leaflet and React runtime styling use inline attributes.
        target_csp = (
            "default-src 'self'; "
            "script-src 'self'; "
            "worker-src 'self' blob:; "
            "img-src 'self' blob: data: https://tile.openstreetmap.org; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "object-src 'none'; "
            "report-uri /api/csp-report"
        )
        if os.environ.get("CSP_REPORT_ONLY") == "1":
            res.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "worker-src 'self' blob:; "
                "img-src 'self' blob: data: https://tile.openstreetmap.org; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' data: https://fonts.gstatic.com; "
                "connect-src 'self'"
            )
            res.headers["Content-Security-Policy-Report-Only"] = target_csp
        else:
            res.headers["Content-Security-Policy"] = target_csp
        if request.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
        return res

    app.extensions["csp_violations"] = deque(maxlen=100)

    @app.post("/api/csp-report")
    def csp_report():
        raw = request.get_json(force=True, silent=True)
        report = raw.get("csp-report") if isinstance(raw, dict) and isinstance(raw.get("csp-report"), dict) else (raw if isinstance(raw, dict) else {})
        entry = {
            "violated_directive": str(report.get("violated-directive") or report.get("effective-directive") or "")[:120],
            "blocked_uri": str(report.get("blocked-uri") or "")[:120].split("?", 1)[0],
            "source_file": str(report.get("source-file") or "")[:120].split("?", 1)[0],
            "line_number": report.get("line-number"),
        }
        if entry["violated_directive"] or entry["blocked_uri"]:
            app.extensions["csp_violations"].append(entry)
            app.logger.warning(
                "CSP report-only violation: directive=%s blocked=%s",
                entry["violated_directive"],
                entry["blocked_uri"],
            )
        return ("", 204)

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

    def _sqlite_user_dto(row):
        return {
            "id": row["id"],
            "username": row["username"],
            "name": row["name"],
            "email": row["email"],
            "phone": row["phone"],
            "role": row["role"],
            "team": row["team"],
            "is_active": bool(row["is_active"]),
            "must_change_password": bool(row["must_change_password"]),
        }

    def current_user():
        uid = session.get("uid")
        if not uid:
            return None
        sv = int(session.get("sv", 0))
        if is_mongo():
            return get_user_repo().get_active_session_user(uid, expected_session_version=sv)
        row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        if not row or not row["is_active"] or int(row["session_version"] or 0) != sv:
            return None
        return _sqlite_user_dto(row)

    _PW_CHANGE_ALLOWLIST = frozenset({"/api/me", "/api/logout", "/api/account/password", "/api/change-password"})

    def need(*roles):
        def wrap(fn):
            @wraps(fn)
            def inner(*args, **kwargs):
                g.user = current_user()
                if not g.user:
                    abort(401)
                if g.user.get("must_change_password") and request.path not in _PW_CHANGE_ALLOWLIST:
                    return jsonify(
                        error="Please change your temporary password before continuing.",
                        code="PASSWORD_CHANGE_REQUIRED",
                    ), 403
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

    def _run_mongo_tx(fn):
        mgr = app.extensions.get("mongo")
        if mgr is not None:
            with mgr.transaction() as sess:
                return fn(sess)
        return fn(None)

    def append_mongo_audit(reason, *, target_type="system", target_id="SETTINGS", session=None):
        mdb = get_mongo_db(app)
        counter = CounterRepo(mdb)
        audit_id, _ = counter.next_business_id("AUD", 6)
        actor = getattr(g, "user", None) or {}
        actor_id = str(actor.get("user_id") or actor.get("id") or actor.get("username") or "system")
        kw = {"session": session} if session is not None else {}
        mdb["audit_logs"].insert_one({
            "audit_id": audit_id,
            "actor_id": actor_id,
            "actor_role": str(actor.get("role") or "admin"),
            "action": "config_updated",
            "target_type": target_type,
            "target_id": str(target_id or "SETTINGS"),
            "reason": str(reason or "Configuration updated.")[:400],
            "timestamp": datetime.now(timezone.utc),
        }, **kw)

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

            def _tx(tx_sess):
                kw = {"session": tx_sess} if tx_sess is not None else {}
                if mdb["risk_policies"].find_one({"policy_id": "SYSTEM-SETTINGS"}, {"_id": 1}, **kw):
                    mdb["risk_policies"].update_one({"policy_id": "SYSTEM-SETTINGS"}, {"$set": fields}, **kw)
                else:
                    mdb["risk_policies"].insert_one({"policy_id": "SYSTEM-SETTINGS", **fields}, **kw)
                append_mongo_audit("Updated settings: " + ", ".join(sorted(clean)), session=tx_sess)

            _run_mongo_tx(_tx)
            return merged
        return service.save_settings(con(), clean, user)

    def _run_mongo_triage(complaint_id, actor_snapshot):
        if current_settings().get("ai_auto_triage", "1") != "1":
            return
        cfg = current_settings()
        ai_model = cfg.get("ai_model")
        ai_sim = cfg.get("ai_sim_mode")
        wf_svc = get_workflow_service()
        circuit = app.extensions["agent_provider_circuit"]

        def _job():
            try:
                with agent.with_ai_runtime(model=ai_model, sim_mode=ai_sim):
                    wf_svc.triage_complaint(
                        complaint_id=complaint_id,
                        actor=actor_snapshot,
                        circuit_state=circuit,
                        allow_ai=True,
                    )
            except Exception as exc:
                app.logger.warning("Mongo complaint triage skipped safely (%s)", type(exc).__name__)

        if ai_in_background:
            threading.Thread(target=_job, daemon=True).start()
        else:
            _job()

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
        raw_body = body()
        identifier = str(raw_body.get("identifier") if raw_body.get("identifier") is not None else (raw_body.get("username") or "")).strip().lower()
        if not identifier:
            raise service.Refused("Please fill in: username.")
        who = (request.remote_addr, identifier)
        recent = [t for t in failed_logins.get(who, []) if t > time.time() - 300]
        if len(recent) >= 5:
            abort(429)
        pw = str(raw_body.get("password") or "")
        remember = bool(raw_body.get("remember"))
        if is_mongo():
            auth_res = get_user_repo().authenticate(identifier, pw)
            if not auth_res:
                failed_logins[who] = recent + [time.time()]
                return jsonify(error="Wrong username or password."), 401
            user, sv = auth_res
            failed_logins.pop(who, None)
            session.clear()
            session.permanent = remember
            session["uid"] = user["id"]
            session["sv"] = sv
            return jsonify(user=user)
        row = con().execute(
            "SELECT * FROM users WHERE username=? OR LOWER(email)=?",
            (identifier, identifier),
        ).fetchone()
        if not row or not row["is_active"] or not check_password_hash(row["password_hash"], pw):
            failed_logins[who] = recent + [time.time()]
            return jsonify(error="Wrong username or password."), 401
        failed_logins.pop(who, None)
        session.clear()
        session.permanent = remember
        session["uid"] = row["id"]
        session["sv"] = int(row["session_version"] or 0)
        return jsonify(user=current_user())

    def create_user(role, team=None, *, must_change_password=False, require_explicit_password=True):
        raw_body = body()
        name = text("name", limit=60)
        raw_pw = raw_body.get("password")
        generated_temp = None
        if raw_pw is None or str(raw_pw) == "":
            if require_explicit_password:
                raise service.Refused("Password must be at least 8 characters and include both a letter and a number.")
            generated_temp = generate_temp_password()
            password = generated_temp
            must_change_password = True
        else:
            password = validate_password_strength(str(raw_pw))
            if "confirm_password" in raw_body and str(raw_body.get("confirm_password") or "") != password:
                raise service.Refused("Passwords do not match.")

        raw_email = str(raw_body.get("email") or "").strip()
        raw_phone = str(raw_body.get("phone") or "").strip()
        norm_email = validate_email_value(raw_email) if raw_email else None
        norm_phone = validate_phone_value(raw_phone) if raw_phone else None
        raw_username = str(raw_body.get("username") or "").strip().lower()[:30]

        if is_mongo():
            actor = getattr(g, "user", None)
            created_by = actor["user_id"] if actor and actor.get("user_id") else "SELF_REGISTER"
            created = get_user_repo().create_user(
                username=raw_username or None,
                name=name,
                password=password,
                role=role,
                team=team,
                email=norm_email,
                phone=norm_phone,
                must_change_password=must_change_password,
                created_by=created_by,
                actor_role=actor["role"] if actor else None,
            )
            return created, generated_temp

        if not raw_username:
            if not norm_email:
                raise service.Refused("Please fill in: username.")
            import re as _re
            stem = _re.sub(r"[^a-z0-9._-]+", "", norm_email.split("@", 1)[0])[:24] or "user"
            cand = stem[:30]
            idx = 1
            while con().execute("SELECT 1 FROM users WHERE username=?", (cand,)).fetchone():
                suf = f"_{idx}"
                cand = f"{stem[:30 - len(suf)]}{suf}"
                idx += 1
            username = cand
        else:
            username = raw_username
        if con().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise service.Refused("That username is taken.")
        if norm_email and con().execute("SELECT 1 FROM users WHERE LOWER(email)=?", (norm_email,)).fetchone():
            raise service.Refused("An account with that email already exists.")
        uid = con().execute(
            "INSERT INTO users(username,name,password_hash,role,team,email,phone,is_active,must_change_password,session_version) "
            "VALUES(?,?,?,?,?,?,?,1,?,0)",
            (username, name, generate_password_hash(password), role, team, norm_email, norm_phone, 1 if must_change_password else 0),
        ).lastrowid
        row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        return _sqlite_user_dto(row), generated_temp

    @app.post("/api/register")
    def register():
        raw_body = body()
        created, _ = create_user("public", require_explicit_password=True)
        auto_login = raw_body.get("auto_login", True)
        if auto_login:
            session.clear()
            session["uid"] = created["id"]
            session["sv"] = 0
        return jsonify(user=created)

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get("/api/me")
    def me():
        backend = app.config["STORAGE_BACKEND"]
        ai_available = agent.available()
        user = current_user()
        if user is None:
            photo_supported = False
            if backend == "sqlite" and ai_available:
                photo_supported = current_settings().get("ai_photo_check", "1") == "1"
            return jsonify(
                user=None,
                ai=ai_available,
                storage_backend=backend,
                photo_check_supported=photo_supported,
                types=list(risk.TYPES),
            )
        cfg = current_settings()
        return jsonify(
            user=user,
            ai=ai_available,
            storage_backend=backend,
            photo_check_supported=(backend == "sqlite" and ai_available and cfg.get("ai_photo_check", "1") == "1"),
            types=list(risk.TYPES),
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

    @app.get("/api/location/resolve")
    @need()
    def resolve_location():
        raw_lat = request.args.get("lat")
        raw_lng = request.args.get("lng")
        try:
            lat, lng = geocoding.validate_lat_lng(raw_lat, raw_lng)
        except ValueError as exc:
            raise service.Refused(str(exc)) from exc
        radius_m = geocoding.parse_radius_meters(request.args.get("radius_m"))
        skip_geocode = str(request.args.get("skip_geocode") or "").strip().lower() in ("1", "true", "yes")
        shared_store = (
            geocoding.MongoGeoStore(get_mongo_db(app))
            if is_mongo()
            else geocoding.SqliteGeoStore(con())
        )
        geo_res = geocoding.reverse_geocode(lat, lng, skip_geocode=skip_geocode, shared_store=shared_store)
        if is_mongo():
            candidates = get_asset_repo().list_geo_assets(area_id=request.args.get("area_id") or None)
        else:
            candidates = []
            for r in con().execute("SELECT id,type,name,place,map_x,map_y FROM assets ORDER BY name"):
                a_lat, a_lng = service.to_geo(r["map_x"], r["map_y"])
                candidates.append(
                    {
                        "id": r["id"],
                        "type": r["type"],
                        "name": r["name"],
                        "place": r["place"],
                        "lat": a_lat,
                        "lng": a_lng,
                        "provenance": "synthetic_asset",
                    }
                )
        nearby = geocoding.find_nearby_assets(candidates, lat, lng, radius_m=radius_m)
        return jsonify(
            coordinates={"lat": round(lat, 6), "lng": round(lng, 6)},
            address_available=bool(geo_res.get("address_available")),
            opted_out=bool(geo_res.get("opted_out")),
            formatted_address=geo_res.get("formatted_address"),
            display_name=geo_res.get("display_name"),
            fallback_text=geo_res.get("fallback_text"),
            components=geo_res.get("components") or {},
            source=geo_res.get("source") or "fallback",
            provider=geo_res.get("provider") or "fallback",
            attribution=geo_res.get("attribution") or geocoding.OSM_ATTRIBUTION_TEXT,
            radius_m=int(round(radius_m)),
            nearby_assets=nearby,
            total_registered_checked=len(candidates),
        )

    @app.post("/api/complaints")
    @need("public", *STAFF)
    def complain():
        raw_aid = str(body().get("asset_id") or "").strip()
        clean_aid = "" if raw_aid in ("", "__UNMATCHED__") else raw_aid
        reported_address = str(body().get("reported_address") or "").strip()[:240] or None
        issue_category = str(body().get("issue_category") or "").strip()[:60] or None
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
                asset_id=clean_aid or None,
                description=text("text"),
                actor=g.user,
                photo_upload=request.files.get("photo"),
                raw_lat=raw.get("lat"),
                raw_lng=raw.get("lng"),
                safety_hazard=haz,
                reported_address=reported_address,
                issue_category=issue_category,
            )
            _run_mongo_triage(out["complaint_id"], dict(g.user))
            return jsonify(id=out["id"], complaint_id=out["complaint_id"]), 201
        lat_val = coordinate("lat", 90)
        lng_val = coordinate("lng", 180)
        if not clean_aid and (lat_val is None or lng_val is None):
            raise service.Refused("Please fill in: asset id.")
        cid = service.add_complaint(
            con(),
            clean_aid or None,
            g.user,
            text("text"),
            save_photo(),
            lat_val,
            lng_val,
            reported_address=reported_address,
            issue_category=issue_category,
        )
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
            "SELECT c.*, COALESCE(a.name, c.issue_category, 'Unlisted Infrastructure Issue') AS asset_name, "
            "COALESCE(c.reported_address, a.place, '') AS resolved_place, "
            "a.type AS asset_type, a.criticality AS asset_criticality, a.exposed AS asset_exposed, "
            "(SELECT status FROM orders o WHERE o.asset_id=c.asset_id AND o.status<>'closed') AS order_status "
            "FROM complaints c LEFT JOIN assets a ON a.id=c.asset_id " + ("WHERE c.user_id=? " if mine else "") + "ORDER BY c.id DESC",
            (g.user["id"],) if mine else ()).fetchall()
        pol = policy.get_sqlite_policy(con())
        labels = {None: "Received", "queued": "Received", "assigned": "Team assigned", "review": "Work done, being checked"}
        out = []
        for r in rows:
            item = {k: r[k] for k in ("id", "asset_id", "asset_name", "text", "created_on", "lat", "lng", "ai_category", "ai_urgency")}
            item["place"] = r["resolved_place"] or (f"{r['lat']:.5f}, {r['lng']:.5f}" if r["lat"] is not None and r["lng"] is not None else "")
            item["reported_address"] = r["reported_address"]
            item["issue_category"] = r["issue_category"]
            item["match_review_required"] = bool(r["asset_id"] is None)
            crit_eval = risk.score_complaint(
                dict(r),
                {"type": r["asset_type"], "criticality": r["asset_criticality"], "exposed": r["asset_exposed"]} if r["asset_id"] else {},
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

    @app.get("/api/orders/<order_id>")
    @need("technician", *STAFF)
    def order_detail(order_id):
        if is_mongo():
            return jsonify(get_workflow_service().get_work_order_detail(order_id=order_id, actor=g.user))
        return jsonify(service.get_work_order_detail(con(), _sqlite_order_id(order_id), g.user))

    @app.post("/api/orders/<order_id>/progress")
    @need("technician", *STAFF)
    def order_progress(order_id):
        if is_mongo():
            return jsonify(
                get_workflow_service().record_work_order_progress(
                    order_id=order_id,
                    note=text("note"),
                    actor=g.user,
                )
            )
        return jsonify(service.record_work_order_progress(con(), _sqlite_order_id(order_id), text("note"), g.user))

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

    @app.get("/api/agent/history")
    @need()
    def get_agent_history():
        if is_mongo():
            return jsonify(get_workflow_service().list_chat_history(actor=g.user, limit=50))
        import json as _json
        rows = con().execute(
            "SELECT role, text, actions_json, created_at FROM chat_history WHERE user_id=? ORDER BY id ASC LIMIT 50",
            (g.user["id"],),
        ).fetchall()
        out = []
        for r in rows:
            try:
                acts = _json.loads(r["actions_json"]) if r["actions_json"] else []
            except ValueError:
                acts = []
            out.append({"role": r["role"], "text": r["text"], "actions": acts, "time": r["created_at"]})
        return jsonify(out)

    @app.delete("/api/agent/history")
    @need()
    def delete_agent_history():
        if is_mongo():
            cleared = get_workflow_service().clear_chat_history(actor=g.user)
            return jsonify(ok=True, cleared=cleared)
        cur = con().execute("DELETE FROM chat_history WHERE user_id=?", (g.user["id"],))
        return jsonify(ok=True, cleared=cur.rowcount)

    @app.post("/api/agent/chat")
    @need()
    def agent_chat():
        import json
        from datetime import datetime, timezone

        raw_action = body().get("action")
        if isinstance(raw_action, str):
            try:
                raw_action = json.loads(raw_action)
            except ValueError:
                raw_action = None

        def _save_sqlite_turn(turn_role, txt, acts=None):
            now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
            con().execute(
                "INSERT INTO chat_history(user_id, role, text, actions_json, created_at) VALUES(?,?,?,?,?)",
                (g.user["id"], turn_role, str(txt or "")[:1500], json.dumps(list(acts or [])), now_s),
            )

        if is_mongo():
            wf = get_workflow_service()
            payload_body = body()
            reject_spoofed_keys(payload_body, allow_team=False)
            if isinstance(raw_action, dict) and raw_action.get("tool"):
                tool_name = str(raw_action["tool"])
                res = wf.run_structured_chat_action(
                    tool=tool_name,
                    args=raw_action.get("args") if isinstance(raw_action.get("args"), dict) else {},
                    actor=g.user,
                    photo_upload=request.files.get("photo"),
                    raw_lat=payload_body.get("lat"),
                    raw_lng=payload_body.get("lng"),
                )
                if tool_name == "submit_complaint":
                    cmp_id = (res.get("result") or {}).get("canonical_complaint_id")
                    if cmp_id:
                        _run_mongo_triage(cmp_id, dict(g.user))
                wf.append_chat_turn(actor=g.user, turn_role="user", text=f"Action: {tool_name}")
                wf.append_chat_turn(actor=g.user, turn_role="ai", text=res.get("reply", ""), actions=res.get("actions"))
                return jsonify(**res)
            question = text("message", limit=1000)
            raw_hist = payload_body.get("history")
            if isinstance(raw_hist, str):
                try:
                    raw_hist = json.loads(raw_hist)
                except ValueError:
                    raw_hist = []
            history = raw_hist if isinstance(raw_hist, list) else []
            if not history:
                history = wf.list_chat_history(actor=g.user, limit=12)
            cfg = current_settings()
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                res = get_agent_coordinator().chat_for_user(
                    actor=g.user,
                    question=question,
                    history=history,
                    photo_upload=request.files.get("photo"),
                    raw_lat=payload_body.get("lat"),
                    raw_lng=payload_body.get("lng"),
                )
            wf.append_chat_turn(actor=g.user, turn_role="user", text=question)
            wf.append_chat_turn(actor=g.user, turn_role="ai", text=res.get("reply", ""), actions=res.get("actions"))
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
            _save_sqlite_turn("user", f"Action: {raw_action['tool']}")
            _save_sqlite_turn("ai", summary, ctx["actions"])
            return jsonify(reply=summary, actions=ctx["actions"], result=out)

        question = text("message", limit=1000)
        raw_hist = body().get("history")
        if isinstance(raw_hist, str):
            try:
                raw_hist = json.loads(raw_hist)
            except ValueError:
                raw_hist = []
        history = raw_hist if isinstance(raw_hist, list) else []
        if not history:
            rows = con().execute(
                "SELECT role, text FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT 12",
                (g.user["id"],),
            ).fetchall()
            history = [{"role": r["role"], "text": r["text"]} for r in reversed(rows)]
        cfg = current_settings()
        try:
            with agent.with_ai_runtime(model=cfg.get("ai_model"), sim_mode=cfg.get("ai_sim_mode")):
                res = agent.chat_for_user(con(), g.user, question, history, photo=photo_name, lat=lat, lng=lng)
            _save_sqlite_turn("user", question)
            _save_sqlite_turn("ai", res.get("reply", ""), res.get("actions"))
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
        q = request.args.get("q") or None
        role_f = request.args.get("role") or None
        status_f = request.args.get("status") or None
        if is_mongo():
            return jsonify(get_user_repo().list_users(q=q, role=role_f, status=status_f))
        rows = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users ORDER BY role,username"
        ).fetchall()
        out = []
        for r in rows:
            dto = _sqlite_user_dto(r)
            dto["status"] = "active" if dto["is_active"] else "disabled"
            if q:
                needle = q.strip().lower()
                if not any(needle in str(dto.get(k) or "").lower() for k in ("username", "name", "email", "phone")):
                    continue
            if role_f and dto["role"] != role_f.strip().lower():
                continue
            if status_f and dto["status"] != status_f.strip().lower():
                continue
            out.append(dto)
        return jsonify(out)

    @app.post("/api/users")
    @need(*ADMINS)
    def add_user():
        role, team = text("role").lower(), text("team", required=False) or None
        if role not in ("public", "employee", "technician", "admin", "super_admin"):
            raise service.Refused("Choose a role.")
        if role == "super_admin" and g.user["role"] != "super_admin":
            abort(403)
        if not is_mongo() and role == "technician" and not con().execute("SELECT 1 FROM teams WHERE name=?", (team,)).fetchone():
            raise service.Refused("Choose a team for the technician.")
        created, temp_pw = create_user(role, team if role == "technician" else None, require_explicit_password=False)
        res_payload = {"id": created["id"], "user": created}
        if temp_pw is not None:
            res_payload["temporary_password"] = temp_pw
        return jsonify(res_payload), 201

    @app.patch("/api/users/<user_id>")
    @need(*ADMINS)
    def patch_user(user_id):
        payload = body()
        if is_mongo():
            updated = get_user_repo().update_user(user_id, payload, actor=g.user)
            return jsonify(user=updated)
        try:
            uid_int = int(user_id)
        except (TypeError, ValueError):
            abort(404)
        row = con().execute("SELECT * FROM users WHERE id=?", (uid_int,)).fetchone()
        if not row:
            abort(404)
        if row["role"] == "super_admin" and g.user["role"] != "super_admin":
            abort(403)
        name = text("name", limit=60) if "name" in payload else row["name"]
        email = validate_email_value(payload["email"]) if ("email" in payload and str(payload.get("email") or "").strip()) else (None if "email" in payload else row["email"])
        if email and con().execute("SELECT 1 FROM users WHERE LOWER(email)=? AND id<>?", (email, uid_int)).fetchone():
            raise service.Refused("Another account already uses this email address.")
        phone = validate_phone_value(payload["phone"]) if ("phone" in payload and str(payload.get("phone") or "").strip()) else (None if "phone" in payload else row["phone"])
        new_role = str(payload.get("role") or row["role"]).strip().lower()
        if new_role not in ("public", "employee", "technician", "admin", "super_admin"):
            raise service.Refused("Choose a valid role.")
        if new_role == "super_admin" and g.user["role"] != "super_admin":
            abort(403)
        if uid_int == g.user["id"] and new_role != row["role"]:
            raise service.Refused("You cannot change your own role.")
        new_team = payload.get("team", row["team"]) if new_role == "technician" else None
        if new_role == "technician" and (not new_team or not con().execute("SELECT 1 FROM teams WHERE name=?", (new_team,)).fetchone()):
            raise service.Refused("Choose a valid team for the technician.")
        if "is_active" in payload:
            is_act = 1 if bool(payload["is_active"]) else 0
        elif "status" in payload:
            st_tok = str(payload["status"] or "").strip().lower()
            if st_tok not in ("active", "disabled"):
                raise service.Refused("status must be active or disabled.")
            is_act = 1 if st_tok == "active" else 0
        else:
            is_act = int(row["is_active"])
        if uid_int == g.user["id"] and not is_act:
            raise service.Refused("You cannot deactivate your own account.")
        if row["role"] == "super_admin" and not is_act:
            raise service.Refused("Super Admin accounts cannot be deactivated here.")
        new_sv = int(row["session_version"] or 0) + (1 if not is_act and row["is_active"] else 0)
        con().execute(
            "UPDATE users SET name=?, email=?, phone=?, role=?, team=?, is_active=?, session_version=? WHERE id=?",
            (name, email, phone, new_role, new_team, is_act, new_sv, uid_int),
        )
        service.audit_setting(con(), g.user["username"], f"Updated user account {row['username']}")
        updated_row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users WHERE id=?",
            (uid_int,),
        ).fetchone()
        dto = _sqlite_user_dto(updated_row)
        dto["status"] = "active" if dto["is_active"] else "disabled"
        return jsonify(user=dto)

    @app.post("/api/users/<user_id>/reset-password")
    @need(*ADMINS)
    def reset_user_password_route(user_id):
        if is_mongo():
            dto, temp_pw = get_user_repo().reset_user_password(user_id, actor=g.user)
            return jsonify(user=dto, temporary_password=temp_pw)
        try:
            uid_int = int(user_id)
        except (TypeError, ValueError):
            abort(404)
        row = con().execute("SELECT * FROM users WHERE id=?", (uid_int,)).fetchone()
        if not row:
            abort(404)
        if uid_int == g.user["id"]:
            raise service.Refused("Use Change Password to update your own password.")
        if row["role"] == "super_admin" and g.user["role"] != "super_admin":
            abort(403)
        temp_pw = generate_temp_password()
        new_sv = int(row["session_version"] or 0) + 1
        con().execute(
            "UPDATE users SET password_hash=?, must_change_password=1, session_version=? WHERE id=?",
            (generate_password_hash(temp_pw), new_sv, uid_int),
        )
        service.audit_setting(con(), g.user["username"], f"Issued temporary password reset for {row['username']}")
        updated_row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users WHERE id=?",
            (uid_int,),
        ).fetchone()
        dto = _sqlite_user_dto(updated_row)
        dto["status"] = "active" if dto["is_active"] else "disabled"
        return jsonify(user=dto, temporary_password=temp_pw)

    @app.post("/api/account/password")
    @app.post("/api/change-password")
    @need()
    def change_password():
        raw = body()
        cur_pw = str(raw.get("current_password") or "")
        new_pw = str(raw.get("new_password") or "")
        if not cur_pw:
            raise service.Refused("Please enter your current password.")
        validate_password_strength(new_pw)
        if "confirm_password" in raw and str(raw.get("confirm_password") or "") != new_pw:
            raise service.Refused("Passwords do not match.")
        if is_mongo():
            repo = get_user_repo()
            uid = g.user.get("user_id") or g.user.get("id")
            new_sv = repo.change_password(uid, cur_pw, new_pw, actor=g.user)
            session["sv"] = new_sv
            return jsonify(ok=True, user=repo.get_active_session_user(uid, expected_session_version=new_sv))
        row = con().execute(
            "SELECT password_hash, session_version FROM users WHERE id=?",
            (g.user["id"],),
        ).fetchone()
        if not row or not check_password_hash(row["password_hash"], cur_pw):
            raise service.Refused("Current password is incorrect.")
        new_sv = int(row["session_version"] or 0) + 1
        con().execute(
            "UPDATE users SET password_hash=?, must_change_password=0, session_version=? WHERE id=?",
            (generate_password_hash(new_pw), new_sv, g.user["id"]),
        )
        service.audit_setting(con(), g.user["username"], "Changed account password")
        session["sv"] = new_sv
        updated = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,session_version "
            "FROM users WHERE id=?",
            (g.user["id"],),
        ).fetchone()
        return jsonify(ok=True, user=_sqlite_user_dto(updated))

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
            telemetry = _compute_mongo_storage_telemetry(mdb)
            storage = {
                "backend": "mongodb",
                "db_file": os.environ.get("MONGO_DB_NAME", mongo.DEFAULT_DB_NAME),
                "db_size_kb": telemetry["db_size_kb"],
                "uploads_count": telemetry["uploads_count"],
                "uploads_kb": telemetry["uploads_kb"],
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

            def _tx_teams(tx_sess):
                kw = {"session": tx_sess} if tx_sess is not None else {}
                if pol_doc is not None:
                    mdb["risk_policies"].update_one(
                        {"policy_id": "POLICY-DEFAULT"},
                        {"$set": {"legacy_teams": updated_teams, "updated_at": datetime.now(timezone.utc)}},
                        **kw,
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
                    }, **kw)
                WorkOrderRepo(mdb, CounterRepo(mdb)).ensure_capacity_counter_synced(name, session=tx_sess)
                append_mongo_audit(reason, target_type="system", target_id=name, session=tx_sess)

            _run_mongo_tx(_tx_teams)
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
                    writer.writerow([
                        sanitize_csv_cell(v)
                        for v in (
                            r.get("id"),
                            r.get("asset_id"),
                            r.get("asset_name"),
                            r.get("place"),
                            r.get("text"),
                            r.get("created_on"),
                            r.get("status"),
                            r.get("ai_category") or "",
                            r.get("ai_urgency") or "",
                        )
                    ])
            else:
                rows = con().execute(
                    "SELECT c.id, c.asset_id, COALESCE(a.name, c.issue_category, 'Unlisted Infrastructure Issue') AS asset_name, "
                    "COALESCE(c.reported_address, a.place, '') AS place, c.text, c.created_on, "
                    "CASE WHEN c.resolved_on IS NOT NULL THEN 'Resolved' ELSE 'Open' END AS status, c.ai_category, c.ai_urgency "
                    "FROM complaints c LEFT JOIN assets a ON a.id=c.asset_id ORDER BY c.id DESC"
                ).fetchall()
                for r in rows:
                    writer.writerow([
                        sanitize_csv_cell(v)
                        for v in (
                            r["id"],
                            r["asset_id"],
                            r["asset_name"],
                            r["place"],
                            r["text"],
                            r["created_on"],
                            r["status"],
                            r["ai_category"] or "",
                            r["ai_urgency"] or "",
                        )
                    ])
        elif kind == "orders":
            writer.writerow(["id", "asset_id", "asset_name", "kind", "status", "team", "due_on", "escalated", "reason", "note"])
            if is_mongo():
                rows = get_workflow_service().list_orders(actor=g.user, include_closed=True)
                for r in rows:
                    writer.writerow([
                        sanitize_csv_cell(v)
                        for v in (
                            r.get("id"),
                            r.get("asset_id"),
                            r.get("asset_name"),
                            r.get("kind"),
                            r.get("status"),
                            r.get("team") or "",
                            r.get("due_on"),
                            r.get("escalated"),
                            r.get("reason") or "",
                            r.get("note") or "",
                        )
                    ])
            else:
                rows = con().execute(
                    "SELECT o.id, o.asset_id, a.name AS asset_name, o.kind, o.status, o.team, o.due_on, o.escalated, o.reason, o.note "
                    "FROM orders o JOIN assets a ON a.id=o.asset_id ORDER BY o.id DESC"
                ).fetchall()
                for r in rows:
                    writer.writerow([
                        sanitize_csv_cell(v)
                        for v in (
                            r["id"],
                            r["asset_id"],
                            r["asset_name"],
                            r["kind"],
                            r["status"],
                            r["team"] or "",
                            r["due_on"],
                            r["escalated"],
                            r["reason"] or "",
                            r["note"] or "",
                        )
                    ])
        else:
            writer.writerow(["at", "who", "what"])
            if is_mongo():
                for d in get_workflow_service().list_agent_logs(limit=500):
                    writer.writerow([sanitize_csv_cell(d.get("at")), "agent", sanitize_csv_cell(d.get("message"))])
            else:
                for r in con().execute("SELECT at, who, what FROM settings_audit ORDER BY id DESC LIMIT 500"):
                    writer.writerow([sanitize_csv_cell(r["at"]), sanitize_csv_cell(r["who"]), sanitize_csv_cell(r["what"])])
                for r in con().execute("SELECT at, message FROM agent_log ORDER BY id DESC LIMIT 500"):
                    writer.writerow([sanitize_csv_cell(r["at"]), "agent", sanitize_csv_cell(r["message"])])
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
    def _load_static_manifest():
        manifest_path = ROOT / "static" / "manifest.json"
        if not manifest_path.is_file():
            return {}
        try:
            raw = _json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out = {}
        for key in ("app.css", "style.css", "app.js"):
            val = raw.get(key)
            if isinstance(val, str) and val.startswith("/static/dist/") and (ROOT / val.lstrip("/")).is_file():
                out[key] = val
        return out

    @app.get("/")
    def index():
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        manifest = _load_static_manifest()
        for logical, hashed in manifest.items():
            html = html.replace(f"/static/{logical}", hashed)
        return Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/static/<path:name>")
    def static_files(name):
        res = send_from_directory(ROOT / "static", name)
        if _HASHED_STATIC_RE.match(name):
            res.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif name == "index.html":
            res.headers["Cache-Control"] = "no-store"
        else:
            res.headers["Cache-Control"] = "no-cache"
        return res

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
