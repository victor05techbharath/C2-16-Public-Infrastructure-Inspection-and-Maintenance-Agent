"""Automated tests for Phase 4 MongoDB Atlas staging configuration & safety guards."""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
from pymongo.errors import OperationFailure

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts import audit_mongo_staging  # noqa: E402
from scripts import migrate_to_mongodb as mig  # noqa: E402
from ward import app as ward_app, mongo  # noqa: E402


class _StagingFakeAdmin:
    def __init__(self, *, set_name: str | None = "atlas-c216-shard-0", logical_session_timeout: int | None = 30):
        self.set_name = set_name
        self.logical_session_timeout = logical_session_timeout
        self.commands: list[str] = []

    def command(self, cmd):
        self.commands.append(cmd)
        if cmd == "ping":
            return {"ok": 1}
        if cmd == "hello":
            res: dict[str, object] = {"ok": 1}
            if self.set_name:
                res["setName"] = self.set_name
            if self.logical_session_timeout is not None:
                res["logicalSessionTimeoutMinutes"] = self.logical_session_timeout
            return res
        return {"ok": 1}


class _StagingFakeCollection:
    def __init__(self, name: str, existing_indexes: dict[str, dict] | None = None):
        self.name = name
        self._existing_indexes = existing_indexes if existing_indexes is not None else {"_id_": {"v": 2, "key": [("_id", 1)]}}

    def index_information(self):
        return self._existing_indexes

    def insert_one(self, *args, **kwargs):  # pragma: no cover - safeguard
        raise AssertionError("Staging audit must never write documents.")

    def create_indexes(self, *args, **kwargs):  # pragma: no cover - safeguard
        raise AssertionError("Staging audit must never create indexes.")


class _StagingFakeDatabase:
    def __init__(
        self,
        name: str,
        *,
        roles: list[dict] | None = None,
        privileges: list[dict] | None = None,
        existing_cols: list[dict] | None = None,
        index_overrides: dict[str, dict[str, dict]] | None = None,
    ):
        self.name = name
        self._roles = roles if roles is not None else [{"role": "readWrite", "db": mongo.STAGING_DB_NAME}]
        self._privileges = privileges
        self._existing_cols = existing_cols if existing_cols is not None else []
        self._index_overrides = index_overrides or {}
        self.mutating_calls: list[str] = []

    def list_collections(self):
        return list(self._existing_cols)

    def list_collection_names(self):
        return [c["name"] for c in self._existing_cols]

    def create_collection(self, *args, **kwargs):  # pragma: no cover - safeguard
        self.mutating_calls.append("create_collection")
        raise AssertionError("Read-only audit must never call create_collection.")

    def command(self, spec):
        if isinstance(spec, dict) and "connectionStatus" in spec:
            privs = (
                self._privileges
                if self._privileges is not None
                else [
                    {
                        "resource": {"db": self.name, "collection": ""},
                        "actions": ["find", "insert", "update", "remove", "createCollection", "createIndex", "collMod"],
                    }
                ]
            )
            return {
                "ok": 1,
                "authInfo": {
                    "authenticatedUsers": [{"user": "wardsense_staging", "db": "admin"}],
                    "authenticatedUserRoles": self._roles,
                    "authenticatedUserPrivileges": privs,
                },
            }
        if isinstance(spec, dict) and "collMod" in spec:  # pragma: no cover - safeguard
            self.mutating_calls.append("collMod")
            raise AssertionError("Read-only audit must never run collMod.")
        return {"ok": 1}

    def __getitem__(self, col_name: str):
        return _StagingFakeCollection(col_name, self._index_overrides.get(col_name))


class _StagingFakeClient:
    def __init__(self, uri: str, *, admin=None, db_factory=None, **kwargs):
        self.uri = uri
        self.admin = admin or _StagingFakeAdmin()
        self.db_factory = db_factory
        self.dbs: dict[str, _StagingFakeDatabase] = {}
        self.closed = False

    def __getitem__(self, name: str):
        if name not in self.dbs:
            self.dbs[name] = self.db_factory(name) if self.db_factory else _StagingFakeDatabase(name)
        return self.dbs[name]

    def close(self):
        self.closed = True


