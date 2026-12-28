"""Workflow on top of the database. Every state change goes through here."""
from datetime import date, datetime, timedelta

from . import risk


class Refused(Exception):
    """A request that breaks a workflow rule. The message is shown to the user."""


def today():
    return date.today()


def log(con, message):
    con.execute("INSERT INTO agent_log(at, message) VALUES(?,?)", (datetime.now().isoformat(timespec="seconds"), message))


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
    return [
        dict(r)
        for r in con.execute(
            "SELECT id, asset_id, created_on, resolved_on, ai_category, ai_urgency "
            "FROM complaints WHERE asset_id=? AND resolved_on IS NULL",
            (asset_id,),
        )
    ]


def assess(con, asset):
    from . import policy

    since = asset["replaced_on"] or "0000"
    failures = [date.fromisoformat(r[0]) for r in con.execute(
        "SELECT on_date FROM events WHERE asset_id=? AND kind='failure' AND on_date>?", (asset["id"], since))]
    pol = policy.get_sqlite_policy(con)
    return risk.score(
        asset,
        failures,
        _complaint_dates(con, asset["id"]),
        today(),
        complaint_criticality_threshold=pol["complaint_criticality_threshold"],
        policy_version=pol["version"],
    )


def to_geo(map_x, map_y):
    """Maps schematic ward coordinates (0..800, 0..480) to geographic coordinates for Google Maps."""
    lat = round(12.9820 - (float(map_y) / 480.0) * 0.0220, 6)
    lng = round(77.5800 + (float(map_x) / 800.0) * 0.0320, 6)
    return lat, lng


