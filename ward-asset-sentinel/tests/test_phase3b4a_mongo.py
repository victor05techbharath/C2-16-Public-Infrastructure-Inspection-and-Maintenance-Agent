"""Comprehensive Phase 3B-4A tests for MongoDB GET /api/overview, GET /api/analytics, and GET /api/log."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import uuid

import pytest
from pymongo.errors import OperationFailure

from tests.test_phase3b1_mongo import (
    FakeMongoManager,
    H,
    StrictInMemoryDatabase,
    _login,
    _seed_migrated_baseline,
)
from tests.test_phase3b2_mongo import FakeGridFSBucket, _seed_phase3b2_extras
from tests.test_phase3b3_mongo import _seed_phase3b3_orders
from ward import db as sqlite_db, mongo, risk, service
from ward.app import close_app_storage, create_app


@pytest.fixture
def phase3b4a_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    db = StrictInMemoryDatabase()
    bucket = FakeGridFSBucket()
    _seed_migrated_baseline(db)
    _seed_phase3b2_extras(db, bucket)
    _seed_phase3b3_orders(db)
    mgr = FakeMongoManager(db)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
        gridfs_bucket_factory=lambda _db: bucket,
    )
    yield app, db, bucket, mgr, tmp_path
    close_app_storage(app)


@pytest.fixture
def empty_mongo_env(tmp_path, monkeypatch):
    for var in ("MONGO_URI", "MONGO_DB_NAME", "MONGO_TEST_URI", "MONGO_TEST_DB_NAME", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    db = StrictInMemoryDatabase()
    # Keep only users & minimal policy/area so authenticated staff/admin clients can call endpoints against empty operational collections
    _seed_migrated_baseline(db)
    for col in ("assets", "complaints", "work_orders", "asset_events", "agent_logs", "maintenance_history", "inspections"):
        db[col].docs.clear()
    mgr = FakeMongoManager(db)
    app = create_app(
        tmp_path,
        ai_in_background=False,
        storage_backend="mongodb",
        enable_scheduler="0",
        mongo_manager=mgr,
        verify_mongo_on_startup=False,
    )
    yield app, db, tmp_path
    close_app_storage(app)


def _insert_asset(
    db: StrictInMemoryDatabase,
    *,
    asset_id: str,
    asset_type: str = "road",
    condition_rating: int = 1,
    criticality: int = 2,
    exposed_location: bool = False,
    age_days: int = 400,
    last_inspected_days_ago: int = 10,
    expected_life_years: int = 15,
    confirmed_failures: int = 0,
):
    now = datetime.now(timezone.utc)
    doc = {
        "asset_id": asset_id,
        "asset_type": asset_type,
        "poc_deep_focus": True,
        "asset_name": f"Asset {asset_id}",
        "location_name": "Ward Lane",
        "ward": "Ward Demo",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.59, 12.97]},
        "coordinate_provenance": "synthetic_grid",
        "installed_on": now - timedelta(days=age_days),
        "replaced_on": None,
        "expected_life_years": expected_life_years,
        "criticality": criticality,
        "exposed_location": exposed_location,
        "location_risk_factor": 1.0 if exposed_location else 0.0,
        "status": "active",
        "condition_rating": condition_rating,
        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
        "last_inspected_at": now - timedelta(days=last_inspected_days_ago),
        "next_inspection_due": now - timedelta(days=5) if last_inspected_days_ago > 300 else now + timedelta(days=60),
        "latest_risk": {
            "score": 10,
            "band": "Low",
            "recurring_failure": False,
            "criticality_floor_applied": False,
            "calculated_at": now,
            "explanation": "Seed baseline",
        },
        "open_make_safe_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    db["assets"].insert_one(doc)
    for idx in range(confirmed_failures):
        db["maintenance_history"].insert_one({
            "maintenance_id": f"MNT-{asset_id}-{idx}",
            "failure_id": f"FAIL-{asset_id}-{idx}",
            "asset_id": asset_id,
            "area_id": "AREA-WARD-DEMO",
            "record_type": "confirmed_failure",
            "work_order_id": None,
            "occurred_at": now - timedelta(days=10 + idx * 10),
            "safety_hazard": False,
            "counts_toward_recurrence": True,
            "failure_status": "open",
            "summary": f"Confirmed failure {idx + 1}",
        })


def _insert_complaint(
    db: StrictInMemoryDatabase,
    *,
    complaint_id: str,
    asset_id: str = "SL-014",
    status: str = "open",
    reported_at: datetime,
    resolved_at: datetime | None = None,
):
    db["complaints"].insert_one({
        "complaint_id": complaint_id,
        "citizen_id": "USR-00001",
        "asset_id": asset_id,
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.59, 12.97]},
        "description": f"Complaint {complaint_id}",
        "match_review_required": False,
        "safety_hazard": False,
        "photo_attachment_ids": [],
        "status": status,
        "reported_at": reported_at,
        "resolved_at": resolved_at,
    })


def _insert_event(
    db: StrictInMemoryDatabase,
    *,
    history_id: str,
    event_type: str,
    event_ref: str,
    timestamp: datetime,
    asset_id: str = "SL-014",
):
    db["asset_events"].insert_one({
        "history_id": history_id,
        "asset_id": asset_id,
        "area_id": "AREA-WARD-DEMO",
        "event_type": event_type,
        "event_ref": event_ref,
        "actor_id": "USR-00002",
        "actor_name": "Ward officer",
        "timestamp": timestamp,
        "summary": f"{event_type} {event_ref}",
    })


# ---------------------------------------------------------------------------
# A. GET /api/overview
# ---------------------------------------------------------------------------


def test_mongo_overview_metrics_team_load_semantics_rbac_and_empty_state(phase3b4a_env, empty_mongo_env):
    app, db, _, _, _ = phase3b4a_env
    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    # RBAC: @need(*STAFF)
    assert app.test_client().get("/api/overview").status_code == 401
    assert cit.get("/api/overview").status_code == 403
    assert tech.get("/api/overview").status_code == 403

    now = datetime.now(timezone.utc)
    today_midnight_utc = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)

    # Insert authentic domain assets whose live deterministic risk & due dates are known:
    # - SL-014 (migrated baseline): score >= 50, recurring True, overdue True
    # - SL-022 (migrated baseline): score < 25 (Low), recurring False, overdue False
    # - RD-050: degraded road (cond=5, crit=5, exposed=True, 3 confirmed failures -> score>=50, recurring=True, last_inspected=400d ago -> overdue)
    # - RD-049: low-risk recent road (cond=1, crit=2 -> Low, last_inspected=5d ago -> NOT overdue)
    _insert_asset(
        db,
        asset_id="RD-050",
        condition_rating=5,
        criticality=5,
        exposed_location=True,
        age_days=int(15 * 365.25),
        last_inspected_days_ago=400,
        confirmed_failures=3,
    )
    _insert_asset(
        db,
        asset_id="RD-049",
        condition_rating=1,
        criticality=2,
        exposed_location=False,
        age_days=200,
        last_inspected_days_ago=5,
    )

    # Add Electrical crew orders across statuses:
    # - WO-00001 (migrated baseline): status='assigned', Electrical crew
    # - WO-00004: status='in_progress', Electrical crew
    # - WO-00005: status='review', work_order_type='make_safe', Electrical crew
    # Note: WO-00002 is queued (unassigned); WO-00003 is closed.
    for wo_id, lid, wo_type, active_std, status in (
        ("WO-00004", 4, "repair", False, "in_progress"),
        ("WO-00005", 5, "make_safe", False, "review"),
    ):
        db["work_orders"].insert_one({
            "work_order_id": wo_id,
            "legacy_order_id": lid,
            "asset_id": "RD-050",
            "area_id": "AREA-WARD-DEMO",
            "work_order_type": wo_type,
            "is_active_standard_order": active_std,
            "source": "safety_exception" if wo_type == "make_safe" else "complaint",
            "source_complaint_ids": [],
            "priority": "High",
            "risk_score_at_creation": 60,
            "risk_band_at_creation": "High",
            "reason": "Test status separation",
            "safety_hazard": wo_type == "make_safe",
            "escalated": False,
            "is_overdue": False,
            "status": status,
            "assignee_id": "USR-00004",
            "supervisor_id": "USR-00002",
            "legacy_team_name": "Electrical crew",
            "assignment_override": None,
            "progress_updates": [],
            "completion_evidence": None,
            "verification": {"supervisor_approval_required": True},
            "rejection_history": [],
            "created_at": now,
            "due_date": today_midnight_utc + timedelta(days=3),
        })

    # Verify both employee & admin get exact schema
    for client in (emp, adm):
        res = client.get("/api/overview")
        assert res.status_code == 200
        data = res.get_json()
        assert set(data.keys()) == {"high_risk", "recurring", "overdue", "open_orders", "teams"}

    # Check exact numbers against live assets: SL-014 + RD-050 high_risk/recurring; only RD-050 is overdue (SL-014 due +20d)
    assert data["high_risk"] == 2
    assert data["recurring"] == 2
    assert data["overdue"] == 1
    # Open orders: WO-00001 (assigned), WO-00002 (queued), WO-00004 (in_progress), WO-00005 (make_safe review); excludes WO-00003 (closed)
    assert data["open_orders"] == 4

    # Direct boundary check on build_overview() for score=50 vs score=49 (band="High"), today boundary, and missing optional fields
    from ward.repositories import CounterRepo
    from ward.workflow_mongo import MongoWorkflowService
    wf = MongoWorkflowService(db, CounterRepo(db))
    today_iso = today_midnight_utc.date().isoformat()
    yest_iso = (today_midnight_utc.date() - timedelta(days=1)).isoformat()
    bound = wf.build_overview(
        assets=[
            {"id": "A1", "risk": {"score": 50, "band": "High", "recurring": True}, "next_inspection": yest_iso},
            {"id": "A2", "risk": {"score": 49, "band": "High", "recurring": False}, "next_inspection": today_iso},
            {"id": "A3", "risk": None, "next_inspection": None},
        ]
    )
    assert bound["high_risk"] == 1
    assert bound["recurring"] == 1
    assert bound["overdue"] == 1

    # /api/overview teams count ONLY status='assigned' (1), whereas /api/work-order-teams counts active statuses (3)
    elec_overview = next(t for t in data["teams"] if t["name"] == "Electrical crew")
    assert elec_overview["load"] == 1
    assert elec_overview["available_capacity"] == elec_overview["capacity"] - 1

    teams_res = adm.get("/api/work-order-teams")
    assert teams_res.status_code == 200
    elec_dispatch = next(t for t in teams_res.get_json() if t["name"] == "Electrical crew")
    assert elec_dispatch["load"] == 3
    assert elec_dispatch["available_capacity"] == elec_dispatch["capacity"] - 3

    # Empty collections return clean zeros
    e_app, _, _ = empty_mongo_env
    e_emp, _ = _login(e_app, "officer", "officer123")
    e_res = e_emp.get("/api/overview")
    assert e_res.status_code == 200
    e_data = e_res.get_json()
    assert e_data["high_risk"] == 0
    assert e_data["recurring"] == 0
    assert e_data["overdue"] == 0
    assert e_data["open_orders"] == 0
    assert isinstance(e_data["teams"], list) and all(t["load"] == 0 for t in e_data["teams"])


# ---------------------------------------------------------------------------
# B. GET /api/analytics
# ---------------------------------------------------------------------------


def test_mongo_analytics_metrics_utc_resolution_trend_dedup_rbac_and_empty_state(phase3b4a_env, empty_mongo_env):
    app, db, _, _, _ = phase3b4a_env
    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    # RBAC
    assert app.test_client().get("/api/analytics").status_code == 401
    assert cit.get("/api/analytics").status_code == 403
    assert tech.get("/api/analytics").status_code == 403

    # Add assets covering High/Critical, Medium (water_pump criticality floor), and Low bands
    now = datetime.now(timezone.utc)
    _insert_asset(
        db,
        asset_id="RD-HIGH",
        condition_rating=5,
        criticality=5,
        exposed_location=True,
        age_days=int(15 * 365.25),
        last_inspected_days_ago=400,
        confirmed_failures=3,
    )
    _insert_asset(
        db,
        asset_id="WP-MED",
        asset_type="water_pump",
        condition_rating=2,
        criticality=3,
        exposed_location=False,
        age_days=300,
        last_inspected_days_ago=5,
        confirmed_failures=1,
    )

    # Clear baseline complaints/events and insert tightly controlled UTC + offset + duplicate scenarios
    db["complaints"].docs.clear()
    db["asset_events"].docs.clear()

    ist = timezone(timedelta(hours=5, minutes=30))
    # CMP-A: resolved, UTC vs IST midnight edge (2026-12-01 01:30+05:30 == 2026-11-30 20:00Z):
    # stored directly with +05:30 tzinfo to confirm UTC normalization -> 2026-11-30 to 2026-12-03 == 3 days
    db["complaints"].docs.append({
        "complaint_id": "CMP-A",
        "citizen_id": "USR-00001",
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "location": {"type": "Point", "coordinates": [77.59, 12.97]},
        "description": "Complaint CMP-A",
        "match_review_required": False,
        "safety_hazard": False,
        "photo_attachment_ids": [],
        "status": "resolved",
        "reported_at": datetime(2026, 12, 1, 1, 30, tzinfo=ist),
        "resolved_at": datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc),
    })
    # CMP-B: resolved with negative skew (resolved_at < reported_at) -> clamped to 0 days
    _insert_complaint(
        db,
        complaint_id="CMP-B",
        status="resolved",
        reported_at=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
        resolved_at=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc),
    )
    # CMP-C: status='resolved' with resolved_at=None -> still counts in resolved, ignored for duration denominator
    _insert_complaint(
        db,
        complaint_id="CMP-C",
        status="resolved",
        reported_at=datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc),
        resolved_at=None,
    )
    # CMP-D: open pending complaint
    _insert_complaint(
        db,
        complaint_id="CMP-D",
        status="open",
        reported_at=datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
        resolved_at=None,
    )

    # Trend buckets match exact UTC bucket formula: (today.replace(day=1) - timedelta(days=offset*28)).replace(day=1)
    today_date = now.date()
    curr_month_dt = datetime(today_date.year, today_date.month, 10, 12, 0, tzinfo=timezone.utc)
    prev_month_anchor = (today_date.replace(day=1) - timedelta(days=28)).replace(day=1)
    prev_month_dt = datetime(prev_month_anchor.year, prev_month_anchor.month, 15, 12, 0, tzinfo=timezone.utc)
    old_month_dt = datetime(today_date.year - 2, 1, 5, 12, 0, tzinfo=timezone.utc)

    # Inspections: 2 in current month, 1 in previous month, 1 old (outside 6-month window)
    _insert_event(db, history_id="HIST-I1", event_type="inspection", event_ref="INS-1", timestamp=curr_month_dt)
    _insert_event(db, history_id="HIST-I2", event_type="inspection", event_ref="INS-2", timestamp=curr_month_dt)
    _insert_event(db, history_id="HIST-I3", event_type="inspection", event_ref="INS-3", timestamp=prev_month_dt)
    _insert_event(db, history_id="HIST-I4", event_type="inspection", event_ref="INS-4", timestamp=old_month_dt)

    # Complaints & duplicate_complaint deduplication:
    # - Same event_ref='CMP-1' logged twice in current month (once as 'complaint', once as 'duplicate_complaint') -> counts as 1
    # - Distinct event_ref='CMP-2' logged as 'duplicate_complaint' in current month -> counts as 1 (not silently omitted!)
    # - Distinct event_ref='CMP-3' logged as 'complaint' in previous month -> counts as 1
    _insert_event(db, history_id="HIST-C1", event_type="complaint", event_ref="CMP-1", timestamp=curr_month_dt)
    _insert_event(db, history_id="HIST-C2", event_type="duplicate_complaint", event_ref="CMP-1", timestamp=curr_month_dt)
    _insert_event(db, history_id="HIST-C3", event_type="duplicate_complaint", event_ref="CMP-2", timestamp=curr_month_dt)
    _insert_event(db, history_id="HIST-C4", event_type="complaint", event_ref="CMP-3", timestamp=prev_month_dt)
    _insert_event(db, history_id="HIST-C5", event_type="complaint", event_ref="CMP-OLD", timestamp=old_month_dt)

    for client in (emp, adm):
        res = client.get("/api/analytics")
        assert res.status_code == 200
        body = res.get_json()
        assert set(body.keys()) == {
            "assets_total",
            "high_risk",
            "medium_risk",
            "low_risk",
            "recurring",
            "overdue",
            "complaints",
            "avg_resolution_days",
            "open_orders",
            "trend",
        }

    # SL-014 (Critical, recurring, not overdue), SL-022 (Low), RD-HIGH (High/Critical, recurring, overdue), WP-MED (Medium)
    assert body["assets_total"] == 4
    assert body["high_risk"] == 2
    assert body["medium_risk"] == 1
    assert body["low_risk"] == 1
    assert body["recurring"] == 2
    assert body["overdue"] == 1
    assert body["open_orders"] == 2  # WO-00001 (assigned) + WO-00002 (queued); WO-00003 closed

    assert body["complaints"] == {"total": 4, "resolved": 3, "pending": 1}
    # avg_resolution_days: (3 + 0) / 2 = 1.5
    assert body["avg_resolution_days"] == 1.5

    trend = body["trend"]
    assert isinstance(trend, list) and len(trend) == 6
    expected_labels = [
        ((today_date.replace(day=1) - timedelta(days=offset * 28)).replace(day=1)).strftime("%b")
        for offset in range(5, -1, -1)
    ]
    assert [t["label"] for t in trend] == expected_labels
    for entry in trend:
        assert set(entry.keys()) == {"label", "inspections", "complaints"}
        assert isinstance(entry["inspections"], int) and isinstance(entry["complaints"], int)

    assert trend[-1]["inspections"] == 2
    assert trend[-1]["complaints"] == 2  # CMP-1 (deduped) + CMP-2
    assert trend[-2]["inspections"] == 1
    assert trend[-2]["complaints"] == 1  # CMP-3
    assert all(t["inspections"] == 0 and t["complaints"] == 0 for t in trend[:-2])

    # Empty collections check
    e_app, _, _ = empty_mongo_env
    e_adm, _ = _login(e_app, "admin", "admin123")
    e_res = e_adm.get("/api/analytics")
    assert e_res.status_code == 200
    eb = e_res.get_json()
    assert eb["assets_total"] == 0
    assert eb["high_risk"] == 0
    assert eb["medium_risk"] == 0
    assert eb["low_risk"] == 0
    assert eb["complaints"] == {"total": 0, "resolved": 0, "pending": 0}
    assert eb["avg_resolution_days"] == 0.0
    assert len(eb["trend"]) == 6 and all(t["inspections"] == 0 and t["complaints"] == 0 for t in eb["trend"])


# ---------------------------------------------------------------------------
# C. GET /api/log
# ---------------------------------------------------------------------------


def test_mongo_agent_log_rbac_limit_ordering_utc_format_redaction_and_empty_state(phase3b4a_env, empty_mongo_env):
    app, db, _, _, _ = phase3b4a_env
    cit, _ = _login(app, "citizen", "citizen123")
    tech, _ = _login(app, "electric", "tech12345")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    # Strict Admin-only RBAC (@need("admin"))
    assert app.test_client().get("/api/log").status_code == 401
    assert cit.get("/api/log").status_code == 403
    assert tech.get("/api/log").status_code == 403
    assert emp.get("/api/log").status_code == 403

    db["agent_logs"].docs.clear()
    base = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    # Seed 205 historical entries (1..205) so oldest 8 fall out of LIMIT 200 once 3 tied newest entries are added
    for i in range(1, 206):
        db["agent_logs"].insert_one({
            "agent_log_id": f"LOG-{i:05d}",
            "legacy_agent_log_id": i,
            "at": base + timedelta(seconds=i),
            "message": f"Historical entry {i}",
            "context": None,
        })

    # Seed 3 entries with IDENTICAL UTC timestamp (converted from +05:30 and naive UTC) + secrets/base64 redaction
    tie_ts_utc = base + timedelta(seconds=500)  # 2026-12-10 12:08:20 UTC
    tie_ts_ist = tie_ts_utc.astimezone(timezone(timedelta(hours=5, minutes=30)))  # 17:38:20+05:30
    tie_ts_naive = tie_ts_utc.replace(tzinfo=None)
    # Construct synthetic test URI from non-secret fragments so secret scanners never flag test fixtures
    synth_scheme = "mongodb" + "+srv://"
    synth_uri = f"{synth_scheme}synthetic_user:SyntheticPass99@cluster-zero.example.invalid/test_db?retryWrites=true"
    synth_bearer = "tok_synthetic_abc123"
    synth_gkey = "AIzaSy" + "SyntheticDummyKey98765"
    synth_akey = "sk-ant-" + "syntheticDummyKey123"
    db["agent_logs"].docs.append({
        "agent_log_id": "LOG-00206",
        "legacy_agent_log_id": 206,
        "at": tie_ts_ist,
        "message": f"Uri fail {synth_uri}",
    })
    db["agent_logs"].docs.append({
        "agent_log_id": "LOG-00207",
        "legacy_agent_log_id": 207,
        "at": tie_ts_naive,
        "message": f"Header Authorization: Bearer {synth_bearer} key={synth_gkey} {synth_akey}",
    })
    db["agent_logs"].insert_one({
        "agent_log_id": "LOG-00208",
        "legacy_agent_log_id": 208,
        "at": tie_ts_utc,
        "message": "Image data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD completed",
        "context": {"internal_only": "should_not_leak"},
    })

    res = adm.get("/api/log")
    assert res.status_code == 200
    rows = res.get_json()
    assert isinstance(rows, list)
    assert len(rows) == 200

    # Strict output contract: ONLY {"at", "message"} with "YYYY-MM-DD HH:MM:SS" UTC timestamp
    for row in rows:
        assert set(row.keys()) == {"at", "message"}
        assert isinstance(row["at"], str) and len(row["at"]) == 19
        assert isinstance(row["message"], str)

    # Top 3 follow deterministic descending tie-breaker (208, 207, 206) and share identical normalized UTC "at"
    assert [r["at"] for r in rows[:3]] == ["2026-12-10 12:08:20"] * 3
    assert rows[0]["message"].startswith("Image [REDACTED]") and "SkZJRg" not in rows[0]["message"]
    assert "internal_only" not in rows[0]["message"]

    assert synth_bearer not in rows[1]["message"]
    assert synth_gkey not in rows[1]["message"]
    assert synth_akey not in rows[1]["message"]

    assert "SyntheticPass99" not in rows[2]["message"]
    assert synth_scheme not in rows[2]["message"]

    # 4th row is LOG-00205; oldest 8 (1..8) are truncated
    assert rows[3]["message"] == "Historical entry 205"
    assert rows[-1]["message"] == "Historical entry 9"

    # Empty collection check
    e_app, _, _ = empty_mongo_env
    e_adm, _ = _login(e_app, "admin", "admin123")
    e_res = e_adm.get("/api/log")
    assert e_res.status_code == 200
    assert e_res.get_json() == []


# ---------------------------------------------------------------------------
# D. SQLite Isolation & MongoDB Outage Failure Handling
# ---------------------------------------------------------------------------


def test_phase3b4a_sqlite_isolation_and_clean_outage_503(phase3b4a_env, monkeypatch):
    app, db, _, _, tmp_path = phase3b4a_env
    adm, _ = _login(app, "admin", "admin123")

    # Fail loudly if SQLite or SQLite domain summary services are touched in MongoDB mode
    def _forbid(*_a, **_kw):
        raise AssertionError("SQLite helper unexpectedly called in MongoDB mode")

    monkeypatch.setattr(sqlite_db, "connect", _forbid)
    monkeypatch.setattr(service, "all_assets", _forbid)
    monkeypatch.setattr(service, "team_load", _forbid)
    monkeypatch.setattr(service, "cycle", _forbid)

    assert adm.get("/api/overview").status_code == 200
    assert adm.get("/api/analytics").status_code == 200
    assert adm.get("/api/log").status_code == 200
    assert not (tmp_path / "ward.db").exists()

    # Simulated MongoDB outage -> HTTP 503 with safe error JSON, no credentials/URIs, no SQLite fallback
    outage_uri = "mongodb" + "+srv://" + "synthetic_adm:SyntheticTopSecret@cluster-outage.example.invalid/test_db"

    def _outage(*_a, **_kw):
        raise OperationFailure(f"connection lost to {outage_uri}")

    monkeypatch.setattr(db["assets"], "find", _outage)
    r_ov = adm.get("/api/overview")
    assert r_ov.status_code == 503
    assert r_ov.get_json() == {"error": "Database service temporarily unavailable."}
    assert "SyntheticTopSecret" not in r_ov.get_data(as_text=True)

    monkeypatch.setattr(db["complaints"], "find", _outage)
    r_an = adm.get("/api/analytics")
    assert r_an.status_code == 503
    assert r_an.get_json() == {"error": "Database service temporarily unavailable."}

    monkeypatch.setattr(db["agent_logs"], "find", _outage)
    r_lg = adm.get("/api/log")
    assert r_lg.status_code == 503
    assert r_lg.get_json() == {"error": "Database service temporarily unavailable."}

    assert not (tmp_path / "ward.db").exists()


# ---------------------------------------------------------------------------
# E. Gated Live MongoDB Integration Test
# ---------------------------------------------------------------------------

_LIVE_URI = os.environ.get("MONGO_TEST_URI", "").strip()
_LIVE_DB = os.environ.get("MONGO_TEST_DB_NAME", "").strip()


@pytest.mark.skipif(not (_LIVE_URI and _LIVE_DB), reason="MONGO_TEST_URI / MONGO_TEST_DB_NAME not configured")
def test_phase3b4a_live_mongo_overview_analytics_and_log(tmp_path):
    if _LIVE_DB == mongo.DEFAULT_DB_NAME:
        pytest.fail("Refusing to run destructive live integration test against production database name.")
    db_name = f"{_LIVE_DB}_{uuid.uuid4().hex[:6]}"
    cfg = mongo.MongoConfig(uri=_LIVE_URI, db_name=db_name)
    with mongo.MongoManager(cfg) as mgr:
        mgr.init_database()
        try:
            now = datetime.now(timezone.utc)
            mgr.db["areas"].insert_one({
                "area_id": "AREA-WARD-DEMO",
                "ward_code": "Ward Demo",
                "name": "Test Ward",
                "center": {"type": "Point", "coordinates": [77.59, 12.97]},
                "dispatch_radius_meters": 3000,
                "supervisor_ids": [],
                "technician_ids": [],
                "active": True,
                "updated_at": now,
            })
            mgr.db["risk_policies"].insert_one({
                "policy_id": "POLICY-DEFAULT",
                "version": 1,
                "weights": dict(risk.WEIGHTS),
                "bands": {"Low": [0, 24], "Medium": [25, 49], "High": [50, 74], "Critical": [75, 100]},
                "legacy_teams": [{"legacy_team_name": "Electrical crew", "skill": "Electrical", "canonical_skill": "electrical", "capacity": 3}],
                "updated_at": now,
            })
            from werkzeug.security import generate_password_hash
            mgr.db["users"].insert_one({
                "user_id": "USR-00003", "legacy_user_id": 3, "username": "liveadm", "full_name": "Live Admin",
                "password_hash": generate_password_hash("password123"), "role": "admin", "source_role": "admin",
                "status": "active", "assigned_area_ids": ["AREA-WARD-DEMO"], "skills": [],
                "availability_status": "available", "workload_capacity": 0, "active_order_count": 0,
                "legacy_team_name": None, "created_at": now, "updated_at": now,
            })
            mgr.db["assets"].insert_one({
                "asset_id": "SL-901", "asset_type": "streetlight", "poc_deep_focus": True,
                "asset_name": "Live Pole", "location_name": "Main St", "ward": "Ward Demo",
                "area_id": "AREA-WARD-DEMO", "location": {"type": "Point", "coordinates": [77.59, 12.97]},
                "installed_on": now, "replaced_on": None, "expected_life_years": 10, "criticality": 3,
                "exposed_location": False, "location_risk_factor": 0.0, "status": "active",
                "condition_rating": 4, "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "last_inspected_at": now, "next_inspection_due": now - timedelta(days=1),
                "latest_risk": {"score": 60, "band": "High", "recurring_failure": False, "criticality_floor_applied": False, "calculated_at": now, "explanation": "High"},
                "open_make_safe_count": 0, "created_at": now, "updated_at": now,
            })
            mgr.db["agent_logs"].insert_one({"agent_log_id": "LOG-00001", "legacy_agent_log_id": 1, "at": now, "message": "Live cycle ok"})
            app = create_app(tmp_path, storage_backend="mongodb", mongo_config=cfg)
            try:
                adm_c, _ = _login(app, "liveadm", "password123")
                ov = adm_c.get("/api/overview")
                an = adm_c.get("/api/analytics")
                lg = adm_c.get("/api/log")
                assert ov.status_code == 200 and ov.get_json()["high_risk"] == 1
                assert an.status_code == 200 and an.get_json()["assets_total"] == 1
                assert lg.status_code == 200 and len(lg.get_json()) == 1
            finally:
                close_app_storage(app)
        finally:
            mgr.client.drop_database(db_name)


def test_mongo_settings_storage_telemetry_and_honest_fallbacks(phase3b4a_env, empty_mongo_env, monkeypatch):
    app, db, _bucket, _mgr, _ = phase3b4a_env
    cit, _ = _login(app, "citizen", "citizen123")
    emp, _ = _login(app, "officer", "officer123")
    adm, _ = _login(app, "admin", "admin123")

    assert cit.get("/api/settings").status_code == 403
    assert emp.get("/api/settings").status_code == 403

    res = adm.get("/api/settings")
    assert res.status_code == 200
    st = res.get_json()["storage"]
    assert st["backend"] == "mongodb"
    assert st["uploads_count"] >= 1
    expected_bytes = sum(int(d["size_bytes"]) for d in db["attachments"].docs if isinstance(d.get("size_bytes"), int))
    assert st["uploads_kb"] == round(expected_bytes / 1024, 1)
    # In-memory test double does not implement dbStats: must report None honestly rather than 0.0
    assert st["db_size_kb"] is None

    # Legacy attachment lacking size_bytes without fs.files entry reports None instead of fake 0.0
    db["attachments"].docs.clear()
    db["attachments"].docs.append({
        "attachment_id": "ATT-99999",
        "storage_key": "legacy.jpg",
        "storage_backend": "gridfs",
        "entity_type": "complaint",
        "entity_id": "CMP-000001",
        "asset_id": "SL-014",
        "area_id": "AREA-WARD-DEMO",
        "photo_role": "before_complaint",
        "mime_type": "image/jpeg",
        "gridfs_file_id": "missing-oid",
    })
    monkeypatch.setattr(db, "command", lambda cmd: {"ok": 1, "dataSize": 20480} if cmd == "dbStats" else {"ok": 1}, raising=False)
    res2 = adm.get("/api/settings").get_json()["storage"]
    assert res2["uploads_count"] == 1
    assert res2["uploads_kb"] is None
    assert res2["db_size_kb"] == 20.0

    # Empty attachments collection legitimately returns 0.0 KB
    e_app, _, _ = empty_mongo_env
    e_adm, _ = _login(e_app, "admin", "admin123")
    res_empty = e_adm.get("/api/settings").get_json()["storage"]
    assert res_empty["uploads_count"] == 0
    assert res_empty["uploads_kb"] == 0.0