def test_staging_env_defaults_to_staging_db_and_blocks_existing_db():
    # Development default remains unchanged for backward compatibility
    dev_cfg = mongo.MongoConfig.from_env({"MONGO_URI": "mongodb://localhost:27017/"})
    assert dev_cfg.app_env == "development"
    assert dev_cfg.db_name == "c2_16_wardsense"

    # Staging defaults automatically to c2_16_wardsense_staging even when MONGO_DB_NAME is omitted
    stg_cfg = mongo.MongoConfig.from_env(
        {
            "WARD_ENV": "staging",
            "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/?retryWrites=true",
        }
    )
    assert stg_cfg.app_env == "staging"
    assert stg_cfg.db_name == "c2_16_wardsense_staging"

    # Matching URI path /c2_16_wardsense_staging is accepted cleanly
    stg_path_cfg = mongo.MongoConfig.from_env(
        {
            "APP_ENV": "staging",
            "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging?retryWrites=true",
            "MONGO_DB_NAME": "c2_16_wardsense_staging",
        }
    )
    assert stg_path_cfg.db_name == "c2_16_wardsense_staging"

    # Reject protected c2_16_wardsense and reserved system DBs in staging
    for forbidden in ("c2_16_wardsense", "C2_16_WARDSENSE", "admin", "local", "config"):
        with pytest.raises(mongo.MongoConfigError, match="Refusing staging connection"):
            mongo.MongoConfig.from_env(
                {
                    "WARD_ENV": "staging",
                    "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/",
                    "MONGO_DB_NAME": forbidden,
                }
            )

    # Reject protected or mismatched DB path inside MONGO_URI in staging
    with pytest.raises(mongo.MongoConfigError, match="MONGO_URI path references protected database"):
        mongo.MongoConfig.from_env(
            {
                "WARD_ENV": "staging",
                "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense?retryWrites=true",
                "MONGO_DB_NAME": "c2_16_wardsense_staging",
            }
        )
    with pytest.raises(mongo.MongoConfigError, match="does not match MONGO_DB_NAME"):
        mongo.MongoConfig.from_env(
            {
                "WARD_ENV": "staging",
                "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/other_db",
                "MONGO_DB_NAME": "c2_16_wardsense_staging",
            }
        )

    # Reject conflicting WARD_ENV vs APP_ENV and unreplaced .env.example placeholders
    with pytest.raises(mongo.MongoConfigError, match="Conflicting WARD_ENV"):
        mongo.MongoConfig.from_env({"WARD_ENV": "staging", "APP_ENV": "production", "MONGO_URI": "mongodb://localhost:27017/"})
    with pytest.raises(mongo.MongoConfigError, match="placeholder"):
        mongo.MongoConfig.from_env({"WARD_ENV": "staging", "MONGO_URI": "mongodb+srv://<staging_user>:<staging_password>@<cluster-url>/"})


def test_get_database_enforces_staging_isolation():
    fake = _StagingFakeClient("mongodb://localhost:27017/")
    assert mongo.get_database(fake, environ={"WARD_ENV": "staging"}).name == "c2_16_wardsense_staging"
    with pytest.raises(mongo.MongoConfigError, match="Refusing staging database handle"):
        mongo.get_database(fake, db_name="c2_16_wardsense", environ={"WARD_ENV": "staging"})


