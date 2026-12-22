"""Unit and startup-safety tests for Phase 3A MongoDB runtime foundation."""
from __future__ import annotations

import atexit
import os
from pathlib import Path
import threading

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from ward import app as ward_app, mongo
from ward.app import close_app_storage, create_app, get_mongo_db, get_mongo_manager, start_scheduler


class _TrackingAdmin:
    def __init__(self, *, ping_exc: Exception | None = None, set_name: str = "rs0"):
        self.ping_exc = ping_exc
        self.set_name = set_name
        self.commands: list[str] = []

    def command(self, cmd: str):
        self.commands.append(cmd)
        if cmd == "ping":
            if self.ping_exc is not None:
                raise self.ping_exc
            return {"ok": 1}
        if cmd == "hello":
            res = {"ok": 1}
            if self.set_name:
                res["setName"] = self.set_name
            return res
        return {"ok": 1}


class _ReadOnlyTrackingDatabase:
    def __init__(self, name: str):
        self.name = name
        self.listed_collections = 0
        self.mutating_calls: list[str] = []

    def list_collection_names(self):
        self.listed_collections += 1
        return list(mongo.ALL_COLLECTIONS)

    def create_collection(self, *args, **kwargs):
        self.mutating_calls.append("create_collection")
        raise AssertionError("Startup must never create collections in MongoDB mode.")

    def command(self, spec):
        if isinstance(spec, dict) and "collMod" in spec:
            self.mutating_calls.append("collMod")
            raise AssertionError("Startup must never run collMod in MongoDB mode.")
        return {"ok": 1}

    def __getitem__(self, name: str):
        raise AssertionError(f"Unexpected collection write/access on startup: {name}")


class _TrackingMongoClient:
    def __init__(self, uri: str, *, admin=None, **kwargs):
        self.uri = uri
        self.kwargs = kwargs
        self.admin = admin or _TrackingAdmin()
        self.dbs: dict[str, _ReadOnlyTrackingDatabase] = {}
        self.closed = False

    def __getitem__(self, name: str):
        return self.dbs.setdefault(name, _ReadOnlyTrackingDatabase(name))

    def close(self):
        self.closed = True


def test_sqlite_remains_default_backend_and_health_works(tmp_path, monkeypatch):
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("ENABLE_SCHEDULER", raising=False)
    app = create_app(tmp_path, ai_in_background=False)
    assert app.config["STORAGE_BACKEND"] == "sqlite"
    assert app.config["SCHEDULER_ENABLED"] is True
    assert app.extensions["mongo"] is None
    assert Path(app.config["DB"]).is_file()

    res = app.test_client().get("/api/health")
    assert res.status_code == 200
    body = res.get_json()
    assert body == {
        "ok": True,
        "storage_backend": "sqlite",
        "scheduler_active": False,
        "scheduler_status": "disabled",
    }


def test_mongodb_mode_requires_valid_config_and_never_falls_back_to_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.delenv("MONGO_URI", raising=False)
    with pytest.raises(mongo.MongoConfigError, match="MONGO_URI"):
        create_app(tmp_path, ai_in_background=False)
    assert not (tmp_path / "ward.db").exists()

    with pytest.raises(mongo.MongoConfigError, match="STORAGE_BACKEND"):
        mongo.resolve_storage_backend("invalid_db")
    with pytest.raises(mongo.MongoConfigError, match="ENABLE_SCHEDULER"):
        mongo.resolve_scheduler_enabled("mongodb", "maybe")

    monkeypatch.setenv("MONGO_URI", "mongodb+srv://u:secret@cluster.example.net/")
    monkeypatch.setenv("MONGO_MAX_POOL_SIZE", "0")
    with pytest.raises(mongo.MongoConfigError, match="MONGO_MAX_POOL_SIZE"):
        mongo.MongoConfig.from_env()


