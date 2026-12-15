"""MongoDB repositories and workflow orchestration for Phase 3B-2:
attachments (GridFS), complaints, inspections, confirmed failures, deterministic risk
recalculation, and internal rule-based maintenance order dispatch.

All writes satisfy strict $jsonSchema validators in `ward/mongo.py` without altering
existing production schemas or indexes.
"""
from __future__ import annotations

import io
import copy
import re
import secrets
import hashlib
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from bson import ObjectId
from gridfs import GridFSBucket
from gridfs.errors import NoFile
from PIL import Image, ImageOps, UnidentifiedImageError
from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import risk, service
from .repositories import (
    CounterRepo,
    _to_iso_date,
    _utc_now,
    _utc_today,
    _validate_coordinates,
)

MAX_PHOTO_BYTES = 6 * 1024 * 1024

_WORK_ORDER_KIND_MAP = {
    "Preventive inspection": "preventive_maintenance",
    "Complaint check": "complaint_check",
    "Corrective repair": "repair",
    "Detailed inspection / replacement": "replacement_assessment",
    "Make-safe task": "make_safe",
}

_COMPLAINT_STATUS_LABELS = {
    None: "Received",
    "queued": "Received",
    "assigned": "Team assigned",
    "in_progress": "Team assigned",
    "partial_blocked": "Team assigned",
    "review": "Work done, being checked",
}


def _map_order_source(legacy_source: str, work_order_type: str) -> str:
    src = str(legacy_source or "").strip().lower()
    if src == "ai":
        return "ai_agent"
    if src == "safety_exception" or work_order_type == "make_safe":
        return "safety_exception"
    if work_order_type == "complaint_check":
        return "complaint"
    if work_order_type in ("repair", "replacement_assessment", "detailed_inspection"):
        return "complaint"
    return "scheduler"


def _top_risk_explanation(r: Mapping[str, Any]) -> str:
    top_factors = sorted(r["factors"], key=lambda f: -f["contribution"])[:2]
    return f"{r['band']} risk ({r['score']}/100): " + ", ".join(
        f"{f['label']}={f['contribution']}" for f in top_factors
    )


def _to_gridfs_object_id(raw_id: Any) -> Any:
    if isinstance(raw_id, str) and len(raw_id) == 24:
        try:
            return ObjectId(raw_id)
        except Exception:
            return raw_id
    return raw_id


class AttachmentRepo:
    """GridFS binary storage and attachment metadata repository with strict RBAC checks."""

    def __init__(
        self,
        db: Any,
        counters: CounterRepo | None = None,
        *,
        bucket: Any | None = None,
        bucket_factory: Callable[[Any], Any] | None = None,
    ):
        self.db = db
        self.attachments = db["attachments"]
        self.complaints = db["complaints"]
        self.work_orders = db["work_orders"]
        self.agent_logs = db["agent_logs"]
        self.counters = counters or CounterRepo(db)
        self._bucket = bucket
        self._bucket_factory = bucket_factory or (lambda database: GridFSBucket(database))

    @property
    def bucket(self) -> Any:
        if self._bucket is None:
            self._bucket = self._bucket_factory(self.db)
        return self._bucket

    @staticmethod
    def sanitize_jpeg_upload(upload: Any) -> dict[str, Any] | None:
        """Validates, EXIF-transposes, strips metadata, resizes, and encodes upload as JPEG."""
        if upload is None or not getattr(upload, "filename", None):
            return None
        stream = getattr(upload, "stream", None)
        if stream is None:
            raise service.Refused("That file is not a readable photo. Use JPG or PNG.")
        try:
            stream.seek(0)
        except Exception:
            pass
        try:
            with Image.open(stream) as opened:
                img = ImageOps.exif_transpose(opened).convert("RGB")
                img.thumbnail((1280, 1280))
                out = io.BytesIO()
                img.save(out, "JPEG", quality=80)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
            raise service.Refused("That file is not a readable photo. Use JPG or PNG.") from exc

        jpeg_bytes = out.getvalue()
        size_bytes = len(jpeg_bytes)
        if size_bytes <= 0:
            raise service.Refused("That file is not a readable photo. Use JPG or PNG.")
        if size_bytes > MAX_PHOTO_BYTES:
            raise service.Refused("The photo is too large (6 MB limit).")
        sha256_hex = hashlib.sha256(jpeg_bytes).hexdigest()
        storage_key = secrets.token_hex(16) + ".jpg"
        return {
            "storage_key": storage_key,
            "raw_bytes": jpeg_bytes,
            "size_bytes": size_bytes,
            "sha256": sha256_hex,
            "mime_type": "image/jpeg",
        }

    def upload_gridfs_bytes(self, prepared: Mapping[str, Any]) -> tuple[str, Any]:
        """Streams sanitized JPEG bytes into GridFS outside any database transaction."""
        att_id, _ = self.counters.next_business_id("ATT", 5)
        file_id = self.bucket.upload_from_stream(
            prepared["storage_key"],
            prepared["raw_bytes"],
            metadata={
                "attachment_id": att_id,
                "sha256": prepared["sha256"],
                "size_bytes": int(prepared["size_bytes"]),
                "mime_type": prepared["mime_type"],
            },
        )
        return att_id, file_id

    def build_attachment_doc(
        self,
        *,
        att_id: str,
        prepared: Mapping[str, Any],
        gridfs_file_id: Any,
        entity_type: str,
        entity_id: str,
        asset_id: str,
        area_id: str,
        photo_role: str,
        uploaded_by: str,
        uploaded_at: datetime,
    ) -> dict[str, Any]:
        return {
            "attachment_id": att_id,
            "storage_key": prepared["storage_key"],
            "storage_backend": "gridfs",
            "entity_type": entity_type,
            "entity_id": entity_id,
            "asset_id": asset_id,
            "area_id": area_id,
            "photo_role": photo_role,
            "mime_type": prepared["mime_type"],
            "size_bytes": int(prepared["size_bytes"]),
            "sha256": prepared["sha256"],
            "gridfs_file_id": str(gridfs_file_id),
            "uploaded_by": uploaded_by,
            "uploaded_at": uploaded_at,
        }

    def delete_unreferenced_gridfs_file(
        self,
        gridfs_file_id: Any,
        *,
        storage_key: str,
        attachment_id: str,
    ) -> bool:
        """Compensating cleanup removing only a newly staged orphan GridFS file."""
        try:
            self.bucket.delete(_to_gridfs_object_id(gridfs_file_id))
            return True
        except Exception as exc:
            try:
                agl_id, _ = self.counters.next_business_id("AGL", 5)
                self.agent_logs.insert_one(
                    {
                        "agent_log_id": agl_id,
                        "at": _utc_now(),
                        "message": f"Orphan GridFS cleanup failed ({attachment_id} / {storage_key}): {type(exc).__name__}",
                        "context": {"attachment_id": attachment_id, "storage_key": storage_key},
                    }
                )
            except Exception:
                pass
            return False

    def _is_authorized(self, att: Mapping[str, Any], storage_key: str, actor: Mapping[str, Any]) -> bool:
        role = str(actor.get("role") or "").strip().lower()
        if role in ("employee", "admin"):
            return True
        uid = actor.get("user_id")
        if role in ("public", "citizen"):
            if not uid:
                return False
            found = self.complaints.find_one(
                {
                    "citizen_id": uid,
                    "$or": [
                        {"photo_attachment_ids": att["attachment_id"]},
                        {"legacy_photo_key": storage_key},
                    ],
                },
                {"_id": 1},
            )
            return found is not None
        if role == "technician":
            team = actor.get("team")
            wo_filters: list[dict[str, Any]] = []
            if team:
                wo_filters.append({"legacy_team_name": team})
            if uid:
                wo_filters.append({"assignee_id": uid})
            if not wo_filters:
                return False
            if att.get("entity_type") == "complaint":
                linked = self.complaints.find_one(
                    {
                        "complaint_id": att.get("entity_id"),
                        "asset_id": att.get("asset_id"),
                    },
                    {"_id": 1},
                )
                if linked is None:
                    return False
                wo = self.work_orders.find_one({"asset_id": att.get("asset_id"), "$or": wo_filters}, {"_id": 1})
                return wo is not None
            if att.get("entity_type") in ("work_order_completion", "work_order_progress"):
                wo = self.work_orders.find_one({"work_order_id": att.get("entity_id"), "$or": wo_filters}, {"_id": 1})
                return wo is not None
            return False
        return False

    def get_authorized_photo(self, name: str, actor: Mapping[str, Any]) -> tuple[bytes, str] | None:
        raw = str(name or "").strip()
        if not raw or "/" in raw or "\\" in raw or ".." in raw or Path(raw).name != raw:
            return None
        att = self.attachments.find_one({"storage_key": raw})
        if not att or att.get("storage_backend") != "gridfs":
            return None
        if not self._is_authorized(att, raw, actor):
            return None

        gridfs_id = att.get("gridfs_file_id")
        stream = None
        if gridfs_id is not None:
            try:
                stream = self.bucket.open_download_stream(_to_gridfs_object_id(gridfs_id))
            except NoFile:
                stream = None
        if stream is None:
            try:
                stream = self.bucket.open_download_stream_by_name(att["storage_key"])
            except NoFile:
                return None
        try:
            data = stream.read()
        finally:
            close_fn = getattr(stream, "close", None)
            if callable(close_fn):
                close_fn()
        return data, str(att.get("mime_type") or "image/jpeg")