def test_audit_staging_target_checks_privileges_transactions_and_readiness_readonly():
    created: list[_StagingFakeClient] = []

    def scoped_factory(uri, **kwargs):
        c = _StagingFakeClient(
            uri,
            db_factory=lambda name: _StagingFakeDatabase(
                name,
                roles=[{"role": "readWrite", "db": mongo.STAGING_DB_NAME}],
            ),
        )
        created.append(c)
        return c

    env = {
        "WARD_ENV": "staging",
        "STORAGE_BACKEND": "mongodb",
        "ENABLE_SCHEDULER": "0",
        "MONGO_URI": "mongodb+srv://stg_user:TopSecretPass@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging",
        "MONGO_DB_NAME": "c2_16_wardsense_staging",
    }

    # Offline audit must never invoke client_factory
    offline = mongo.audit_staging_target(env, perform_live_checks=False, client_factory=scoped_factory)
    assert created == []
    assert offline["config_valid_for_staging"] is True
    assert offline["effective_db_name"] == "c2_16_wardsense_staging"
    assert "TopSecretPass" not in offline["uri_redacted"]

    # Read-only live audit checks transactions, strict staging isolation, and non-mutating readiness
    live = mongo.audit_staging_target(env, perform_live_checks=True, client_factory=scoped_factory)
    assert len(created) == 1
    assert created[0].closed is True
    assert mongo.DEFAULT_DB_NAME not in created[0].dbs  # Never touches c2_16_wardsense!
    assert live["connection"]["ok"] is True
    assert live["transactions_supported"] is True
    assert live["privileges"]["isolated_to_staging_only"] is True
    assert live["privileges"]["missing_staging_actions"] == []
    assert live["schema_readiness"]["init_database_safe_to_run"] is True
    assert live["schema_readiness"]["missing_collections"] == list(mongo.ALL_COLLECTIONS)

    # Flag overbroad Atlas privileges reaching c2_16_wardsense or cluster-wide roles
    def overbroad_factory(uri, **kwargs):
        return _StagingFakeClient(
            uri,
            admin=_StagingFakeAdmin(set_name=None, logical_session_timeout=None),
            db_factory=lambda name: _StagingFakeDatabase(
                name,
                roles=[
                    {"role": "readWrite", "db": "c2_16_wardsense_staging"},
                    {"role": "readWriteAnyDatabase", "db": "admin"},
                ],
                privileges=[
                    {"resource": {"db": "c2_16_wardsense", "collection": ""}, "actions": ["find", "insert"]},
                ],
                existing_cols=[{"name": "assets", "options": {"validator": {"$jsonSchema": {}}, "validationLevel": "strict"}}],
                index_overrides={
                    "assets": {
                        "uidx_assets_asset_id": {"v": 2, "key": [("asset_id", 1)], "unique": False},  # conflicting non-unique!
                    }
                },
            ),
        )

    risky = mongo.audit_staging_target(env, perform_live_checks=True, client_factory=overbroad_factory)
    assert risky["transactions_supported"] is False
    assert risky["privileges"]["isolated_to_staging_only"] is False
    assert len(risky["privileges"]["overbroad_or_production_roles"]) == 1
    assert risky["schema_readiness"]["validator_mismatches"] == ["assets"]
    assert risky["schema_readiness"]["index_conflicts"] == [{"collection": "assets", "index": "uidx_assets_asset_id"}]
    assert risky["schema_readiness"]["init_database_safe_to_run"] is False


