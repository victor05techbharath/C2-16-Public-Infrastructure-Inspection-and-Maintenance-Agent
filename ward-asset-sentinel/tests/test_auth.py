from pathlib import Path
import sqlite3

import pytest
from werkzeug.security import check_password_hash, generate_password_hash

from seed import seed
from ward import db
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


def _login(app, identifier, password, remember=False):
    client = app.test_client()
    res = client.post("/api/login", json={"identifier": identifier, "password": password, "remember": remember}, headers=H)
    return client, res


def test_demo_accounts_login_roles_and_no_exposed_passwords(app):
    # 1-5: All four demo roles log in through unified /api/login with original credentials
    cases = [
        ("citizen", "citizen123", "public", "/api/complaints"),
        ("officer", "officer123", "employee", "/api/assets"),
        ("admin", "admin123", "admin", "/api/users"),
        ("electric", "tech12345", "technician", "/api/orders"),
    ]
    for username, password, expected_role, role_route in cases:
        client, res = _login(app, username, password)
        assert res.status_code == 200
        user = res.get_json()["user"]
        assert user["username"] == username
        assert user["role"] == expected_role
        assert user["must_change_password"] is False
        assert "password_hash" not in user
        assert client.get(role_route).status_code == 200

    # Ensure demo passwords are not exposed in /api/me or built frontend bundle
    me_text = app.test_client().get("/api/me").get_data(as_text=True)
    for pw in ("citizen123", "officer123", "admin123", "tech12345"):
        assert pw not in me_text
    app_js = Path(__file__).resolve().parent.parent / "static" / "app.js"
    if app_js.is_file():
        js_text = app_js.read_text(encoding="utf-8")
        for pw in ("citizen123", "officer123", "admin123", "tech12345"):
            assert pw not in js_text


def test_customer_registration_validation_and_role_enforcement(app):
    client = app.test_client()

    # 8: Invalid email & phone rejection
    assert client.post("/api/register", json={
        "name": "Priya", "email": "not-an-email", "phone": "+91 9876543210",
        "password": "Password1", "confirm_password": "Password1",
    }, headers=H).status_code == 400
    assert client.post("/api/register", json={
        "name": "Priya", "email": "priya@example.com", "phone": "123",
        "password": "Password1", "confirm_password": "Password1",
    }, headers=H).status_code == 400

    # 9: Password mismatch
    assert client.post("/api/register", json={
        "name": "Priya", "email": "priya@example.com", "phone": "+91 9876543210",
        "password": "Password1", "confirm_password": "Password2",
    }, headers=H).status_code == 400

    # 10: Weak password rejection
    for weak in ("short1", "onlyletters", "12345678"):
        assert client.post("/api/register", json={
            "name": "Priya", "email": "priya@example.com", "phone": "+91 9876543210",
            "password": weak, "confirm_password": weak,
        }, headers=H).status_code == 400

    # 11-13: Attempted privileged role registration must be rejected
    for forbidden_role in ("employee", "technician", "admin"):
        res = client.post("/api/register", json={
            "name": "Attacker", "email": f"{forbidden_role}@example.com", "phone": "+91 9876543210",
            "password": "Password1", "confirm_password": "Password1", "role": forbidden_role,
        }, headers=H)
        assert res.status_code == 403

    # 6 & 14: Successful customer registration assigns public/customer role automatically
    reg = client.post("/api/register", json={
        "name": "Priya Sharma", "email": "Priya.Sharma@example.com", "phone": "+91 98765 43210",
        "password": "Password1", "confirm_password": "Password1", "auto_login": False,
    }, headers=H)
    assert reg.status_code == 201
    user = reg.get_json()["user"]
    assert user["role"] == "public"
    assert user["email"] == "priya.sharma@example.com"
    assert user["must_change_password"] is False
    # auto_login=False did not authenticate yet
    assert client.get("/api/me").get_json()["user"] is None

    # 7: Duplicate email registration rejected
    dup = client.post("/api/register", json={
        "name": "Priya Two", "email": "priya.sharma@example.com", "phone": "+91 98765 43210",
        "password": "Password1", "confirm_password": "Password1",
    }, headers=H)
    assert dup.status_code == 400

    # 30: Password stored as secure hash, not plaintext, and customer logs in via email
    con = db.connect(app.config["DB"])
    row = con.execute("SELECT password_hash, role FROM users WHERE LOWER(email)=?", ("priya.sharma@example.com",)).fetchone()
    con.close()
    assert row["role"] == "public"
    assert row["password_hash"] != "Password1"
    assert check_password_hash(row["password_hash"], "Password1")

    logged_client, login_res = _login(app, "priya.sharma@example.com", "Password1", remember=True)
    assert login_res.status_code == 200
    assert login_res.get_json()["user"]["role"] == "public"
    assert logged_client.get("/api/complaints").status_code == 200


