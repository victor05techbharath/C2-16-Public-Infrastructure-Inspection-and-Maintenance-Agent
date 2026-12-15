import io
from datetime import date, timedelta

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
    password = "super1234" if username == "superadmin" else "tech12345" if username in ("electric", "civil", "pump") else f"{username}123"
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
    assert me["maps_key"] == "test-map-key"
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


def test_csp_permits_osm_tiles_and_keeps_maps_key_compat(app, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "compat-key")
    client = app.test_client()
    home = client.get("/")
    assert home.status_code == 200
    csp = home.headers.get("Content-Security-Policy", "")
    assert "https://tile.openstreetmap.org" in csp
    assert "maps.googleapis.com" not in csp
    ref_policy = home.headers.get("Referrer-Policy", "").lower()
    assert "no-referrer" not in ref_policy
    me = client.get("/api/me").get_json()
    assert me["maps_key"] == "compat-key"


def test_policy_versioning_audit_and_ai_draft_approval(app, monkeypatch):
    # Policy RBAC: officer gets 403 on GET, admin can GET but gets 403 on POST, superadmin can POST
    assert login(app, "officer").get("/api/policy").status_code == 403
    admin = login(app, "admin")
    assert admin.get("/api/policy").status_code == 200
    assert admin.post("/api/policy", json={"threshold": 5}, headers=H).status_code == 403

    super_admin = login(app, "superadmin")
    res = super_admin.post("/api/policy", json={"threshold": 5, "note": "Tighten threshold"}, headers=H)
    assert res.status_code == 200
    pol_data = res.get_json()
    assert pol_data["policy"]["version"] == 2 and pol_data["policy"]["threshold"] == 5
    assert any("Changed critical threshold 7 to 5" in a["what"] for a in pol_data["audit"])

    # AI analysis retries + fallback when offline, and human draft approval creates work order + audit entry
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    def fail(*a, **k):
        raise RuntimeError("503 unavailable")
    monkeypatch.setattr(agent, "call_model", fail)
    officer = login(app, "officer")
    an = officer.post("/api/assets/SL-014/analyse", json={}, headers=H).get_json()
    assert an["fallback"] is True and len(an["log"]) >= 4
    ap = officer.post("/api/assets/SL-014/approve-draft", json=an["draft"], headers=H)
    assert ap.status_code == 200 and ap.get_json()["id"].startswith("WO-")
    audit_rows = super_admin.get("/api/policy").get_json()["audit"]
    assert any("Approved draft WO-" in r["what"] for r in audit_rows)


def test_settings_teams_exports_password_and_ai_simulation(app):
    assert login(app, "officer").get("/api/settings").status_code == 403
    admin = login(app, "admin")
    s_res = admin.get("/api/settings")
    assert s_res.status_code == 200 and s_res.get_json()["settings"]["ai_sim_mode"] == "ok"

    # Simulate 429 quota exceeded via Settings and verify retry/backoff fallback
    assert admin.post("/api/settings", json={"ai_sim_mode": "429", "ward_label": "Visakhapatnam Ward"}, headers=H).status_code == 200
    sim_an = admin.post("/api/assets/SL-014/analyse", json={}, headers=H).get_json()
    assert sim_an["fallback"] is True and any("429 quota exceeded" in row["t"] for row in sim_an["log"])

    # Team capacity update and crew creation
    t_res = admin.post("/api/settings/teams", json={"name": "Electrical crew", "capacity": 5}, headers=H)
    assert t_res.status_code == 200 and any(t["name"] == "Electrical crew" and t["capacity"] == 5 for t in t_res.get_json()["teams"])
    c_team = admin.post("/api/settings/teams", json={"action": "create", "name": "Drain rapid crew", "skill": "Civil", "capacity": 2}, headers=H)
    assert c_team.status_code == 200 and any(t["name"] == "Drain rapid crew" for t in c_team.get_json()["teams"])

    # Mongo test endpoint, CSV export, and Super Admin reset guard
    assert admin.post("/api/settings/test-mongo", json={}, headers=H).get_json()["configured"] is False
    csv_res = admin.get("/api/settings/export/complaints")
    assert csv_res.status_code == 200 and "text/csv" in csv_res.content_type and "SL-014" in csv_res.get_data(as_text=True)
    assert admin.post("/api/settings/reset-demo", json={}, headers=H).status_code == 403
    assert login(app, "superadmin").post("/api/settings/reset-demo", json={}, headers=H).status_code == 200

    # Password change works for any signed-in user
    cit = login(app, "citizen")
    assert cit.post("/api/account/password", json={"current_password": "wrong", "new_password": "newpass123"}, headers=H).status_code == 400
    assert cit.post("/api/account/password", json={"current_password": "citizen123", "new_password": "newpass123"}, headers=H).status_code == 200
    assert app.test_client().post("/api/login", json={"username": "citizen", "password": "newpass123"}, headers=H).status_code == 200
