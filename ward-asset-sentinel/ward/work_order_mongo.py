"""MongoDB WorkOrder repository and team-capacity primitives for Phase 3B-3.

Provides SQLite-compatible work-order DTO enrichment without N+1 queries,
atomic team capacity reservation via `counters` + conditional status updates,
and helper builders compliant with strict `$jsonSchema` rules in `ward/mongo.py`.
"""
from __future__ import annotations

from typing import Any, Mapping

from pymongo import ReturnDocument

from . import risk, service
from .repositories import CounterRepo, _to_iso_date


def parse_strict_bool(value: Any, field_name: str, *, default: bool | None = None) -> bool:
    """Validates boolean parameters strictly; rejects ambiguous truthy strings like 'false' via bool()."""
    if value is None:
        if default is not None:
            return default
        raise service.Refused(f"{field_name} must be a boolean.")
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in ("true", "1"):
            return True
        if token in ("false", "0"):
            return False
        if token == "" and default is not None:
            return default
    raise service.Refused(f"{field_name} must be a boolean.")


def _cap_counter_id(team_name: str) -> str:
    return f"CAP::{team_name}"


class WorkOrderRepo:
    """MongoDB persistence for work orders, batch DTO enrichment, and atomic capacity slots."""

    ACTIVE_LOAD_STATUSES = ("assigned", "in_progress", "partial_blocked", "review")

    def __init__(self, db: Any, counters: CounterRepo | None = None):
        self.db = db
        self.work_orders = db["work_orders"]
        self.assets = db["assets"]
        self.complaints = db["complaints"]
        self.maintenance = db["maintenance_history"]
        self.attachments = db["attachments"]
        self.users = db["users"]
        self.policies = db["risk_policies"]
        self.areas = db["areas"]
        self.counters = counters or CounterRepo(db)

    @staticmethod
    def _skw(session: Any) -> dict[str, Any]:
        return {"session": session} if session is not None else {}

    def get_by_legacy_or_business_id(self, order_id: int | str, *, session: Any = None) -> dict[str, Any]:
        kw = self._skw(session)
        if isinstance(order_id, int) and not isinstance(order_id, bool):
            doc = self.work_orders.find_one({"legacy_order_id": order_id}, **kw)
            if doc:
                return doc
        else:
            raw = str(order_id or "").strip()
            if raw.isdigit():
                doc = self.work_orders.find_one({"legacy_order_id": int(raw)}, **kw)
                if doc:
                    return doc
            doc = self.work_orders.find_one({"work_order_id": raw}, **kw)
            if doc:
                return doc
        raise service.Refused("That work order does not exist.")

    def _resolve_team_catalog(self, session: Any = None) -> dict[str, dict[str, Any]]:
        kw = self._skw(session)
        policy = self.policies.find_one({"policy_id": "POLICY-DEFAULT"}, {"legacy_teams": 1}, **kw)
        teams = list((policy or {}).get("legacy_teams") or [])
        if not teams:
            area = self.areas.find_one({"active": True}, {"legacy_teams": 1}, **kw)
            teams = list((area or {}).get("legacy_teams") or [])
        catalog: dict[str, dict[str, Any]] = {}
        for t in teams:
            name = t.get("legacy_team_name")
            if name:
                catalog[name] = {
                    "name": name,
                    "skill": str(t.get("skill") or ""),
                    "canonical_skill": str(t.get("canonical_skill") or ""),
                    "capacity": int(t.get("capacity", 3)),
                }
        return catalog

    def validate_team_for_asset(
        self, team_name: str, asset_doc: Mapping[str, Any], *, session: Any = None
    ) -> dict[str, Any]:
        clean = str(team_name or "").strip()
        catalog = self._resolve_team_catalog(session=session)
        team_meta = catalog.get(clean)
        _, _, required_skill, _ = risk._asset_meta(asset_doc)
        req_low = required_skill.strip().lower()
        if not team_meta:
            raise service.Refused(f"This job needs a {required_skill} team.")
        team_skill = team_meta["skill"].strip().lower()
        team_can = team_meta["canonical_skill"].replace("_", " ").strip().lower()
        if team_skill != req_low and team_can != req_low:
            raise service.Refused(f"This job needs a {required_skill} team.")
        return team_meta

    def _live_active_order_ids(self, team_name: str, *, session: Any = None) -> list[str]:
        kw = self._skw(session)
        return sorted(
            {
                w["work_order_id"]
                for w in self.work_orders.find(
                    {"legacy_team_name": team_name, "status": {"$in": list(self.ACTIVE_LOAD_STATUSES)}},
                    {"_id": 0, "work_order_id": 1},
                    **kw,
                )
                if w.get("work_order_id")
            }
        )

    def active_team_load(self, team_name: str, *, session: Any = None) -> int:
        return len(self._live_active_order_ids(team_name, session=session))

    def count_open_orders(self, *, session: Any = None) -> int:
        """Returns count of non-closed work orders (including coexisting make-safe and standard orders)."""
        kw = self._skw(session)
        return sum(1 for _ in self.work_orders.find({"status": {"$ne": "closed"}}, {"_id": 1}, **kw))

    def list_work_order_teams(
        self,
        *,
        statuses: tuple[str, ...] | None = None,
        session: Any = None,
    ) -> list[dict[str, Any]]:
        """Read-only team capacity summary; defaults to capacity-slot statuses unless overridden (e.g. ('assigned',) for /api/overview)."""
        kw = self._skw(session)
        catalog = self._resolve_team_catalog(session=session)
        if not catalog:
            return []
        target_statuses = list(statuses) if statuses is not None else list(self.ACTIVE_LOAD_STATUSES)
        loads: dict[str, int] = {name: 0 for name in catalog}
        for o in self.work_orders.find(
            {"status": {"$in": target_statuses}},
            {"_id": 0, "legacy_team_name": 1},
            **kw,
        ):
            tname = o.get("legacy_team_name")
            if tname in loads:
                loads[tname] += 1
        out: list[dict[str, Any]] = []
        for name in sorted(catalog):
            meta = catalog[name]
            cap = int(meta["capacity"])
            load = loads.get(name, 0)
            out.append(
                {
                    "name": name,
                    "skill": meta["skill"],
                    "capacity": cap,
                    "load": load,
                    "available_capacity": max(0, cap - load),
                }
            )
        return out

    def ensure_capacity_counter_synced(self, team_name: str, *, session: Any = None) -> dict[str, Any]:
        """Database-atomic initialization and non-destructive reconciliation of `CAP::<team>`."""
        kw = self._skw(session)
        cap_id = _cap_counter_id(team_name)
        live_ids = self._live_active_order_ids(team_name, session=session)
        doc = self.counters.col.find_one({"_id": cap_id}, **kw)
        if doc is None:
            doc = self.counters.col.find_one_and_update(
                {"_id": cap_id},
                {"$setOnInsert": {"seq": len(live_ids), "active_order_ids": live_ids}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            return doc or {"_id": cap_id, "seq": len(live_ids), "active_order_ids": live_ids}

        # Upgrade legacy/synthetic numeric-only counter via exact CAS without discarding concurrent additions
        if doc.get("active_order_ids") is None:
            observed_seq = int(doc.get("seq", 0))
            if observed_seq < len(live_ids):
                target_seq = len(live_ids)
            elif observed_seq > len(live_ids):
                # Reconcile legacy stale-high counter (when active_order_ids is absent) to actual live active orders
                target_seq = len(live_ids)
            else:
                target_seq = len(live_ids)
            upgraded = self.counters.col.find_one_and_update(
                {"_id": cap_id, "seq": observed_seq, "active_order_ids": {"$exists": False}},
                {"$set": {"seq": target_seq, "active_order_ids": live_ids}},
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            if upgraded is not None:
                doc = upgraded
            else:
                doc = self.counters.col.find_one({"_id": cap_id}, **kw) or doc

        # Non-destructive merge for pre-existing active orders not yet recorded in active_order_ids
        tracked_set = set(doc.get("active_order_ids") or [])
        for missing_id in live_ids:
            if missing_id not in tracked_set:
                updated = self.counters.col.find_one_and_update(
                    {"_id": cap_id, "active_order_ids": {"$ne": missing_id}},
                    {"$addToSet": {"active_order_ids": missing_id}, "$inc": {"seq": 1}},
                    return_document=ReturnDocument.AFTER,
                    **kw,
                )
                if updated is not None:
                    doc = updated
                    tracked_set = set(doc.get("active_order_ids") or [])

        # If manual corruption lowered seq below len(active_order_ids), reconcile upward via exact CAS
        tracked_list = list(doc.get("active_order_ids") or [])
        cur_seq = int(doc.get("seq", 0))
        if cur_seq < len(tracked_list):
            fixed = self.counters.col.find_one_and_update(
                {"_id": cap_id, "seq": cur_seq, "active_order_ids": tracked_list},
                {"$set": {"seq": len(tracked_list)}},
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            if fixed is not None:
                doc = fixed
        return doc

    def _prune_provably_dead_slots(self, team_name: str, *, session: Any = None) -> None:
        """Removes only closed, reassigned-away, or deleted order IDs via per-ID atomic `$pull`."""
        kw = self._skw(session)
        cap_id = _cap_counter_id(team_name)
        doc = self.counters.col.find_one({"_id": cap_id}, **kw)
        if not doc:
            return
        tracked = list(doc.get("active_order_ids") or [])
        if tracked:
            found = {
                w["work_order_id"]: w
                for w in self.work_orders.find(
                    {"work_order_id": {"$in": tracked}},
                    {"_id": 0, "work_order_id": 1, "status": 1, "legacy_team_name": 1},
                    **kw,
                )
            }
            for tid in tracked:
                wo = found.get(tid)
                # Only prune IDs provably no longer owned by team_name (never prune queued/in-flight unassigned!)
                is_dead = (
                    wo is None
                    or wo.get("status") == "closed"
                    or (wo.get("legacy_team_name") not in (team_name, None))
                )
                if is_dead:
                    self.counters.col.find_one_and_update(
                        {"_id": cap_id, "active_order_ids": tid, "seq": {"$gt": 0}},
                        {"$pull": {"active_order_ids": tid}, "$inc": {"seq": -1}},
                        **kw,
                    )
        # Check whether seq exceeds len(active_order_ids) due to manual counter poisoning
        after = self.counters.col.find_one({"_id": cap_id}, **kw)
        if after and isinstance(after.get("active_order_ids"), list):
            after_ids = list(after["active_order_ids"])
            obs_seq = int(after.get("seq", 0))
            if obs_seq > len(after_ids):
                self.counters.col.find_one_and_update(
                    {"_id": cap_id, "seq": obs_seq, "active_order_ids": after_ids},
                    {"$set": {"seq": len(after_ids)}},
                    **kw,
                )

    def acquire_team_slot(
        self,
        team_name: str,
        capacity: int,
        *,
        work_order_id: str | None = None,
        session: Any = None,
    ) -> bool:
        """Database-atomic, idempotent per-order capacity reservation on `counters[CAP::<team>]`."""
        kw = self._skw(session)
        cap_id = _cap_counter_id(team_name)
        cap_int = int(capacity)

        doc = self.ensure_capacity_counter_synced(team_name, session=session)
        if work_order_id and work_order_id in (doc.get("active_order_ids") or []):
            # Order already owns a capacity slot on this team -> idempotent success without double-counting
            return True

        for attempt in range(2):
            if work_order_id:
                claimed = self.counters.col.find_one_and_update(
                    {"_id": cap_id, "active_order_ids": {"$ne": work_order_id}, "seq": {"$lt": cap_int}},
                    {"$addToSet": {"active_order_ids": work_order_id}, "$inc": {"seq": 1}},
                    return_document=ReturnDocument.AFTER,
                    **kw,
                )
                if claimed is not None:
                    return True
                cur = self.counters.col.find_one({"_id": cap_id}, **kw)
                if cur and work_order_id in (cur.get("active_order_ids") or []):
                    return True
            else:
                claimed = self.counters.col.find_one_and_update(
                    {"_id": cap_id, "seq": {"$lt": cap_int}},
                    {"$inc": {"seq": 1}},
                    return_document=ReturnDocument.AFTER,
                    **kw,
                )
                if claimed is not None:
                    return True

            if attempt == 0:
                self._prune_provably_dead_slots(team_name, session=session)

        return False

    def release_team_slot(
        self,
        team_name: str | None,
        *,
        work_order_id: str | None = None,
        session: Any = None,
    ) -> None:
        """Database-atomic, idempotent release of 1 team slot (never double-releases for an order)."""
        if not team_name:
            return
        kw = self._skw(session)
        cap_id = _cap_counter_id(team_name)
        if work_order_id:
            res = self.counters.col.find_one_and_update(
                {"_id": cap_id, "active_order_ids": work_order_id, "seq": {"$gt": 0}},
                {"$pull": {"active_order_ids": work_order_id}, "$inc": {"seq": -1}},
                return_document=ReturnDocument.AFTER,
                **kw,
            )
            if res is not None:
                return
            doc = self.counters.col.find_one({"_id": cap_id}, **kw)
            if doc is None:
                self.ensure_capacity_counter_synced(team_name, session=session)
                return
            if isinstance(doc.get("active_order_ids"), list):
                if int(doc.get("seq", 0)) > len(doc["active_order_ids"]):
                    self._prune_provably_dead_slots(team_name, session=session)
                # Order was not held in active_order_ids -> duplicate release is an idempotent no-op
                return
            # Legacy counter doc lacked active_order_ids: reconcile safely via CAS
            self.ensure_capacity_counter_synced(team_name, session=session)
            return

        res = self.counters.col.find_one_and_update(
            {"_id": cap_id, "seq": {"$gt": 0}},
            {"$inc": {"seq": -1}},
            return_document=ReturnDocument.AFTER,
            **kw,
        )
        if res is None:
            self.ensure_capacity_counter_synced(team_name, session=session)

    def adjust_technician_active_count(self, user_id: str | None, delta: int, *, session: Any = None) -> None:
        if not user_id or delta == 0:
            return
        kw = self._skw(session)
        delta_int = int(delta)
        if delta_int > 0:
            self.users.find_one_and_update(
                {"user_id": user_id},
                {"$inc": {"active_order_count": delta_int}},
                **kw,
            )
            return
        need = abs(delta_int)
        dec = self.users.find_one_and_update(
            {"user_id": user_id, "active_order_count": {"$gte": need}},
            {"$inc": {"active_order_count": -need}},
            **kw,
        )
        if dec is None:
            self.users.update_one(
                {"user_id": user_id, "active_order_count": {"$lt": need}},
                {"$set": {"active_order_count": 0}},
                **kw,
            )

    def resolve_assignee_for_team(self, team_name: str, *, session: Any = None) -> str | None:
        kw = self._skw(session)
        tech = self.users.find_one(
            {"role": "technician", "status": "active", "legacy_team_name": team_name},
            {"user_id": 1},
            **kw,
        )
        return tech["user_id"] if tech else None

    def list_orders(
        self,
        *,
        actor: Mapping[str, Any],
        include_closed: bool = False,
        ref_date: Any = None,
    ) -> list[dict[str, Any]]:
        role = str(actor.get("role") or "").strip().lower()
        query: dict[str, Any] = {}
        if role == "technician":
            team = actor.get("team")
            if not team:
                return []
            query["legacy_team_name"] = team
            if not include_closed:
                query["status"] = {"$ne": "closed"}
        elif role not in ("employee", "admin", "super_admin"):
            return []

        orders = list(self.work_orders.find(query))
        if not orders:
            return []

        asset_ids = sorted({o["asset_id"] for o in orders if o.get("asset_id")})
        assets_by_id = {
            a["asset_id"]: a for a in self.assets.find({"asset_id": {"$in": asset_ids}})
        } if asset_ids else {}

        failures_by_asset: dict[str, list[dict[str, Any]]] = {}
        for f in self.maintenance.find({"asset_id": {"$in": asset_ids}, "record_type": "confirmed_failure"}):
            failures_by_asset.setdefault(f["asset_id"], []).append(f)

        complaints_by_asset: dict[str, list[dict[str, Any]]] = {}
        for c in self.complaints.find({"asset_id": {"$in": asset_ids}, "status": {"$ne": "resolved"}, "resolved_at": None}):
            complaints_by_asset.setdefault(c["asset_id"], []).append(c)

        att_ids = sorted({
            (o.get("completion_evidence") or {}).get("photo_attachment_id")
            for o in orders
            if (o.get("completion_evidence") or {}).get("photo_attachment_id")
        })
        storage_by_att_id = {
            a["attachment_id"]: a["storage_key"]
            for a in self.attachments.find({"attachment_id": {"$in": att_ids}}, {"_id": 0, "attachment_id": 1, "storage_key": 1})
        } if att_ids else {}

        # Sort parity with SQLite: status='closed' last, escalated DESC, due_date ASC
        def _sort_key(o: Mapping[str, Any]) -> tuple[int, int, str, int]:
            is_closed = 1 if o.get("status") == "closed" else 0
            esc = -int(bool(o.get("escalated")))
            due_iso = _to_iso_date(o.get("due_date")) or "9999-12-31"
            lid = int(o["legacy_order_id"]) if isinstance(o.get("legacy_order_id"), int) else 0
            return (is_closed, esc, due_iso, lid)

        orders.sort(key=_sort_key)

        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()

        out: list[dict[str, Any]] = []
        for o in orders:
            aid = o["asset_id"]
            asset = assets_by_id.get(aid)
            if asset:
                cond_scale = asset.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
                open_complaints = complaints_by_asset.get(aid, [])
                r = risk.score(
                    asset,
                    failures_by_asset.get(aid, []),
                    open_complaints,
                    today=ref_date,
                    condition_scale=cond_scale,
                    complaint_criticality_threshold=threshold,
                    policy_version=policy_ver,
                )
                coords = (asset.get("location") or {}).get("coordinates") or [None, None]
                lat, lng = coords[1], coords[0]
                map_x = asset.get("legacy_map_x", 400)
                map_y = asset.get("legacy_map_y", 240)
                asset_type_label = risk._ASSET_TYPE_ALIASES.get(
                    str(asset.get("asset_type") or "").lower(), (str(asset.get("asset_type") or ""), "")
                )[0]
                asset_name = asset.get("asset_name", aid)
                place = asset.get("location_name") or asset.get("ward") or ""
                comp_texts = [str(c.get("description") or "") for c in open_complaints if c.get("description")]
            else:
                r = {
                    "score": int(o.get("risk_score_at_creation") or 0),
                    "band": o.get("risk_band_at_creation") or "Low",
                    "recurring": False,
                    "factors": [],
                }
                lat, lng = None, None
                map_x, map_y = 400, 240
                asset_type_label = ""
                asset_name = aid
                place = ""
                comp_texts = []

            ce = o.get("completion_evidence") or {}
            ver = o.get("verification") or {}
            att_id = ce.get("photo_attachment_id")
            photo_key = storage_by_att_id.get(att_id) if att_id else ce.get("photo_storage_key")
            note_val = ce.get("notes") if ce else ver.get("comment")

            out.append(
                {
                    "id": o.get("legacy_order_id") if o.get("legacy_order_id") is not None else o["work_order_id"],
                    "work_order_id": o["work_order_id"],
                    "asset_id": aid,
                    "asset_name": asset_name,
                    "place": place,
                    "map_x": map_x,
                    "map_y": map_y,
                    "type": asset_type_label,
                    "kind": o.get("legacy_kind") or o.get("work_order_type"),
                    "reason": o.get("reason", ""),
                    "source": o.get("legacy_source") or o.get("source"),
                    "due_on": _to_iso_date(o.get("due_date")),
                    "status": o.get("status"),
                    "team": o.get("legacy_team_name"),
                    "note": note_val,
                    "photo": photo_key,
                    "ai_check": ce.get("ai_check") if ce else None,
                    "escalated": 1 if o.get("escalated") else 0,
                    "created_on": _to_iso_date(o.get("created_at")),
                    "closed_on": _to_iso_date(o.get("resolved_at")),
                    "lat": lat,
                    "lng": lng,
                    "risk": r,
                    "complaints": comp_texts,
                }
            )
        return out