def test_create_app_in_staging_uses_staging_db_and_rejects_production_db(tmp_path, monkeypatch):
    monkeypatch.setenv("WARD_ENV", "staging")
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.setenv("MONGO_URI", "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging")
    monkeypatch.delenv("MONGO_DB_NAME", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        ward_app.create_app(tmp_path / "stg_no_secret", mongo_client_factory=lambda u, **kw: _StagingFakeClient(u))

    monkeypatch.setenv("SECRET_KEY", "test-staging-secret-key-0123456789abcdef")

    app = ward_app.create_app(
        tmp_path / "stg_ok",
        mongo_client_factory=lambda u, **kw: _StagingFakeClient(u),
    )
    try:
        assert app.config["APP_ENV"] == "staging"
        assert ward_app.get_mongo_db(app).name == "c2_16_wardsense_staging"
        res = app.test_client().get("/api/health")
        assert res.status_code == 200
        body = res.get_data(as_text=True)
        assert "c2_16_wardsense" not in body
        assert "Pass123" not in body
    finally:
        ward_app.close_app_storage(app)

    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_wardsense")
    with pytest.raises(mongo.MongoConfigError, match="Refusing staging connection"):
        ward_app.create_app(tmp_path / "stg_bad")


def test_gitignore_excludes_env_files_and_templates_contain_no_secrets():
    for ignored in (".env", ".env.staging", ".env.local"):
        res = subprocess.run(["git", "check-ignore", "-q", ignored], cwd=str(APP_ROOT), check=False)
        assert res.returncode == 0, f"{ignored} must be excluded by .gitignore"

    for allowed in (".env.example", ".env.staging.example"):
        res = subprocess.run(["git", "check-ignore", "-q", allowed], cwd=str(APP_ROOT), check=False)
        assert res.returncode != 0, f"{allowed} template must remain trackable"
        text = (APP_ROOT / allowed).read_text(encoding="utf-8")
        assert "mongodb+srv://<" in text


def test_audit_cli_reports_cleanly_without_secrets(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MONGO_URI", raising=False)
    monkeypatch.delenv("MONGO_DB_NAME", raising=False)
    monkeypatch.delenv("WARD_ENV", raising=False)
    exit_code = audit_mongo_staging.main(["--env-file", str(tmp_path / "nonexistent.env")])
    assert exit_code == 1  # MONGO_URI unset -> clearly flagged without crashing
    out = json.loads(capsys.readouterr().out)
    assert out["env_file_exists"] is False
    assert out["gitignore"]["env_files_ignored"] is True
    assert out["audit"]["intended_staging_db"] == "c2_16_wardsense_staging"
    assert out["audit"]["live_checks_performed"] is False


def test_sync_schema_rejects_production_system_mismatched_and_override_attempts(monkeypatch):
    def forbid_client(*args, **kwargs):
        raise AssertionError("MongoClient must never be constructed for unsafe --sync-schema configuration!")

    valid_stg_uri = "mongodb+srv://stg_init:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging?retryWrites=true"
    base_env = {
        "WARD_ENV": "staging",
        "APP_ENV": "staging",
        "MONGO_DB_NAME": "c2_16_wardsense_staging",
        "MONGO_URI": valid_stg_uri,
    }

    # 1. WARD_ENV=production
    with pytest.raises(mongo.MongoConfigError, match="WARD_ENV"):
        mig.sync_target_schema(
            environ={**base_env, "WARD_ENV": "production", "APP_ENV": "staging"},
            client_factory=forbid_client,
        )

    # 2. APP_ENV=production
    with pytest.raises(mongo.MongoConfigError, match="APP_ENV"):
        mig.sync_target_schema(
            environ={**base_env, "WARD_ENV": "staging", "APP_ENV": "production"},
            client_factory=forbid_client,
        )

    # 3. Missing WARD_ENV / development override attempt
    with pytest.raises(mongo.MongoConfigError, match="WARD_ENV='staging'"):
        mig.sync_target_schema(
            environ={"MONGO_URI": valid_stg_uri, "MONGO_DB_NAME": "c2_16_wardsense_staging"},
            client_factory=forbid_client,
        )
    with pytest.raises(mongo.MongoConfigError, match="WARD_ENV"):
        mig.sync_target_schema(
            environ={**base_env, "WARD_ENV": "development", "APP_ENV": "development"},
            client_factory=forbid_client,
        )

    # 4. --db-name c2_16_wardsense and other non-staging DBs
    for bad_db in ("c2_16_wardsense", "C2_16_WARDSENSE", "admin", "local", "config", "custom_db"):
        with pytest.raises(mongo.MongoConfigError, match="c2_16_wardsense_staging"):
            mig.sync_target_schema(db_name=bad_db, environ=base_env, client_factory=forbid_client)
        with pytest.raises(mongo.MongoConfigError, match="c2_16_wardsense_staging"):
            mig.sync_target_schema(environ={**base_env, "MONGO_DB_NAME": bad_db}, client_factory=forbid_client)

    # 5. URI pointing to production database
    with pytest.raises(mongo.MongoConfigError, match="protected database"):
        mig.sync_target_schema(
            environ={
                **base_env,
                "MONGO_URI": "mongodb+srv://stg_init:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense",
            },
            client_factory=forbid_client,
        )

    # 6. URI pointing to system databases
    for sys_db in ("admin", "local", "config"):
        with pytest.raises(mongo.MongoConfigError, match="protected database"):
            mig.sync_target_schema(
                environ={
                    **base_env,
                    "MONGO_URI": f"mongodb+srv://stg_init:Pass123@c2-16-cluster.example.mongodb.net/{sys_db}",
                },
                client_factory=forbid_client,
            )

    # 7. URI / database-name mismatch
    with pytest.raises(mongo.MongoConfigError, match="does not match MONGO_DB_NAME"):
        mig.sync_target_schema(
            environ={
                **base_env,
                "MONGO_URI": "mongodb+srv://stg_init:Pass123@c2-16-cluster.example.mongodb.net/other_staging_db",
            },
            client_factory=forbid_client,
        )

    # 8. Placeholder credentials
    for bad_pw in ("<staging_password>", "<db_password>", "<password>"):
        with pytest.raises(mongo.MongoConfigError, match="placeholder"):
            mig.sync_target_schema(
                environ={
                    **base_env,
                    "MONGO_URI": f"mongodb+srv://wardsense_staging_init:{bad_pw}@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging",
                },
                client_factory=forbid_client,
            )

    # 9. CLI shell overrides calling mig.main(["--sync-schema", ...]) fail before constructing MongoClient
    monkeypatch.setattr("pymongo.MongoClient", forbid_client)
    monkeypatch.setenv("WARD_ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MONGO_URI", valid_stg_uri)
    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_wardsense")
    with pytest.raises(mongo.MongoConfigError):
        mig.main(["--sync-schema", "--db-name", "c2_16_wardsense"])
    with pytest.raises(mongo.MongoConfigError):
        mig.main(["--sync-schema", "--dry-run", "--db-name", "c2_16_wardsense"])


def test_normal_production_migration_config_remains_preserved():
    prod_cfg = mongo.MongoConfig.from_env(
        {
            "WARD_ENV": "production",
            "MONGO_URI": "mongodb+srv://prod_user:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense",
            "MONGO_DB_NAME": "c2_16_wardsense",
        }
    )
    assert prod_cfg.app_env == "production"
    assert prod_cfg.db_name == "c2_16_wardsense"


def test_permission_failures_missing_collections_and_shutdown_lifecycle(tmp_path, monkeypatch):
    # Startup permission failure (e.g., AtlasError 8000 on listCollections) closes client cleanly and avoids SQLite
    created: list[_StagingFakeClient] = []

    class _PermFailDB(_StagingFakeDatabase):
        def list_collection_names(self):
            raise OperationFailure(
                "user is not allowed to do action [listCollections] on [c2_16_wardsense_staging.]",
                code=8000,
            )

    def perm_fail_factory(uri, **kwargs):
        c = _StagingFakeClient(uri, db_factory=lambda name: _PermFailDB(name))
        created.append(c)
        return c

    monkeypatch.setenv("WARD_ENV", "staging")
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.setenv("SECRET_KEY", "test-staging-secret-key-0123456789abcdef")
    monkeypatch.setenv("MONGO_URI", "mongodb+srv://stg_user:SuperSecret@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging")
    monkeypatch.setenv("MONGO_DB_NAME", "c2_16_wardsense_staging")

    with pytest.raises(OperationFailure):
        ward_app.create_app(tmp_path / "perm_startup", mongo_client_factory=perm_fail_factory)
    assert len(created) == 1
    assert created[0].closed is True
    assert not (tmp_path / "perm_startup" / "ward.db").exists()

    # verify_target_schema_ready raises clearly on missing collections
    empty_db = _StagingFakeDatabase("c2_16_wardsense_staging", existing_cols=[])
    with pytest.raises(mig.MigrationValidationError, match="Missing required collections"):
        mig.verify_target_schema_ready(empty_db)

    # Shutdown via close_app_storage releases MongoClient cleanly, and environment switching works cleanly
    ok_client: list[_StagingFakeClient] = []

    def ok_factory(uri, **kwargs):
        c = _StagingFakeClient(uri)
        ok_client.append(c)
        return c

    stg_app = ward_app.create_app(tmp_path / "stg_life", mongo_client_factory=ok_factory)
    assert stg_app.config["STORAGE_BACKEND"] == "mongodb"
    assert stg_app.config["APP_ENV"] == "staging"
    assert ok_client[0].closed is False
    ward_app.close_app_storage(stg_app)
    assert ok_client[0].closed is True
    assert stg_app.extensions["mongo"]._client is None

    # Switching back to local sqlite development environment works cleanly
    monkeypatch.setenv("WARD_ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    sql_app = ward_app.create_app(tmp_path / "dev_sql", ai_in_background=False)
    assert sql_app.config["STORAGE_BACKEND"] == "sqlite"
    assert sql_app.config["APP_ENV"] == "development"
    assert sql_app.test_client().get("/api/health").get_json()["ok"] is True


def test_runtime_permission_failure_returns_503_without_leaking_secrets(tmp_path, monkeypatch):
    class _RuntimePermColl(_StagingFakeCollection):
        def find(self, *args, **kwargs):
            raise OperationFailure(
                "user is not allowed to do action [find] on mongodb+srv://stg_user:SuperSecret@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging",
                code=8000,
            )

    class _RuntimePermDB(_StagingFakeDatabase):
        def list_collection_names(self):
            return list(mongo.ALL_COLLECTIONS)

        def __getitem__(self, col_name: str):
            if col_name == "assets":
                return _RuntimePermColl(col_name)
            return super().__getitem__(col_name)

    monkeypatch.setenv("WARD_ENV", "staging")
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.setenv("SECRET_KEY", "test-staging-secret-key-0123456789abcdef")
    monkeypatch.setenv("MONGO_URI", "mongodb+srv://stg_user:SuperSecret@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging")

    app = ward_app.create_app(
        tmp_path / "rt_perm",
        mongo_client_factory=lambda u, **kw: _StagingFakeClient(u, db_factory=lambda n: _RuntimePermDB(n)),
        user_repo=type("StubUserRepo", (), {
            "get_active_session_user": staticmethod(lambda uid, **_kw: {"id": uid, "user_id": uid, "role": "employee", "name": "Officer", "username": "officer"}),
        })(),
    )
    try:
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["uid"] = "USR-0001"
        res = client.get("/api/assets")
        assert res.status_code == 503
        body = res.get_data(as_text=True)
        assert res.get_json() == {"error": "Database service temporarily unavailable."}
        assert "SuperSecret" not in body
        assert "c2-16-cluster" not in body
    finally:
        ward_app.close_app_storage(app)


def test_deployment_artifacts_wsgi_and_gitignore_security(tmp_path, monkeypatch):
    # Verify WSGI module starts cleanly in SQLite mode without requiring live network
    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("WARD_ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "wsgi_data"))
    import run as run_mod
    monkeypatch.setattr(run_mod, "_load_env", lambda: None)

    wsgi_mod = importlib.reload(importlib.import_module("wsgi"))
    client = wsgi_mod.app.test_client()
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.get_json()["ok"] is True
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200

    # Verify explicit SECRET_KEY stays consistent across workers / distinct DATA_DIRs
    monkeypatch.setenv("SECRET_KEY", "shared-explicit-production-secret-key-0123456789")
    app_a = ward_app.create_app(tmp_path / "worker_a", ai_in_background=False)
    app_b = ward_app.create_app(tmp_path / "worker_b", ai_in_background=False)
    assert app_a.config["SECRET_KEY"] == "shared-explicit-production-secret-key-0123456789"
    assert app_a.config["SECRET_KEY"] == app_b.config["SECRET_KEY"]

    # Verify gunicorn.conf.py defaults and WEB_CONCURRENCY configurability
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    gconf: dict[str, object] = {}
    exec((APP_ROOT / "gunicorn.conf.py").read_text(encoding="utf-8"), gconf)
    assert gconf["workers"] == 1
    assert gconf["worker_class"] == "gthread"
    assert gconf["threads"] == 4
    monkeypatch.setenv("WEB_CONCURRENCY", "3")
    gconf_override: dict[str, object] = {}
    exec((APP_ROOT / "gunicorn.conf.py").read_text(encoding="utf-8"), gconf_override)
    assert gconf_override["workers"] == 3

    # Verify deployment files contain placeholders only (no real secrets or credentials)
    repo_root = APP_ROOT.parent
    deploy_files = [
        repo_root / "render.yaml",
        repo_root / "docs" / "DEPLOYMENT.md",
        APP_ROOT / "Dockerfile",
        APP_ROOT / "gunicorn.conf.py",
        APP_ROOT / "requirements.txt",
    ]
    for path in deploy_files:
        assert path.is_file(), f"Missing deployment artifact: {path}"
        text = path.read_text(encoding="utf-8")
        assert "v1jlvso" not in text
    assert "gunicorn" in (APP_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    dockerfile_text = (APP_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=frontend-builder /build/static/app.js ./static/app.js" in dockerfile_text
    assert "COPY --from=frontend-builder /build/static/app.css ./static/app.css" in dockerfile_text
    render_text = (repo_root / "render.yaml").read_text(encoding="utf-8")
    assert "npm ci --include=dev && npm run build" in render_text
    assert "SECRET_KEY" in render_text
    assert "/tmp/ward-data" in (repo_root / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")

    # Verify all required sensitive/generated patterns are ignored by .gitignore
    for ignored in (
        ".env",
        ".env.staging",
        ".env.local",
        "ward.db",
        "backup.sqlite",
        "debug.log",
        "dump.archive",
        "data/sample.json",
        "backups/bak.zip",
        "logs/app.log",
        "venv/bin/python",
    ):
        res = subprocess.run(["git", "check-ignore", "-q", ignored], cwd=str(APP_ROOT), check=False)
        assert res.returncode == 0, f"{ignored} must be ignored by .gitignore"


def test_audit_recognizes_native_mongodb_text_index_and_catches_weight_mismatches():
    schemas = mongo.build_collection_schemas()
    indexes = mongo.build_collection_indexes()
    existing_cols = [
        {
            "name": col,
            "options": {
                "validator": {"$jsonSchema": schemas[col]},
                "validationLevel": "strict",
                "validationAction": "error",
            },
        }
        for col in mongo.ALL_COLLECTIONS
    ]

    full_idx_map: dict[str, dict[str, dict]] = {}
    for col, models in indexes.items():
        col_indexes: dict[str, dict] = {"_id_": {"v": 2, "key": [("_id", 1)]}}
        for model in models:
            doc = model.document
            idx_name = doc["name"]
            if idx_name == "txt_assets_search":
                # Native MongoDB Atlas representation using _fts / _ftsx + weights
                col_indexes[idx_name] = {
                    "v": 2,
                    "key": [("_fts", "text"), ("_ftsx", 1)],
                    "weights": {"asset_id": 1, "asset_name": 1, "location_name": 1},
                    "default_language": "english",
                    "language_override": "language",
                    "textIndexVersion": 3,
                }
            else:
                entry = {"v": 2, "key": list(doc["key"].items())}
                if doc.get("unique"):
                    entry["unique"] = True
                if "partialFilterExpression" in doc:
                    entry["partialFilterExpression"] = doc["partialFilterExpression"]
                if "sparse" in doc:
                    entry["sparse"] = doc["sparse"]
                col_indexes[idx_name] = entry
        full_idx_map[col] = col_indexes

    env = {
        "WARD_ENV": "staging",
        "STORAGE_BACKEND": "mongodb",
        "ENABLE_SCHEDULER": "0",
        "MONGO_URI": "mongodb+srv://stg_user:Pass123@c2-16-cluster.example.mongodb.net/c2_16_wardsense_staging",
        "MONGO_DB_NAME": "c2_16_wardsense_staging",
    }

    def ok_factory(uri, **kwargs):
        return _StagingFakeClient(
            uri,
            db_factory=lambda name: _StagingFakeDatabase(
                name,
                roles=[{"role": "readWrite", "db": mongo.STAGING_DB_NAME}],
                existing_cols=existing_cols,
                index_overrides=full_idx_map,
            ),
        )

    clean = mongo.audit_staging_target(env, perform_live_checks=True, client_factory=ok_factory)
    readiness = clean["schema_readiness"]
    assert readiness["missing_collections"] == []
    assert readiness["validator_mismatches"] == []
    assert readiness["missing_indexes"] == {}
    assert readiness["index_conflicts"] == []
    assert readiness["init_database_safe_to_run"] is True
    assert readiness["expected_non_id_indexes_total"] == 58

    # Mismatched weights (e.g., missing 'location_name') or wrong unique/partial filter must still flag a conflict
    bad_idx_map = {
        **full_idx_map,
        "assets": {
            **full_idx_map["assets"],
            "txt_assets_search": {
                "v": 2,
                "key": [("_fts", "text"), ("_ftsx", 1)],
                "weights": {"asset_id": 1, "asset_name": 1},
            },
        },
        "work_orders": {
            **full_idx_map["work_orders"],
            "uidx_work_orders_active_standard_per_asset": {
                "v": 2,
                "key": [("asset_id", 1)],
                "unique": True,
                "partialFilterExpression": {"is_active_standard_order": False},
            },
        },
    }

    def bad_factory(uri, **kwargs):
        return _StagingFakeClient(
            uri,
            db_factory=lambda name: _StagingFakeDatabase(
                name,
                roles=[{"role": "readWrite", "db": mongo.STAGING_DB_NAME}],
                existing_cols=existing_cols,
                index_overrides=bad_idx_map,
            ),
        )

    mismatched = mongo.audit_staging_target(env, perform_live_checks=True, client_factory=bad_factory)
    assert {"collection": "assets", "index": "txt_assets_search"} in mismatched["schema_readiness"]["index_conflicts"]
    assert {"collection": "work_orders", "index": "uidx_work_orders_active_standard_per_asset"} in mismatched["schema_readiness"]["index_conflicts"]
    assert mismatched["schema_readiness"]["init_database_safe_to_run"] is False


