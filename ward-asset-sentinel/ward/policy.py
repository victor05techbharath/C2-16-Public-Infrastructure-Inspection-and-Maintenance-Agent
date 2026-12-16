"""Dynamic complaint criticality policy management and audit persistence for SQLite & MongoDB."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import risk, service

POLICY_ID = "POLICY-DEFAULT"
DEFAULT_BANDS = {"Low": [0, 24], "Medium": [25, 49], "High": [50, 74], "Critical": [75, 100]}
_ALLOWED_PATCH_FIELDS = frozenset({"complaint_criticality_threshold", "reason"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc_iso(val: Any) -> str:
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    if val:
        return str(val)
    return _utc_now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def complaint_scoring_spec() -> dict[str, Any]:
    """Read-only metadata describing the deterministic 0-100 complaint criticality formula."""
    return {
        "scale": "0_to_100",
        "max_asset_risk_contribution": int(risk.WEIGHTS["citizen_complaints"]),
        "critical_complaint_multiplier": float(risk.CRITICAL_COMPLAINT_WEIGHT_MULTIPLIER),
        "components": {
            "safety_hazard": 40,
            "urgency_high": 35,
            "urgency_medium": 20,
            "urgency_low": 5,
            "asset_criticality_max": 20,
            "exposure_or_floor_asset": 5,
        },
    }


def validate_policy_patch(payload: Any) -> tuple[int, str | None]:
    """Strictly validates Super Admin risk-policy PATCH payloads."""
    if not isinstance(payload, Mapping):
        raise service.Refused("Request body must be a JSON object.")
    unknown = sorted(set(payload.keys()) - _ALLOWED_PATCH_FIELDS)
    if unknown:
        raise service.Refused(f"Unsupported policy field(s): {', '.join(unknown)}.")
    if "complaint_criticality_threshold" not in payload:
        raise service.Refused("Please provide complaint_criticality_threshold.")

    raw_threshold = payload["complaint_criticality_threshold"]
    if isinstance(raw_threshold, bool) or not isinstance(raw_threshold, int):
        raise service.Refused("complaint_criticality_threshold must be an integer between 1 and 100.")
    if not (risk.MIN_COMPLAINT_CRITICALITY_THRESHOLD <= raw_threshold <= risk.MAX_COMPLAINT_CRITICALITY_THRESHOLD):
        raise service.Refused("complaint_criticality_threshold must be between 1 and 100.")

    raw_reason = payload.get("reason")
    reason: str | None = None
    if raw_reason is not None:
        if not isinstance(raw_reason, str):
            raise service.Refused("reason must be a string.")
        trimmed = raw_reason.strip()[:300]
        reason = trimmed or None

    return raw_threshold, reason


def policy_to_dto(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Maps a SQLite row or MongoDB `risk_policies` document to the safe API DTO."""
    threshold_raw = doc.get("complaint_criticality_threshold")
    threshold = (
        int(threshold_raw)
        if threshold_raw is not None and not isinstance(threshold_raw, bool)
        else risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
    )
    weights = dict(doc.get("weights") or risk.WEIGHTS)
    bands = dict(doc.get("bands") or DEFAULT_BANDS)
    reason = doc.get("policy_reason") if "policy_reason" in doc else doc.get("reason")
    return {
        "policy_id": str(doc.get("policy_id") or POLICY_ID),
        "version": int(doc.get("version") or 1),
        "complaint_criticality_threshold": threshold,
        "complaint_scoring": complaint_scoring_spec(),
        "weights": weights,
        "bands": bands,
        "updated_by": doc.get("updated_by") or "SYSTEM",
        "updated_by_role": doc.get("updated_by_role") or "system",
        "updated_at": _format_utc_iso(doc.get("updated_at")),
        "reason": reason,
    }


def _default_mongo_policy_doc(now_dt: datetime) -> dict[str, Any]:
    return {
        "policy_id": POLICY_ID,
        "version": 1,
        "complaint_criticality_threshold": risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD,
        "weights": dict(risk.WEIGHTS),
        "bands": {k: list(v) for k, v in DEFAULT_BANDS.items()},
        "inspection_intervals_days": {
            risk._ASSET_TYPE_ALIASES[k.lower()][1]: int(v[0]) for k, v in risk.TYPES.items()
        },
        "criticality_floor_types": sorted(risk.CRITICALITY_FLOOR_TYPES),
        "updated_by": "SYSTEM",
        "updated_by_role": "system",
        "updated_at": now_dt,
        "policy_reason": "Default complaint criticality policy.",
    }