def test_mongodb_client_is_process_scoped_reused_and_never_mutates_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.delenv("ENABLE_SCHEDULER", raising=False)

    created_clients: list[_TrackingMongoClient] = []

    def client_factory(uri, **kwargs):
        c = _TrackingMongoClient(uri, **kwargs)
        created_clients.append(c)
        return c

    cfg = mongo.MongoConfig(
        uri="mongodb+srv://vincent:S3cr3tPass!@c2-16.example.mongodb.net/",
        db_name="c2_16_wardsense",
        server_selection_timeout_ms=4000,
        max_pool_size=15,
    )
    app = create_app(tmp_path, mongo_config=cfg, mongo_client_factory=client_factory)

    try:
        # Exactly one process-scoped client created, using bounded pool/timeouts, no SQLite DB created
        assert len(created_clients) == 1
        assert created_clients[0].kwargs["maxPoolSize"] == 15
        assert created_clients[0].kwargs["serverSelectionTimeoutMS"] == 4000
        assert created_clients[0].kwargs["connectTimeoutMS"] == mongo.DEFAULT_CONNECT_TIMEOUT_MS
        assert created_clients[0].kwargs["socketTimeoutMS"] == mongo.DEFAULT_SOCKET_TIMEOUT_MS
        assert not (tmp_path / "ward.db").exists()

        # Startup inspected collections read-only without mutating validators/indexes/docs
        live_db = get_mongo_db(app)
        assert live_db.name == "c2_16_wardsense"
        assert live_db.listed_collections == 1
        assert live_db.mutating_calls == []

        # Multiple HTTP requests reuse the exact same client without creating new clients
        # Public /api/health returns minimal operational state without exposing URIs, hostnames, db_name, or set_name
        client = app.test_client()
        for _ in range(5):
            r = client.get("/api/health")
            assert r.status_code == 200
            payload = r.get_json()
            assert payload == {
                "ok": True,
                "storage_backend": "mongodb",
                "scheduler_active": False,
                "scheduler_status": "disabled",
            }
            raw_body = r.get_data(as_text=True)
            for sensitive in ("S3cr3tPass", "c2-16.example.mongodb.net", "c2_16_wardsense", "rs0"):
                assert sensitive not in raw_body
        assert len(created_clients) == 1

        # Unmigrated operational routes (e.g., /api/orders/1/check-photo) keep RBAC (401 when unauthenticated) and fail 503 without SQLite fallback
        assert client.post("/api/agent/run", json={}, headers={"X-Ward": "1"}).status_code == 401
        assert client.post("/api/orders/1/check-photo", json={}, headers={"X-Ward": "1"}).status_code == 401
        fake_auth_app = create_app(
            tmp_path / "unmig",
            storage_backend="mongodb",
            mongo_config=cfg,
            mongo_client_factory=client_factory,
            user_repo=type("U", (), {"get_active_session_user": staticmethod(lambda uid, **_kw: {"id": 1, "user_id": "USR-00001", "role": "admin", "name": "Admin", "username": "admin", "team": None, "session_version": 0, "must_change_password": False})})(),
        )
        try:
            c2 = fake_auth_app.test_client()
            with c2.session_transaction() as sess:
                sess["uid"] = 1
            unmigrated = c2.post("/api/orders/1/check-photo", json={}, headers={"X-Ward": "1"})
            assert unmigrated.status_code == 503
            assert "Phase 3A" in unmigrated.get_json()["error"]
            assert not (tmp_path / "unmig" / "ward.db").exists()
        finally:
            close_app_storage(fake_auth_app)
    finally:
        close_app_storage(app)

    assert created_clients[0].closed is True
    assert get_mongo_manager(app)._client is None


def test_mongodb_connection_failure_handled_safely_without_leaking_secrets(tmp_path):
    bad_admin = _TrackingAdmin(ping_exc=ServerSelectionTimeoutError("connection timed out"))
    clients: list[_TrackingMongoClient] = []

    def failing_factory(uri, **kwargs):
        c = _TrackingMongoClient(uri, admin=bad_admin, **kwargs)
        clients.append(c)
        return c

    cfg = mongo.MongoConfig(
        uri="mongodb+srv://dbuser:TopSecretPass99@cluster.example.net/",
        db_name="c2_16_wardsense",
    )
    with pytest.raises(mongo.MongoConnectionError) as exc_info:
        create_app(tmp_path, storage_backend="mongodb", mongo_config=cfg, mongo_client_factory=failing_factory)
    assert "TopSecretPass99" not in str(exc_info.value)
    assert clients[0].closed is True
    assert not (tmp_path / "ward.db").exists()

    # Post-startup runtime disconnect returns safe minimal 503 on /api/health without leaking raw exception text
    live_admin = _TrackingAdmin()
    app = create_app(
        tmp_path,
        storage_backend="mongodb",
        mongo_config=cfg,
        mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, admin=live_admin, **kw),
    )
    try:
        live_admin.ping_exc = ServerSelectionTimeoutError("Atlas unreachable at cluster.example.net")
        res = app.test_client().get("/api/health")
        assert res.status_code == 503
        body = res.get_json()
        assert body == {
            "ok": False,
            "storage_backend": "mongodb",
            "scheduler_active": False,
            "scheduler_status": "disabled",
            "error": "Database connectivity check failed.",
        }
        raw_body = res.get_data(as_text=True)
        for sensitive in ("TopSecretPass99", "cluster.example.net", "Atlas unreachable", "c2_16_wardsense", "rs0"):
            assert sensitive not in raw_body
    finally:
        close_app_storage(app)


