"""Unit tests for the deterministic SDD risk engine (ward/risk.py)."""
from datetime import date, datetime, timedelta, timezone

import pytest

from ward import risk

TODAY = date(2026, 12, 9)


def _base_asset(**overrides):
    asset = {
        "asset_id": "SL-0001",
        "asset_type": "streetlight",
        "condition": 5,  # best on default 1_unsafe_to_5_good scale
        "criticality": 1,
        "exposed": False,
        "installed_on": "2026-12-09",
        "last_inspected": "2026-12-09",
        "expected_life_years": 10,
    }
    asset.update(overrides)
    return asset


def test_weights_sum_to_100_and_breakdown_is_transparent():
    assert sum(risk.WEIGHTS.values()) == 100
    assert risk.WEIGHTS == {
        "inspection_findings": 25,
        "previous_failures": 20,
        "citizen_complaints": 15,
        "usage_criticality": 15,
        "asset_age": 10,
        "maintenance_history": 10,
        "location_risk": 5,
    }

    asset = _base_asset(condition=1, criticality=5, exposed=True, installed_on="2000-01-01", last_inspected="2020-01-01")
    res = risk.score(asset, [TODAY] * 3, [TODAY] * 3, TODAY)
    assert res["raw_weighted_score"] == 100.0
    assert res["raw_score"] == 100
    assert res["score"] == 100
    assert res["band"] == "Critical"
    assert res["criticality_floor_applied"] is False
    assert len(res["factors"]) == 7
    for f in res["factors"]:
        assert 0.0 <= f["normalized"] <= 1.0
        assert f["contribution"] == f["value"]
        assert f["weight"] == f["max"]


def test_individual_factors_normalized_and_weighted_accurately():
    # 1. Inspection findings (weight 25) - legacy 1=unsafe..5=good scale
    r1 = risk.score(_base_asset(condition=3, criticality=0), [], [], TODAY)
    f_insp = next(f for f in r1["factors"] if f["key"] == "inspection_findings")
    assert f_insp["normalized"] == 0.5 and f_insp["contribution"] == 12.5

    # 1b. Inspection findings (weight 25) - dataset 1=best..5=worst scale
    r1b = risk.score(_base_asset(condition_rating=4, criticality=0, condition_rating_scale="1_best_to_5_worst"), [], [], TODAY)
    f_insp_b = next(f for f in r1b["factors"] if f["key"] == "inspection_findings")
    assert f_insp_b["normalized"] == 0.75 and f_insp_b["contribution"] == 18.75

    # 2. Previous failures (weight 20)
    r2 = risk.score(_base_asset(criticality=0), [TODAY - timedelta(days=10)], [], TODAY)
    f_fail = next(f for f in r2["factors"] if f["key"] == "previous_failures")
    assert f_fail["normalized"] == pytest.approx(1 / 3, abs=1e-4)
    assert f_fail["contribution"] == pytest.approx(6.67, abs=0.01)

    # 3. Citizen complaints (weight 15)
    r3 = risk.score(_base_asset(criticality=0), [], [TODAY - timedelta(days=5), TODAY - timedelta(days=20)], TODAY)
    f_comp = next(f for f in r3["factors"] if f["key"] == "citizen_complaints")
    assert f_comp["normalized"] == pytest.approx(2 / 3, abs=1e-4)
    assert f_comp["contribution"] == 10.0

    # 4. Usage / criticality (weight 15)
    r4 = risk.score(_base_asset(criticality=4), [], [], TODAY)
    f_crit = next(f for f in r4["factors"] if f["key"] == "usage_criticality")
    assert f_crit["normalized"] == 0.8 and f_crit["contribution"] == 12.0

    # 5. Asset age (weight 10)
    r5 = risk.score(_base_asset(criticality=0, installed_on="2021-12-09", expected_life_years=10), [], [], TODAY)
    f_age = next(f for f in r5["factors"] if f["key"] == "asset_age")
    assert f_age["normalized"] == pytest.approx(0.5, abs=0.01)
    assert f_age["contribution"] == pytest.approx(5.0, abs=0.05)

    # 6. Maintenance history overdue (weight 10; streetlight interval=90d -> due 2026-12-02 -> 7d overdue = 1 week = 0.2 norm = 2.0 pts)
    last_insp = (TODAY - timedelta(days=97)).isoformat()
    r6 = risk.score(_base_asset(criticality=0, last_inspected=last_insp), [], [], TODAY)
    f_maint = next(f for f in r6["factors"] if f["key"] == "maintenance_history")
    assert f_maint["normalized"] == 0.2 and f_maint["contribution"] == 2.0

    # 7. Location risk (weight 5) - float & boolean
    r7a = risk.score(_base_asset(criticality=0, location_risk_factor=0.4), [], [], TODAY)
    f_loc_a = next(f for f in r7a["factors"] if f["key"] == "location_risk")
    assert f_loc_a["normalized"] == 0.4 and f_loc_a["contribution"] == 2.0

    r7b = risk.score(_base_asset(criticality=0, exposed=True), [], [], TODAY)
    f_loc_b = next(f for f in r7b["factors"] if f["key"] == "location_risk")
    assert f_loc_b["normalized"] == 1.0 and f_loc_b["contribution"] == 5.0


