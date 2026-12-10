import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory, session
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.security import check_password_hash, generate_password_hash

from . import agent, db, risk, service

ROOT = Path(__file__).resolve().parent.parent
STAFF = ("employee", "admin")
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\s\-()]{6,18}[0-9]$")


def _validate_email(raw):
    email = str(raw or "").strip().lower()
    if not email or len(email) > 120 or not EMAIL_RE.match(email):
        raise service.Refused("Enter a valid email address.")
    return email


def _validate_phone(raw):
    phone = str(raw or "").strip()
    digits = re.sub(r"\D", "", phone)
    if not phone or not PHONE_RE.match(phone) or not (7 <= len(digits) <= 15):
        raise service.Refused("Enter a valid phone number (7 to 15 digits).")
    return phone[:24]


def _validate_password_strength(pw):
    if not isinstance(pw, str) or len(pw) < 8 or len(pw) > 128:
        raise service.Refused("Password must be between 8 and 128 characters.")
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"[0-9]", pw):
        raise service.Refused("Password must include at least one letter and one number.")


def _generate_temp_password(length=12):
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lower = "abcdefghijkmnopqrstuvwxyz"
    digits = "23456789"
    symbols = "!@#$%&*?"
    chars = (
        [secrets.choice(upper) for _ in range(2)]
        + [secrets.choice(lower) for _ in range(2)]
        + [secrets.choice(digits) for _ in range(2)]
        + [secrets.choice(symbols) for _ in range(2)]
        + [secrets.choice(upper + lower + digits + symbols) for _ in range(max(0, length - 8))]
    )
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _derive_username(con, email):
    local = re.sub(r"[^a-z0-9._-]", "", email.split("@", 1)[0].lower())[:20] or "user"
    candidate = local
    idx = 2
    while con.execute("SELECT 1 FROM users WHERE LOWER(username)=?", (candidate,)).fetchone():
        suffix = f"_{idx}"
        candidate = f"{local[:30 - len(suffix)]}{suffix}"
        idx += 1
    return candidate


def _user_payload(row):
    if not row:
        return None
    d = dict(row)
    return {
        "id": d["id"],
        "username": d["username"],
        "name": d["name"],
        "email": d.get("email") or "",
        "phone": d.get("phone") or "",
        "role": d["role"],
        "team": d["team"],
        "is_active": bool(d.get("is_active", 1)),
        "must_change_password": bool(d.get("must_change_password", 0)),
        "created_at": d.get("created_at") or "",
    }


