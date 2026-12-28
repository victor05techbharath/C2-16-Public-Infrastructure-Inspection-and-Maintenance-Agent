import io
from datetime import date, timedelta
from pathlib import Path

import pytest
from PIL import Image

from seed import seed
from ward import agent, db, risk, service
from ward.app import create_app

H = {"X-Ward": "1"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    app = create_app(tmp_path, ai_in_background=False)
    con = db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    return app


def login(app, username):
    client = app.test_client()
    password = "tech12345" if username in ("electric", "civil", "pump") else f"{username}123"
    assert client.post("/api/login", json={"username": username, "password": password}, headers=H).status_code == 200
    return client


def photo():
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), "green").save(buf, "PNG")
    buf.seek(0)
    return (buf, "proof.png")


def test_risk_score_matches_the_published_weights():
    today = date(2026, 1, 1)
    asset = {"type": "Streetlight", "condition": 1, "criticality": 5, "exposed": 1,
             "installed_on": "2000-01-01", "last_inspected": "2020-01-01"}
    result = risk.score(asset, [today] * 3, [today] * 3, today)
    assert result["score"] == 100 and result["recurring"] and result["band"] == "Critical"
    assert not risk.score(asset, [today - timedelta(days=200)] * 3, [], today)["recurring"]


def test_roles_are_enforced(app):
    assert app.test_client().get("/api/assets").status_code == 401
    citizen = login(app, "citizen")
    assert citizen.get("/api/assets").status_code == 403
    assert citizen.get("/api/users").status_code == 403
    assert login(app, "officer").post("/api/agent/run", json={}, headers=H).status_code == 403
    assert citizen.post("/api/complaints", json={"asset_id": "SL-014", "text": "x"}).status_code == 403  # no CSRF header
    citizen.post("/api/register", json={"username": "second", "name": "Second", "password": "password99"}, headers=H)
    assert citizen.get("/api/complaints").get_json() == []