# ---------------------------------------------------------------------------
# SQLite Risk Policy Helpers
# ---------------------------------------------------------------------------


def ensure_sqlite_policy(con: Any) -> dict[str, Any]:
    row = con.execute("SELECT * FROM risk_policies WHERE policy_id=?", (POLICY_ID,)).fetchone()
    if row is None:
        now_iso = _format_utc_iso(_utc_now())
        con.execute(
            "INSERT OR IGNORE INTO risk_policies(policy_id, version, complaint_criticality_threshold, updated_by, updated_by_role, updated_at, reason) "
            "VALUES(?, 1, ?, 'SYSTEM', 'system', ?, 'Default complaint criticality policy.')",
            (POLICY_ID, risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD, now_iso),
        )
        row = con.execute("SELECT * FROM risk_policies WHERE policy_id=?", (POLICY_ID,)).fetchone()
    return dict(row)


def get_sqlite_policy(con: Any) -> dict[str, Any]:
    row = con.execute("SELECT * FROM risk_policies WHERE policy_id=?", (POLICY_ID,)).fetchone()
    if row is None:
        return policy_to_dto({"policy_id": POLICY_ID, "version": 1, "complaint_criticality_threshold": risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD})
    return policy_to_dto(dict(row))


def update_sqlite_policy(con: Any, *, payload: Any, actor: Mapping[str, Any]) -> dict[str, Any]:
    if str(actor.get("role") or "").strip().lower() != "super_admin":
        raise PermissionError("Only super_admin may update risk policies.")
    new_threshold, reason = validate_policy_patch(payload)
    cur = ensure_sqlite_policy(con)
    prev_threshold = int(cur["complaint_criticality_threshold"])
    prev_version = int(cur["version"])
    new_version = prev_version + 1
    now_iso = _format_utc_iso(_utc_now())
    actor_id = str(actor.get("user_id") or actor.get("username") or actor.get("id") or "super_admin")
    effective_reason = reason or f"Updated complaint criticality threshold from {prev_threshold} to {new_threshold}."

    res = con.execute(
        "UPDATE risk_policies SET complaint_criticality_threshold=?, version=?, updated_by=?, updated_by_role=?, updated_at=?, reason=? "
        "WHERE policy_id=? AND version=?",
        (new_threshold, new_version, actor_id, "super_admin", now_iso, effective_reason, POLICY_ID, prev_version),
    )
    if res.rowcount != 1:
        raise service.Refused("Risk policy was updated concurrently. Please retry.")

    con.execute(
        "INSERT INTO policy_audit(policy_id, previous_threshold, new_threshold, previous_version, new_version, actor_id, actor_role, reason, changed_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (POLICY_ID, prev_threshold, new_threshold, prev_version, new_version, actor_id, "super_admin", effective_reason, now_iso),
    )
    service.log(con, f"Policy {POLICY_ID} v{new_version}: complaint_criticality_threshold {prev_threshold} -> {new_threshold} by {actor_id}.")
    updated = con.execute("SELECT * FROM risk_policies WHERE policy_id=?", (POLICY_ID,)).fetchone()
    return policy_to_dto(dict(updated))


