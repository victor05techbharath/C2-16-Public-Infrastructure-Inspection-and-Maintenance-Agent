"""End-to-end 4-role workflow, AI chatbot RBAC/tool execution, and security tests."""
import io
from pathlib import Path
import sys

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from seed import seed  # noqa: E402
from ward import agent, app as app_mod, db  # noqa: E402

H = {"X-Ward": "1"}


def _jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (40, 140, 220)).save(buf, format="JPEG")
    buf.seek(0)
    return buf


@pytest.fixture
def live_like_app(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("WARD_ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app = app_mod.create_app(tmp_path, ai_in_background=False)
    con = db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    return app


def test_complete_four_role_workflow_and_audit_trail(live_like_app):
    # 1. Customer registers (or logs in) and submits a complaint with photo + GPS
    cust = live_like_app.test_client()
    reg = cust.post("/api/register", headers=H, json={
        "name": "Ravi Citizen",
        "username": "ravi_e2e",
        "password": "StrongPassword1",
    })
    assert reg.status_code == 200
    assert reg.get_json()["user"]["role"] == "public"

    comp = cust.post("/api/complaints", headers=H, data={
        "asset_id": "SL-022",
        "text": "Pole light completely dark near school crosswalk",
        "lat": "17.7521",
        "lng": "83.3105",
        "photo": (_jpeg(), "lamp.jpg"),
    })
    assert comp.status_code == 201
    photo_name = cust.get("/api/complaints").get_json()[0]["photo"]
    assert photo_name and cust.get(f"/api/photos/{photo_name}").status_code == 200

    # 2. Employee reviews complaint, records inspection, checks asset risk & analytics
    emp = live_like_app.test_client()
    assert emp.post("/api/login", headers=H, json={"username": "officer", "password": "officer123"}).status_code == 200
    emp_complaints = emp.get("/api/complaints").get_json()
    assert any("completely dark" in c["text"] for c in emp_complaints)
    assert emp.post("/api/assets/SL-022/inspections", headers=H, json={
        "condition": 2,
        "findings": "Damaged luminaire ballast",
    }).status_code == 200

    # 3. Technician logs in, checks assigned work order, submits proof photo
    tech = live_like_app.test_client()
    assert tech.post("/api/login", headers=H, json={"username": "electric", "password": "tech12345"}).status_code == 200
    orders = tech.get("/api/orders").get_json()
    target_order = next(o for o in orders if o["asset_id"] == "SL-022")
    assert target_order["status"] == "assigned"

    sub = tech.post(f"/api/orders/{target_order['id']}/submit", headers=H, data={
        "note": "Replaced ballast and tested illumination",
        "photo": (_jpeg(), "proof.jpg"),
    })
    assert sub.status_code == 200

    # 4. Employee/Admin verifies completion -> order closes, complaints resolve, analytics/audit reflect closure
    ver = emp.post(f"/api/orders/{target_order['id']}/verify", headers=H, json={
        "approved": True,
        "replaced": False,
        "comment": "Verified illumination at night",
    })
    assert ver.status_code == 200

    adm = live_like_app.test_client()
    assert adm.post("/api/login", headers=H, json={"username": "admin", "password": "admin123"}).status_code == 200
    detail = adm.get("/api/assets/SL-022").get_json()
    assert detail["order"] is None
    assert any("verified and closed" in h["text"] for h in detail["history"])
    assert adm.get("/api/analytics").get_json()["complaints"]["resolved"] >= 1
    assert isinstance(adm.get("/api/log").get_json(), list)


def test_ai_chatbot_tool_execution_and_rbac_blocking(live_like_app, monkeypatch):
    # Customer cannot execute privileged tools via direct action or chat tool use
    cust = live_like_app.test_client()
    assert cust.post("/api/login", headers=H, json={"username": "citizen", "password": "citizen123"}).status_code == 200

    for forbidden_tool, args in (
        ("register_asset", {"type": "Drain", "name": "Fake", "place": "Nowhere", "criticality": 5, "exposed": True}),
        ("verify_work_order", {"order_id": 1, "approved": True, "replaced": False, "comment": "Bypass"}),
        ("assign_team", {"order_id": 1, "team": "Electrical crew"}),
        ("run_planning_cycle", {}),
    ):
        res = cust.post("/api/agent/chat", headers=H, json={"action": {"tool": forbidden_tool, "args": args}})
        assert res.status_code == 400
        assert "permission" in res.get_json()["error"].lower()

    # Valid tool invocation via mocked model actually persists complaint & risk update in DB
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-mock-e2e-key")
    turns = iter([
        {"content": [{
            "type": "tool_use",
            "id": "call_1",
            "name": "submit_complaint",
            "input": {"asset_id": "SL-022", "text": "Chatbot reported flickering lamp"},
        }]},
        {"content": [{"type": "text", "text": "I have lodged your complaint for SL-022."}]},
    ])
    monkeypatch.setattr(agent, "call_model", lambda *a, **k: next(turns))

    chat = cust.post("/api/agent/chat", headers=H, json={"message": "Report flickering on SL-022"})
    assert chat.status_code == 200
    payload = chat.get_json()
    assert "SL-022" in payload["reply"]
    assert any("SL-022" in act for act in payload["actions"])
    complaints = cust.get("/api/complaints").get_json()
    assert any("Chatbot reported flickering lamp" in c["text"] for c in complaints)

    # Invalid/missing asset lookup in tool loop returns graceful response without crashing
    turns_err = iter([
        {"content": [{"type": "tool_use", "id": "call_2", "name": "get_asset_history", "input": {"asset_id": "NO-SUCH-ASSET"}}]},
        {"content": [{"type": "text", "text": "I could not find asset NO-SUCH-ASSET."}]},
    ])
    monkeypatch.setattr(agent, "call_model", lambda *a, **k: next(turns_err))
    adm = live_like_app.test_client()
    assert adm.post("/api/login", headers=H, json={"username": "admin", "password": "admin123"}).status_code == 200
    err_chat = adm.post("/api/agent/chat", headers=H, json={"message": "Check NO-SUCH-ASSET"})
    assert err_chat.status_code == 200
    assert "NO-SUCH-ASSET" in err_chat.get_json()["reply"]


def test_security_csrf_cors_uploads_and_path_traversal(live_like_app):
    c = live_like_app.test_client()
    # Mutating request without X-Ward: 1 CSRF header blocked with 403
    assert c.post("/api/login", json={"username": "admin", "password": "admin123"}).status_code == 403

    # Permissive wildcard CORS headers must never be sent
    res = c.get("/api/health")
    assert "Access-Control-Allow-Origin" not in res.headers
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["Cache-Control"] == "no-store"
    assert "default-src 'self'" in res.headers["Content-Security-Policy"]

    # Login as admin and check path traversal / bad file upload rejection
    assert c.post("/api/login", headers=H, json={"username": "admin", "password": "admin123"}).status_code == 200
    assert c.get("/api/photos/../../secret.key").status_code == 404
    assert c.get("/api/photos/nonexistent.jpg").status_code == 404

    bad_upload = c.post("/api/complaints", headers=H, data={
        "asset_id": "SL-022",
        "text": "Test bad file",
        "photo": (io.BytesIO(b"#!/bin/sh\necho pwned"), "shell.sh"),
    })
    assert bad_upload.status_code == 400