class ComplaintRepo:
    """MongoDB persistence for citizen complaints and SQLite-compatible DTO projection."""

    def __init__(self, db: Any, counters: CounterRepo | None = None):
        self.db = db
        self.complaints = db["complaints"]
        self.assets = db["assets"]
        self.work_orders = db["work_orders"]
        self.attachments = db["attachments"]
        self.counters = counters or CounterRepo(db)

    def build_complaint_doc(
        self,
        *,
        cmp_seq: int,
        asset_doc: Mapping[str, Any],
        citizen_id: str,
        description: str,
        reported_at: datetime,
        geo_point: dict[str, Any] | None,
        safety_hazard: bool,
        attachment_id: str | None = None,
        storage_key: str | None = None,
    ) -> dict[str, Any]:
        cmp_id = f"CMP-{cmp_seq:06d}"
        doc: dict[str, Any] = {
            "complaint_id": cmp_id,
            "legacy_complaint_id": cmp_seq,
            "legacy_complaint_code": f"C-{cmp_seq}",
            "citizen_id": citizen_id,
            "asset_id": asset_doc["asset_id"],
            "area_id": asset_doc["area_id"],
            "location_name": asset_doc.get("location_name") or asset_doc.get("ward") or "",
            "ward": asset_doc["ward"],
            "description": description,
            "category": None,
            "ai_urgency": None,
            "matching_confidence": 1.0,
            "match_review_required": False,
            "safety_hazard": bool(safety_hazard),
            "duplicate_of_complaint_id": None,
            "canonical_complaint_id": cmp_id,
            "linked_work_order_id": None,
            "photo_attachment_ids": [attachment_id] if attachment_id else [],
            "legacy_photo_key": storage_key,
            "status": "open",
            "migration_warnings": [],
            "reported_at": reported_at,
            "resolved_at": None,
        }
        if geo_point is not None:
            doc["location"] = geo_point
            doc["coordinate_provenance"] = "citizen_gps"
        else:
            # Omit location completely when GPS was not captured so sparse 2dsphere index stays clean
            doc["coordinate_provenance"] = "missing_gps"
        return doc

    def list_complaints(self, *, actor: Mapping[str, Any]) -> list[dict[str, Any]]:
        role = str(actor.get("role") or "").strip().lower()
        query: dict[str, Any] = {}
        if role in ("public", "citizen"):
            query["citizen_id"] = actor["user_id"]
        elif role not in ("employee", "admin"):
            return []

        docs = list(
            self.complaints.find(query).sort(
                [("reported_at", DESCENDING), ("legacy_complaint_id", DESCENDING)]
            )
        )
        if not docs:
            return []

        asset_ids = sorted({d["asset_id"] for d in docs if d.get("asset_id")})
        assets_by_id = {
            a["asset_id"]: a
            for a in self.assets.find(
                {"asset_id": {"$in": asset_ids}},
                {"_id": 0, "asset_id": 1, "asset_name": 1, "location_name": 1, "ward": 1},
            )
        } if asset_ids else {}

        open_orders_by_asset: dict[str, dict[str, Any]] = {}
        if asset_ids:
            for wo in self.work_orders.find({"asset_id": {"$in": asset_ids}, "status": {"$ne": "closed"}}):
                aid = wo["asset_id"]
                if wo.get("is_active_standard_order") or aid not in open_orders_by_asset:
                    open_orders_by_asset[aid] = wo

        att_ids = sorted({aid for d in docs for aid in (d.get("photo_attachment_ids") or [])})
        storage_keys_by_att_id = {
            a["attachment_id"]: a["storage_key"]
            for a in self.attachments.find(
                {"attachment_id": {"$in": att_ids}},
                {"_id": 0, "attachment_id": 1, "storage_key": 1},
            )
        } if att_ids else {}

        out: list[dict[str, Any]] = []
        for c in docs:
            aid = c.get("asset_id")
            asset = assets_by_id.get(aid or "", {})
            open_wo = open_orders_by_asset.get(aid or "")
            order_status = open_wo.get("status") if open_wo else None
            if c.get("resolved_at") is not None or c.get("status") == "resolved":
                label = "Resolved"
            else:
                label = _COMPLAINT_STATUS_LABELS.get(order_status, "Received")

            coords = (c.get("location") or {}).get("coordinates") or [None, None]
            att_list = c.get("photo_attachment_ids") or []
            photo_key = (
                storage_keys_by_att_id.get(att_list[0])
                if att_list and att_list[0] in storage_keys_by_att_id
                else c.get("legacy_photo_key")
            )
            legacy_id = c.get("legacy_complaint_id")
            out.append(
                {
                    "id": legacy_id if legacy_id is not None else c["complaint_id"],
                    "complaint_id": c["complaint_id"],
                    "asset_id": aid,
                    "asset_name": asset.get("asset_name") or c.get("location_name") or "",
                    "place": asset.get("location_name") or c.get("location_name") or asset.get("ward") or "",
                    "text": c.get("description", ""),
                    "created_on": _to_iso_date(c.get("reported_at")),
                    "lat": coords[1],
                    "lng": coords[0],
                    "ai_category": c.get("category"),
                    "ai_urgency": c.get("ai_urgency"),
                    "status": label,
                    "photo": photo_key,
                }
            )
        return out


