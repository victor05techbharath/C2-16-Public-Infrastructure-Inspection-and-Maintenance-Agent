"""Risk score and maintenance rules. Pure functions: no database, no network."""
import math
from datetime import date, datetime, timedelta, timezone

# Legacy UI/service asset type metadata:
# type: (inspection interval in days, design life in years, team skill)
TYPES = {
    "Streetlight": (90, 10, "Electrical"),
    "Road segment": (120, 8, "Civil"),
    "Drain": (60, 25, "Civil"),
    "Water pump": (45, 12, "Mechanical"),
    "Public toilet": (15, 15, "Sanitation"),
    "CCTV camera": (60, 6, "Electrical"),
    "Park equipment": (60, 8, "Civil"),
    "Fire extinguisher": (30, 10, "Fire safety"),
}

# Canonical snake_case asset type aliases -> legacy TYPES key + canonical key
_ASSET_TYPE_ALIASES = {
    "streetlight": ("Streetlight", "streetlight"),
    "road segment": ("Road segment", "road"),
    "road": ("Road segment", "road"),
    "drain": ("Drain", "drainage"),
    "drainage": ("Drain", "drainage"),
    "water pump": ("Water pump", "water_pump"),
    "water_pump": ("Water pump", "water_pump"),
    "public toilet": ("Public toilet", "public_toilet"),
    "public_toilet": ("Public toilet", "public_toilet"),
    "cctv camera": ("CCTV camera", "cctv"),
    "cctv": ("CCTV camera", "cctv"),
    "park equipment": ("Park equipment", "park_equipment"),
    "park_equipment": ("Park equipment", "park_equipment"),
    "fire extinguisher": ("Fire extinguisher", "fire_safety"),
    "fire_safety": ("Fire extinguisher", "fire_safety"),
}

CRITICALITY_FLOOR_TYPES = frozenset({"fire_safety", "water_pump"})
POC_DEEP_FOCUS_TYPES = frozenset({"streetlight", "water_pump", "drainage"})

CONDITION_SCALE_LEGACY = "1_unsafe_to_5_good"
CONDITION_SCALE_CANONICAL = "1_best_to_5_worst"
VALID_CONDITION_SCALES = frozenset({CONDITION_SCALE_LEGACY, CONDITION_SCALE_CANONICAL})


def convert_condition_rating(value, *, from_scale=CONDITION_SCALE_LEGACY, to_scale=CONDITION_SCALE_CANONICAL):
    """Converts a 1..5 condition rating between legacy and canonical scales without silent drift."""
    if from_scale not in VALID_CONDITION_SCALES:
        raise ValueError(f"Unsupported source condition scale: {from_scale!r}")
    if to_scale not in VALID_CONDITION_SCALES:
        raise ValueError(f"Unsupported target condition scale: {to_scale!r}")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Condition rating must be an integer 1..5, got {value!r}")
    if not 1 <= value <= 5:
        raise ValueError(f"Condition rating out of bounds (1..5): {value!r}")
    if from_scale == to_scale:
        return value
    return 6 - value

# Legacy ordered standard work-order kinds preserved for service.py / agent.py compatibility
KINDS = [
    "Preventive inspection",
    "Complaint check",
    "Corrective repair",
    "Detailed inspection / replacement",
]
MAKE_SAFE_KIND = "Make-safe task"
MONITOR_KIND = "Monitor"
ACTION_KINDS = [MONITOR_KIND, *KINDS, MAKE_SAFE_KIND]

# Solution Design Document deterministic weights (sum = 100)
WEIGHTS = {
    "inspection_findings": 25,
    "previous_failures": 20,
    "citizen_complaints": 15,
    "usage_criticality": 15,
    "asset_age": 10,
    "maintenance_history": 10,
    "location_risk": 5,
}

# Solution Design Document risk bands
BANDS = (
    (75, "Critical"),
    (50, "High"),
    (25, "Medium"),
    (0, "Low"),
)

# Recurrence & scoring lookback windows (days)
FAILURE_WINDOW_DAYS = 183
COMPLAINT_WINDOW_DAYS = 90
RULE_B_WINDOW_DAYS = 30
RECENT_COMPLAINT_PLAN_DAYS = 14

DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD = 60
MIN_COMPLAINT_CRITICALITY_THRESHOLD = 1
MAX_COMPLAINT_CRITICALITY_THRESHOLD = 100
CRITICAL_COMPLAINT_WEIGHT_MULTIPLIER = 2.0

_URGENCY_CRITICALITY_POINTS = {
    "high": 35,
    "medium": 20,
    "low": 5,
}

_REPAIR_ONLY_TYPES = frozenset({
    "repair",
    "preventive_maintenance",
    "make_safe",
    "replacement",
    "retirement",
    "maintenance",
    "inspection",
    "complaint",
    "corrective repair",
    "preventive inspection",
})


def _clamp01(value):
    return max(0.0, min(1.0, float(value)))


def _to_utc_date(value):
    """Normalizes date, datetime (naive treated as UTC), or ISO-8601 string to a UTC date."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if "T" in text or " " in text or text.endswith("Z"):
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(normalized)
        dt = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date()
    return date.fromisoformat(text)


def _to_utc_datetime(value):
    """Normalizes date, datetime, or ISO-8601 string to a timezone-aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    text = str(value).strip()
    if "T" in text or " " in text or text.endswith("Z"):
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(normalized)
        dt = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    d = date.fromisoformat(text)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def _has_time(value):
    if isinstance(value, datetime):
        return True
    if isinstance(value, str) and ("T" in value or " " in value or value.endswith("Z")):
        return True
    return False


def _is_after_replacement(event_val, replaced_val):
    """Returns True when an event occurred strictly after the latest full replacement."""
    if replaced_val is None:
        return True
    if _has_time(event_val) and _has_time(replaced_val):
        return _to_utc_datetime(event_val) > _to_utc_datetime(replaced_val)
    return _to_utc_date(event_val) > _to_utc_date(replaced_val)


def _asset_meta(asset):
    """Resolves legacy or canonical asset_type to (interval_days, life_years, skill, canonical_type)."""
    raw = asset.get("asset_type") or asset.get("type") or ""
    key = str(raw).strip().lower()
    if key in _ASSET_TYPE_ALIASES:
        legacy_key, canonical = _ASSET_TYPE_ALIASES[key]
        interval, life, skill = TYPES[legacy_key]
        expected_life = asset.get("expected_life_years") or life
        return interval, float(expected_life), skill, canonical
    raise KeyError(f"Unknown asset type: {raw!r}")


def band_for_score(total):
    """Maps 0-100 risk score to SDD risk band."""
    for threshold, name in BANDS:
        if total >= threshold:
            return name
    return "Low"


def due_date(asset):
    """Returns next inspection due date (UTC date) from last inspection and asset interval."""
    interval, _, _, _ = _asset_meta(asset)
    last_val = asset.get("last_inspected_at") if asset.get("last_inspected_at") is not None else asset.get("last_inspected")
    last_d = _to_utc_date(last_val)
    if last_d is None:
        return None
    return last_d + timedelta(days=interval)


def _extract_confirmed_failures(failures, replaced_on):
    """
    Filters confirmed failures strictly after replaced_on.
    Never treats repair work orders or imported recurring_failure_flag as confirmed failures.
    """
    confirmed = []
    has_open_failure = False
    has_hazard = False

    for item in failures or ():
        if isinstance(item, dict):
            rtype = str(item.get("record_type") or item.get("kind") or "").strip().lower()
            if rtype in _REPAIR_ONLY_TYPES:
                continue
            if rtype and rtype not in ("confirmed_failure", "failure"):
                continue
            if item.get("counts_toward_recurrence") is False:
                # Even if excluded from recurrence count, check open/hazard status if still open
                pass
            ev_val = (
                item.get("occurred_at")
                or item.get("on_date")
                or item.get("date")
                or item.get("created_at")
            )
            if ev_val is None or not _is_after_replacement(ev_val, replaced_on):
                continue
            ev_date = _to_utc_date(ev_val)
            status = str(item.get("failure_status") or "").strip().lower()
            is_open = (status == "open") or (
                not status and "failure_status" in item and item.get("resolved_at") is None
            )
            if is_open:
                has_open_failure = True
                if item.get("safety_hazard"):
                    has_hazard = True
            elif item.get("safety_hazard") and not item.get("resolved_at") and status != "resolved":
                has_hazard = True

            if item.get("counts_toward_recurrence") is not False:
                confirmed.append(ev_date)
        else:
            if item is None or not _is_after_replacement(item, replaced_on):
                continue
            confirmed.append(_to_utc_date(item))

    return confirmed, has_open_failure, has_hazard