def test_admin_staff_management_temp_credentials_and_activation(app):
    admin_client, _ = _login(app, "admin", "admin123")
    citizen_client, _ = _login(app, "citizen", "citizen123")
    officer_client, _ = _login(app, "officer", "officer123")
    tech_client, _ = _login(app, "electric", "tech12345")

    # 17, 18, 26, 27, 28: Non-admins cannot create staff, access admin APIs, or modify roles
    for non_admin in (citizen_client, officer_client, tech_client):
        assert non_admin.post("/api/users", json={
            "name": "X", "email": "x@ward.gov", "phone": "9876543210", "role": "employee",
        }, headers=H).status_code == 403
        assert non_admin.post("/api/users", json={
            "name": "Y", "email": "y@ward.gov", "phone": "9876543210", "role": "technician", "team": "Electrical crew",
        }, headers=H).status_code == 403
        assert non_admin.patch("/api/users/1", json={"role": "admin"}, headers=H).status_code == 403
    assert citizen_client.get("/api/users").status_code == 403
    assert citizen_client.get("/api/log").status_code == 403

    # Admin cannot create another admin via /api/users
    assert admin_client.post("/api/users", json={
        "name": "Bad Admin", "email": "badadmin@ward.gov", "phone": "9876543210", "role": "admin",
    }, headers=H).status_code == 403

    # 15: Admin creates Employee with generated temporary password
    emp_res = admin_client.post("/api/users", json={
        "name": "Anita Officer", "email": "anita.officer@ward.gov", "phone": "9876543211", "role": "employee",
    }, headers=H)
    assert emp_res.status_code == 201
    emp_data = emp_res.get_json()
    emp_temp_pw = emp_data["temporary_password"]
    assert len(emp_temp_pw) >= 8 and emp_data["user"]["role"] == "employee"
    assert emp_data["user"]["must_change_password"] is True

    # Temporary password must NOT appear in logs or GET /api/users
    logs = admin_client.get("/api/log").get_json()
    assert all(emp_temp_pw not in row["message"] for row in logs)
    users_text = admin_client.get("/api/users").get_data(as_text=True)
    assert emp_temp_pw not in users_text
    assert "password_hash" not in users_text

    # 16: Admin creates Technician (team required & validated)
    assert admin_client.post("/api/users", json={
        "name": "No Team", "email": "noteam@ward.gov", "phone": "9876543212", "role": "technician",
    }, headers=H).status_code == 400
    tech_res = admin_client.post("/api/users", json={
        "name": "Ravi Tech", "email": "ravi.tech@ward.gov", "phone": "9876543212",
        "role": "technician", "team": "Electrical crew",
    }, headers=H)
    assert tech_res.status_code == 201
    tech_user = tech_res.get_json()["user"]
    tech_temp_pw = tech_res.get_json()["temporary_password"]
    assert tech_user["role"] == "technician" and tech_user["team"] == "Electrical crew"

    # 22: Temporary password forced change on first login
    staff_client, s_login = _login(app, "anita.officer@ward.gov", emp_temp_pw)
    assert s_login.status_code == 200 and s_login.get_json()["user"]["must_change_password"] is True
    blocked = staff_client.get("/api/assets")
    assert blocked.status_code == 403 and blocked.get_json()["code"] == "PASSWORD_CHANGE_REQUIRED"

    assert staff_client.post("/api/change-password", json={
        "current_password": emp_temp_pw, "new_password": "NewStaffPassword9", "confirm_password": "NewStaffPassword9",
    }, headers=H).status_code == 200
    assert staff_client.get("/api/assets").status_code == 200

    # Same first-login flow for technician
    t_client, _ = _login(app, "ravi.tech@ward.gov", tech_temp_pw)
    assert t_client.get("/api/orders").status_code == 403
    assert t_client.post("/api/change-password", json={
        "current_password": tech_temp_pw, "new_password": "TechNewPassword9", "confirm_password": "TechNewPassword9",
    }, headers=H).status_code == 200
    assert t_client.get("/api/orders").status_code == 200

    # 19: Admin edits user info & searches
    upd = admin_client.patch(f"/api/users/{emp_data['id']}", json={
        "name": "Anita Senior Officer", "phone": "+91 99999 00000",
    }, headers=H)
    assert upd.status_code == 200 and upd.get_json()["user"]["name"] == "Anita Senior Officer"
    found = admin_client.get("/api/users?q=anita&role=employee&status=active").get_json()
    assert len(found) == 1 and found[0]["id"] == emp_data["id"]

    # Admin cannot elevate user to admin
    assert admin_client.patch(f"/api/users/{emp_data['id']}", json={"role": "admin"}, headers=H).status_code == 403

    # 20 & 21: Admin deactivates account -> existing session invalidated & login rejected
    deact = admin_client.patch(f"/api/users/{emp_data['id']}", json={"is_active": False}, headers=H)
    assert deact.status_code == 200 and deact.get_json()["user"]["is_active"] is False
    assert staff_client.get("/api/assets").status_code == 401
    _, denied = _login(app, "anita.officer@ward.gov", "NewStaffPassword9")
    assert denied.status_code == 403

    # Reactivate & reset password
    assert admin_client.patch(f"/api/users/{emp_data['id']}", json={"is_active": True}, headers=H).status_code == 200
    reset = admin_client.post(f"/api/users/{emp_data['id']}/reset-password", json={}, headers=H)
    assert reset.status_code == 200 and reset.get_json()["user"]["must_change_password"] is True