def test_risk_band_thresholds():
    assert risk.band_for_score(0) == "Low"
    assert risk.band_for_score(24) == "Low"
    assert risk.band_for_score(25) == "Medium"
    assert risk.band_for_score(49) == "Medium"
    assert risk.band_for_score(50) == "High"
    assert risk.band_for_score(74) == "High"
    assert risk.band_for_score(75) == "Critical"
    assert risk.band_for_score(100) == "Critical"

    # End-to-end score() across exact band boundaries
    # crit=5 (15) + loc=0.8 (4) + insp=1/4 (6.25 -> wait: cond=4 -> 6.25 -> 25.25 -> 25 Medium; loc=0.6 -> 24.25 -> 24 Low)
    low = risk.score(_base_asset(condition=4, criticality=5, location_risk_factor=0.6), [], [], TODAY)
    assert low["score"] == 24 and low["band"] == "Low"

    med = risk.score(_base_asset(condition=4, criticality=5, location_risk_factor=0.8), [], [], TODAY)
    assert med["score"] == 25 and med["band"] == "Medium"

    # High: 50 (insp=25 + crit=15 + age=10)
    high = risk.score(_base_asset(condition=1, criticality=5, installed_on="2010-01-01"), [], [], TODAY)
    assert high["score"] == 50 and high["band"] == "High"

    # Critical: 75 (insp=25 + fail=20 + comp=15 + crit=15)
    crit = risk.score(_base_asset(condition=1, criticality=5), [TODAY] * 3, [TODAY] * 3, TODAY)
    assert crit["score"] == 75 and crit["band"] == "Critical"


def test_rule_a_confirmed_failures_183_day_boundary():
    asset = _base_asset()
    # Exactly 183 days ago is inclusive
    boundary_183 = TODAY - timedelta(days=183)
    res_in = risk.score(asset, [boundary_183, TODAY - timedelta(days=10), TODAY], [], TODAY)
    assert res_in["rule_a_triggered"] is True
    assert res_in["recurring"] is True
    assert res_in["recurrence_rule_matched"] == "rule_a_3_in_6m"
    assert res_in["failures"] == 3

    # 184 days ago is outside the 183-day window
    outside_184 = TODAY - timedelta(days=184)
    res_out = risk.score(asset, [outside_184, TODAY - timedelta(days=10), TODAY], [], TODAY)
    assert res_out["rule_a_triggered"] is False
    assert res_out["recurring"] is False
    assert res_out["recurrence_rule_matched"] is None
    assert res_out["failures"] == 2