def list_sqlite_policy_audit(con: Any) -> list[dict[str, Any]]:
    rows = con.execute("SELECT * FROM policy_audit WHERE policy_id=? ORDER BY id DESC LIMIT 100", (POLICY_ID,)).fetchall()
    return [
        {
            "audit_id": f"AUD-{int(r['id']):05d}",
            "actor_id": r["actor_id"],
            "actor_role": r["actor_role"],
            "action": "config_updated",
            "target_id": r["policy_id"],
            "previous_threshold": int(r["previous_threshold"]),
            "new_threshold": int(r["new_threshold"]),
            "previous_version": int(r["previous_version"]),
            "new_version": int(r["new_version"]),
            "reason": r["reason"],
            "timestamp": r["changed_at"],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# MongoDB Risk Policy Repository
# ---------------------------------------------------------------------------


class RiskPolicyRepo:
    """MongoDB persistence for active complaint criticality policy and immutable audit logs."""

    def __init__(self, db: Any, counters: Any = None, *, tx_factory: Callable[[], Any] | None = None):
        from .repositories import CounterRepo

        self.db = db
        self.policies = db["risk_policies"]
        self.audit = db["audit_logs"]
        self.agent_logs = db["agent_logs"]
        self.counters = counters or CounterRepo(db)
        self.tx_factory = tx_factory

    @staticmethod
    def _skw(session: Any) -> dict[str, Any]:
        return {"session": session} if session is not None else {}

    def _ensure_policy_doc(self, *, session: Any = None) -> dict[str, Any]:
        kw = self._skw(session)
        doc = self.policies.find_one({"policy_id": POLICY_ID}, **kw)
        if doc is not None:
            return doc
        now_dt = _utc_now()
        try:
            created = self.policies.find_one_and_update(
                {"policy_id": POLICY_ID},
                {"$setOnInsert": _default_mongo_policy_doc(now_dt)},
                upsert=True,
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            if created is not None:
                return created
        except DuplicateKeyError:
            pass
        doc = self.policies.find_one({"policy_id": POLICY_ID}, **kw)
        if doc is None:
            raise service.Refused("Unable to initialize default risk policy.")
        return doc

    def get_policy(self, *, session: Any = None) -> dict[str, Any]:
        doc = self._ensure_policy_doc(session=session)
        return policy_to_dto(doc)

    def get_active_threshold_and_version(self, *, session: Any = None) -> tuple[int, int]:
        kw = self._skw(session)
        doc = self.policies.find_one(
            {"policy_id": POLICY_ID},
            {"_id": 0, "version": 1, "complaint_criticality_threshold": 1},
            **kw,
        )
        if doc is None:
            return risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD, 1
        raw_t = doc.get("complaint_criticality_threshold")
        thresh = (
            int(raw_t)
            if raw_t is not None and not isinstance(raw_t, bool)
            else risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
        )
        return thresh, int(doc.get("version") or 1)

    def update_policy(self, *, payload: Any, actor: Mapping[str, Any]) -> dict[str, Any]:
        if str(actor.get("role") or "").strip().lower() != "super_admin":
            raise PermissionError("Only super_admin may update risk policies.")
        new_threshold, reason = validate_policy_patch(payload)
        now_dt = _utc_now()
        actor_id = str(actor.get("user_id") or actor.get("username") or actor.get("id") or "super_admin")

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            cur = self._ensure_policy_doc(session=session)
            cur_version = int(cur.get("version") or 1)
            raw_prev = cur.get("complaint_criticality_threshold")
            prev_threshold = (
                int(raw_prev)
                if raw_prev is not None and not isinstance(raw_prev, bool)
                else risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
            )
            effective_reason = reason or (
                f"Updated complaint criticality threshold from {prev_threshold} to {new_threshold}."
            )
            updated = self.policies.find_one_and_update(
                {"policy_id": POLICY_ID, "version": cur_version},
                {
                    "$set": {
                        "complaint_criticality_threshold": new_threshold,
                        "updated_by": actor_id,
                        "updated_by_role": "super_admin",
                        "updated_at": now_dt,
                        "policy_reason": effective_reason,
                    },
                    "$inc": {"version": 1},
                },
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            if updated is None:
                raise service.Refused("Risk policy was updated concurrently. Please retry.")

            new_version = int(updated["version"])
            aud_id, _ = self.counters.next_business_id("AUD", 5)
            audit_doc = {
                "audit_id": aud_id,
                "actor_id": actor_id,
                "actor_role": "super_admin",
                "action": "config_updated",
                "target_type": "risk_policy",
                "target_id": POLICY_ID,
                "area_id": None,
                "reason": effective_reason,
                "metadata": {
                    "previous_threshold": prev_threshold,
                    "new_threshold": new_threshold,
                    "previous_version": cur_version,
                    "new_version": new_version,
                },
                "timestamp": now_dt,
            }
            self.audit.insert_one(audit_doc, **kw)

            log_id, log_seq = self.counters.next_business_id("LOG", 5)
            self.agent_logs.insert_one(
                {
                    "agent_log_id": log_id,
                    "legacy_agent_log_id": log_seq,
                    "at": now_dt,
                    "message": (
                        f"Policy {POLICY_ID} v{new_version}: complaint_criticality_threshold "
                        f"{prev_threshold} -> {new_threshold}."
                    ),
                    "context": {
                        "policy_id": POLICY_ID,
                        "previous_version": cur_version,
                        "new_version": new_version,
                    },
                },
                **kw,
            )
            return policy_to_dto(updated)

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                return _tx(session)

        # Standalone non-transactional double fallback with explicit snapshot compensation on audit failure
        pre_snapshot = dict(self._ensure_policy_doc())
        prev_version = int(pre_snapshot.get("version") or 1)
        raw_prev = pre_snapshot.get("complaint_criticality_threshold")
        prev_threshold = (
            int(raw_prev)
            if raw_prev is not None and not isinstance(raw_prev, bool)
            else risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
        )
        effective_reason = reason or (
            f"Updated complaint criticality threshold from {prev_threshold} to {new_threshold}."
        )
        updated = self.policies.find_one_and_update(
            {"policy_id": POLICY_ID, "version": prev_version},
            {
                "$set": {
                    "complaint_criticality_threshold": new_threshold,
                    "updated_by": actor_id,
                    "updated_by_role": "super_admin",
                    "updated_at": now_dt,
                    "policy_reason": effective_reason,
                },
                "$inc": {"version": 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise service.Refused("Risk policy was updated concurrently. Please retry.")

        new_version = int(updated["version"])
        try:
            aud_id, _ = self.counters.next_business_id("AUD", 5)
            self.audit.insert_one(
                {
                    "audit_id": aud_id,
                    "actor_id": actor_id,
                    "actor_role": "super_admin",
                    "action": "config_updated",
                    "target_type": "risk_policy",
                    "target_id": POLICY_ID,
                    "area_id": None,
                    "reason": effective_reason,
                    "metadata": {
                        "previous_threshold": prev_threshold,
                        "new_threshold": new_threshold,
                        "previous_version": prev_version,
                        "new_version": new_version,
                    },
                    "timestamp": now_dt,
                }
            )
            log_id, log_seq = self.counters.next_business_id("LOG", 5)
            self.agent_logs.insert_one(
                {
                    "agent_log_id": log_id,
                    "legacy_agent_log_id": log_seq,
                    "at": now_dt,
                    "message": (
                        f"Policy {POLICY_ID} v{new_version}: complaint_criticality_threshold "
                        f"{prev_threshold} -> {new_threshold}."
                    ),
                    "context": {
                        "policy_id": POLICY_ID,
                        "previous_version": prev_version,
                        "new_version": new_version,
                    },
                }
            )
        except Exception:
            restore = {k: v for k, v in pre_snapshot.items() if k != "_id"}
            self.policies.update_one({"policy_id": POLICY_ID}, {"$set": restore})
            raise
        return policy_to_dto(updated)

    def list_policy_audit(self, *, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        cursor = self.audit.find(
            {"target_type": "risk_policy", "target_id": POLICY_ID},
            {"_id": 0},
        ).sort([("timestamp", DESCENDING), ("audit_id", DESCENDING)])
        limit_fn = getattr(cursor, "limit", None)
        docs = list(limit_fn(safe_limit) if callable(limit_fn) else list(cursor)[:safe_limit])
        out: list[dict[str, Any]] = []
        for d in docs:
            meta = dict(d.get("metadata") or {})
            out.append(
                {
                    "audit_id": d.get("audit_id"),
                    "actor_id": d.get("actor_id"),
                    "actor_role": d.get("actor_role"),
                    "action": d.get("action"),
                    "target_id": d.get("target_id"),
                    "previous_threshold": meta.get("previous_threshold"),
                    "new_threshold": meta.get("new_threshold"),
                    "previous_version": meta.get("previous_version"),
                    "new_version": meta.get("new_version"),
                    "reason": d.get("reason"),
                    "timestamp": _format_utc_iso(d.get("timestamp")),
                }
            )
        return out
