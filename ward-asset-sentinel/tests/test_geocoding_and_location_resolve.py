"""Tests for dynamic reverse geocoding, nearby registered assets, and unmatched location reporting."""
from __future__ import annotations

import os
import pytest

from seed import seed
from tests.test_phase3b1_mongo import FakeMongoManager, StrictInMemoryDatabase, _login as _mongo_login, _seed_migrated_baseline
from tests.test_phase3b2_mongo import FakeGridFSBucket, _seed_phase3b2_extras
from ward import db, geocoding
from ward.app import close_app_storage, create_app

H = {"X-Ward": "1"}


@pytest.fixture
def sqlite_app(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("GEO_REVERSE_DISABLED", "0")
    geocoding.clear_reverse_geocode_cache()
    app = create_app(tmp_path, ai_in_background=False)
    con = db.connect(app.config["DB"])
    seed(con)
    con.commit()
    con.close()
    return app


def _login_sqlite(app, username):
    client = app.test_client()
    password = "tech12345" if username in ("electric", "civil", "pump") else f"{username}123"
    assert client.post("/api/login", json={"username": username, "password": password}, headers=H).status_code == 200
    return client


def test_dynamic_reverse_geocoding_three_visakhapatnam_coords_and_privacy_hygiene():
    geocoding.clear_reverse_geocode_cache()
    observed_urls: list[str] = []

    samples = {
        (17.7143, 83.3237): {
            "display_name": "Beach Road, Pandurangapuram, Visakhapatnam, Andhra Pradesh, 530003, India",
            "address": {
                "road": "Beach Road",
                "neighbourhood": "Pandurangapuram",
                "city": "Visakhapatnam",
                "state": "Andhra Pradesh",
                "postcode": "530003",
                "country_code": "in",
            },
        },
        (17.7385, 83.3340): {
            "display_name": "MVP Main Road, MVP Colony, Visakhapatnam, Andhra Pradesh, 530017, India",
            "address": {
                "road": "MVP Main Road",
                "suburb": "MVP Colony",
                "city": "Visakhapatnam",
                "state": "Andhra Pradesh",
                "postcode": "530017",
                "country_code": "in",
            },
        },
        (17.8190, 83.3560): {
            "display_name": "NH16 Service Road, Madhurawada, Visakhapatnam, Andhra Pradesh, 530048, India",
            "address": {
                "road": "NH16 Service Road",
                "neighbourhood": "Madhurawada",
                "city": "Visakhapatnam",
                "state": "Andhra Pradesh",
                "postcode": "530048",
                "country_code": "in",
            },
        },
    }

    def fake_fetcher(lat, lng, *, url, user_agent, timeout):
        assert "WardSense" in user_agent
        observed_urls.append(f"{url}?lat={lat}&lon={lng}")
        key = min(samples.keys(), key=lambda k: abs(k[0] - lat) + abs(k[1] - lng))
        return samples[key]

    r1 = geocoding.reverse_geocode(17.7143, 83.3237, fetcher=fake_fetcher)
    r2 = geocoding.reverse_geocode(17.7385, 83.3340, fetcher=fake_fetcher)
    r3 = geocoding.reverse_geocode(17.8190, 83.3560, fetcher=fake_fetcher)
    r1_cached = geocoding.reverse_geocode(17.7143, 83.3237, fetcher=fake_fetcher)

    assert r1["address_available"] and "Pandurangapuram" in r1["formatted_address"]
    assert r2["address_available"] and "MVP Colony" in r2["formatted_address"]
    assert r3["address_available"] and "Madhurawada" in r3["formatted_address"]
    assert len({r1["formatted_address"], r2["formatted_address"], r3["formatted_address"]}) == 3
    assert r1_cached["cached"] is True
    assert len(observed_urls) == 3  # 4th call served from cache

    def failing_fetcher(*args, **kwargs):
        raise TimeoutError("upstream timeout")

    fallback = geocoding.reverse_geocode(17.7999, 83.3999, fetcher=failing_fetcher)
    assert fallback["ok"] is False
    assert fallback["address_available"] is False
    assert fallback["formatted_address"] is None
    assert fallback["fallback_text"] == geocoding.FALLBACK_ADDRESS_TEXT

    # Opt-out privacy mode never invokes external fetcher
    opted_out = geocoding.reverse_geocode(
        17.7555,
        83.3111,
        fetcher=lambda *a, **k: (_ for _ in ()).throw(AssertionError("External fetcher called during opt-out")),
        skip_geocode=True,
    )
    assert opted_out["opted_out"] is True
    assert opted_out["source"] == "opted_out"
    assert opted_out["fallback_text"] == geocoding.OPTED_OUT_TEXT


def test_global_rate_limit_shared_cache_and_provider_switch(tmp_path, monkeypatch):
    from tests.test_phase3b1_mongo import StrictInMemoryDatabase

    geocoding.clear_reverse_geocode_cache()
    db_path = tmp_path / "geo.db"
    db.init(str(db_path))
    con = db.connect(str(db_path))
    store = geocoding.SqliteGeoStore(con)

    calls = 0
    slept = []

    def fake_fetcher(lat, lng, *, url, user_agent, timeout, api_key=""):
        nonlocal calls
        calls += 1
        return {
            "display_name": "Beach Road, Visakhapatnam, Andhra Pradesh",
            "address": {"road": "Beach Road", "city": "Visakhapatnam", "state": "Andhra Pradesh"},
        }

    # Two distinct instances/calls without shared L1 cache hit shared SqliteGeoStore L2 cache
    res1 = geocoding.reverse_geocode(
        17.7143, 83.3237, fetcher=fake_fetcher, shared_store=store, sleep_fn=slept.append, now_ms_fn=lambda: 10000
    )
    assert res1["address_available"] is True
    assert calls == 1

    geocoding.clear_reverse_geocode_cache()  # Wipe L1 process-local cache to simulate second worker/instance
    res2 = geocoding.reverse_geocode(17.7143, 83.3237, fetcher=fake_fetcher, shared_store=store)
    assert res2["address_available"] is True
    assert res2["shared_cache"] is True
    assert calls == 1  # Zero second outbound request!

    # Shared MongoDB global rate-limiter slot reservation passes StrictInMemoryDatabase validation & enforces pacing
    strict_db = StrictInMemoryDatabase("geo_rate_test")
    m_store = geocoding.MongoGeoStore(strict_db)
    slot1 = m_store.acquire_rate_slot(now_ms=10000)
    slot2 = m_store.acquire_rate_slot(now_ms=10100)
    slot3 = m_store.acquire_rate_slot(now_ms=10200)
    slot4 = m_store.acquire_rate_slot(now_ms=10250)  # > max_wait_ms (2200) -> sheds burst cleanly
    assert slot1 == 0
    assert slot2 >= 900
    assert slot3 >= 1900
    assert slot4 is None

    # Provider switch to disabled
    monkeypatch.setenv("GEO_PROVIDER", "disabled")
    disabled_res = geocoding.reverse_geocode(17.7385, 83.3340)
    assert disabled_res["source"] == "disabled"
    assert disabled_res["address_available"] is False
    con.close()


def test_location_resolve_endpoint_and_unmatched_complaint_sqlite(sqlite_app, monkeypatch):
    def fake_reverse(lat, lng, **kwargs):
        return {
            "ok": True,
            "address_available": True,
            "formatted_address": "RK Beach Road, Pandurangapuram, Visakhapatnam, Andhra Pradesh",
            "display_name": "RK Beach Road, Pandurangapuram, Visakhapatnam",
            "fallback_text": None,
            "components": {"road": "RK Beach Road", "neighbourhood": "Pandurangapuram", "city": "Visakhapatnam", "state": "Andhra Pradesh"},
            "source": "nominatim",
            "cached": False,
        }

    monkeypatch.setattr(geocoding, "reverse_geocode", fake_reverse)
    citizen = _login_sqlite(sqlite_app, "citizen")
    officer = _login_sqlite(sqlite_app, "officer")
    admin = _login_sqlite(sqlite_app, "admin")

    # 1. Visakhapatnam coordinate has NO Bengaluru assets within 500m
    res_vizag = citizen.get("/api/location/resolve?lat=17.7143&lng=83.3237&radius_m=500")
    assert res_vizag.status_code == 200
    body_vizag = res_vizag.get_json()
    assert body_vizag["address_available"] is True
    assert "Pandurangapuram" in body_vizag["formatted_address"]
    assert body_vizag["nearby_assets"] == []

    # 2. Coordinate near seeded SL-014 (Bengalurum map_x=180, map_y=120 -> 12.9765, 77.5872) finds registered assets nearby
    con = db.connect(sqlite_app.config["DB"])
    row = con.execute("SELECT map_x, map_y FROM assets WHERE id='SL-014'").fetchone()
    con.close()
    from ward import service
    a_lat, a_lng = service.to_geo(row["map_x"], row["map_y"])
    res_near = citizen.get(f"/api/location/resolve?lat={a_lat}&lng={a_lng}&radius_m=500")
    assert res_near.status_code == 200
    nearby_ids = [a["id"] for a in res_near.get_json()["nearby_assets"]]
    assert "SL-014" in nearby_ids
    assert res_near.get_json()["nearby_assets"][0]["distance_m"] == 0

    # 3. Citizen submits general complaint at Visakhapatnam with No matched asset
    create_res = citizen.post(
        "/api/complaints",
        data={
            "asset_id": "",
            "text": "Broken footpath drain cover near RK Beach promenade",
            "lat": "17.7143",
            "lng": "83.3237",
            "reported_address": "RK Beach Road, Pandurangapuram, Visakhapatnam, Andhra Pradesh",
            "issue_category": "Drain",
        },
        headers=H,
    )
    assert create_res.status_code == 201
    cid = create_res.get_json()["id"]

    # 4. Verify persistence across Citizen, Officer, Admin, and CSV export
    for client in (citizen, officer, admin):
        items = client.get("/api/complaints").get_json()
        match = next((c for c in items if c["id"] == cid), None)
        assert match is not None
        assert match["asset_id"] is None
        assert match["match_review_required"] is True
        assert abs(match["lat"] - 17.7143) < 1e-4
        assert abs(match["lng"] - 83.3237) < 1e-4
        assert "Pandurangapuram" in match["reported_address"]
        assert "Pandurangapuram" in match["place"]

    csv_res = admin.get("/api/settings/export/complaints")
    assert csv_res.status_code == 200
    assert "Pandurangapuram" in csv_res.get_data(as_text=True)


def test_location_resolve_and_unmatched_complaint_strict_mongodb(tmp_path, monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "mongodb")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    fake_db = StrictInMemoryDatabase("c2_16_test")
    fake_mgr = FakeMongoManager(fake_db)
    fake_bucket = FakeGridFSBucket()
    _seed_migrated_baseline(fake_mgr.db)
    _seed_phase3b2_extras(fake_mgr.db, fake_bucket)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler=False,
        mongo_manager=fake_mgr,
        verify_mongo_on_startup=False,
        gridfs_bucket_factory=lambda _db: fake_bucket,
    )

    def fake_reverse(lat, lng, **kwargs):
        return {
            "ok": True,
            "address_available": True,
            "formatted_address": "MVP Main Road, MVP Colony, Visakhapatnam, Andhra Pradesh",
            "display_name": "MVP Main Road, MVP Colony, Visakhapatnam",
            "fallback_text": None,
            "components": {"road": "MVP Main Road", "neighbourhood": "MVP Colony", "city": "Visakhapatnam"},
            "source": "nominatim",
            "cached": False,
        }

    monkeypatch.setattr(geocoding, "reverse_geocode", fake_reverse)
    try:
        citizen, _ = _mongo_login(app, "citizen", "citizen123")
        officer, _ = _mongo_login(app, "officer", "officer123")
        admin, _ = _mongo_login(app, "admin", "admin123")

        res = citizen.get("/api/location/resolve?lat=17.7385&lng=83.3340&radius_m=500")
        assert res.status_code == 200
        data = res.get_json()
        assert data["nearby_assets"] == []
        assert "MVP Colony" in data["formatted_address"]

        # Privacy opt-out skips external geocoding cleanly while still checking local assets
        monkeypatch.undo()
        opt_out_res = citizen.get("/api/location/resolve?lat=17.7385&lng=83.3340&radius_m=500&skip_geocode=1")
        assert opt_out_res.status_code == 200
        opt_out_data = opt_out_res.get_json()
        assert opt_out_data["opted_out"] is True
        assert opt_out_data["address_available"] is False
        assert opt_out_data["source"] == "opted_out"
        assert opt_out_data["nearby_assets"] == []

        post_res = citizen.post(
            "/api/complaints",
            data={
                "asset_id": "",
                "text": "Unlit intersection near MVP Colony circle",
                "lat": "17.7385",
                "lng": "83.3340",
                "reported_address": data["formatted_address"],
                "issue_category": "Streetlight",
            },
            headers=H,
        )
        assert post_res.status_code == 201
        cid = post_res.get_json()["id"]

        for client in (citizen, officer, admin):
            items = client.get("/api/complaints").get_json()
            rec = next((c for c in items if c["id"] == cid), None)
            assert rec is not None
            assert rec["asset_id"] is None
            assert rec["match_review_required"] is True
            assert "MVP Colony" in rec["reported_address"]
            assert abs(rec["lat"] - 17.7385) < 1e-4
            assert abs(rec["lng"] - 83.3340) < 1e-4

        csv_res = admin.get("/api/settings/export/complaints")
        assert csv_res.status_code == 200
        assert "MVP Colony" in csv_res.get_data(as_text=True)
    finally:
        close_app_storage(app)