def _normalize_complaint_threshold(threshold):
    if threshold is None:
        return DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
    if isinstance(threshold, bool) or not isinstance(threshold, int):
        raise ValueError(f"Complaint criticality threshold must be an integer 1..100, got {threshold!r}")
    if not (MIN_COMPLAINT_CRITICALITY_THRESHOLD <= threshold <= MAX_COMPLAINT_CRITICALITY_THRESHOLD):
        raise ValueError(f"Complaint criticality threshold out of bounds (1..100): {threshold!r}")
    return threshold


def score_complaint(complaint, asset=None, *, threshold=None):
    """
    Deterministic 0-100 complaint criticality score and cutoff classification.
    Uses only existing complaint & asset attributes:
    - safety_hazard: +40
    - ai_urgency ('high': +35, 'medium': +20, 'low': +5)
    - asset criticality (1..5): 4..20 points
    - exposed location or criticality-floor asset type: +5
    """
    active_threshold = _normalize_complaint_threshold(threshold)
    comp = complaint if isinstance(complaint, dict) else {}
    asset_map = asset if isinstance(asset, dict) else {}

    safety_pts = 40 if comp.get("safety_hazard") else 0
    urgency_raw = str(comp.get("ai_urgency") or "").strip().lower()
    urgency_pts = _URGENCY_CRITICALITY_POINTS.get(urgency_raw, 0)

    raw_crit = asset_map.get("criticality", 3)
    try:
        crit_val = max(1, min(5, int(raw_crit)))
    except (TypeError, ValueError):
        crit_val = 3
    crit_pts = int(round((crit_val / 5.0) * 20))

    canonical_type = ""
    if asset_map.get("asset_type") or asset_map.get("type"):
        try:
            _, _, _, canonical_type = _asset_meta(asset_map)
        except KeyError:
            canonical_type = ""
    exposed = bool(asset_map.get("exposed_location") or asset_map.get("exposed"))
    exposure_pts = 5 if (exposed or canonical_type in CRITICALITY_FLOOR_TYPES) else 0

    total = min(100, safety_pts + urgency_pts + crit_pts + exposure_pts)
    return {
        "score": total,
        "threshold": active_threshold,
        "is_critical": total >= active_threshold,
        "components": {
            "safety_hazard": safety_pts,
            "urgency": urgency_pts,
            "asset_criticality": crit_pts,
            "exposure": exposure_pts,
        },
    }


def _extract_qualifying_complaints(complaints, replaced_on, *, asset=None, threshold=None):
    """
    Extracts qualifying unresolved complaints strictly after replaced_on,
    deduplicated by canonical complaint ID so duplicate reports do not inflate counts.
    Returns (qualifying_entries, has_hazard) where each entry is (utc_date, is_critical, comp_score).
    """
    active_threshold = _normalize_complaint_threshold(threshold)
    seen_canonical = {}
    anonymous_entries = []
    has_hazard = False

    for item in complaints or ():
        if isinstance(item, dict):
            status = str(item.get("status") or "").strip().lower()
            if status in ("resolved", "pending_asset_match") or item.get("resolved_at") or item.get("resolved_on"):
                continue
            ev_val = item.get("reported_at") or item.get("created_on") or item.get("date")
            if ev_val is None or not _is_after_replacement(ev_val, replaced_on):
                continue
            ev_date = _to_utc_date(ev_val)
            if item.get("safety_hazard"):
                has_hazard = True

            c_eval = score_complaint(item, asset, threshold=active_threshold)
            entry = (ev_date, c_eval["is_critical"], c_eval["score"])

            canonical_key = (
                item.get("canonical_complaint_id")
                or item.get("duplicate_of_complaint_id")
                or item.get("complaint_id")
                or item.get("id")
            )
            if canonical_key is not None:
                prev = seen_canonical.get(canonical_key)
                if prev is None:
                    seen_canonical[canonical_key] = entry
                else:
                    best_date = ev_date if ev_date > prev[0] else prev[0]
                    best_crit = prev[1] or c_eval["is_critical"]
                    best_score = max(prev[2], c_eval["score"])
                    seen_canonical[canonical_key] = (best_date, best_crit, best_score)
            else:
                if status != "duplicate":
                    anonymous_entries.append(entry)
        else:
            if item is None or not _is_after_replacement(item, replaced_on):
                continue
            ev_date = _to_utc_date(item)
            c_eval = score_complaint({}, asset, threshold=active_threshold)
            anonymous_entries.append((ev_date, c_eval["is_critical"], c_eval["score"]))

    return list(seen_canonical.values()) + anonymous_entries, has_hazard