def test_mongodb_me_gates_photo_check_and_startup_banner_is_accurate(tmp_path, monkeypatch):
    import run as run_entry

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    cfg = mongo.MongoConfig(
        uri="mongodb+srv://dbuser:TopSecretPass99@cluster.example.net/",
        db_name="c2_16_runtime_banner_test",
    )
    live_admin = _TrackingAdmin()
    app = create_app(
        tmp_path / "mongo_me",
        storage_backend="mongodb",
        mongo_config=cfg,
        mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, admin=live_admin, **kw),
        user_repo=type("U", (), {"get_active_session_user": staticmethod(lambda uid, **_kw: {"id": 1, "user_id": "USR-00001", "role": "citizen", "name": "Cit", "username": "cit", "team": None, "session_version": 0, "must_change_password": False})})(),
    )
    try:
        client = app.test_client()
        me = client.get("/api/me").get_json()
        assert me["ai"] is True
        assert me["storage_backend"] == "mongodb"
        assert me["photo_check_supported"] is False

        with client.session_transaction() as sess:
            sess["uid"] = 1
        assert client.post("/api/orders/1/check-photo", json={}, headers={"X-Ward": "1"}).status_code == 403

        banner = run_entry.verify_and_describe_storage(app)
        assert "Phase 3A" not in banner
        assert "mongodb" in banner and "c2_16_runtime_banner_test" in banner
        assert "TopSecretPass99" not in banner

        live_admin.ping_exc = ServerSelectionTimeoutError("cluster offline")
        with pytest.raises(mongo.MongoConnectionError):
            run_entry.verify_and_describe_storage(app)
    finally:
        close_app_storage(app)

    sql_app = create_app(tmp_path / "sql_banner", storage_backend="sqlite", enable_scheduler=False)
    try:
        sql_banner = run_entry.verify_and_describe_storage(sql_app)
        assert "Storage backend: sqlite (verified db=ward.db)." == sql_banner
    finally:
        close_app_storage(sql_app)


def test_atexit_handlers_do_not_accumulate_and_real_pymongo_client_options_bind(tmp_path):
    # 1. Verify create_app() + close_app_storage() never accumulates atexit callbacks or active managers
    before_callbacks = atexit._ncallbacks()
    before_managers = len(ward_app._ACTIVE_MONGO_MANAGERS)
    cfg = mongo.MongoConfig(
        uri="mongodb://user:pass@localhost:27017/",
        db_name="c2_16_wardsense",
        server_selection_timeout_ms=1234,
        max_pool_size=12,
        connect_timeout_ms=2345,
        socket_timeout_ms=3456,
    )
    for idx in range(3):
        app = create_app(
            tmp_path / f"fake_{idx}",
            storage_backend="mongodb",
            mongo_config=cfg,
            mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, **kw),
        )
        assert len(ward_app._ACTIVE_MONGO_MANAGERS) == before_managers + 1
        close_app_storage(app)
        assert len(ward_app._ACTIVE_MONGO_MANAGERS) == before_managers
    assert atexit._ncallbacks() == before_callbacks

    # 2. Verify real pymongo.MongoClient binds pool/timeout/tz options without connecting on startup
    app_real = create_app(
        tmp_path / "real_pymongo",
        storage_backend="mongodb",
        mongo_config=cfg,
        verify_mongo_on_startup=False,
    )
    try:
        real_client = get_mongo_manager(app_real).client
        assert real_client.options.pool_options.max_pool_size == 12
        assert real_client.options.server_selection_timeout == 1.234
        assert real_client.options.pool_options.connect_timeout == 2.345
        assert real_client.options.pool_options.socket_timeout == 3.456
    finally:
        close_app_storage(app_real)