@pytest.mark.skipif(
    not (
        os.environ.get("MONGO_TEST_URI")
        and os.environ.get("MONGO_TEST_DB_NAME")
        and os.environ.get("MONGO_TEST_DB_NAME") != "c2_16_wardsense"
    ),
    reason="MONGO_TEST_URI and isolated non-production MONGO_TEST_DB_NAME required for live MongoDB unmatched-complaint write test.",
)
def test_live_isolated_mongodb_unmatched_complaint_write_path(tmp_path):
    from ward import mongo as ward_mongo

    cfg = ward_mongo.MongoConfig(
        uri=os.environ["MONGO_TEST_URI"],
        db_name=os.environ["MONGO_TEST_DB_NAME"],
    )
    mgr = ward_mongo.MongoManager(cfg)
    try:
        mgr.init_database(update_validators=True, create_indexes=True)
        doc = {
            "complaint_id": f"CMP-TEST-{os.getpid()}",
            "citizen_id": "USR-TEST",
            "asset_id": None,
            "area_id": None,
            "location_name": "Beach Road, Visakhapatnam",
            "ward": None,
            "location": {"type": "Point", "coordinates": [83.3237, 17.7143]},
            "description": "Isolated schema write verification",
            "category": "Streetlight",
            "ai_urgency": None,
            "matching_confidence": None,
            "match_review_required": True,
            "safety_hazard": False,
            "duplicate_of_complaint_id": None,
            "canonical_complaint_id": f"CMP-TEST-{os.getpid()}",
            "linked_work_order_id": None,
            "photo_attachment_ids": [],
            "status": "pending_asset_match",
            "migration_warnings": [],
            "reported_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            "resolved_at": None,
        }
        mgr.db["complaints"].insert_one(doc)
        loaded = mgr.db["complaints"].find_one({"complaint_id": doc["complaint_id"]})
        assert loaded is not None and loaded["match_review_required"] is True
        mgr.db["complaints"].delete_one({"complaint_id": doc["complaint_id"]})
    finally:
        mgr.close()