def _inspection_norm(asset, condition_scale=None):
    """
    Normalizes condition rating [1..5] to [0.0..1.0].
    Supports both '1_unsafe_to_5_good' (current service/UI default) and
    '1_best_to_5_worst' (dataset/recommended MongoDB convention).
    """
    raw = asset.get("condition_rating") if asset.get("condition_rating") is not None else asset.get("condition", 3)
    cond = max(1, min(5, int(raw)))
    scale = condition_scale or asset.get("condition_rating_scale") or "1_unsafe_to_5_good"
    if scale == "1_best_to_5_worst":
        return (cond - 1) / 4.0
    return (5 - cond) / 4.0


def score(
    asset,
    failure_dates,
    complaint_dates,
    today=None,
    *,
    condition_scale=None,
    has_open_failure=None,
    safety_hazard=None,
    complaint_criticality_threshold=None,
    policy_version=None,
):
    """
    Deterministic SDD risk score (0-100), factor breakdown, recurrence rules,
    criticality floor, safety hazard detection, and configurable complaint criticality cutoff.
    """
    ref_date = _to_utc_date(today) if today is not None else datetime.now(timezone.utc).date()
    replaced_on = asset.get("replaced_on")
    _, life_years, _, canonical_type = _asset_meta(asset)
    active_threshold = _normalize_complaint_threshold(complaint_criticality_threshold)

    confirmed_failures, open_fail_from_records, hazard_from_failures = _extract_confirmed_failures(
        failure_dates, replaced_on
    )
    qualifying_entries, hazard_from_complaints = _extract_qualifying_complaints(
        complaint_dates, replaced_on, asset=asset, threshold=active_threshold
    )

    cutoff_183 = ref_date - timedelta(days=FAILURE_WINDOW_DAYS)
    cutoff_90 = ref_date - timedelta(days=COMPLAINT_WINDOW_DAYS)
    cutoff_30 = ref_date - timedelta(days=RULE_B_WINDOW_DAYS)

    failures_183d = sum(1 for d in confirmed_failures if cutoff_183 <= d <= ref_date)
    failures_30d = sum(1 for d in confirmed_failures if cutoff_30 <= d <= ref_date)
    entries_90d = [e for e in qualifying_entries if cutoff_90 <= e[0] <= ref_date]
    complaints_90d = len(entries_90d)
    critical_complaints_90d = sum(1 for e in entries_90d if e[1])
    effective_complaints_90d = sum(CRITICAL_COMPLAINT_WEIGHT_MULTIPLIER if e[1] else 1.0 for e in entries_90d)
    complaints_30d = sum(1 for e in qualifying_entries if cutoff_30 <= e[0] <= ref_date)

    # Rule A: >=3 confirmed failures in previous 183 days (post-replacement)
    rule_a = failures_183d >= 3
    # Rule B: >=2 qualifying complaints AND >=1 confirmed failure in previous 30 days (post-replacement)
    rule_b = complaints_30d >= 2 and failures_30d >= 1
    recurring = rule_a or rule_b
    if rule_a and rule_b:
        recurrence_rule_matched = "both"
    elif rule_a:
        recurrence_rule_matched = "rule_a_3_in_6m"
    elif rule_b:
        recurrence_rule_matched = "rule_b_2c_1f_30d"
    else:
        recurrence_rule_matched = None

    # Normalized factors [0.0 .. 1.0] reconciled with existing ward/risk.py & SDD
    insp_norm = _inspection_norm(asset, condition_scale=condition_scale)
    fail_norm = _clamp01(failures_183d / 3.0)
    comp_norm = _clamp01(effective_complaints_90d / 3.0)
    crit_raw = float(asset.get("criticality", 3))
    crit_norm = _clamp01(crit_raw / 5.0)

    installed_date = _to_utc_date(asset.get("installed_on"))
    age_years = max(0.0, (ref_date - installed_date).days / 365.25) if installed_date else 0.0
    age_norm = _clamp01(age_years / max(1.0, life_years))

    due = due_date(asset)
    overdue_days = max(0, (ref_date - due).days) if due is not None else 0
    maint_norm = _clamp01(math.ceil(overdue_days / 7) / 5.0) if overdue_days > 0 else 0.0

    if asset.get("location_risk_factor") is not None:
        loc_norm = _clamp01(asset["location_risk_factor"])
    else:
        loc_norm = 1.0 if (asset.get("exposed_location") or asset.get("exposed")) else 0.0

    cond_display = asset.get("condition_rating") if asset.get("condition_rating") is not None else asset.get("condition", 3)
    raw_factors = [
        ("inspection_findings", f"Inspection finding ({cond_display} of 5)", insp_norm, WEIGHTS["inspection_findings"]),
        ("previous_failures", f"Confirmed failures in 6 months ({failures_183d})", fail_norm, WEIGHTS["previous_failures"]),
        ("citizen_complaints", f"Qualifying complaints in 90 days ({complaints_90d})", comp_norm, WEIGHTS["citizen_complaints"]),
        ("usage_criticality", f"Criticality and usage ({int(crit_raw)} of 5)", crit_norm, WEIGHTS["usage_criticality"]),
        ("asset_age", f"Age ({int(age_years)} of {int(life_years)} years)", age_norm, WEIGHTS["asset_age"]),
        ("maintenance_history", f"Overdue inspection ({overdue_days} days)", maint_norm, WEIGHTS["maintenance_history"]),
        ("location_risk", "Location and exposure risk", loc_norm, WEIGHTS["location_risk"]),
    ]

    factors = []
    raw_weighted_score = 0.0
    for key, label, norm, weight in raw_factors:
        contrib = round(norm * weight, 2)
        raw_weighted_score += norm * weight
        factors.append({
            "key": key,
            "label": label,
            "normalized": round(norm, 4),
            "weight": weight,
            "contribution": contrib,
            "value": contrib,
            "max": weight,
        })

    raw_weighted_score = round(raw_weighted_score, 2)
    raw_score = max(0, min(100, round(raw_weighted_score)))

    open_failure_active = (
        bool(has_open_failure)
        if has_open_failure is not None
        else bool(asset.get("has_open_failure") or open_fail_from_records)
    )
    hazard_active = (
        bool(safety_hazard)
        if safety_hazard is not None
        else bool(asset.get("safety_hazard") or hazard_from_failures or hazard_from_complaints)
    )

    final_score = raw_score
    criticality_floor_applied = False
    if canonical_type in CRITICALITY_FLOOR_TYPES and open_failure_active and final_score < 25:
        final_score = 25
        criticality_floor_applied = True

    band = band_for_score(final_score)
    return {
        "score": final_score,
        "raw_score": raw_score,
        "raw_weighted_score": raw_weighted_score,
        "band": band,
        "recurring": recurring,
        "recurrence_rule_matched": recurrence_rule_matched,
        "rule_a_triggered": rule_a,
        "rule_b_triggered": rule_b,
        "criticality_floor_applied": criticality_floor_applied,
        "safety_hazard": hazard_active,
        "failures": failures_183d,
        "failures_30d": failures_30d,
        "complaints": complaints_90d,
        "critical_complaints": critical_complaints_90d,
        "complaint_criticality_threshold": active_threshold,
        "policy_version": policy_version,
        "complaints_30d": complaints_30d,
        "weights": dict(WEIGHTS),
        "factors": factors,
    }