def test_scheduler_opt_in_behavior_and_actual_state_across_backends(tmp_path, monkeypatch):
    # SQLite default & ENABLE_SCHEDULER=1 actually activates scheduler_active and avoids duplicate start
    started_threads = []

    class _FakeThread:
        def __init__(self, target=None, daemon=None):
            self.target = target
            self.daemon = daemon
            started_threads.append(self)

        def start(self):
            pass

    monkeypatch.setattr(threading, "Thread", _FakeThread)
    monkeypatch.setenv("ENABLE_SCHEDULER", "1")
    app_sqlite_on = create_app(tmp_path / "sql_on", storage_backend="sqlite", ai_in_background=False)
    assert app_sqlite_on.config["SCHEDULER_ENABLED"] is True
    assert app_sqlite_on.test_client().get("/api/health").get_json()["scheduler_active"] is False
    assert start_scheduler(app_sqlite_on) is True
    assert start_scheduler(app_sqlite_on) is True  # idempotent: does not spawn a second thread
    assert len(started_threads) == 1
    health_on = app_sqlite_on.test_client().get("/api/health").get_json()
    assert health_on["scheduler_active"] is True
    assert health_on["scheduler_status"] == "running"

    # SQLite allows explicit opt-out via ENABLE_SCHEDULER=0
    monkeypatch.setenv("ENABLE_SCHEDULER", "0")
    app_sqlite_off = create_app(tmp_path / "sql_off", storage_backend="sqlite", ai_in_background=False)
    assert app_sqlite_off.config["SCHEDULER_ENABLED"] is False
    assert start_scheduler(app_sqlite_off) is False
    assert len(started_threads) == 1

    # MongoDB defaults scheduler OFF and explicitly reports unsupported_in_phase_3a if ENABLE_SCHEDULER=1
    monkeypatch.delenv("ENABLE_SCHEDULER", raising=False)
    cfg = mongo.MongoConfig(uri="mongodb://localhost:27017/", db_name="c2_16_wardsense")
    app_mongo_default = create_app(
        tmp_path / "m_def",
        storage_backend="mongodb",
        mongo_config=cfg,
        mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, **kw),
    )
    try:
        assert app_mongo_default.config["SCHEDULER_ENABLED"] is False
        assert start_scheduler(app_mongo_default) is False
        assert app_mongo_default.test_client().get("/api/health").get_json()["scheduler_status"] == "disabled"
    finally:
        close_app_storage(app_mongo_default)

    app_mongo_zero = create_app(
        tmp_path / "m_zero",
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_config=cfg,
        mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, **kw),
    )
    try:
        assert app_mongo_zero.config["SCHEDULER_ENABLED"] is False
        assert start_scheduler(app_mongo_zero) is False
    finally:
        close_app_storage(app_mongo_zero)

    app_mongo_opted = create_app(
        tmp_path / "m_opt",
        storage_backend="mongodb",
        enable_scheduler="1",
        mongo_config=cfg,
        mongo_client_factory=lambda u, **kw: _TrackingMongoClient(u, **kw),
    )
    try:
        assert app_mongo_opted.config["SCHEDULER_ENABLED"] is True
        assert start_scheduler(app_mongo_opted) is False
        h = app_mongo_opted.test_client().get("/api/health").get_json()
        assert h["scheduler_active"] is False
        assert h["scheduler_status"] == "unsupported_in_phase_3a"
        assert len(started_threads) == 1
    finally:
        close_app_storage(app_mongo_opted)


_TEST_URI = os.environ.get("MONGO_TEST_URI", "").strip()


@pytest.mark.skipif(not _TEST_URI, reason="MONGO_TEST_URI is not set; skipping gated live MongoDB runtime check.")
def test_gated_live_mongodb_runtime_startup_readonly(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.setenv("MONGO_URI", _TEST_URI)
    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_runtime_check")
    app = create_app(tmp_path)
    try:
        r = app.test_client().get("/api/health")
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
    finally:
        close_app_storage(app)