def test_login_failures_and_logout_invalidation(app):
    # 23: Invalid credentials
    _, bad = _login(app, "citizen", "wrong-password")
    assert bad.status_code == 401

    # 24 & 25: Unauthorized access
    anon = app.test_client()
    assert anon.get("/api/assets").status_code == 401
    assert anon.get("/api/orders").status_code == 401
    assert anon.post("/api/login", json={"identifier": "citizen", "password": "citizen123"}).status_code == 403  # missing X-Ward

    # 29: Logout invalidates session
    client, _ = _login(app, "officer", "officer123")
    assert client.get("/api/assets").status_code == 200
    assert client.post("/api/logout", json={}, headers=H).status_code == 200
    assert client.get("/api/me").get_json()["user"] is None
    assert client.get("/api/assets").status_code == 401


def test_backward_compatible_migration_preserves_existing_demo_users(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    con = sqlite3.connect(legacy_db)
    con.executescript("""
        CREATE TABLE teams(name TEXT PRIMARY KEY, skill TEXT NOT NULL, capacity INTEGER NOT NULL);
        CREATE TABLE users(
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, password_hash TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('public','employee','technician','admin')), team TEXT REFERENCES teams(name));
        INSERT INTO teams VALUES('Electrical crew', 'Electrical', 3);
        INSERT INTO users(username, name, password_hash, role, team) VALUES
          ('citizen', 'Demo citizen', '""" + generate_password_hash("citizen123") + """', 'public', NULL),
          ('admin', 'Administrator', '""" + generate_password_hash("admin123") + """', 'admin', NULL);
    """)
    con.commit()
    con.close()

    app = create_app(tmp_path, ai_in_background=False)
    # Wait: create_app uses data_dir / 'ward.db', so test db.init directly on legacy_db and via app
    db.init(str(legacy_db))
    mcon = db.connect(str(legacy_db))
    seed(mcon)  # should not overwrite or fail
    rows = {r["username"]: dict(r) for r in mcon.execute("SELECT * FROM users")}
    mcon.close()
    assert rows["citizen"]["is_active"] == 1 and rows["citizen"]["must_change_password"] == 0
    assert check_password_hash(rows["citizen"]["password_hash"], "citizen123")
    assert check_password_hash(rows["admin"]["password_hash"], "admin123")