def test_repeated_wrong_passwords_are_throttled(app):
    client = app.test_client()
    codes = [client.post("/api/login", json={"username": "admin", "password": "no"}, headers=H).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_full_lifecycle(app):
    admin, citizen, tech, officer = (login(app, u) for u in ("admin", "citizen", "electric", "officer"))
    admin.post("/api/agent/run", json={}, headers=H)
    first = citizen.post("/api/complaints", data={"asset_id": "SL-014", "text": "Off again", "photo": photo()}, headers=H)
    assert first.status_code == 201
    mine = [o for o in admin.get("/api/orders").get_json() if o["asset_id"] == "SL-014"]
    assert len(mine) == 1 and mine[0]["kind"] == risk.KINDS[3]  # merged, and recurring
    order = mine[0]["id"]
    assert tech.post(f"/api/orders/{order}/submit", data={"note": "done"}, headers=H).status_code == 400  # no photo
    assert login(app, "civil").post(f"/api/orders/{order}/submit", data={"note": "x", "photo": photo()}, headers=H).status_code == 400
    assert tech.post(f"/api/orders/{order}/submit", data={"note": "New driver", "photo": photo()}, headers=H).status_code == 200
    officer.post(f"/api/orders/{order}/verify", json={"approved": False, "comment": "Still dark"}, headers=H)
    assert tech.post(f"/api/orders/{order}/submit", data={"note": "Replaced", "photo": photo()}, headers=H).status_code == 200
    officer.post(f"/api/orders/{order}/verify", json={"approved": True, "replaced": True}, headers=H)
    asset = officer.get("/api/assets/SL-014").get_json()
    assert asset["order"] is None and asset["risk"]["score"] < 35 and not asset["risk"]["recurring"]
    assert {c["status"] for c in citizen.get("/api/complaints").get_json() if c["asset_id"] == "SL-014"} == {"Resolved"}


def test_bad_photo_is_rejected(app):
    res = login(app, "citizen").post("/api/complaints", headers=H,
                                     data={"asset_id": "SL-014", "text": "x", "photo": (io.BytesIO(b"not an image"), "a.jpg")})
    assert res.status_code == 400


def test_agent_calls_tools_but_cannot_weaken_rules(app, monkeypatch):
    def use(i, name, **args):
        return {"type": "tool_use", "id": str(i), "name": name, "input": args}
    replies = iter([
        {"content": [use(1, "get_asset_history", asset_id="SL-014"),
                     use(2, "create_or_update_work_order", asset_id="SL-014", kind=risk.KINDS[0], days=30, reason="minor"),
                     use(3, "assign_team", order_id=999, team="Nobody")]},
        {"content": [{"type": "text", "text": "Done."}]},
    ])
    monkeypatch.setattr(agent, "call_model", lambda *a, **k: next(replies))
    con = db.connect(app.config["DB"])
    assert agent.run(con, "go") == "Done."
    order = service.open_order(con, "SL-014")
    assert order["kind"] == risk.KINDS[3]  # recurring assets are never downgraded
    assert order["due_on"] <= (date.today() + timedelta(days=3)).isoformat()


def test_ai_failure_does_not_block_a_complaint(app, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    def boom(*a, **k):
        raise RuntimeError("offline")
    monkeypatch.setattr(agent, "call_model", boom)
    res = login(app, "citizen").post("/api/complaints", json={"asset_id": "SL-022", "text": "Dim"}, headers=H)
    assert res.status_code == 201
    log = login(app, "admin").get("/api/log").get_json()
    assert any("AI unavailable" in row["message"] for row in log)


def test_analytics_chat_and_geo_fields(app, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test-map-key")
    me = app.test_client().get("/api/me").get_json()
    assert "maps_key" not in me
    assert "settings" not in me
    assert login(app, "citizen").get("/api/analytics").status_code == 403
    admin = login(app, "admin")
    analytics = admin.get("/api/analytics").get_json()
    assert analytics["assets_total"] == 10 and len(analytics["trend"]) == 6
    assets = admin.get("/api/assets").get_json()
    assert all("lat" in a and "lng" in a for a in assets)
    chat_res = admin.post("/api/agent/chat", json={"message": "Top risks?"}, headers=H)
    assert chat_res.status_code == 200 and "SL-014" in chat_res.get_json()["reply"]
    cit_chat = login(app, "citizen").post("/api/agent/chat", json={"message": "My complaints?"}, headers=H)
    assert cit_chat.status_code == 200 and "complaints" in cit_chat.get_json()["reply"].lower()
    tech_chat = login(app, "electric").post("/api/agent/chat", json={"message": "My jobs?"}, headers=H)
    assert tech_chat.status_code == 200 and "Electrical crew" in tech_chat.get_json()["reply"]


def test_chatbot_actions_and_complaints_for_all_roles(app, monkeypatch):
    def use(i, name, **args):
        return {"type": "tool_use", "id": str(i), "name": name, "input": args}

    # Citizen files a complaint with photo + GPS via multipart /api/agent/chat
    replies = iter([
        {"content": [use(1, "submit_complaint", asset_id="SL-022", text="Lamp flickering")]},
        {"content": [{"type": "text", "text": "Filed your complaint on SL-022."}]},
    ])
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(agent, "call_model", lambda *a, **k: next(replies))
    citizen = login(app, "citizen")
    res = citizen.post(
        "/api/agent/chat",
        data={"message": "Lamp flickering on SL-022", "lat": "12.9716", "lng": "77.5946", "photo": photo()},
        headers=H,
    )
    assert res.status_code == 200
    body = res.get_json()
    assert any("SL-022" in a for a in body["actions"])
    c_list = citizen.get("/api/complaints").get_json()
    assert any(c["asset_id"] == "SL-022" and c["photo"] and c["lat"] == 12.9716 for c in c_list)

    # Role permission enforcement on chat tools
    con = db.connect(app.config["DB"])
    with pytest.raises(service.Refused):
        agent.run_chat_tool(con, {"id": 1, "role": "public", "team": None, "name": "C"}, "assign_team", {"order_id": 1, "team": "Electrical crew"}, {"actions": []})
    # Technician can file complaints via chatbot too
    ctx = {"photo": None, "lat": None, "lng": None, "actions": []}
    out = agent.run_chat_tool(con, {"id": 4, "role": "technician", "team": "Electrical crew", "name": "Tech"}, "submit_complaint", {"asset_id": "SL-014", "text": "Broken pole"}, ctx)
    assert out["asset_id"] == "SL-014" and ctx["actions"]
    con.close()

    # Deterministic wizard action path via /api/agent/chat
    wiz_res = citizen.post(
        "/api/agent/chat",
        data={"action": '{"tool":"submit_complaint","args":{"asset_id":"SL-022","text":"Wizard test"}}', "photo": photo()},
        headers=H,
    )
    assert wiz_res.status_code == 200 and "C-" in wiz_res.get_json()["reply"]
    assert citizen.post("/api/agent/chat", json={"action": {"tool": "record_inspection", "args": {"asset_id": "SL-022", "condition": 5, "findings": "x"}}}, headers=H).status_code == 400
    contents = agent._to_gemini_contents([
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "get_asset_history", "input": {"asset_id": "SL-014"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "{\"ok\":true}"}]},
    ])
    assert contents[1]["parts"][0]["functionCall"]["name"] == "get_asset_history"
    assert contents[2]["parts"][0]["functionResponse"]["name"] == "get_asset_history"


def test_csp_permits_osm_tiles_and_security_headers(app, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "compat-key")
    client = app.test_client()
    home = client.get("/", base_url="https://wardsense.example.test")
    assert home.status_code == 200
    assert home.headers["Cache-Control"] == "no-store"
    assert home.headers["X-Content-Type-Options"] == "nosniff"
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "geolocation=(self)" in home.headers["Permissions-Policy"]
    assert "max-age=31536000" in home.headers["Strict-Transport-Security"]

    csp = home.headers.get("Content-Security-Policy", "")
    assert "script-src 'self';" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "style-src 'self' 'unsafe-inline'" in csp
    assert "https://tile.openstreetmap.org" in csp
    assert "maps.googleapis.com" not in csp
    assert "frame-ancestors 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp
    assert "object-src 'none'" in csp
    assert "report-uri /api/csp-report" in csp
    assert not home.headers.get("Content-Security-Policy-Report-Only")
    assert "camera=(), microphone=(), geolocation=(self)" in home.headers["Permissions-Policy"]
    ref_policy = home.headers.get("Referrer-Policy", "").lower()
    assert "no-referrer" not in ref_policy

    monkeypatch.setenv("CSP_REPORT_ONLY", "1")
    ro_home = client.get("/", base_url="https://wardsense.example.test")
    assert "script-src 'self';" in ro_home.headers.get("Content-Security-Policy-Report-Only", "")

    report_res = client.post(
        "/api/csp-report",
        json={"csp-report": {"violated-directive": "script-src", "blocked-uri": "https://evil.test/x.js?tok=secret"}},
    )
    assert report_res.status_code == 204
    assert app.extensions["csp_violations"][-1]["blocked_uri"] == "https://evil.test/x.js"

    me = client.get("/api/me").get_json()
    assert "maps_key" not in me
    assert "settings" not in me
    assert me["storage_backend"] == "sqlite"
    assert me["photo_check_supported"] is False


def test_hashed_static_manifest_and_cache_control(app):
    client = app.test_client()
    root_dir = Path(__file__).resolve().parent.parent / "static"
    manifest_file = root_dir / "manifest.json"
    html = client.get("/").get_data(as_text=True)

    if manifest_file.is_file():
        import json as _json
        manifest = _json.loads(manifest_file.read_text(encoding="utf-8"))
        for logical in ("app.css", "style.css", "app.js"):
            hashed_url = manifest[logical]
            assert hashed_url.startswith("/static/dist/")
            assert hashed_url in html
            res = client.get(hashed_url)
            assert res.status_code == 200
            assert "immutable" in res.headers.get("Cache-Control", "")
            assert "max-age=31536000" in res.headers.get("Cache-Control", "")

    unhashed = client.get("/static/style.css")
    assert unhashed.status_code == 200
    assert unhashed.headers.get("Cache-Control") == "no-cache"
    assert "stale-while-revalidate" not in unhashed.headers.get("Cache-Control", "")


def test_sqlite_photo_check_preserved_when_ai_key_enabled(app, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    me = app.test_client().get("/api/me").get_json()
    assert me["ai"] is True
    assert me["storage_backend"] == "sqlite"
    assert me["photo_check_supported"] is True

    citizen, officer, tech = (login(app, u) for u in ("citizen", "officer", "electric"))
    assert citizen.post("/api/complaints", json={"asset_id": "SL-014", "text": "Light out"}, headers=H).status_code == 201
    mine = [o for o in officer.get("/api/orders").get_json() if o["asset_id"] == "SL-014"]
    order_id = mine[0]["id"]
    assert tech.post(f"/api/orders/{order_id}/submit", data={"note": "Fixed", "photo": photo()}, headers=H).status_code == 200

    monkeypatch.setattr(agent, "check_photo", lambda con, oid, path: f"Photo verified for WO-{oid}")
    res = officer.post(f"/api/orders/{order_id}/check-photo", json={}, headers=H)
    assert res.status_code == 200
    assert res.get_json()["text"] == f"Photo verified for WO-{order_id}"
    assert citizen.post(f"/api/orders/{order_id}/check-photo", json={}, headers=H).status_code == 403


def test_top5_settings_and_password_sqlite(app, monkeypatch):
    from werkzeug.security import generate_password_hash

    con = db.connect(app.config["DB"])
    con.execute(
        "INSERT INTO users(username,name,password_hash,role,team) VALUES(?,?,?,?,?)",
        ("superadmin", "Super Admin", generate_password_hash("superadmin123"), "super_admin", None),
    )
    con.commit()
    con.close()

    citizen, officer, admin, superadmin = (login(app, u) for u in ("citizen", "officer", "admin", "superadmin"))

    # RBAC: non-admins cannot read/write /api/settings, only super_admin can reset demo
    assert citizen.get("/api/settings").status_code == 403
    assert officer.get("/api/settings").status_code == 403
    assert admin.get("/api/settings").status_code == 200
    assert admin.post("/api/settings/reset-demo", json={}, headers=H).status_code == 403

    # 1. AI & Demo controls + 3. Ward & Map config
    save_res = admin.post("/api/settings", json={
        "ai_model": "gemini-3-flash-preview",
        "ai_sim_mode": "429",
        "ai_auto_triage": "0",
        "ai_photo_check": "0",
        "ward_label": "Ward 16 Demo",
        "map_lat": "12.98",
        "map_lng": "77.60",
        "map_zoom": "15",
        "map_theme": "standard",
    }, headers=H)
    assert save_res.status_code == 200
    saved = save_res.get_json()["settings"]
    assert saved["ward_label"] == "Ward 16 Demo"
    assert saved["ai_model"] == "gemini-3-flash-preview"
    assert saved["ai_sim_mode"] == "429"
    me = admin.get("/api/me").get_json()
    assert me["settings"]["ward_label"] == "Ward 16 Demo"
    assert me["photo_check_supported"] is False

    # Simulated 429 triggers graceful fallback on /api/agent/run even with GEMINI_API_KEY set
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    run_res = admin.post("/api/agent/run", json={}, headers=H)
    assert run_res.status_code == 200
    assert "did not respond, so rules were used" in run_res.get_json()["summary"]

    # 2. Maintenance Team capacity update & new crew creation
    cap_res = admin.post("/api/settings/teams", json={"action": "update", "name": "Electrical crew", "capacity": 7}, headers=H)
    assert cap_res.status_code == 200
    assert any(t["name"] == "Electrical crew" and t["capacity"] == 7 for t in cap_res.get_json()["teams"])
    add_res = admin.post("/api/settings/teams", json={"action": "create", "name": "North Lighting", "skill": "Electrical", "capacity": 4}, headers=H)
    assert add_res.status_code == 200
    assert any(t["name"] == "North Lighting" and t["capacity"] == 4 for t in add_res.get_json()["teams"])

    # 4. Mongo health check (unconfigured in SQLite), CSV exports, and super_admin demo reset
    mongo_res = admin.post("/api/settings/test-mongo", json={}, headers=H)
    assert mongo_res.status_code == 200 and mongo_res.get_json()["ok"] is False
    for kind in ("complaints", "orders", "audit"):
        exp = admin.get(f"/api/settings/export/{kind}")
        assert exp.status_code == 200 and "text/csv" in exp.content_type
    assert superadmin.post("/api/settings/reset-demo", json={}, headers=H).status_code == 200

    # 5. Account password change for any signed-in role
    assert citizen.post("/api/account/password", json={"current_password": "wrong", "new_password": "newpass123"}, headers=H).status_code == 400
    assert citizen.post("/api/account/password", json={"current_password": "citizen123", "new_password": "citizen-new-pass1"}, headers=H).status_code == 200
    assert app.test_client().post("/api/login", json={"username": "citizen", "password": "citizen-new-pass1"}, headers=H).status_code == 200