class InspectionFailureRepo:
    """MongoDB persistence builders for inspections and confirmed failures."""

    def __init__(self, db: Any, counters: CounterRepo | None = None):
        self.db = db
        self.inspections = db["inspections"]
        self.maintenance = db["maintenance_history"]
        self.counters = counters or CounterRepo(db)

    def build_inspection_doc(
        self,
        *,
        insp_id: str,
        asset_doc: Mapping[str, Any],
        inspector_id: str,
        work_order_id: str | None,
        inspection_dt: datetime,
        next_due_dt: datetime,
        raw_notes: str,
        canonical_condition: int,
    ) -> dict[str, Any]:
        return {
            "inspection_id": insp_id,
            "asset_id": asset_doc["asset_id"],
            "area_id": asset_doc["area_id"],
            "inspector_id": inspector_id,
            "work_order_id": work_order_id,
            "inspection_date": inspection_dt,
            "raw_notes": raw_notes,
            "structured_findings": None,
            "condition_rating": canonical_condition,
            "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
            "inspection_status": "follow_up_required" if canonical_condition >= 4 else "completed",
            "next_inspection_due": next_due_dt,
            "photo_attachment_ids": [],
            "created_at": inspection_dt,
        }

    def build_confirmed_failure_doc(
        self,
        *,
        mnt_id: str,
        fail_id: str,
        asset_doc: Mapping[str, Any],
        actor_id: str,
        occurred_at: datetime,
        summary: str,
        safety_hazard: bool = False,
    ) -> dict[str, Any]:
        return {
            "maintenance_id": mnt_id,
            "failure_id": fail_id,
            "asset_id": asset_doc["asset_id"],
            "area_id": asset_doc["area_id"],
            "record_type": "confirmed_failure",
            "work_order_id": None,
            "occurred_at": occurred_at,
            "reported_by": actor_id,
            "confirmed_by": actor_id,
            "source_type": "field_report",
            "source_ref_id": None,
            "failure_category": "operational_failure",
            "severity": "major",
            "safety_hazard": bool(safety_hazard),
            "failure_status": "open",
            "counts_toward_recurrence": True,
            "resolved_by_work_order_id": None,
            "resolved_at": None,
            "summary": summary,
        }


