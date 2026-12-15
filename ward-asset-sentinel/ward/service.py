"""Workflow on top of the database. Every state change goes through here."""
from datetime import date, datetime, timedelta

from . import risk


class Refused(Exception):
    """A request that breaks a workflow rule. The message is shown to the user."""


def today():
    return date.today()


def log(con, message):
    con.execute("INSERT INTO agent_log(at, message) VALUES(?,?)", (datetime.now().isoformat(timespec="seconds"), message))


def audit(con, who, what):
    con.execute("INSERT INTO audit_log(at, who, what) VALUES(?,?,?)",
                (datetime.now().strftime("%Y-%m-%d %H:%M"), who, what))


def audit_entries(con, limit=100):
    return [dict(r) for r in con.execute("SELECT at, who, what FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))]


def active_policy(con):
    row = con.execute("SELECT version, threshold, changed_by, changed_at, note FROM risk_policies ORDER BY version DESC LIMIT 1").fetchone()
    if row:
        return dict(row)
    return {"version": 1, "threshold": 7, "changed_by": "Super Admin", "changed_at": today().isoformat(), "note": "Initial policy"}


def policy_history(con):
    return [dict(r) for r in con.execute("SELECT version, threshold, changed_by, changed_at, note FROM risk_policies ORDER BY version DESC")]


def update_policy(con, threshold, user, note=""):
    if not 1 <= int(threshold) <= 10:
        raise Refused("Enter a whole number from 1 to 10.")
    cur = active_policy(con)
    if int(threshold) == cur["threshold"]:
        raise Refused("The threshold is unchanged, so no new version was created.")
    new_ver = cur["version"] + 1
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    who = user["name"]
    con.execute("INSERT INTO risk_policies(version, threshold, changed_by, changed_at, note) VALUES(?,?,?,?,?)",
                (new_ver, int(threshold), who, now, str(note or "")[:200]))
    audit(con, who, f"Changed critical threshold {cur['threshold']} to {int(threshold)}, created policy v{new_ver}")
    return active_policy(con)


SETTING_KEYS = {
    "ai_sim_mode", "ai_model", "ai_auto_triage", "ai_photo_check",
    "ward_label", "map_lat", "map_lng", "map_zoom", "map_theme",
}
VALID_SKILLS = sorted({v[2] for v in risk.TYPES.values()})


def get_settings(con):
    return {r[0]: r[1] for r in con.execute("SELECT key, value FROM app_settings")}


def save_settings(con, updates, user):
    clean = {}
    for k, v in updates.items():
        if k not in SETTING_KEYS:
            continue
        val = str(v).strip()
        if k == "ai_sim_mode" and val not in ("ok", "429", "503"):
            raise Refused("Invalid AI simulation mode.")
        if k == "ai_model" and val not in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3-flash-preview"):
            raise Refused("Choose a supported Gemini model.")
        if k in ("ai_auto_triage", "ai_photo_check"):
            val = "1" if str(v).lower() in ("1", "true", "yes", "on") else "0"
        if k == "map_theme" and val not in ("dark", "standard"):
            raise Refused("Choose dark or standard map theme.")
        if k == "map_lat":
            try:
                f = float(val)
                if not -90 <= f <= 90:
                    raise ValueError
            except ValueError:
                raise Refused("Latitude must be between -90 and 90.")
        if k == "map_lng":
            try:
                f = float(val)
                if not -180 <= f <= 180:
                    raise ValueError
            except ValueError:
                raise Refused("Longitude must be between -180 and 180.")
        if k == "map_zoom":
            try:
                z = int(val)
                if not 3 <= z <= 19:
                    raise ValueError
            except ValueError:
                raise Refused("Zoom must be between 3 and 19.")
        if k == "ward_label":
            if not val:
                raise Refused("Ward label cannot be empty.")
            val = val[:80]
        con.execute("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, val))
        clean[k] = val
    if clean:
        audit(con, user["name"], f"Updated system settings: {', '.join(sorted(clean))}")
    return get_settings(con)


def update_team_capacity(con, name, capacity, user):
    cap = int(capacity)
    if not 1 <= cap <= 50:
        raise Refused("Team capacity must be between 1 and 50.")
    row = con.execute("SELECT capacity FROM teams WHERE name=?", (name,)).fetchone()
    if not row:
        raise Refused("That team does not exist.")
    con.execute("UPDATE teams SET capacity=? WHERE name=?", (cap, name))
    audit(con, user["name"], f"Updated {name} capacity from {row[0]} to {cap}")
    dispatch(con)


def create_team(con, name, skill, capacity, user):
    tname = str(name or "").strip()[:50]
    if not tname:
        raise Refused("Enter a team name.")
    if skill not in VALID_SKILLS:
        raise Refused("Choose a valid team skill.")
    cap = int(capacity)
    if not 1 <= cap <= 50:
        raise Refused("Team capacity must be between 1 and 50.")
    if con.execute("SELECT 1 FROM teams WHERE name=?", (tname,)).fetchone():
        raise Refused("A team with that name already exists.")
    con.execute("INSERT INTO teams(name,skill,capacity) VALUES(?,?,?)", (tname, skill, cap))
    audit(con, user["name"], f"Created maintenance team {tname} ({skill}, capacity {cap})")
    dispatch(con)


def event(con, asset_id, kind, text, actor="System", on=None):
    con.execute("INSERT INTO events(asset_id,on_date,kind,text,actor) VALUES(?,?,?,?,?)",
                (asset_id, (on or today()).isoformat(), kind, text, actor))


def get_asset(con, asset_id):
    row = con.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
    if not row:
        raise Refused("That asset does not exist.")
    return dict(row)


def get_order(con, order_id):
    row = con.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not row:
        raise Refused("That work order does not exist.")
    return dict(row)


def open_order(con, asset_id):
    row = con.execute("SELECT * FROM orders WHERE asset_id=? AND status<>'closed'", (asset_id,)).fetchone()
    return dict(row) if row else None


def _complaint_dates(con, asset_id):
    return [date.fromisoformat(r[0]) for r in con.execute(
        "SELECT created_on FROM complaints WHERE asset_id=? AND resolved_on IS NULL", (asset_id,))]


def assess(con, asset):
    since = asset["replaced_on"] or "0000"
    failures = [date.fromisoformat(r[0]) for r in con.execute(
        "SELECT on_date FROM events WHERE asset_id=? AND kind='failure' AND on_date>?", (asset["id"], since))]
    return risk.score(asset, failures, _complaint_dates(con, asset["id"]), today())


def to_geo(map_x, map_y):
    """Maps schematic ward coordinates (0..800, 0..480) to geographic coordinates for Google Maps."""
    lat = round(12.9820 - (float(map_y) / 480.0) * 0.0220, 6)
    lng = round(77.5800 + (float(map_x) / 800.0) * 0.0320, 6)
    return lat, lng


def describe(con, asset):
    r = assess(con, asset)
    p = risk.plan(asset, r, _complaint_dates(con, asset["id"]), today())
    lat, lng = to_geo(asset["map_x"], asset["map_y"])
    pol = active_policy(con)
    crit_c = con.execute(
        "SELECT COUNT(*) FROM complaints WHERE asset_id=? AND resolved_on IS NULL AND severity>=?",
        (asset["id"], pol["threshold"]),
    ).fetchone()[0]
    return {**asset, "lat": lat, "lng": lng, "risk": r, "next_inspection": risk.due_date(asset).isoformat(),
            "policy": {"version": pol["version"], "threshold": pol["threshold"]},
            "critical_complaints": crit_c,
            "recommendation": {"kind": p[0], "reason": p[2]} if p else None, "order": open_order(con, asset["id"])}


def all_assets(con):
    items = [describe(con, dict(r)) for r in con.execute("SELECT * FROM assets")]
    return sorted(items, key=lambda a: -a["risk"]["score"])


def upsert_order(con, asset_id, kind, days, reason, source="rules"):
    """Keeps one open order per asset. Severity and deadline can only get stricter."""
    asset = get_asset(con, asset_id)
    if kind not in risk.KINDS:
        raise Refused("Unknown task kind.")
    if assess(con, asset)["recurring"]:
        kind, days = risk.KINDS[3], min(days, 3)
    due = (today() + timedelta(days=max(1, min(30, days)))).isoformat()
    existing = open_order(con, asset_id)
    if not existing:
        cur = con.execute("INSERT INTO orders(asset_id,kind,reason,source,due_on,status,created_on) VALUES(?,?,?,?,?,'queued',?)",
                          (asset_id, kind, reason, source, due, today().isoformat()))
        event(con, asset_id, "note", f"WO-{cur.lastrowid} raised: {kind}", "AI agent" if source == "ai" else "System")
        log(con, f"WO-{cur.lastrowid}: {kind.lower()} for {asset_id} ({source}).")
        return cur.lastrowid
    if existing["status"] == "review":
        return existing["id"]
    upgraded = risk.KINDS.index(kind) > risk.KINDS.index(existing["kind"])
    if upgraded or source == "ai":
        new_kind = kind if upgraded else existing["kind"]
        con.execute("UPDATE orders SET kind=?, reason=?, source=?, due_on=? WHERE id=?",
                    (new_kind, reason, source, min(due, existing["due_on"]), existing["id"]))
        log(con, f"WO-{existing['id']}: updated to {new_kind.lower()} ({source}).")
    return existing["id"]


def evaluate(con, asset_id):
    asset = get_asset(con, asset_id)
    p = risk.plan(asset, assess(con, asset), _complaint_dates(con, asset_id), today())
    return upsert_order(con, asset_id, *p) if p else None


def team_load(con):
    return [dict(r) for r in con.execute(
        "SELECT t.name,t.skill,t.capacity,COUNT(o.id) AS load FROM teams t "
        "LEFT JOIN orders o ON o.team=t.name AND o.status='assigned' GROUP BY t.name ORDER BY t.name")]


def assign(con, order_id, team):
    order = get_order(con, order_id)
    if order["status"] not in ("queued", "assigned"):
        raise Refused("Only queued or assigned work can be given to a team.")
    skill = risk.TYPES[get_asset(con, order["asset_id"])["type"]][2]
    match = next((t for t in team_load(con) if t["name"] == team), None)
    if not match or match["skill"] != skill:
        raise Refused(f"This job needs a {skill} team.")
    if order["team"] != team and match["load"] >= match["capacity"]:
        raise Refused(f"{team} has no free capacity.")
    con.execute("UPDATE orders SET team=?, status='assigned' WHERE id=?", (team, order_id))
    event(con, order["asset_id"], "note", f"WO-{order_id} assigned to {team}")
    log(con, f"WO-{order_id}: assigned to {team}.")


def dispatch(con):
    queued = [dict(r) for r in con.execute("SELECT * FROM orders WHERE status='queued'")]
    queued.sort(key=lambda o: (-o["escalated"], -assess(con, get_asset(con, o["asset_id"]))["score"]))
    for order in queued:
        skill = risk.TYPES[get_asset(con, order["asset_id"])["type"]][2]
        free = [t for t in team_load(con) if t["skill"] == skill and t["load"] < t["capacity"]]
        if free:
            assign(con, order["id"], min(free, key=lambda t: t["load"])["name"])


def cycle(con):
    before = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    for asset in all_assets(con):
        evaluate(con, asset["id"])
    dispatch(con)
    return con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] - before


def add_complaint(con, asset_id, user, text, photo=None, lat=None, lng=None, severity=5):
    get_asset(con, asset_id)
    sev = max(1, min(10, int(severity)))
    cur = con.execute("INSERT INTO complaints(asset_id,user_id,text,photo,lat,lng,created_on,severity) VALUES(?,?,?,?,?,?,?,?)",
                      (asset_id, user["id"], text, photo, lat, lng, today().isoformat(), sev))
    event(con, asset_id, "complaint", f"Complaint C-{cur.lastrowid}: {text}", user["name"])
    evaluate(con, asset_id)
    dispatch(con)
    return cur.lastrowid


def report_failure(con, asset_id, text, user):
    asset = get_asset(con, asset_id)
    event(con, asset_id, "failure", text, user["name"])
    con.execute("UPDATE assets SET condition=? WHERE id=?", (min(asset["condition"], 2), asset_id))
    evaluate(con, asset_id)
    dispatch(con)


def record_inspection(con, asset_id, condition, findings, user):
    get_asset(con, asset_id)
    con.execute("UPDATE assets SET condition=?, last_inspected=? WHERE id=?", (condition, today().isoformat(), asset_id))
    event(con, asset_id, "inspection", f"Condition {condition} of 5. {findings}".strip(), user["name"])
    order = open_order(con, asset_id)
    if order and order["kind"] == risk.KINDS[0] and condition >= 3:
        con.execute("UPDATE orders SET status='review', note=? WHERE id=?", (f"Inspection recorded: {findings}", order["id"]))
    else:
        evaluate(con, asset_id)
    dispatch(con)


def submit_work(con, order_id, note, photo, user):
    order = get_order(con, order_id)
    if order["status"] != "assigned" or order["team"] != user["team"]:
        raise Refused("This job is not assigned to your team.")
    if not photo:
        raise Refused("Attach a photo of the finished work.")
    con.execute("UPDATE orders SET status='review', note=?, photo=?, ai_check=NULL WHERE id=?", (note, photo, order_id))
    event(con, order["asset_id"], "note", f"WO-{order_id} work reported done. {note}".strip(), user["name"])


def verify(con, order_id, approved, replaced, comment, user):
    order = get_order(con, order_id)
    if order["status"] != "review":
        raise Refused("This job is not waiting for verification.")
    asset_id = order["asset_id"]
    if not approved:
        due = (today() + timedelta(days=2)).isoformat()
        con.execute("UPDATE orders SET status=?, due_on=?, photo=NULL, ai_check=NULL WHERE id=?",
                    ("assigned" if order["team"] else "queued", due, order_id))
        event(con, asset_id, "note", f"WO-{order_id} rejected and reopened. {comment}".strip(), user["name"])
        dispatch(con)
        return
    now = today().isoformat()
    con.execute("UPDATE orders SET status='closed', closed_on=? WHERE id=?", (now, order_id))
    con.execute("UPDATE complaints SET resolved_on=? WHERE asset_id=? AND resolved_on IS NULL", (now, asset_id))
    if replaced:
        con.execute("UPDATE assets SET installed_on=?, replaced_on=?, condition=5, last_inspected=? WHERE id=?", (now, now, now, asset_id))
    elif order["kind"] != risk.KINDS[0]:
        con.execute("UPDATE assets SET condition=MAX(condition,4), last_inspected=? WHERE id=?", (now, asset_id))
    kind = "inspection" if order["kind"] == risk.KINDS[0] else "maintenance"
    event(con, asset_id, kind, f"WO-{order_id} verified and closed{' (asset replaced)' if replaced else ''}. {comment}".strip(), user["name"])
    dispatch(con)