def create_app(data_dir=None, ai_in_background=True):
    data = Path(data_dir or os.environ.get("DATA_DIR") or ROOT / "data")
    (data / "uploads").mkdir(parents=True, exist_ok=True)
    key_file = data / "secret.key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)

    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=key_file.read_text(), DB=str(data / "ward.db"), UPLOADS=data / "uploads",
                      MAX_CONTENT_LENGTH=6 * 1024 * 1024, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_HTTPONLY=True, PERMANENT_SESSION_LIFETIME=timedelta(days=14),
                      SESSION_COOKIE_SECURE=os.environ.get("HTTPS") == "1")
    db.init(app.config["DB"])
    failed_logins = {}

    def con():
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
            "script-src 'self' 'unsafe-inline' https://maps.googleapis.com https://maps.gstatic.com; "
            "worker-src 'self' blob:; "
            "img-src 'self' blob: data: https://*.googleapis.com https://*.gstatic.com https://*.ggpht.com https://*.googleusercontent.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "connect-src 'self' https://*.googleapis.com https://*.gstatic.com"
        )
        if request.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
        return res

    @app.errorhandler(service.Refused)
    def refused(exc):
        if "con" in g:
            g.con.rollback()
        return jsonify(error=str(exc)), 400

    for code, message in ((401, "Please sign in."), (403, "You do not have access to that."),
                          (404, "Not found."), (413, "The photo is too large (6 MB limit)."), (429, "Too many attempts. Wait a few minutes.")):
        app.register_error_handler(code, lambda e, m=message, c=code: (jsonify(error=m), c))

    def current_user():
        uid = session.get("uid")
        if not uid:
            return None
        row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        if not row or not row["is_active"]:
            session.clear()
            return None
        return _user_payload(row)

    def need(*roles, allow_password_change=False):
        def wrap(fn):
            @wraps(fn)
            def inner(*args, **kwargs):
                g.user = current_user()
                if not g.user:
                    abort(401)
                if not allow_password_change and g.user.get("must_change_password"):
                    return jsonify(error="Password change required before continuing.", code="PASSWORD_CHANGE_REQUIRED"), 403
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
        raw_id = body().get("identifier") if body().get("identifier") is not None else body().get("username")
        identifier = str(raw_id or "").strip().lower()
        if not identifier:
            raise service.Refused("Please enter your email address or username.")
        password = str(body().get("password") or "")
        if not password:
            raise service.Refused("Please enter your password.")
        who = (request.remote_addr, identifier)
        recent = [t for t in failed_logins.get(who, []) if t > time.time() - 300]
        if len(recent) >= 5:
            abort(429)
        row = con().execute(
            "SELECT * FROM users WHERE LOWER(username)=? OR (email IS NOT NULL AND LOWER(email)=?)",
            (identifier, identifier),
        ).fetchone()
        if not row or not check_password_hash(row["password_hash"], password):
            failed_logins[who] = recent + [time.time()]
            return jsonify(error="Invalid email/username or password."), 401
        if not row["is_active"]:
            return jsonify(error="This account is deactivated. Contact an administrator."), 403
        failed_logins.pop(who, None)
        session.clear()
        session["uid"] = row["id"]
        session.permanent = bool(body().get("remember"))
        return jsonify(user=current_user())

    @app.post("/api/register")
    def register():
        data = body()
        requested_role = data.get("role")
        if requested_role is not None and str(requested_role).strip().lower() not in ("", "public", "customer"):
            return jsonify(error="Only customer accounts can be created through public registration."), 403

        name = text("name", limit=60)
        password = str(data.get("password") or "")
        _validate_password_strength(password)
        if "confirm_password" in data and str(data.get("confirm_password") or "") != password:
            raise service.Refused("Passwords do not match.")

        raw_email = str(data.get("email") or "").strip().lower()
        raw_phone = str(data.get("phone") or "").strip()
        raw_username = str(data.get("username") or "").strip().lower()

        if raw_email or not raw_username:
            email = _validate_email(raw_email)
            phone = _validate_phone(raw_phone)
            if con().execute("SELECT 1 FROM users WHERE LOWER(email)=?", (email,)).fetchone():
                raise service.Refused("An account with this email address already exists.")
            username = raw_username[:30] if raw_username else _derive_username(con(), email)
        else:
            email = None
            phone = None
            username = text("username", limit=30).lower()

        if con().execute("SELECT 1 FROM users WHERE LOWER(username)=?", (username,)).fetchone():
            raise service.Refused("That username is already taken.")

        now = datetime.now().isoformat(timespec="seconds")
        uid = con().execute(
            "INSERT INTO users(username,name,password_hash,role,team,email,phone,is_active,must_change_password,created_at) "
            "VALUES(?,?,?,'public',NULL,?,?,1,0,?)",
            (username, name, generate_password_hash(password), email, phone, now),
        ).lastrowid

        row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        if data.get("auto_login", True):
            session.clear()
            session["uid"] = uid
        return jsonify(user=_user_payload(row)), 201

    @app.post("/api/change-password")
    @need(allow_password_change=True)
    def change_password():
        data = body()
        current_pw = str(data.get("current_password") or "")
        new_pw = str(data.get("new_password") or "")
        confirm_pw = str(data.get("confirm_password") or "")
        row = con().execute("SELECT * FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not row or not check_password_hash(row["password_hash"], current_pw):
            raise service.Refused("Current password is incorrect.")
        _validate_password_strength(new_pw)
        if new_pw != confirm_pw:
            raise service.Refused("New passwords do not match.")
        if new_pw == current_pw:
            raise service.Refused("Choose a new password that differs from your current password.")
        con().execute(
            "UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
            (generate_password_hash(new_pw), g.user["id"]),
        )
        return jsonify(ok=True, user=current_user())

    @app.post("/api/logout")
    def logout():
        session.clear()
        res = jsonify(ok=True)
        res.delete_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        return res

    @app.get("/api/me")
    def me():
        return jsonify(user=current_user(), ai=agent.available(), types=list(risk.TYPES),
                       maps_key=os.environ.get("GOOGLE_MAPS_API_KEY", ""))

    # ---------- public ----------
    @app.get("/api/places")
    @need()
    def places():
        return jsonify([dict(r) for r in con().execute("SELECT id,type,name,place FROM assets ORDER BY name")])

    @app.post("/api/complaints")
    @need("public", *STAFF)
    def complain():
        cid = service.add_complaint(con(), text("asset_id"), g.user, text("text"), save_photo(),
                                    coordinate("lat", 90), coordinate("lng", 180))
        if agent.available():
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
            item = {k: r[k] for k in ("id", "asset_id", "asset_name", "place", "text", "created_on", "lat", "lng", "ai_category", "ai_urgency")}
            item.update(status="Resolved" if r["resolved_on"] else labels[r["order_status"]], photo=r["photo"])
            out.append(item)
        return jsonify(out)

    # ---------- staff ----------
    @app.get("/api/assets")
    @need(*STAFF)
    def assets():
        return jsonify(service.all_assets(con()))

    @app.get("/api/assets/<asset_id>")
    @need(*STAFF)
    def asset_detail(asset_id):
        item = service.describe(con(), service.get_asset(con(), asset_id))
        item["history"] = [dict(r) for r in con().execute(
            "SELECT on_date,kind,text,actor FROM events WHERE asset_id=? ORDER BY on_date DESC,id DESC", (asset_id,))]
        return jsonify(item)

    @app.post("/api/assets")
    @need("admin")
    def add_asset():
        kind = text("type")
        if kind not in risk.TYPES:
            raise service.Refused("Choose an asset type.")
        count = con().execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        asset_id, now = f"AS-{count + 1:03d}", service.today().isoformat()
        con().execute("INSERT INTO assets(id,type,name,place,map_x,map_y,installed_on,criticality,exposed,condition,last_inspected) "
                      "VALUES(?,?,?,?,?,?,?,?,?,5,?)",
                      (asset_id, kind, text("name", limit=80), text("place", limit=120), number("map_x", 0, 800), number("map_y", 0, 480),
                       now, number("criticality", 1, 5), 1 if body().get("exposed") else 0, now))
        service.event(con(), asset_id, "note", "Asset registered", g.user["name"])
        return jsonify(id=asset_id), 201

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
    @need("admin")
    def assign(order_id):
        service.assign(con(), order_id, text("team"))
        return jsonify(ok=True)

    @app.post("/api/orders/<int:order_id>/check-photo")
    @need(*STAFF)
    def check_photo(order_id):
        order = service.get_order(con(), order_id)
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

    @app.post("/api/agent/run")
    @need("admin")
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
    @need("admin")
    def agent_log():
        return jsonify([dict(r) for r in con().execute("SELECT at,message FROM agent_log ORDER BY id DESC LIMIT 200")])

    @app.get("/api/users")
    @need("admin")
    def users():
        q = str(request.args.get("q") or "").strip().lower()
        role_filter = str(request.args.get("role") or "").strip().lower()
        status_filter = str(request.args.get("status") or "").strip().lower()
        sql = (
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at "
            "FROM users WHERE 1=1"
        )
        args = []
        if q:
            like = f"%{q}%"
            sql += " AND (LOWER(name) LIKE ? OR LOWER(username) LIKE ? OR LOWER(COALESCE(email,'')) LIKE ? OR LOWER(COALESCE(phone,'')) LIKE ?)"
            args.extend([like, like, like, like])
        if role_filter in ("public", "employee", "technician", "admin"):
            sql += " AND role=?"
            args.append(role_filter)
        if status_filter == "active":
            sql += " AND is_active=1"
        elif status_filter == "inactive":
            sql += " AND is_active=0"
        sql += " ORDER BY role,username"
        return jsonify([_user_payload(r) for r in con().execute(sql, args)])

    @app.post("/api/users")
    @need("admin")
    def add_user():
        data = body()
        role = text("role").lower()
        if role == "admin":
            return jsonify(error="Administrator accounts cannot be created through user management."), 403
        if role not in ("public", "employee", "technician"):
            raise service.Refused("Choose a valid role (employee, technician, or public).")
        name = text("name", limit=60)
        email = _validate_email(data.get("email"))
        phone = _validate_phone(data.get("phone"))
        if con().execute("SELECT 1 FROM users WHERE LOWER(email)=?", (email,)).fetchone():
            raise service.Refused("An account with this email address already exists.")
        raw_username = str(data.get("username") or "").strip().lower()
        username = raw_username[:30] if raw_username else _derive_username(con(), email)
        if con().execute("SELECT 1 FROM users WHERE LOWER(username)=?", (username,)).fetchone():
            raise service.Refused("That username is already taken.")

        team = text("team", required=False) or None
        if role == "technician":
            if not team or not con().execute("SELECT 1 FROM teams WHERE name=?", (team,)).fetchone():
                raise service.Refused("Choose a valid team for the technician.")
        else:
            team = None

        raw_pw = str(data.get("password") or "")
        if raw_pw:
            _validate_password_strength(raw_pw)
            temp_pw = raw_pw
            must_change = 1 if data.get("must_change_password", role in ("employee", "technician")) else 0
        else:
            temp_pw = _generate_temp_password()
            must_change = 1

        now = datetime.now().isoformat(timespec="seconds")
        uid = con().execute(
            "INSERT INTO users(username,name,password_hash,role,team,email,phone,is_active,must_change_password,created_at) "
            "VALUES(?,?,?,?,?,?,?,1,?,?)",
            (username, name, generate_password_hash(temp_pw), role, team, email, phone, must_change, now),
        ).lastrowid
        service.log(con(), f"Admin {g.user['username']} created {role} account {username}.")
        row = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at FROM users WHERE id=?",
            (uid,),
        ).fetchone()
        return jsonify(id=uid, user=_user_payload(row), temporary_password=temp_pw), 201

    @app.patch("/api/users/<int:user_id>")
    @need("admin")
    def update_user(user_id):
        row = con().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            abort(404)
        data = body()
        name = text("name", limit=60) if "name" in data else row["name"]

        if "email" in data:
            raw_email = str(data.get("email") or "").strip().lower()
            if raw_email:
                email = _validate_email(raw_email)
                dup = con().execute("SELECT 1 FROM users WHERE LOWER(email)=? AND id<>?", (email, user_id)).fetchone()
                if dup:
                    raise service.Refused("Another account already uses this email address.")
            else:
                email = None
        else:
            email = row["email"]

        if "phone" in data:
            raw_phone = str(data.get("phone") or "").strip()
            phone = _validate_phone(raw_phone) if raw_phone else None
        else:
            phone = row["phone"]

        new_role = str(data.get("role") or row["role"]).strip().lower()
        if new_role not in ("public", "employee", "technician", "admin"):
            raise service.Refused("Invalid role.")
        if row["role"] == "admin" and new_role != "admin":
            raise service.Refused("Administrator role cannot be changed here.")
        if row["role"] != "admin" and new_role == "admin":
            return jsonify(error="Administrator privileges cannot be assigned through user management."), 403
        if user_id == g.user["id"] and new_role != row["role"]:
            raise service.Refused("You cannot change your own role.")

        new_team = data.get("team", row["team"])
        if new_role == "technician":
            if not new_team or not con().execute("SELECT 1 FROM teams WHERE name=?", (new_team,)).fetchone():
                raise service.Refused("Choose a valid team for the technician.")
        else:
            new_team = None

        is_active = int(bool(data["is_active"])) if "is_active" in data else row["is_active"]
        if user_id == g.user["id"] and not is_active:
            raise service.Refused("You cannot deactivate your own account.")
        if row["role"] == "admin" and not is_active:
            raise service.Refused("Administrator accounts cannot be deactivated.")

        con().execute(
            "UPDATE users SET name=?, email=?, phone=?, role=?, team=?, is_active=? WHERE id=?",
            (name, email, phone, new_role, new_team, is_active, user_id),
        )
        service.log(con(), f"Admin {g.user['username']} updated account {row['username']}.")
        updated = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        return jsonify(user=_user_payload(updated))

    @app.post("/api/users/<int:user_id>/reset-password")
    @need("admin")
    def reset_user_password(user_id):
        row = con().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            abort(404)
        if user_id == g.user["id"]:
            raise service.Refused("Use Change Password to update your own password.")
        if row["role"] == "admin":
            raise service.Refused("Administrator passwords cannot be reset through this endpoint.")
        temp_pw = _generate_temp_password()
        con().execute(
            "UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",
            (generate_password_hash(temp_pw), user_id),
        )
        service.log(con(), f"Admin {g.user['username']} issued a temporary password reset for {row['username']}.")
        updated = con().execute(
            "SELECT id,username,name,email,phone,role,team,is_active,must_change_password,created_at FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        return jsonify(user=_user_payload(updated), temporary_password=temp_pw)

    # ---------- website ----------
    @app.get("/")
    @app.get("/login")
    @app.get("/register")
    def index():
        return send_from_directory(ROOT / "static", "index.html")

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(ROOT / "static", name)

    return app


def start_scheduler(app, every=24 * 3600):
    """Finds overdue inspections and re-scores assets, at startup and then daily."""
    def loop():
        while True:
            c = db.connect(app.config["DB"])
            try:
                service.cycle(c)
                c.commit()
            finally:
                c.close()
            time.sleep(every)
    threading.Thread(target=loop, daemon=True).start()