class MongoWorkflowService:
    """Cohesive orchestrator for MongoDB complaint, photo, inspection, failure, risk, and dispatch workflows."""

    def __init__(
        self,
        db: Any,
        counters: CounterRepo | None = None,
        *,
        tx_factory: Callable[[], Any] | None = None,
        bucket: Any | None = None,
        bucket_factory: Callable[[Any], Any] | None = None,
    ):
        self.db = db
        self.counters = counters or CounterRepo(db)
        self.tx_factory = tx_factory
        self.assets = db["assets"]
        self.areas = db["areas"]
        self.users = db["users"]
        self.complaints = db["complaints"]
        self.maintenance = db["maintenance_history"]
        self.inspections = db["inspections"]
        self.work_orders = db["work_orders"]
        self.risk_assessments = db["risk_assessments"]
        self.events = db["asset_events"]
        self.attachments = db["attachments"]
        self.audit = db["audit_logs"]
        self.agent_logs = db["agent_logs"]
        self.policies = db["risk_policies"]

        self.attachment_repo = AttachmentRepo(
            db, self.counters, bucket=bucket, bucket_factory=bucket_factory
        )
        self.complaint_repo = ComplaintRepo(db, self.counters)
        self.inspection_failure_repo = InspectionFailureRepo(db, self.counters)
        self._local = threading.local()

    def _track_insert(self, coll: Any, flt: dict[str, Any]) -> None:
        stack = getattr(self._local, "undo_inserts", None)
        if stack is not None:
            stack.append((coll, flt))

    def _run_in_tx(self, fn: Callable[[Any], Any], *, asset_id: str) -> Any:
        if self.tx_factory is not None:
            with self.tx_factory() as session:
                return fn(session)
        # Standalone non-transactional fallback: record compensating rollback metadata
        prior_asset = copy.deepcopy(self.assets.find_one({"asset_id": asset_id}))
        prior_orders = copy.deepcopy(list(self.work_orders.find({"asset_id": asset_id})))
        self._local.undo_inserts = []
        try:
            return fn(None)
        except Exception:
            for coll, flt in reversed(self._local.undo_inserts):
                try:
                    coll.delete_one(flt)
                except Exception:
                    pass
            if prior_asset is not None:
                try:
                    restore_asset = {k: v for k, v in prior_asset.items() if k != "_id"}
                    self.assets.update_one({"asset_id": asset_id}, {"$set": restore_asset})
                except Exception:
                    pass
            for wo in prior_orders:
                try:
                    restore_wo = {k: v for k, v in wo.items() if k != "_id"}
                    self.work_orders.update_one({"work_order_id": wo["work_order_id"]}, {"$set": restore_wo})
                except Exception:
                    pass
            raise
        finally:
            self._local.undo_inserts = None

    @staticmethod
    def _skw(session: Any) -> dict[str, Any]:
        return {"session": session} if session is not None else {}

    def _get_asset_or_raise(self, asset_id: str, session: Any = None) -> dict[str, Any]:
        doc = self.assets.find_one({"asset_id": asset_id}, **self._skw(session))
        if not doc:
            raise service.Refused("That asset does not exist.")
        return doc

    def _load_asset_context(
        self, asset_id: str, session: Any = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]]]:
        kw = self._skw(session)
        failures = list(
            self.maintenance.find({"asset_id": asset_id, "record_type": "confirmed_failure"}, **kw)
        )
        open_complaints = list(
            self.complaints.find({"asset_id": asset_id, "status": {"$ne": "resolved"}, "resolved_at": None}, **kw)
        )
        open_orders = list(self.work_orders.find({"asset_id": asset_id, "status": {"$ne": "closed"}}, **kw))
        std_order = next((wo for wo in open_orders if wo.get("is_active_standard_order")), None)
        make_safe_orders = [wo for wo in open_orders if wo.get("work_order_type") == "make_safe"]
        return failures, open_complaints, std_order, make_safe_orders

    def _team_catalog(self, session: Any = None) -> list[dict[str, Any]]:
        kw = self._skw(session)
        policy = self.policies.find_one({"policy_id": "POLICY-DEFAULT"}, {"legacy_teams": 1}, **kw)
        teams = list((policy or {}).get("legacy_teams") or [])
        if not teams:
            area = self.areas.find_one({"active": True}, {"legacy_teams": 1}, **kw)
            teams = list((area or {}).get("legacy_teams") or [])
        out = []
        for t in teams:
            name = t.get("legacy_team_name")
            if name:
                out.append(
                    {
                        "name": name,
                        "skill": str(t.get("skill") or ""),
                        "canonical_skill": str(t.get("canonical_skill") or ""),
                        "capacity": int(t.get("capacity", 3)),
                    }
                )
        out.sort(key=lambda item: item["name"])
        return out

    def _default_supervisor_id(self, area_id: str, session: Any = None) -> str | None:
        kw = self._skw(session)
        area = self.areas.find_one({"area_id": area_id}, {"supervisor_ids": 1}, **kw)
        sup_ids = (area or {}).get("supervisor_ids") or []
        if sup_ids:
            return sup_ids[0]
        sup = self.users.find_one({"role": "employee", "status": "active"}, {"user_id": 1}, **kw)
        return sup["user_id"] if sup else None

    def _record_risk_snapshot(
        self,
        *,
        asset_doc: Mapping[str, Any],
        r: Mapping[str, Any],
        trigger_type: str,
        now_dt: datetime,
        session: Any = None,
    ) -> dict[str, Any]:
        rs_id, _ = self.counters.next_business_id("RS", 5)
        explanation = _top_risk_explanation(r)
        snap = {
            "risk_score_id": rs_id,
            "asset_id": asset_doc["asset_id"],
            "trigger_type": trigger_type,
            "calculated_at": now_dt,
            "risk_score": int(r["score"]),
            "raw_weighted_score": int(r["raw_score"]),
            "risk_band": r["band"],
            "weights_used": dict(r["weights"]),
            "factors_norm": {f["key"]: float(f["normalized"]) for f in r["factors"]},
            "recurring_failure_flag": bool(r["recurring"]),
            "recurring_rule_matched": r["recurrence_rule_matched"],
            "criticality_floor_applied": bool(r["criticality_floor_applied"]),
            "explanation": explanation,
        }
        self.risk_assessments.insert_one(snap, **self._skw(session))
        self._track_insert(self.risk_assessments, {"risk_score_id": rs_id})
        return {
            "score": int(r["score"]),
            "band": r["band"],
            "recurring_failure": bool(r["recurring"]),
            "criticality_floor_applied": bool(r["criticality_floor_applied"]),
            "calculated_at": now_dt,
            "explanation": explanation,
        }

    def _append_event(
        self,
        *,
        asset_doc: Mapping[str, Any],
        event_type: str,
        legacy_kind: str,
        event_ref: str,
        actor_id: str,
        actor_name: str,
        timestamp: datetime,
        summary: str,
        session: Any = None,
    ) -> str:
        hist_id, _ = self.counters.next_business_id("HIST", 5)
        self.events.insert_one(
            {
                "history_id": hist_id,
                "asset_id": asset_doc["asset_id"],
                "area_id": asset_doc["area_id"],
                "event_type": event_type,
                "legacy_event_kind": legacy_kind,
                "event_ref": event_ref,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "timestamp": timestamp,
                "summary": summary,
            },
            **self._skw(session),
        )
        self._track_insert(self.events, {"history_id": hist_id})
        return hist_id

    def _append_audit(
        self,
        *,
        actor: Mapping[str, Any],
        action: str,
        target_type: str,
        target_id: str,
        area_id: str | None,
        reason: str,
        metadata: dict[str, Any] | None,
        timestamp: datetime,
        session: Any = None,
    ) -> str:
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        self.audit.insert_one(
            {
                "audit_id": aud_id,
                "actor_id": str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
                "actor_role": actor.get("role"),
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "area_id": area_id,
                "reason": reason,
                "metadata": metadata,
                "timestamp": timestamp,
            },
            **self._skw(session),
        )
        self._track_insert(self.audit, {"audit_id": aud_id})
        return aud_id

    def _append_agent_log(self, message: str, *, context: dict[str, Any] | None = None, at: datetime, session: Any = None) -> None:
        agl_id, _ = self.counters.next_business_id("AGL", 5)
        self.agent_logs.insert_one(
            {
                "agent_log_id": agl_id,
                "at": at,
                "message": message,
                "context": context,
            },
            **self._skw(session),
        )
        self._track_insert(self.agent_logs, {"agent_log_id": agl_id})

    def _upsert_internal_order(
        self,
        *,
        asset_doc: dict[str, Any],
        r: Mapping[str, Any],
        open_complaints: list[dict[str, Any]],
        std_order: dict[str, Any] | None,
        make_safe_orders: list[dict[str, Any]],
        plan_tuple: tuple[str, int, str],
        now_dt: datetime,
        today_dt: datetime,
        legacy_source: str = "rules",
        complaint_id: str | None = None,
        session: Any = None,
    ) -> dict[str, Any]:
        kw = self._skw(session)
        kind, days, reason = plan_tuple
        if kind not in risk.KINDS and kind != risk.MAKE_SAFE_KIND:
            raise service.Refused("Unknown task kind.")

        if kind != risk.MAKE_SAFE_KIND and r.get("recurring"):
            kind = risk.KINDS[3]
            days = min(days, 3)

        wo_type = _WORK_ORDER_KIND_MAP[kind]
        is_make_safe = wo_type == "make_safe"
        due_dt = today_dt + timedelta(days=max(1, min(30, int(days))))
        asset_id = asset_doc["asset_id"]
        needs_supervisor = bool(
            r["band"] in ("High", "Critical") or r.get("recurring") or wo_type == "replacement_assessment"
        )

        # Make-safe task path (always coexists with standard work orders; never sets is_active_standard_order=True)
        if is_make_safe:
            existing_ms = next((wo for wo in make_safe_orders if wo.get("status") != "closed"), None)
            if existing_ms is not None:
                updates: dict[str, Any] = {}
                if existing_ms.get("status") != "review":
                    updates["reason"] = reason
                    if due_dt < existing_ms["due_date"]:
                        updates["due_date"] = due_dt
                if complaint_id and complaint_id not in (existing_ms.get("source_complaint_ids") or []):
                    updates["source_complaint_ids"] = list(existing_ms.get("source_complaint_ids") or []) + [complaint_id]
                if updates:
                    self.work_orders.update_one(
                        {"work_order_id": existing_ms["work_order_id"]},
                        {"$set": updates},
                        **kw,
                    )
                    existing_ms = {**existing_ms, **updates}
                return existing_ms

            wo_seq = self.counters.next_seq("WO")
            wo_id = f"WO-{wo_seq:05d}"
            src_complaints = [c["complaint_id"] for c in open_complaints if c.get("complaint_id")]
            if complaint_id and complaint_id not in src_complaints:
                src_complaints.append(complaint_id)
            wo_doc = {
                "work_order_id": wo_id,
                "legacy_order_id": wo_seq,
                "asset_id": asset_id,
                "area_id": asset_doc["area_id"],
                "work_order_type": "make_safe",
                "legacy_kind": risk.MAKE_SAFE_KIND,
                "is_active_standard_order": False,
                "source": "safety_exception",
                "legacy_source": legacy_source,
                "source_complaint_ids": src_complaints,
                "priority": "Critical",
                "risk_score_at_creation": int(r["score"]),
                "risk_band_at_creation": r["band"],
                "reason": reason,
                "safety_hazard": True,
                "escalated": True,
                "is_overdue": False,
                "status": "queued",
                "assignee_id": None,
                "supervisor_id": self._default_supervisor_id(asset_doc["area_id"], session=session),
                "legacy_team_name": None,
                "assignment_override": None,
                "progress_updates": [],
                "completion_evidence": None,
                "verification": {"supervisor_approval_required": True},
                "rejection_history": [],
                "created_at": now_dt,
                "due_date": due_dt,
                "resolved_at": None,
            }
            self.work_orders.insert_one(wo_doc, **kw)
            self._track_insert(self.work_orders, {"work_order_id": wo_id})
            self._append_event(
                asset_doc=asset_doc,
                event_type="work_order",
                legacy_kind="note",
                event_ref=wo_id,
                actor_id="SYSTEM",
                actor_name="System",
                timestamp=now_dt,
                summary=f"WO-{wo_seq} raised: {risk.MAKE_SAFE_KIND}",
                session=session,
            )
            self._append_agent_log(
                f"WO-{wo_seq}: make-safe task for {asset_id} ({legacy_source}).",
                context={"asset_id": asset_id, "work_order_id": wo_id},
                at=now_dt,
                session=session,
            )
            return wo_doc

        # Standard active work-order path (at most one per asset via uidx_work_orders_active_standard_per_asset)
        if std_order is None:
            wo_seq = self.counters.next_seq("WO")
            wo_id = f"WO-{wo_seq:05d}"
            src_complaints = [c["complaint_id"] for c in open_complaints if c.get("complaint_id")]
            if complaint_id and complaint_id not in src_complaints:
                src_complaints.append(complaint_id)
            wo_doc = {
                "work_order_id": wo_id,
                "legacy_order_id": wo_seq,
                "asset_id": asset_id,
                "area_id": asset_doc["area_id"],
                "work_order_type": wo_type,
                "legacy_kind": kind,
                "is_active_standard_order": True,
                "source": _map_order_source(legacy_source, wo_type),
                "legacy_source": legacy_source,
                "source_complaint_ids": src_complaints,
                "priority": r["band"],
                "risk_score_at_creation": int(r["score"]),
                "risk_band_at_creation": r["band"],
                "reason": reason,
                "safety_hazard": False,
                "escalated": False,
                "is_overdue": False,
                "status": "queued",
                "assignee_id": None,
                "supervisor_id": self._default_supervisor_id(asset_doc["area_id"], session=session),
                "legacy_team_name": None,
                "assignment_override": None,
                "progress_updates": [],
                "completion_evidence": None,
                "verification": {"supervisor_approval_required": needs_supervisor},
                "rejection_history": [],
                "created_at": now_dt,
                "due_date": due_dt,
                "resolved_at": None,
            }
            try:
                self.work_orders.insert_one(wo_doc, **kw)
                self._track_insert(self.work_orders, {"work_order_id": wo_id})
            except DuplicateKeyError:
                std_order = self.work_orders.find_one(
                    {"asset_id": asset_id, "is_active_standard_order": True}, **kw
                )
                if std_order is None:
                    raise
            else:
                asset_doc["active_standard_order"] = {
                    "work_order_id": wo_id,
                    "legacy_order_id": wo_seq,
                    "work_order_type": wo_type,
                    "status": "queued",
                    "due_date": due_dt,
                    "escalated": False,
                }
                self._append_event(
                    asset_doc=asset_doc,
                    event_type="work_order",
                    legacy_kind="note",
                    event_ref=wo_id,
                    actor_id="SYSTEM",
                    actor_name="AI agent" if legacy_source == "ai" else "System",
                    timestamp=now_dt,
                    summary=f"WO-{wo_seq} raised: {kind}",
                    session=session,
                )
                self._append_agent_log(
                    f"WO-{wo_seq}: {kind.lower()} for {asset_id} ({legacy_source}).",
                    context={"asset_id": asset_id, "work_order_id": wo_id},
                    at=now_dt,
                    session=session,
                )
                return wo_doc

        # Existing open standard work order found
        if std_order.get("status") == "review":
            if complaint_id and complaint_id not in (std_order.get("source_complaint_ids") or []):
                merged = list(std_order.get("source_complaint_ids") or []) + [complaint_id]
                self.work_orders.update_one(
                    {"work_order_id": std_order["work_order_id"]},
                    {"$set": {"source_complaint_ids": merged}},
                    **kw,
                )
                std_order = {**std_order, "source_complaint_ids": merged}
            return std_order

        existing_kind = std_order.get("legacy_kind") or risk.KINDS[0]
        cur_idx = risk.KINDS.index(existing_kind) if existing_kind in risk.KINDS else 0
        new_idx = risk.KINDS.index(kind) if kind in risk.KINDS else 0
        upgraded = new_idx > cur_idx

        updates = {}
        merged_complaints = list(std_order.get("source_complaint_ids") or [])
        if complaint_id and complaint_id not in merged_complaints:
            merged_complaints.append(complaint_id)
            updates["source_complaint_ids"] = merged_complaints

        if upgraded or legacy_source == "ai":
            chosen_kind = kind if upgraded else existing_kind
            chosen_type = _WORK_ORDER_KIND_MAP[chosen_kind]
            min_due = min(due_dt, std_order["due_date"])
            updates.update(
                {
                    "legacy_kind": chosen_kind,
                    "work_order_type": chosen_type,
                    "reason": reason,
                    "source": _map_order_source(legacy_source, chosen_type),
                    "legacy_source": legacy_source,
                    "priority": r["band"],
                    "due_date": min_due,
                }
            )
            self._append_agent_log(
                f"WO-{std_order.get('legacy_order_id') or std_order['work_order_id']}: updated to {chosen_kind.lower()} ({legacy_source}).",
                context={"asset_id": asset_id, "work_order_id": std_order["work_order_id"]},
                at=now_dt,
                session=session,
            )

        if updates:
            self.work_orders.update_one(
                {"work_order_id": std_order["work_order_id"]},
                {"$set": updates},
                **kw,
            )
            std_order = {**std_order, **updates}
            asset_doc["active_standard_order"] = {
                "work_order_id": std_order["work_order_id"],
                "legacy_order_id": std_order.get("legacy_order_id"),
                "work_order_type": std_order["work_order_type"],
                "status": std_order["status"],
                "due_date": std_order["due_date"],
                "escalated": bool(std_order.get("escalated")),
            }
        return std_order

    def _dispatch_queued_orders(self, *, now_dt: datetime, session: Any = None) -> list[dict[str, Any]]:
        kw = self._skw(session)
        teams = self._team_catalog(session=session)
        if not teams:
            return []

        active_orders = list(
            self.work_orders.find({"status": {"$in": ["assigned", "in_progress", "partial_blocked"]}}, **kw)
        )
        load_by_team: dict[str, int] = {t["name"]: 0 for t in teams}
        for o in active_orders:
            tname = o.get("legacy_team_name")
            if tname in load_by_team:
                load_by_team[tname] += 1

        tech_by_team: dict[str, str] = {}
        for u in self.users.find({"role": "technician", "status": "active"}, {"user_id": 1, "legacy_team_name": 1}, **kw):
            tname = u.get("legacy_team_name")
            if tname and tname not in tech_by_team:
                tech_by_team[tname] = u["user_id"]

        queued = list(self.work_orders.find({"status": "queued"}, **kw))
        if not queued:
            return []

        asset_ids = sorted({q["asset_id"] for q in queued})
        assets_map = {
            a["asset_id"]: a
            for a in self.assets.find({"asset_id": {"$in": asset_ids}}, **kw)
        }

        def _priority_key(wo: Mapping[str, Any]) -> tuple[int, int, Any]:
            a = assets_map.get(wo["asset_id"], {})
            score_val = int(((a.get("latest_risk") or {}).get("score")) or wo.get("risk_score_at_creation") or 0)
            return (-int(bool(wo.get("escalated"))), -score_val, wo.get("created_at") or now_dt)

        queued.sort(key=_priority_key)
        dispatched: list[dict[str, Any]] = []

        for wo in queued:
            asset = assets_map.get(wo["asset_id"])
            if not asset:
                continue
            _, _, required_skill, _ = risk._asset_meta(asset)
            req_low = required_skill.strip().lower()
            free = [
                t
                for t in teams
                if (t["skill"].strip().lower() == req_low or t["canonical_skill"].replace("_", " ").lower() == req_low)
                and load_by_team.get(t["name"], 0) < t["capacity"]
            ]
            if not free:
                continue
            chosen = min(free, key=lambda t: (load_by_team.get(t["name"], 0), t["name"]))
            team_name = chosen["name"]
            assignee_uid = tech_by_team.get(team_name)
            res = self.work_orders.update_one(
                {"work_order_id": wo["work_order_id"], "status": "queued"},
                {"$set": {"status": "assigned", "legacy_team_name": team_name, "assignee_id": assignee_uid}},
                **kw,
            )
            if getattr(res, "modified_count", 1) == 0:
                continue

            load_by_team[team_name] = load_by_team.get(team_name, 0) + 1
            wo_updated = {**wo, "status": "assigned", "legacy_team_name": team_name, "assignee_id": assignee_uid}
            dispatched.append(wo_updated)

            if wo.get("is_active_standard_order"):
                summary_order = {
                    "work_order_id": wo["work_order_id"],
                    "legacy_order_id": wo.get("legacy_order_id"),
                    "work_order_type": wo["work_order_type"],
                    "status": "assigned",
                    "due_date": wo["due_date"],
                    "escalated": bool(wo.get("escalated")),
                }
                self.assets.update_one(
                    {"asset_id": asset["asset_id"]},
                    {"$set": {"active_standard_order": summary_order, "updated_at": now_dt}},
                    **kw,
                )
                asset["active_standard_order"] = summary_order
                # Move open unblocked complaints on this asset to 'in_progress' when assigned
                for comp in self.complaints.find(
                    {"asset_id": asset["asset_id"], "status": "open", "resolved_at": None},
                    **kw,
                ):
                    self.complaints.update_one(
                        {"complaint_id": comp["complaint_id"]},
                        {"$set": {"status": "in_progress", "linked_work_order_id": wo["work_order_id"]}},
                        **kw,
                    )

            wo_label = f"WO-{wo['legacy_order_id']}" if wo.get("legacy_order_id") else wo["work_order_id"]
            self._append_event(
                asset_doc=asset,
                event_type="work_order",
                legacy_kind="note",
                event_ref=wo["work_order_id"],
                actor_id="SYSTEM",
                actor_name="System",
                timestamp=now_dt,
                summary=f"{wo_label} assigned to {team_name}",
                session=session,
            )
            self._append_agent_log(
                f"{wo_label}: assigned to {team_name}.",
                context={"asset_id": asset["asset_id"], "work_order_id": wo["work_order_id"]},
                at=now_dt,
                session=session,
            )
        return dispatched

    def _sync_asset_risk_and_orders(
        self,
        *,
        asset_doc: dict[str, Any],
        asset_field_updates: dict[str, Any],
        trigger_type: str,
        now_dt: datetime,
        today_dt: datetime,
        complaint_id: str | None = None,
        skip_plan: bool = False,
        session: Any = None,
    ) -> dict[str, Any]:
        kw = self._skw(session)
        asset_id = asset_doc["asset_id"]
        merged_asset = {**asset_doc, **asset_field_updates}
        failures, open_complaints, std_order, make_safe_orders = self._load_asset_context(asset_id, session=session)
        cond_scale = merged_asset.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL

        r = risk.score(
            merged_asset,
            failures,
            open_complaints,
            today=now_dt.date(),
            condition_scale=cond_scale,
        )
        latest_risk = self._record_risk_snapshot(
            asset_doc=merged_asset,
            r=r,
            trigger_type=trigger_type,
            now_dt=now_dt,
            session=session,
        )
        merged_asset["latest_risk"] = latest_risk

        if not skip_plan:
            plan_tuple = risk.plan(
                merged_asset,
                r,
                open_complaints,
                today=now_dt.date(),
                has_open_standard_order=bool(std_order),
                condition_scale=cond_scale,
            )
            if plan_tuple is not None:
                self._upsert_internal_order(
                    asset_doc=merged_asset,
                    r=r,
                    open_complaints=open_complaints,
                    std_order=std_order,
                    make_safe_orders=make_safe_orders,
                    plan_tuple=plan_tuple,
                    now_dt=now_dt,
                    today_dt=today_dt,
                    complaint_id=complaint_id,
                    session=session,
                )

        # Refresh make_safe open count from current work_orders
        open_ms_count = sum(
            1
            for wo in self.work_orders.find(
                {"asset_id": asset_id, "work_order_type": "make_safe", "status": {"$ne": "closed"}},
                **kw,
            )
        )
        final_asset_patch = {
            **asset_field_updates,
            "latest_risk": latest_risk,
            "active_standard_order": merged_asset.get("active_standard_order"),
            "open_make_safe_count": open_ms_count,
            "updated_at": now_dt,
        }
        self.assets.update_one({"asset_id": asset_id}, {"$set": final_asset_patch}, **kw)
        self._dispatch_queued_orders(now_dt=now_dt, session=session)
        return r

    # ------------------------------------------------------------------
    # Public Phase 3B-2 Workflow Entrypoints
    # ------------------------------------------------------------------

    def submit_complaint(
        self,
        *,
        asset_id: str,
        description: str,
        actor: Mapping[str, Any],
        photo_upload: Any = None,
        raw_lat: Any = None,
        raw_lng: Any = None,
        safety_hazard: bool = False,
    ) -> dict[str, Any]:
        clean_aid = str(asset_id or "").strip()
        clean_text = str(description or "").strip()[:500]
        if not clean_aid:
            raise service.Refused("Please fill in: asset id.")
        if not clean_text:
            raise service.Refused("Please fill in: text.")

        # Validate asset existence before streaming any photo bytes
        asset_doc = self._get_asset_or_raise(clean_aid)

        lat_absent = raw_lat is None or str(raw_lat).strip() == ""
        lng_absent = raw_lng is None or str(raw_lng).strip() == ""
        if lat_absent and lng_absent:
            geo_point = None
        elif lat_absent != lng_absent:
            raise service.Refused("Provide both lat and lng when submitting GPS coordinates.")
        else:
            geo_point = _validate_coordinates(raw_lng, raw_lat)

        prepared_photo = self.attachment_repo.sanitize_jpeg_upload(photo_upload)
        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        cmp_seq = self.counters.next_seq("CMP")
        cmp_id = f"CMP-{cmp_seq:06d}"

        staged_att_id: str | None = None
        staged_gridfs_id: Any = None
        if prepared_photo is not None:
            # Stage 1: stream binary bytes to GridFS OUTSIDE any transaction
            staged_att_id, staged_gridfs_id = self.attachment_repo.upload_gridfs_bytes(prepared_photo)

        def _db_tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            fresh_asset = self._get_asset_or_raise(clean_aid, session=session)
            if prepared_photo is not None and staged_att_id is not None:
                att_doc = self.attachment_repo.build_attachment_doc(
                    att_id=staged_att_id,
                    prepared=prepared_photo,
                    gridfs_file_id=staged_gridfs_id,
                    entity_type="complaint",
                    entity_id=cmp_id,
                    asset_id=fresh_asset["asset_id"],
                    area_id=fresh_asset["area_id"],
                    photo_role="before_complaint",
                    uploaded_by=str(actor["user_id"]),
                    uploaded_at=now_dt,
                )
                self.attachments.insert_one(att_doc, **kw)
                self._track_insert(self.attachments, {"attachment_id": staged_att_id})

            comp_doc = self.complaint_repo.build_complaint_doc(
                cmp_seq=cmp_seq,
                asset_doc=fresh_asset,
                citizen_id=str(actor["user_id"]),
                description=clean_text,
                reported_at=now_dt,
                geo_point=geo_point,
                safety_hazard=safety_hazard,
                attachment_id=staged_att_id,
                storage_key=prepared_photo["storage_key"] if prepared_photo else None,
            )
            self.complaints.insert_one(comp_doc, **kw)
            self._track_insert(self.complaints, {"complaint_id": cmp_id})
            self._append_event(
                asset_doc=fresh_asset,
                event_type="complaint",
                legacy_kind="complaint",
                event_ref=cmp_id,
                actor_id=str(actor["user_id"]),
                actor_name=str(actor.get("name") or actor.get("username") or "Citizen"),
                timestamp=now_dt,
                summary=f"Complaint C-{cmp_seq}: {clean_text}",
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="manual_asset_linked",
                target_type="complaint",
                target_id=cmp_id,
                area_id=fresh_asset["area_id"],
                reason="Citizen complaint submitted against selected asset.",
                metadata={
                    "asset_id": fresh_asset["asset_id"],
                    "has_photo": prepared_photo is not None,
                    "has_gps": geo_point is not None,
                },
                timestamp=now_dt,
                session=session,
            )
            self._sync_asset_risk_and_orders(
                asset_doc=fresh_asset,
                asset_field_updates={},
                trigger_type="complaint",
                now_dt=now_dt,
                today_dt=today_dt,
                complaint_id=cmp_id,
                skip_plan=False,
                session=session,
            )
            # Reflect active standard order status on the new complaint if dispatched immediately
            std_after = self.work_orders.find_one(
                {"asset_id": fresh_asset["asset_id"], "is_active_standard_order": True}, **kw
            )
            if std_after is not None:
                c_upd: dict[str, Any] = {"linked_work_order_id": std_after["work_order_id"]}
                if std_after["status"] in ("assigned", "in_progress", "partial_blocked"):
                    c_upd["status"] = "in_progress"
                elif std_after["status"] == "review":
                    c_upd["status"] = "under_review"
                self.complaints.update_one({"complaint_id": cmp_id}, {"$set": c_upd}, **kw)

            return {"id": cmp_seq, "complaint_id": cmp_id}

        try:
            return self._run_in_tx(_db_tx, asset_id=clean_aid)
        except Exception:
            if staged_gridfs_id is not None and prepared_photo is not None and staged_att_id is not None:
                self.attachment_repo.delete_unreferenced_gridfs_file(
                    staged_gridfs_id,
                    storage_key=prepared_photo["storage_key"],
                    attachment_id=staged_att_id,
                )
            raise

    def list_complaints(self, *, actor: Mapping[str, Any]) -> list[dict[str, Any]]:
        return self.complaint_repo.list_complaints(actor=actor)

    def get_photo(self, *, name: str, actor: Mapping[str, Any]) -> tuple[bytes, str] | None:
        return self.attachment_repo.get_authorized_photo(name, actor)

    def record_inspection(
        self,
        *,
        asset_id: str,
        condition: int,
        findings: str,
        actor: Mapping[str, Any],
    ) -> None:
        if isinstance(condition, bool) or not isinstance(condition, int) or not 1 <= condition <= 5:
            raise service.Refused("condition must be between 1 and 5.")
        canonical_cond = risk.convert_condition_rating(
            condition, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL
        )
        clean_findings = str(findings or "").strip()[:500]
        self._get_asset_or_raise(asset_id)
        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        insp_id, _ = self.counters.next_business_id("INSP", 5)

        def _tx(session: Any) -> None:
            kw = self._skw(session)
            asset_doc = self._get_asset_or_raise(asset_id, session=session)
            interval_days, _, _, _ = risk._asset_meta(asset_doc)
            next_due_dt = today_dt + timedelta(days=int(interval_days))

            std_order = self.work_orders.find_one(
                {"asset_id": asset_id, "is_active_standard_order": True}, **kw
            )
            insp_doc = self.inspection_failure_repo.build_inspection_doc(
                insp_id=insp_id,
                asset_doc=asset_doc,
                inspector_id=str(actor["user_id"]),
                work_order_id=std_order["work_order_id"] if std_order else None,
                inspection_dt=now_dt,
                next_due_dt=next_due_dt,
                raw_notes=clean_findings,
                canonical_condition=canonical_cond,
            )
            self.inspections.insert_one(insp_doc, **kw)
            self._track_insert(self.inspections, {"inspection_id": insp_id})
            self._append_event(
                asset_doc=asset_doc,
                event_type="inspection",
                legacy_kind="inspection",
                event_ref=insp_id,
                actor_id=str(actor["user_id"]),
                actor_name=str(actor.get("name") or actor.get("username") or "Officer"),
                timestamp=now_dt,
                summary=f"Condition {condition} of 5. {clean_findings}".strip(),
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="inspection_logged",
                target_type="inspection",
                target_id=insp_id,
                area_id=asset_doc["area_id"],
                reason="Staff asset inspection logged.",
                metadata={
                    "asset_id": asset_id,
                    "legacy_condition": condition,
                    "condition_rating": canonical_cond,
                },
                timestamp=now_dt,
                session=session,
            )

            asset_updates = {
                "condition_rating": canonical_cond,
                "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                "last_inspected_at": today_dt,
                "next_inspection_due": next_due_dt,
            }

            # Parity with service.py:168-173: an open Preventive inspection moves to review when condition >= 3
            close_insp_order = (
                std_order is not None
                and std_order.get("legacy_kind") == risk.KINDS[0]
                and condition >= 3
            )
            if close_insp_order and std_order is not None:
                note_msg = f"Inspection recorded: {clean_findings}".strip()
                verif = dict(std_order.get("verification") or {"supervisor_approval_required": False})
                verif["comment"] = note_msg
                self.work_orders.update_one(
                    {"work_order_id": std_order["work_order_id"]},
                    {"$set": {"status": "review", "verification": verif}},
                    **kw,
                )
                asset_updates["active_standard_order"] = {
                    "work_order_id": std_order["work_order_id"],
                    "legacy_order_id": std_order.get("legacy_order_id"),
                    "work_order_type": std_order["work_order_type"],
                    "status": "review",
                    "due_date": std_order["due_date"],
                    "escalated": bool(std_order.get("escalated")),
                }

            self._sync_asset_risk_and_orders(
                asset_doc=asset_doc,
                asset_field_updates=asset_updates,
                trigger_type="inspection",
                now_dt=now_dt,
                today_dt=today_dt,
                skip_plan=close_insp_order,
                session=session,
            )

        self._run_in_tx(_tx, asset_id=asset_id)

    def report_failure(
        self,
        *,
        asset_id: str,
        summary: str,
        actor: Mapping[str, Any],
    ) -> str:
        clean_text = str(summary or "").strip()[:500]
        if not clean_text:
            raise service.Refused("Please fill in: text.")
        self._get_asset_or_raise(asset_id)
        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        mnt_id, _ = self.counters.next_business_id("MNT", 5)
        fail_id, _ = self.counters.next_business_id("FAIL", 5)

        def _tx(session: Any) -> str:
            kw = self._skw(session)
            asset_doc = self._get_asset_or_raise(asset_id, session=session)
            cur_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
            cur_canonical = risk.convert_condition_rating(
                int(asset_doc["condition_rating"]),
                from_scale=cur_scale,
                to_scale=risk.CONDITION_SCALE_CANONICAL,
            )
            # Parity with service.py:159 min(condition, 2) on 1=unsafe..5=good -> max(rating, 4) on 1=best..5=worst
            degraded_canonical = max(cur_canonical, 4)

            fail_doc = self.inspection_failure_repo.build_confirmed_failure_doc(
                mnt_id=mnt_id,
                fail_id=fail_id,
                asset_doc=asset_doc,
                actor_id=str(actor["user_id"]),
                occurred_at=now_dt,
                summary=clean_text,
                safety_hazard=False,
            )
            self.maintenance.insert_one(fail_doc, **kw)
            self._track_insert(self.maintenance, {"maintenance_id": mnt_id})
            self._append_event(
                asset_doc=asset_doc,
                event_type="failure",
                legacy_kind="failure",
                event_ref=fail_id,
                actor_id=str(actor["user_id"]),
                actor_name=str(actor.get("name") or actor.get("username") or "Officer"),
                timestamp=now_dt,
                summary=clean_text,
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="failure_confirmed",
                target_type="asset",
                target_id=asset_id,
                area_id=asset_doc["area_id"],
                reason="Confirmed asset failure recorded by staff.",
                metadata={"failure_id": fail_id, "maintenance_id": mnt_id},
                timestamp=now_dt,
                session=session,
            )
            self._sync_asset_risk_and_orders(
                asset_doc=asset_doc,
                asset_field_updates={
                    "condition_rating": degraded_canonical,
                    "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                },
                trigger_type="confirmed_failure",
                now_dt=now_dt,
                today_dt=today_dt,
                skip_plan=False,
                session=session,
            )
            return fail_id

        return self._run_in_tx(_tx, asset_id=asset_id)

    _CHAT_ROLE_PERMISSIONS = {
        "public": frozenset({"list_ward_assets", "submit_complaint", "list_complaints"}),
        "citizen": frozenset({"list_ward_assets", "submit_complaint", "list_complaints"}),
        "technician": frozenset({"list_ward_assets", "submit_complaint", "list_complaints", "list_my_work_orders", "complete_work_order"}),
        "employee": frozenset({
            "list_ward_assets", "submit_complaint", "list_complaints",
            "get_asset_history", "record_inspection", "report_failure",
            "verify_work_order", "create_or_update_work_order", "escalate", "record_triage",
        }),
        "admin": frozenset({
            "list_ward_assets", "submit_complaint", "list_complaints",
            "get_asset_history", "record_inspection", "report_failure",
            "verify_work_order", "create_or_update_work_order", "escalate", "record_triage",
            "assign_team", "register_asset", "run_planning_cycle",
        }),
    }
    _KNOWN_CHAT_TOOLS = _CHAT_ROLE_PERMISSIONS["admin"] | _CHAT_ROLE_PERMISSIONS["technician"]
    _SUPPORTED_STRUCTURED_ACTIONS = frozenset({"submit_complaint", "record_inspection", "report_failure"})

    def _resolve_asset_id_for_chat(self, raw_id: Any) -> str:
        q = str(raw_id or "").strip()
        if not q:
            raise service.Refused("Could not find asset ''. Ask to list ward assets to see valid IDs.")
        exact = self.assets.find_one(
            {"asset_id": {"$regex": f"^{re.escape(q)}$", "$options": "i"}},
            {"_id": 0, "asset_id": 1},
        )
        if exact:
            return exact["asset_id"]
        pat = re.escape(q)
        by_name = self.assets.find_one(
            {"$or": [{"asset_name": {"$regex": pat, "$options": "i"}}, {"location_name": {"$regex": pat, "$options": "i"}}]},
            {"_id": 0, "asset_id": 1},
        )
        if by_name:
            return by_name["asset_id"]
        raise service.Refused(f"Could not find asset '{raw_id}'. Ask to list ward assets to see valid IDs.")

    def run_structured_chat_action(
        self,
        *,
        tool: str,
        args: Mapping[str, Any],
        actor: Mapping[str, Any],
        photo_upload: Any = None,
        raw_lat: Any = None,
        raw_lng: Any = None,
    ) -> dict[str, Any]:
        """Deterministic MongoDB bridge for explicitly structured chatbot wizard actions."""
        tool_name = str(tool or "").strip()
        role = str(actor.get("role") or "").strip().lower()
        allowed = self._CHAT_ROLE_PERMISSIONS.get(role, frozenset())
        if tool_name not in self._KNOWN_CHAT_TOOLS:
            raise service.Refused("Unknown chat action.")
        if tool_name not in allowed:
            raise service.Refused("You do not have permission for that action.")
        if tool_name not in self._SUPPORTED_STRUCTURED_ACTIONS:
            raise NotImplementedError(
                f"Chat action '{tool_name}' is not yet migrated to MongoDB (deferred to Phase 3B-3/3B-4)."
            )

        if tool_name == "submit_complaint":
            aid = self._resolve_asset_id_for_chat(args.get("asset_id"))
            text_val = str(args.get("text") or "").strip()[:500]
            if not text_val:
                raise service.Refused("Please describe what is wrong with the asset.")
            raw_haz = args.get("safety_hazard")
            if raw_haz in (None, "", False, "false", "0", 0):
                haz = False
            elif raw_haz in (True, "true", "1", 1):
                haz = True
            else:
                raise service.Refused("safety_hazard must be a boolean.")
            out = self.submit_complaint(
                asset_id=aid,
                description=text_val,
                actor=actor,
                photo_upload=photo_upload,
                raw_lat=raw_lat,
                raw_lng=raw_lng,
                safety_hazard=haz,
            )
            action_msg = f"Filed Complaint C-{out['id']} on {aid}"
            return {
                "reply": (
                    f"Complaint C-{out['id']} has been officially lodged for {aid}. "
                    "Risk score and maintenance dispatch have been updated."
                ),
                "actions": [action_msg],
                "result": {
                    "complaint_id": out["id"],
                    "canonical_complaint_id": out["complaint_id"],
                    "asset_id": aid,
                    "status": "Received",
                },
            }

        if tool_name == "record_inspection":
            aid = self._resolve_asset_id_for_chat(args.get("asset_id"))
            raw_cond = args.get("condition")
            if isinstance(raw_cond, bool):
                raise service.Refused("condition must be a number.")
            try:
                cond = int(raw_cond)
            except (TypeError, ValueError) as exc:
                raise service.Refused("condition must be a number.") from exc
            findings = str(args.get("findings") or "").strip()[:500]
            self.record_inspection(asset_id=aid, condition=cond, findings=findings, actor=actor)
            action_msg = f"Recorded inspection ({cond}/5) on {aid}"
            return {
                "reply": action_msg,
                "actions": [action_msg],
                "result": {"asset_id": aid, "condition": cond},
            }

        # report_failure
        aid = self._resolve_asset_id_for_chat(args.get("asset_id"))
        fail_text = str(args.get("text") or "").strip()[:500]
        if not fail_text:
            raise service.Refused("Please fill in: text.")
        fail_id = self.report_failure(asset_id=aid, summary=fail_text, actor=actor)
        action_msg = f"Reported failure on {aid}"
        return {
            "reply": action_msg,
            "actions": [action_msg],
            "result": {"asset_id": aid, "failure_id": fail_id, "status": "failure_recorded"},
        }