def _is_poor_condition(asset, condition_scale=None):
    raw = asset.get("condition_rating") if asset.get("condition_rating") is not None else asset.get("condition", 3)
    cond = max(1, min(5, int(raw)))
    scale = condition_scale or asset.get("condition_rating_scale") or "1_unsafe_to_5_good"
    if scale == "1_best_to_5_worst":
        return cond >= 4
    return cond <= 2


def plan(
    asset,
    risk,
    complaint_dates,
    today=None,
    *,
    safety_hazard=None,
    has_open_standard_order=False,
    condition_scale=None,
):
    """
    Returns (kind, due_days, reason) or None.
    Safety Exception takes absolute precedence over recurring-failure suppression
    and any existing standard work order.
    """
    ref_date = _to_utc_date(today) if today is not None else datetime.now(timezone.utc).date()
    replaced_on = asset.get("replaced_on")

    qualifying_entries, hazard_from_complaints = _extract_qualifying_complaints(
        complaint_dates, replaced_on, asset=asset
    )
    qualifying_complaints = [e[0] for e in qualifying_entries]
    hazard_active = (
        bool(safety_hazard)
        if safety_hazard is not None
        else bool(risk.get("safety_hazard") or asset.get("safety_hazard") or hazard_from_complaints)
    )
    if hazard_active:
        return (
            MAKE_SAFE_KIND,
            1,
            "Safety exception: immediate hazard requires a Make-Safe Task at once"
            + (" (coexists with active standard work order)." if has_open_standard_order else "."),
        )

    if risk["recurring"]:
        rule = risk.get("recurrence_rule_matched")
        if rule == "both":
            detail = f"{risk['failures']} confirmed failures in 6 months and {risk['complaints_30d']} complaints + {risk['failures_30d']} failure(s) in 30 days"
        elif rule == "rule_b_2c_1f_30d":
            detail = f"{risk['complaints_30d']} qualifying complaints and {risk['failures_30d']} confirmed failure(s) within 30 days"
        else:
            detail = f"{risk['failures']} confirmed failures in 6 months"
        return (
            KINDS[3],
            3,
            f"High-risk recurring asset ({detail}). Another patch repair is unlikely to hold. Inspect in detail and plan replacement.",
        )

    cond_display = asset.get("condition_rating") if asset.get("condition_rating") is not None else asset.get("condition", 3)
    if _is_poor_condition(asset, condition_scale=condition_scale) or risk["score"] >= 50:
        return (
            KINDS[2],
            2 if risk["score"] >= 75 else 7,
            f"{risk['band']} risk ({risk['score']}), condition {cond_display} of 5.",
        )

    cutoff_14 = ref_date - timedelta(days=RECENT_COMPLAINT_PLAN_DAYS)
    if any(cutoff_14 <= d <= ref_date for d in qualifying_complaints):
        return (KINDS[1], 7, "A recent complaint needs a site check.")

    due = due_date(asset)
    if due is not None and due < ref_date:
        return (KINDS[0], 7, f"Inspection was due on {due.isoformat()}.")

    return None


def recommend(
    asset,
    risk,
    complaint_dates,
    today=None,
    *,
    safety_hazard=None,
    has_open_standard_order=False,
    condition_scale=None,
):
    """Structured recommendation wrapper around plan() including coexistence & approval metadata."""
    res = plan(
        asset,
        risk,
        complaint_dates,
        today,
        safety_hazard=safety_hazard,
        has_open_standard_order=has_open_standard_order,
        condition_scale=condition_scale,
    )
    if res is None:
        return {
            "kind": MONITOR_KIND,
            "due_days": None,
            "reason": "Asset within normal parameters; continue routine monitoring.",
            "is_make_safe": False,
            "coexists_with_standard_order": False,
            "supervisor_approval_required": False,
        }
    kind, days, reason = res
    is_make_safe = kind == MAKE_SAFE_KIND
    needs_approval = bool(
        risk["recurring"] or risk["band"] in ("High", "Critical") or kind == KINDS[3]
    )
    return {
        "kind": kind,
        "due_days": days,
        "reason": reason,
        "is_make_safe": is_make_safe,
        "coexists_with_standard_order": is_make_safe and bool(has_open_standard_order),
        "supervisor_approval_required": needs_approval,
    }