def test_rule_b_complaints_and_failure_30_day_boundary():
    asset = _base_asset()
    d30 = TODAY - timedelta(days=30)
    d31 = TODAY - timedelta(days=31)

    # Exactly 30 days ago: 2 complaints + 1 confirmed failure -> triggers Rule B
    res_b = risk.score(asset, [d30], [d30, TODAY - timedelta(days=2)], TODAY)
    assert res_b["rule_a_triggered"] is False
    assert res_b["rule_b_triggered"] is True
    assert res_b["recurring"] is True
    assert res_b["recurrence_rule_matched"] == "rule_b_2c_1f_30d"

    # 1 complaint at 31 days (outside 30d window) -> Rule B does NOT trigger
    res_out = risk.score(asset, [TODAY - timedelta(days=1)], [d31, TODAY - timedelta(days=2)], TODAY)
    assert res_out["rule_b_triggered"] is False
    assert res_out["recurring"] is False

    # 2 complaints + 0 failures -> Rule B does NOT trigger
    res_no_fail = risk.score(asset, [], [TODAY, TODAY - timedelta(days=3)], TODAY)
    assert res_no_fail["rule_b_triggered"] is False

    # Both Rule A and Rule B triggered
    res_both = risk.score(asset, [TODAY - timedelta(days=100), TODAY - timedelta(days=50), TODAY - timedelta(days=5)], [TODAY, TODAY - timedelta(days=1)], TODAY)
    assert res_both["rule_a_triggered"] is True
    assert res_both["rule_b_triggered"] is True
    assert res_both["recurrence_rule_matched"] == "both"


def test_replacement_window_reset_and_timezone_boundaries():
    # Events on or before replaced_on are excluded from scoring & recurrence
    asset = _base_asset(replaced_on="2026-12-01T12:00:00Z")
    failures = [
        {"record_type": "confirmed_failure", "occurred_at": "2026-11-25T10:00:00Z"},
        {"record_type": "confirmed_failure", "occurred_at": "2026-12-01T11:59:59Z"},  # 1s before replacement
        {"record_type": "confirmed_failure", "occurred_at": "2026-12-01T12:00:00Z"},  # equal to replacement -> excluded
        {"record_type": "confirmed_failure", "occurred_at": "2026-12-02T00:00:00Z"},  # after replacement -> counted
    ]
    complaints = [
        {"complaint_id": "CMP-1", "reported_at": "2026-11-30T10:00:00Z", "status": "open"},
        {"complaint_id": "CMP-2", "reported_at": "2026-12-03T10:00:00Z", "status": "open"},
    ]
    res = risk.score(asset, failures, complaints, datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc))
    assert res["failures"] == 1
    assert res["complaints"] == 1
    assert res["recurring"] is False

    # Timezone conversion: 2026-12-09T01:00:00+05:30 is 2026-12-08T19:30:00Z (UTC date 2026-12-08)
    asset_ist = _base_asset(replaced_on="2026-12-08")
    ist_failure = [{"record_type": "confirmed_failure", "occurred_at": "2026-12-09T01:00:00+05:30"}]
    # Converted to UTC date 2026-12-08, which is NOT strictly after 2026-12-08
    res_ist = risk.score(asset_ist, ist_failure, [], TODAY)
    assert res_ist["failures"] == 0


def test_duplicate_complaints_are_deduplicated_by_canonical_root():
    asset = _base_asset()
    failures = [{"record_type": "confirmed_failure", "occurred_at": "2026-12-05T10:00:00Z", "failure_status": "open"}]
    # 1 primary complaint + 3 duplicate complaints pointing to same canonical issue
    complaints = [
        {"complaint_id": "CMP-001", "canonical_complaint_id": "CMP-001", "reported_at": "2026-12-01T10:00:00Z", "status": "open"},
        {"complaint_id": "CMP-002", "duplicate_of_complaint_id": "CMP-001", "canonical_complaint_id": "CMP-001", "reported_at": "2026-12-02T10:00:00Z", "status": "duplicate"},
        {"complaint_id": "CMP-003", "duplicate_of_complaint_id": "CMP-001", "canonical_complaint_id": "CMP-001", "reported_at": "2026-12-03T10:00:00Z", "status": "duplicate"},
        {"complaint_id": "CMP-004", "duplicate_of_complaint_id": "CMP-001", "canonical_complaint_id": "CMP-001", "reported_at": "2026-12-04T10:00:00Z", "status": "duplicate"},
    ]
    res = risk.score(asset, failures, complaints, TODAY)
    assert res["complaints"] == 1
    assert res["complaints_30d"] == 1
    assert res["rule_b_triggered"] is False  # Only 1 canonical complaint, NOT 4

    # Adding a second distinct canonical complaint triggers Rule B
    complaints.append({"complaint_id": "CMP-005", "canonical_complaint_id": "CMP-005", "reported_at": "2026-12-06T10:00:00Z", "status": "open"})
    res2 = risk.score(asset, failures, complaints, TODAY)
    assert res2["complaints_30d"] == 2
    assert res2["rule_b_triggered"] is True