def describe(con, asset):
    r = assess(con, asset)
    p = risk.plan(asset, r, _complaint_dates(con, asset["id"]), today())
    lat, lng = to_geo(asset["map_x"], asset["map_y"])
    return {**asset, "lat": lat, "lng": lng, "risk": r, "next_inspection": risk.due_date(asset).isoformat(),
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


def add_complaint(
    con,
    asset_id,
    user,
    text,
    photo=None,
    lat=None,
    lng=None,
    *,
    reported_address=None,
    issue_category=None,
):
    clean_aid = str(asset_id or "").strip() or None
    clean_addr = str(reported_address or "").strip()[:240] or None
    clean_cat = str(issue_category or "").strip()[:60] or None
    if clean_aid:
        get_asset(con, clean_aid)
    elif lat is None or lng is None:
        raise Refused("Please select a registered asset or pin a valid GPS location.")
    cur = con.execute(
        "INSERT INTO complaints(asset_id,user_id,text,photo,lat,lng,created_on,reported_address,issue_category) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (clean_aid, user["id"], text, photo, lat, lng, today().isoformat(), clean_addr, clean_cat),
    )
    if clean_aid:
        event(con, clean_aid, "complaint", f"Complaint C-{cur.lastrowid}: {text}", user["name"])
        evaluate(con, clean_aid)
        dispatch(con)
    else:
        loc_desc = clean_addr or f"{float(lat):.5f}, {float(lng):.5f}"
        log(con, f"Unmatched location complaint C-{cur.lastrowid} ({clean_cat or 'General'}) at {loc_desc}.")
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
        prior_info = f" [prior note: {order['note'] or '-'}, prior photo: {order['photo'] or 'none'}]"
        con.execute("UPDATE orders SET status=?, due_on=?, photo=NULL, ai_check=NULL WHERE id=?",
                    ("assigned" if order["team"] else "queued", due, order_id))
        event(con, asset_id, "note", f"WO-{order_id} rejected and reopened. {comment}{prior_info}".strip(), user["name"])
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


SETTING_KEYS = {
    "ai_sim_mode", "ai_model", "ai_auto_triage", "ai_photo_check",
    "ward_label", "map_lat", "map_lng", "map_zoom", "map_theme",
}
VALID_SKILLS = sorted({v[2] for v in risk.TYPES.values()})


def default_settings(ai_model="gemini-3.5-flash-lite"):
    return {
        "ai_sim_mode": "ok",
        "ai_model": ai_model,
        "ai_auto_triage": "1",
        "ai_photo_check": "1",
        "ward_label": "WardSense · Smart Ward",
        "map_lat": "12.9716",
        "map_lng": "77.5946",
        "map_zoom": "14",
        "map_theme": "dark",
    }


def validate_settings_updates(updates):
    clean = {}
    for k, v in (updates or {}).items():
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
        clean[k] = val
    return clean


def audit_setting(con, who, what):
    con.execute("INSERT INTO settings_audit(at, who, what) VALUES(?,?,?)",
                (datetime.now().strftime("%Y-%m-%d %H:%M"), who, what))


def get_settings(con):
    merged = default_settings()
    for k, v in con.execute("SELECT key, value FROM app_settings"):
        merged[k] = v
    return merged


def save_settings(con, updates, user):
    clean = validate_settings_updates(updates)
    for k, val in clean.items():
        con.execute("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, val))
    if clean:
        audit_setting(con, user["name"], f"Updated settings: {', '.join(sorted(clean))}")
    return get_settings(con)


def update_team_capacity(con, name, capacity, user):
    try:
        cap = int(capacity)
    except (TypeError, ValueError):
        raise Refused("Team capacity must be a number.")
    if not 1 <= cap <= 50:
        raise Refused("Team capacity must be between 1 and 50.")
    row = con.execute("SELECT capacity FROM teams WHERE name=?", (name,)).fetchone()
    if not row:
        raise Refused("That team does not exist.")
    con.execute("UPDATE teams SET capacity=? WHERE name=?", (cap, name))
    audit_setting(con, user["name"], f"Updated {name} capacity from {row[0]} to {cap}")
    dispatch(con)


def create_team(con, name, skill, capacity, user):
    tname = str(name or "").strip()[:50]
    if not tname:
        raise Refused("Enter a team name.")
    if skill not in VALID_SKILLS:
        raise Refused("Choose a valid team skill.")
    try:
        cap = int(capacity)
    except (TypeError, ValueError):
        raise Refused("Team capacity must be a number.")
    if not 1 <= cap <= 50:
        raise Refused("Team capacity must be between 1 and 50.")
    if con.execute("SELECT 1 FROM teams WHERE name=?", (tname,)).fetchone():
        raise Refused("A team with that name already exists.")
    con.execute("INSERT INTO teams(name,skill,capacity) VALUES(?,?,?)", (tname, skill, cap))
    audit_setting(con, user["name"], f"Created maintenance team {tname} ({skill}, capacity {cap})")
    dispatch(con)


def record_work_order_progress(con, order_id, note, user):
    clean_note = str(note or "").strip()[:500]
    if not clean_note:
        raise Refused("Please provide a progress update note.")
    order = get_order(con, order_id)
    if order["status"] not in ("assigned",):
        raise Refused("Progress updates can only be added while work is assigned.")
    role = str(user.get("role") or "").strip().lower()
    if role == "technician" and order.get("team") != user.get("team"):
        raise Refused("This job is not assigned to your team.")
    con.execute("UPDATE orders SET note=? WHERE id=?", (clean_note, order_id))
    event(con, order["asset_id"], "progress", f"WO-{order_id} progress: {clean_note}", user.get("name") or user.get("username") or "Staff")
    prog_count = con.execute(
        "SELECT COUNT(*) FROM events WHERE asset_id=? AND kind='progress' AND text LIKE ?",
        (order["asset_id"], f"%WO-{order_id}%"),
    ).fetchone()[0]
    return {"ok": True, "order_id": order_id, "status": order["status"], "note": clean_note, "progress_count": int(prog_count)}


def get_work_order_detail(con, order_id, user):
    order = get_order(con, order_id)
    role = str(user.get("role") or "").strip().lower()
    if role == "technician" and order.get("team") != user.get("team"):
        raise Refused("This job is not assigned to your team.")
    if role not in ("technician", "employee", "admin", "super_admin"):
        raise Refused("You do not have access to this work order.")
    asset = get_asset(con, order["asset_id"])
    r = assess(con, asset)
    ev_rows = [
        dict(row)
        for row in con.execute(
            "SELECT on_date, kind, text, actor FROM events WHERE asset_id=? ORDER BY id DESC LIMIT 40",
            (asset["id"],),
        )
    ]
    progress_updates = [
        {
            "at": ev["on_date"],
            "by": ev["actor"],
            "by_name": ev["actor"],
            "by_role": "technician",
            "note": ev["text"].split(": ", 1)[-1] if ": " in ev["text"] else ev["text"],
        }
        for ev in ev_rows
        if ev["kind"] == "progress" and f"WO-{order['id']}" in ev["text"]
    ]
    rejection_history = [
        {"rejected_at": ev["on_date"], "rejected_by": ev["actor"], "comment": ev["text"]}
        for ev in ev_rows
        if f"WO-{order['id']} rejected" in ev["text"]
    ]
    complaints = [
        c["text"]
        for c in con.execute(
            "SELECT text FROM complaints WHERE asset_id=? AND resolved_on IS NULL ORDER BY id DESC",
            (asset["id"],),
        )
    ]
    timeline = [
        {"at": ev["on_date"], "kind": ev["kind"], "actor": ev["actor"], "summary": ev["text"]}
        for ev in ev_rows
    ]
    ver_decision = "approved" if order["status"] == "closed" else ("rejected" if rejection_history else None)
    prog_reversed = list(reversed(progress_updates))
    rej_reversed = list(reversed(rejection_history))
    return {
        "id": order["id"],
        "work_order_id": f"WO-{order['id']}",
        "asset_id": asset["id"],
        "asset_name": asset["name"],
        "asset_type": asset["type"],
        "place": asset["place"],
        "status": order["status"],
        "kind": order["kind"],
        "reason": order["reason"],
        "source": order["source"],
        "priority": r["band"],
        "escalated": bool(order["escalated"]),
        "safety_hazard": False,
        "team": order["team"],
        "assignee_id": None,
        "due_on": order["due_on"],
        "created_on": order["created_on"],
        "closed_on": order["closed_on"],
        "note": order["note"],
        "photo": order["photo"],
        "photo_url": f"/api/photos/{order['photo']}" if order["photo"] else None,
        "ai_check": order["ai_check"],
        "complaints": complaints,
        "linked_complaints": complaints,
        "risk": r,
        "progress_updates": prog_reversed,
        "progress_count": len(prog_reversed),
        "completion_evidence": (
            {"notes": order["note"], "photo": order["photo"]}
            if (order["photo"] or order["status"] in ("review", "closed"))
            else None
        ),
        "verification": {
            "decision": ver_decision,
            "verified_at": order["closed_on"],
        },
        "verification_decision": ver_decision,
        "rejection_history": rej_reversed,
        "rejection_count": len(rej_reversed),
        "timeline": timeline,
        "audit_trail": [ev for ev in timeline if ev.get("kind") in ("progress", "order", "verified", "reopened")],
        "available_teams": team_load(con) if role in ("admin", "super_admin") else [],
    }