def test_repair_orders_and_imported_flag_never_count_as_confirmed_failures():
    asset = _base_asset(recurring_failure_flag=True)  # Synthetic CSV flag must be ignored
    records = [
        {"record_type": "repair", "occurred_at": "2026-12-01T10:00:00Z"},
        {"record_type": "preventive_maintenance", "occurred_at": "2026-12-02T10:00:00Z"},
        {"kind": "Corrective repair", "on_date": "2026-12-03"},
        {"record_type": "confirmed_failure", "occurred_at": "2026-12-04T10:00:00Z", "counts_toward_recurrence": False},
    ]
    res = risk.score(asset, records, [], TODAY)
    assert res["failures"] == 0
    assert res["recurring"] is False
    assert res["recurrence_rule_matched"] is None


def test_criticality_floor_open_vs_resolved_failures():
    # Fire safety & water pump with low raw score (<25) must be floored to 25 (Medium) while a failure is open
    for atype in ("fire_safety", "Fire extinguisher", "water_pump", "Water pump"):
        asset = _base_asset(asset_type=atype, condition=5, criticality=1, exposed=False)
        open_fail = [{"record_type": "confirmed_failure", "occurred_at": TODAY, "failure_status": "open"}]
        res_open = risk.score(asset, open_fail, [], TODAY)
        assert res_open["raw_score"] < 25
        assert res_open["score"] == 25
        assert res_open["band"] == "Medium"
        assert res_open["criticality_floor_applied"] is True

        # Resolved failure does NOT apply the criticality floor
        resolved_fail = [{"record_type": "confirmed_failure", "occurred_at": TODAY, "failure_status": "resolved", "resolved_at": TODAY}]
        res_closed = risk.score(asset, resolved_fail, [], TODAY)
        assert res_closed["score"] < 25
        assert res_closed["band"] == "Low"
        assert res_closed["criticality_floor_applied"] is False

    # Streetlight does NOT get the criticality floor
    sl_asset = _base_asset(asset_type="streetlight", condition=5, criticality=1, exposed=False)
    res_sl = risk.score(sl_asset, [{"record_type": "confirmed_failure", "occurred_at": TODAY, "failure_status": "open"}], [], TODAY)
    assert res_sl["score"] < 25
    assert res_sl["band"] == "Low"
    assert res_sl["criticality_floor_applied"] is False


def test_safety_exception_overrides_recurrence_and_coexists_with_standard_order():
    asset = _base_asset(condition=1, criticality=5, safety_hazard=True)
    failures = [{"record_type": "confirmed_failure", "occurred_at": TODAY - timedelta(days=d), "failure_status": "open"} for d in (1, 10, 20)]
    r = risk.score(asset, failures, [], TODAY)
    assert r["recurring"] is True
    assert r["safety_hazard"] is True

    # Even when recurring=True and an open standard work order already exists, Safety Exception produces Make-safe task
    kind, days, reason = risk.plan(asset, r, [], TODAY, has_open_standard_order=True)
    assert kind == risk.MAKE_SAFE_KIND
    assert days == 1
    assert "Make-Safe Task" in reason

    rec = risk.recommend(asset, r, [], TODAY, has_open_standard_order=True)
    assert rec["is_make_safe"] is True
    assert rec["coexists_with_standard_order"] is True
