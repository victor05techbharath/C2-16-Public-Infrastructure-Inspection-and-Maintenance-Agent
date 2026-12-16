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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from bson import ObjectId
from gridfs import GridFSBucket
from gridfs.errors import NoFile
from PIL import Image, ImageOps, UnidentifiedImageError
from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import mongo, risk, service
from .repositories import (
    CounterRepo,
    _to_iso_date,
    _utc_now,
    _utc_today,
    _validate_coordinates,
    resolve_legacy_or_skill_teams,
    skill_matches_required,
)
from .work_order_mongo import WorkOrderRepo, format_order_label, parse_strict_bool


def _parse_chat_order_id(raw_oid: Any) -> int | str:
    """Validates integer or canonical string work-order IDs (e.g. 12 or 'WO-00001') without bool coercion."""
    if isinstance(raw_oid, bool) or raw_oid is None:
        raise service.Refused("order_id must be a valid work order ID.")
    if isinstance(raw_oid, int):
        return raw_oid
    text = str(raw_oid).strip()
    if not text:
        raise service.Refused("order_id must be a valid work order ID.")
    return int(text) if text.isdigit() else text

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


_LOG_SECRET_PATTERNS = (
    re.compile(r"mongodb(?:\+srv)?://\S+", re.IGNORECASE),
    re.compile(r"data:image/[^;\s]+;base64,[A-Za-z0-9+/=]+", re.IGNORECASE),
    re.compile(r"(?i)\bbearer\s+\S+"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"\bsk-ant-[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"(?i)\b(?:password|secret|api[_-]?key|token)\s*[:=]\s*\S+"),
)


def _parse_utc_datetime(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val.replace(tzinfo=timezone.utc) if val.tzinfo is None else val.astimezone(timezone.utc)
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            try:
                d = date.fromisoformat(raw[:10])
                return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


def _parse_utc_date(val: Any) -> date | None:
    dt = _parse_utc_datetime(val)
    return dt.date() if dt is not None else None


def _format_log_timestamp(val: Any) -> str:
    dt = _parse_utc_datetime(val)
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt is not None else ""


def _redact_sensitive_log_text(message: Any) -> str:
    text = str(message or "")
    for pat in _LOG_SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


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
        if role in ("employee", "admin", "super_admin"):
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
                wo = self.work_orders.find_one(
                    {"work_order_id": att.get("entity_id")},
                    {"_id": 0, "assignee_id": 1, "legacy_team_name": 1, "completion_evidence": 1},
                )
                if wo is None:
                    return False
                if att.get("entity_type") == "work_order_completion":
                    ce = wo.get("completion_evidence") or {}
                    if (
                        ce.get("photo_attachment_id") != att.get("attachment_id")
                        and ce.get("photo_storage_key") != storage_key
                    ):
                        # Rejected or superseded completion evidence is retained for staff audit, never technician access
                        return False
                if wo.get("assignee_id"):
                    return bool(uid and wo["assignee_id"] == uid)
                return bool(team and wo.get("legacy_team_name") == team)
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

    def list_complaints(
        self,
        *,
        actor: Mapping[str, Any],
        allow_technician_summary: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        role = str(actor.get("role") or "").strip().lower()
        query: dict[str, Any] = {}
        if role in ("public", "citizen"):
            query["citizen_id"] = actor["user_id"]
        elif role == "technician":
            if not allow_technician_summary:
                return []
        elif role not in ("employee", "admin", "super_admin"):
            return []

        cursor = self.complaints.find(query).sort(
            [("reported_at", DESCENDING), ("legacy_complaint_id", DESCENDING)]
        )
        if limit is not None and limit > 0:
            limit_fn = getattr(cursor, "limit", None)
            docs = list(limit_fn(int(limit)) if callable(limit_fn) else list(cursor)[: int(limit)])
        else:
            docs = list(cursor)
        if not docs:
            return []

        asset_ids = sorted({d["asset_id"] for d in docs if d.get("asset_id")})
        assets_by_id = {
            a["asset_id"]: a
            for a in self.assets.find(
                {"asset_id": {"$in": asset_ids}},
                {
                    "_id": 0,
                    "asset_id": 1,
                    "asset_name": 1,
                    "asset_type": 1,
                    "criticality": 1,
                    "exposed_location": 1,
                    "location_name": 1,
                    "ward": 1,
                },
            )
        } if asset_ids else {}
        from .policy import RiskPolicyRepo

        active_threshold, _ = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()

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
            crit_eval = risk.score_complaint(c, asset, threshold=active_threshold)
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
                    "complaint_criticality": crit_eval,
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
        allow_standalone_compensation: bool = False,
    ):
        self.db = db
        self.counters = counters or CounterRepo(db)
        self.tx_factory = tx_factory
        self.allow_standalone_compensation = bool(allow_standalone_compensation)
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
        self.work_order_repo = WorkOrderRepo(db, self.counters)
        self._local = threading.local()

    def _track_insert(self, coll: Any, flt: dict[str, Any]) -> None:
        stack = getattr(self._local, "undo_inserts", None)
        if stack is not None:
            stack.append((coll, flt))

    def _track_acquired_cap(self, team_name: str) -> None:
        cap_list = getattr(self._local, "acquired_caps", None)
        if cap_list is not None:
            cap_list.append(team_name)

    def _track_snapshot(self, coll: Any, key_field: str, key_val: Any, doc: Any) -> None:
        snaps = getattr(self._local, "extra_snapshots", None)
        if snaps is None or doc is None:
            return
        uid = (id(coll), key_field, key_val)
        if uid not in snaps:
            snaps[uid] = (coll, key_field, key_val, copy.deepcopy(doc))

    def _mark_dirty(self) -> None:
        if getattr(self._local, "undo_inserts", None) is not None:
            self._local.tx_dirty = True

    def _snapshot_cap_doc(self, team_name: str | None) -> None:
        if not team_name or getattr(self._local, "cap_snapshots", None) is None:
            return
        cap_id = f"CAP::{team_name}"
        if cap_id not in self._local.cap_snapshots:
            existing = self.counters.col.find_one({"_id": cap_id})
            self._local.cap_snapshots[cap_id] = (existing is None, copy.deepcopy(existing))

    def _run_in_tx(self, fn: Callable[[Any], Any], *, asset_id: str | None = None) -> Any:
        if self.tx_factory is not None:
            with self.tx_factory() as session:
                return fn(session)
        # Fail closed on real multi-process MongoDB clients lacking replica-set transactions unless explicitly allowed
        if getattr(self.db, "client", None) is not None and not self.allow_standalone_compensation:
            raise mongo.MongoTransactionError(
                "MongoDB multi-document work-order/capacity operations require a replica-set transaction."
            )
        # Standalone non-transactional test fallback: record compensating rollback metadata
        prior_asset = copy.deepcopy(self.assets.find_one({"asset_id": asset_id})) if asset_id else None
        prior_orders = copy.deepcopy(list(self.work_orders.find({"asset_id": asset_id}))) if asset_id else []
        prior_complaints = copy.deepcopy(list(self.complaints.find({"asset_id": asset_id}))) if asset_id else []
        prior_maint = copy.deepcopy(list(self.maintenance.find({"asset_id": asset_id}))) if asset_id else []
        prior_techs = copy.deepcopy(list(self.users.find({"role": "technician"})))
        self._local.undo_inserts = []
        self._local.extra_snapshots = {}
        self._local.cap_snapshots = {}
        self._local.tx_dirty = False
        try:
            return fn(None)
        except Exception:
            for coll, flt in reversed(self._local.undo_inserts):
                try:
                    coll.delete_one(flt)
                except Exception:
                    pass
            if self._local.tx_dirty or self._local.undo_inserts or self._local.extra_snapshots:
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
                for c_doc in prior_complaints:
                    try:
                        restore_c = {k: v for k, v in c_doc.items() if k != "_id"}
                        self.complaints.update_one({"complaint_id": c_doc["complaint_id"]}, {"$set": restore_c})
                    except Exception:
                        pass
                for m_doc in prior_maint:
                    try:
                        restore_m = {k: v for k, v in m_doc.items() if k != "_id"}
                        self.maintenance.update_one({"maintenance_id": m_doc["maintenance_id"]}, {"$set": restore_m})
                    except Exception:
                        pass
                for coll, key_field, key_val, orig_doc in self._local.extra_snapshots.values():
                    try:
                        restore_doc = {k: v for k, v in orig_doc.items() if k != "_id"}
                        coll.update_one({key_field: key_val}, {"$set": restore_doc})
                    except Exception:
                        pass
                for cap_id, (was_missing, orig_cap) in self._local.cap_snapshots.items():
                    try:
                        if was_missing:
                            self.counters.col.delete_one({"_id": cap_id})
                        elif orig_cap is not None:
                            self.counters.col.update_one(
                                {"_id": cap_id},
                                {"$set": {k: v for k, v in orig_cap.items() if k != "_id"}},
                            )
                    except Exception:
                        pass
                for u_doc in prior_techs:
                    try:
                        self.users.update_one({"user_id": u_doc["user_id"]}, {"$set": {"active_order_count": u_doc.get("active_order_count", 0)}})
                    except Exception:
                        pass
            raise
        finally:
            self._local.undo_inserts = None
            self._local.extra_snapshots = None
            self._local.cap_snapshots = None
            self._local.tx_dirty = False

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
        return resolve_legacy_or_skill_teams(self.db, session=session)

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
            "policy_id": "POLICY-DEFAULT",
            "policy_version": int(r.get("policy_version") or 1),
            "complaint_criticality_threshold": int(
                r.get("complaint_criticality_threshold") or risk.DEFAULT_COMPLAINT_CRITICALITY_THRESHOLD
            ),
            "explanation": explanation,
        }
        self.risk_assessments.insert_one(snap, **self._skw(session))
        self._track_insert(self.risk_assessments, {"risk_score_id": rs_id})
        return {
            "score": int(r["score"]),
            "band": r["band"],
            "recurring_failure": bool(r["recurring"]),
            "criticality_floor_applied": bool(r["criticality_floor_applied"]),
            "policy_version": snap["policy_version"],
            "complaint_criticality_threshold": snap["complaint_criticality_threshold"],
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

        higher_prio = (
            self._PRIORITY_ORDER.get(r["band"], 0)
            > self._PRIORITY_ORDER.get(str(std_order.get("priority") or "Low"), 0)
        )
        if upgraded or higher_prio or legacy_source == "ai":
            chosen_kind = kind if upgraded else existing_kind
            chosen_type = _WORK_ORDER_KIND_MAP[chosen_kind]
            min_due = min(due_dt, std_order["due_date"])
            chosen_priority = self._max_priority(std_order.get("priority"), r["band"])
            updates.update(
                {
                    "legacy_kind": chosen_kind,
                    "work_order_type": chosen_type,
                    "reason": reason,
                    "source": _map_order_source(legacy_source, chosen_type),
                    "legacy_source": legacy_source,
                    "priority": chosen_priority,
                    "due_date": min_due,
                }
            )
            self._append_agent_log(
                f"{format_order_label(std_order.get('legacy_order_id'), std_order['work_order_id'])}: updated to {chosen_kind.lower()} ({legacy_source}).",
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
            self.work_orders.find({"status": {"$in": list(WorkOrderRepo.ACTIVE_LOAD_STATUSES)}}, **kw)
        )
        load_by_team: dict[str, int] = {t["name"]: 0 for t in teams}
        missing_assignees = sorted({o["assignee_id"] for o in active_orders if not o.get("legacy_team_name") and o.get("assignee_id")})
        assignee_teams = self.work_order_repo._assignee_team_map(missing_assignees, session=session)
        for o in active_orders:
            tname = o.get("legacy_team_name") or assignee_teams.get(o.get("assignee_id") or "")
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
            free = [
                t
                for t in teams
                if (skill_matches_required(t["skill"], required_skill) or skill_matches_required(t["canonical_skill"], required_skill))
                and load_by_team.get(t["name"], 0) < t["capacity"]
            ]
            if not free:
                continue
            chosen = min(free, key=lambda t: (load_by_team.get(t["name"], 0), t["name"]))
            team_name = chosen["name"]
            self._snapshot_cap_doc(team_name)
            if not self.work_order_repo.acquire_team_slot(
                team_name, chosen["capacity"], work_order_id=wo["work_order_id"], session=session
            ):
                continue
            self._track_snapshot(self.work_orders, "work_order_id", wo["work_order_id"], wo)
            self._track_snapshot(self.assets, "asset_id", asset["asset_id"], asset)
            assignee_uid = tech_by_team.get(team_name) or self.work_order_repo.resolve_assignee_for_team(
                team_name, area_id=asset.get("area_id"), session=session
            )
            res = self.work_orders.update_one(
                {"work_order_id": wo["work_order_id"], "status": "queued"},
                {"$set": {"status": "assigned", "legacy_team_name": team_name, "assignee_id": assignee_uid}},
                **kw,
            )
            if getattr(res, "modified_count", 1) == 0:
                self.work_order_repo.release_team_slot(
                    team_name, work_order_id=wo["work_order_id"], session=session
                )
                continue
            self._mark_dirty()

            self.work_order_repo.adjust_technician_active_count(assignee_uid, 1, session=session)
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
                    self._track_snapshot(self.complaints, "complaint_id", comp["complaint_id"], comp)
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
        skip_dispatch: bool = False,
        session: Any = None,
    ) -> dict[str, Any]:
        kw = self._skw(session)
        asset_id = asset_doc["asset_id"]
        merged_asset = {**asset_doc, **asset_field_updates}
        failures, open_complaints, std_order, make_safe_orders = self._load_asset_context(asset_id, session=session)
        cond_scale = merged_asset.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version(
            session=session
        )

        r = risk.score(
            merged_asset,
            failures,
            open_complaints,
            today=now_dt.date(),
            condition_scale=cond_scale,
            complaint_criticality_threshold=threshold,
            policy_version=policy_ver,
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
        if not skip_dispatch:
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

    # ------------------------------------------------------------------
    # Phase 3B-3: Work-Order Listing, Assignment, Completion & Verification
    # ------------------------------------------------------------------

    def list_work_order_teams(self) -> list[dict[str, Any]]:
        return self.work_order_repo.list_work_order_teams()

    # ------------------------------------------------------------------
    # Phase 3B-4A: Dashboard Overview, Analytics & Activity Log Reads
    # ------------------------------------------------------------------

    def _get_assets_for_summary(self, assets: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if assets is not None:
            return list(assets)
        from .repositories import AreaAssetRepo

        return AreaAssetRepo(self.db, self.counters, tx_factory=self.tx_factory).list_assets()

    def build_overview(self, *, assets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Read-only MongoDB equivalent of GET /api/overview preserving SQLite team_load ('assigned') semantics."""
        items = self._get_assets_for_summary(assets)
        today = _utc_today()
        high_risk = 0
        recurring = 0
        overdue = 0
        for a in items:
            risk_obj = a.get("risk") or {}
            if int(risk_obj.get("score") or 0) >= 50:
                high_risk += 1
            if bool(risk_obj.get("recurring")):
                recurring += 1
            due_d = _parse_utc_date(a.get("next_inspection"))
            if due_d is not None and due_d < today:
                overdue += 1
        return {
            "high_risk": high_risk,
            "recurring": recurring,
            "overdue": overdue,
            "open_orders": self.work_order_repo.count_open_orders(),
            "teams": self.work_order_repo.list_work_order_teams(statuses=("assigned",)),
        }

    def build_analytics(self, *, assets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Read-only MongoDB equivalent of GET /api/analytics using UTC dates and non-double-counted events."""
        items = self._get_assets_for_summary(assets)
        today = _utc_today()
        high_risk = 0
        medium_risk = 0
        low_risk = 0
        recurring = 0
        overdue = 0
        for a in items:
            risk_obj = a.get("risk") or {}
            band = risk_obj.get("band")
            if band in ("Critical", "High"):
                high_risk += 1
            elif band == "Medium":
                medium_risk += 1
            elif band == "Low":
                low_risk += 1
            if bool(risk_obj.get("recurring")):
                recurring += 1
            due_d = _parse_utc_date(a.get("next_inspection"))
            if due_d is not None and due_d < today:
                overdue += 1

        c_docs = list(
            self.complaints.find(
                {},
                {"_id": 0, "reported_at": 1, "resolved_at": 1, "status": 1},
            )
        )
        total_complaints = len(c_docs)
        resolved_count = 0
        durations: list[int] = []
        for c in c_docs:
            is_resolved = c.get("resolved_at") is not None or c.get("status") == "resolved"
            if not is_resolved:
                continue
            resolved_count += 1
            rep_d = _parse_utc_date(c.get("reported_at"))
            res_d = _parse_utc_date(c.get("resolved_at"))
            if rep_d is not None and res_d is not None:
                durations.append(max(0, (res_d - rep_d).days))
        avg_days = round(sum(durations) / len(durations), 1) if durations else 0.0

        # Inspection & complaint (including duplicate_complaint without double-counting) events by UTC YYYY-MM
        insp_by_ym: dict[str, int] = {}
        cmp_refs_by_ym: dict[str, set[str]] = {}
        cmp_fallback_by_ym: dict[str, int] = {}
        ev_cursor = self.events.find(
            {"event_type": {"$in": ["inspection", "complaint", "duplicate_complaint"]}},
            {"_id": 1, "history_id": 1, "event_type": 1, "event_ref": 1, "timestamp": 1},
        )
        for ev in ev_cursor:
            ev_d = _parse_utc_date(ev.get("timestamp"))
            if ev_d is None:
                continue
            ym = ev_d.strftime("%Y-%m")
            etype = ev.get("event_type")
            if etype == "inspection":
                insp_by_ym[ym] = insp_by_ym.get(ym, 0) + 1
            elif etype in ("complaint", "duplicate_complaint"):
                ref = str(ev.get("event_ref") or ev.get("history_id") or ev.get("_id") or "").strip()
                if ref:
                    cmp_refs_by_ym.setdefault(ym, set()).add(ref)
                else:
                    cmp_fallback_by_ym[ym] = cmp_fallback_by_ym.get(ym, 0) + 1

        trend: list[dict[str, Any]] = []
        for offset in range(5, -1, -1):
            month_date = (today.replace(day=1) - timedelta(days=offset * 28)).replace(day=1)
            ym = month_date.strftime("%Y-%m")
            trend.append(
                {
                    "label": month_date.strftime("%b"),
                    "inspections": insp_by_ym.get(ym, 0),
                    "complaints": len(cmp_refs_by_ym.get(ym, ())) + cmp_fallback_by_ym.get(ym, 0),
                }
            )

        return {
            "assets_total": len(items),
            "high_risk": high_risk,
            "medium_risk": medium_risk,
            "low_risk": low_risk,
            "recurring": recurring,
            "overdue": overdue,
            "complaints": {
                "total": total_complaints,
                "resolved": resolved_count,
                "pending": total_complaints - resolved_count,
            },
            "avg_resolution_days": avg_days,
            "open_orders": self.work_order_repo.count_open_orders(),
            "trend": trend,
        }

    def list_agent_logs(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Returns latest admin activity log entries with deterministic DESC ordering and secret redaction."""
        safe_limit = max(1, min(int(limit), 200))
        cursor = self.agent_logs.find(
            {},
            {"_id": 1, "at": 1, "message": 1, "agent_log_id": 1, "legacy_agent_log_id": 1},
        ).sort(
            [
                ("at", DESCENDING),
                ("legacy_agent_log_id", DESCENDING),
                ("agent_log_id", DESCENDING),
                ("_id", DESCENDING),
            ]
        )
        limit_fn = getattr(cursor, "limit", None)
        docs = list(limit_fn(safe_limit) if callable(limit_fn) else list(cursor)[:safe_limit])
        return [
            {
                "at": _format_log_timestamp(d.get("at")),
                "message": _redact_sensitive_log_text(d.get("message")),
            }
            for d in docs
        ]

    def list_orders(self, *, actor: Mapping[str, Any], include_closed: bool = False) -> list[dict[str, Any]]:
        return self.work_order_repo.list_orders(
            actor=actor,
            include_closed=include_closed,
            ref_date=_utc_today(),
        )

    def assign_work_order(
        self,
        *,
        order_id: int | str,
        team: str,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        clean_team = str(team or "").strip()
        if not clean_team:
            raise service.Refused("Please fill in: team.")

        wo_pre = self.work_order_repo.get_by_legacy_or_business_id(order_id)
        if wo_pre.get("status") not in ("queued", "assigned", "in_progress"):
            raise service.Refused("Only queued, assigned, or in-progress work can be given to a team.")
        asset_pre = self._get_asset_or_raise(wo_pre["asset_id"])
        resolved_meta = self.work_order_repo.validate_team_for_asset(clean_team, asset_pre)
        canonical_team = resolved_meta["name"]

        now_dt = _utc_now()
        wo_label = format_order_label(wo_pre.get("legacy_order_id"), wo_pre["work_order_id"])

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            wo = self.work_order_repo.get_by_legacy_or_business_id(order_id, session=session)
            if wo.get("status") not in ("queued", "assigned", "in_progress"):
                raise service.Refused("Only queued, assigned, or in-progress work can be given to a team.")
            asset_doc = self._get_asset_or_raise(wo["asset_id"], session=session)
            team_meta = self.work_order_repo.validate_team_for_asset(canonical_team, asset_doc, session=session)

            wo_id = wo["work_order_id"]
            actual_old_team = wo.get("legacy_team_name")
            prev_assignee = wo.get("assignee_id")
            new_assignee = self.work_order_repo.resolve_assignee_for_team(
                canonical_team, area_id=asset_doc.get("area_id"), session=session
            )

            # Clear extra snapshots on pure CAS contention before tx writes so aborted contender doesn't clobber winner
            need_slot = actual_old_team != canonical_team
            if need_slot:
                self._snapshot_cap_doc(canonical_team)
                if not self.work_order_repo.acquire_team_slot(
                    canonical_team, team_meta["capacity"], work_order_id=wo_id, session=session
                ):
                    raise service.Refused(f"{canonical_team} has no free capacity.")

            if actual_old_team == canonical_team and wo.get("status") == "assigned" and prev_assignee == new_assignee:
                # Ensure legacy/missing capacity counter records this existing assignment idempotently
                self._snapshot_cap_doc(canonical_team)
                self.work_order_repo.acquire_team_slot(
                    canonical_team, team_meta["capacity"], work_order_id=wo_id, session=session
                )
                return {"ok": True, "work_order_id": wo_id, "team": canonical_team}

            res = self.work_orders.update_one(
                {
                    "work_order_id": wo_id,
                    "status": wo["status"],
                    "legacy_team_name": actual_old_team,
                },
                {"$set": {"status": "assigned", "legacy_team_name": canonical_team, "assignee_id": new_assignee}},
                **kw,
            )
            if getattr(res, "modified_count", 0) == 0:
                latest = self.work_orders.find_one(
                    {"work_order_id": wo_id},
                    {"_id": 0, "status": 1, "legacy_team_name": 1},
                    **kw,
                )
                if latest and latest.get("status") == "assigned" and latest.get("legacy_team_name") == canonical_team:
                    return {"ok": True, "work_order_id": wo_id, "team": canonical_team}
                if need_slot:
                    self.work_order_repo.release_team_slot(
                        canonical_team, work_order_id=wo_id, session=session
                    )
                raise service.Refused("Work order was modified concurrently; please retry.")

            self._mark_dirty()
            if need_slot and actual_old_team:
                self._snapshot_cap_doc(actual_old_team)
                self.work_order_repo.release_team_slot(
                    actual_old_team, work_order_id=wo_id, session=session
                )

            if prev_assignee != new_assignee:
                if prev_assignee:
                    self.work_order_repo.adjust_technician_active_count(prev_assignee, -1, session=session)
                if new_assignee:
                    self.work_order_repo.adjust_technician_active_count(new_assignee, 1, session=session)

            if wo.get("is_active_standard_order"):
                cur_std = asset_doc.get("active_standard_order")
                if not cur_std or cur_std.get("work_order_id") == wo_id:
                    summary_order = {
                        "work_order_id": wo_id,
                        "legacy_order_id": wo.get("legacy_order_id"),
                        "work_order_type": wo["work_order_type"],
                        "status": "assigned",
                        "due_date": wo["due_date"],
                        "escalated": bool(wo.get("escalated")),
                    }
                    self.assets.update_one(
                        {"asset_id": asset_doc["asset_id"]},
                        {"$set": {"active_standard_order": summary_order, "updated_at": now_dt}},
                        **kw,
                    )
                for comp in self.complaints.find(
                    {"asset_id": asset_doc["asset_id"], "status": "open", "resolved_at": None},
                    **kw,
                ):
                    self.complaints.update_one(
                        {"complaint_id": comp["complaint_id"]},
                        {"$set": {"status": "in_progress", "linked_work_order_id": wo_id}},
                        **kw,
                    )

            self._append_event(
                asset_doc=asset_doc,
                event_type="work_order",
                legacy_kind="note",
                event_ref=wo_id,
                actor_id=str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
                actor_name=str(actor.get("name") or "Administrator"),
                timestamp=now_dt,
                summary=f"{wo_label} assigned to {canonical_team}",
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="work_order_assigned",
                target_type="work_order",
                target_id=wo_id,
                area_id=asset_doc["area_id"],
                reason=f"Assigned work order to {canonical_team}.",
                metadata={"team": canonical_team, "previous_team": actual_old_team},
                timestamp=now_dt,
                session=session,
            )
            self._append_agent_log(
                f"{wo_label}: assigned to {canonical_team}.",
                context={"asset_id": asset_doc["asset_id"], "work_order_id": wo_id},
                at=now_dt,
                session=session,
            )
            return {"ok": True, "work_order_id": wo_id, "team": canonical_team}

        return self._run_in_tx(_tx, asset_id=wo_pre["asset_id"])

    def submit_work_order(
        self,
        *,
        order_id: int | str,
        note: str,
        photo_upload: Any,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        clean_note = str(note or "").strip()[:500]
        if not clean_note:
            raise service.Refused("Please fill in: note.")

        wo_pre = self.work_order_repo.get_by_legacy_or_business_id(order_id)
        actor_team = actor.get("team")
        actor_uid = str(actor.get("user_id") or "")
        wo_assignee = wo_pre.get("assignee_id")
        wo_team = wo_pre.get("legacy_team_name")
        if wo_pre.get("status") not in ("assigned", "in_progress"):
            raise service.Refused("This job is not assigned to your team.")
        if wo_assignee:
            if not actor_uid or wo_assignee != actor_uid:
                raise service.Refused("This job is not assigned to your team.")
        elif not actor_team or wo_team != actor_team:
            raise service.Refused("This job is not assigned to your team.")

        prepared_photo = self.attachment_repo.sanitize_jpeg_upload(photo_upload)
        if prepared_photo is None:
            raise service.Refused("Attach a photo of the finished work.")

        # Stage 1: upload proof bytes to GridFS outside any DB transaction
        staged_att_id, staged_gridfs_id = self.attachment_repo.upload_gridfs_bytes(prepared_photo)
        now_dt = _utc_now()
        wo_num = wo_pre.get("legacy_order_id") or wo_pre["work_order_id"]
        wo_label = format_order_label(wo_pre.get("legacy_order_id"), wo_pre["work_order_id"])

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            asset_doc = self._get_asset_or_raise(wo_pre["asset_id"], session=session)
            cond_filter: dict[str, Any] = {
                "work_order_id": wo_pre["work_order_id"],
                "status": wo_pre["status"],
            }
            if wo_assignee:
                cond_filter["assignee_id"] = actor_uid
            else:
                cond_filter["legacy_team_name"] = actor_team

            completion_doc = {
                "submitted_by": actor_uid,
                "submitted_at": now_dt,
                "notes": clean_note,
                "photo_attachment_id": staged_att_id,
                "photo_storage_key": prepared_photo["storage_key"],
                "ai_check": None,
            }
            res = self.work_orders.update_one(
                cond_filter,
                {"$set": {"status": "review", "completion_evidence": completion_doc}},
                **kw,
            )
            if getattr(res, "modified_count", 0) == 0:
                raise service.Refused("This job is not assigned to your team.")

            att_doc = self.attachment_repo.build_attachment_doc(
                att_id=staged_att_id,
                prepared=prepared_photo,
                gridfs_file_id=staged_gridfs_id,
                entity_type="work_order_completion",
                entity_id=wo_pre["work_order_id"],
                asset_id=asset_doc["asset_id"],
                area_id=asset_doc["area_id"],
                photo_role="after_completion",
                uploaded_by=actor_uid,
                uploaded_at=now_dt,
            )
            self.attachments.insert_one(att_doc, **kw)
            self._track_insert(self.attachments, {"attachment_id": staged_att_id})

            if wo_pre.get("is_active_standard_order"):
                cur_std = asset_doc.get("active_standard_order")
                if cur_std and cur_std.get("work_order_id") == wo_pre["work_order_id"]:
                    self.assets.update_one(
                        {"asset_id": asset_doc["asset_id"]},
                        {
                            "$set": {
                                "active_standard_order": {**cur_std, "status": "review"},
                                "updated_at": now_dt,
                            }
                        },
                        **kw,
                    )
                for comp in self.complaints.find(
                    {"asset_id": asset_doc["asset_id"], "status": {"$in": ["open", "in_progress"]}, "resolved_at": None},
                    **kw,
                ):
                    self.complaints.update_one(
                        {"complaint_id": comp["complaint_id"]},
                        {"$set": {"status": "under_review", "linked_work_order_id": wo_pre["work_order_id"]}},
                        **kw,
                    )

            self._append_event(
                asset_doc=asset_doc,
                event_type="progress",
                legacy_kind="note",
                event_ref=wo_pre["work_order_id"],
                actor_id=actor_uid,
                actor_name=str(actor.get("name") or actor.get("username") or "Technician"),
                timestamp=now_dt,
                summary=f"{wo_label} work reported done. {clean_note}".strip(),
                session=session,
            )
            return {"ok": True, "order_id": wo_num, "status": "review"}

        try:
            return self._run_in_tx(_tx, asset_id=wo_pre["asset_id"])
        except Exception:
            self.attachment_repo.delete_unreferenced_gridfs_file(
                staged_gridfs_id,
                storage_key=prepared_photo["storage_key"],
                attachment_id=staged_att_id,
            )
            raise

    def verify_work_order(
        self,
        *,
        order_id: int | str,
        approved: Any,
        replaced: Any = False,
        comment: str = "",
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        approved_bool = parse_strict_bool(approved, "approved")
        replaced_bool = parse_strict_bool(replaced, "replaced", default=False)
        clean_comment = str(comment or "").strip()[:500]

        wo_pre = self.work_order_repo.get_by_legacy_or_business_id(order_id)
        if wo_pre.get("status") != "review":
            raise service.Refused("This job is not waiting for verification.")

        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        wo_id = wo_pre["work_order_id"]
        wo_num = wo_pre.get("legacy_order_id") or wo_id
        wo_label = format_order_label(wo_pre.get("legacy_order_id"), wo_id)
        actor_uid = str(actor.get("user_id") or actor.get("id") or "SYSTEM")
        actor_name = str(actor.get("name") or actor.get("username") or "Officer")

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            wo = self.work_order_repo.get_by_legacy_or_business_id(order_id, session=session)
            if wo.get("status") != "review":
                raise service.Refused("This job is not waiting for verification.")
            asset_doc = self._get_asset_or_raise(wo["asset_id"], session=session)
            prev_ver = dict(wo.get("verification") or {"supervisor_approval_required": False})

            if not approved_bool:
                next_status = "assigned" if (wo.get("legacy_team_name") or wo.get("assignee_id")) else "queued"
                new_due = today_dt + timedelta(days=2)
                rej_hist = list(wo.get("rejection_history") or [])
                if wo.get("completion_evidence") is not None:
                    rej_hist.append(
                        {
                            "rejected_at": now_dt,
                            "rejected_by": actor_uid,
                            "comment": clean_comment,
                            "prior_evidence": wo.get("completion_evidence"),
                        }
                    )
                ver_doc = {
                    "supervisor_approval_required": bool(prev_ver.get("supervisor_approval_required", False)),
                    "decision": "rejected",
                    "verified_by": actor_uid,
                    "verified_at": now_dt,
                    "comment": clean_comment or None,
                    "asset_replaced": False,
                    "asset_retired": False,
                }
                res = self.work_orders.update_one(
                    {"work_order_id": wo_id, "status": "review"},
                    {
                        "$set": {
                            "status": next_status,
                            "due_date": new_due,
                            "completion_evidence": None,
                            "verification": ver_doc,
                            "rejection_history": rej_hist,
                        }
                    },
                    **kw,
                )
                if getattr(res, "modified_count", 0) == 0:
                    raise service.Refused("This job is not waiting for verification.")

                if wo.get("is_active_standard_order"):
                    cur_std = asset_doc.get("active_standard_order")
                    if cur_std and cur_std.get("work_order_id") == wo_id:
                        self.assets.update_one(
                            {"asset_id": asset_doc["asset_id"]},
                            {
                                "$set": {
                                    "active_standard_order": {**cur_std, "status": next_status, "due_date": new_due},
                                    "updated_at": now_dt,
                                }
                            },
                            **kw,
                        )
                    target_c_status = "in_progress" if next_status == "assigned" else "open"
                    for comp in self.complaints.find(
                        {"asset_id": asset_doc["asset_id"], "status": "under_review", "resolved_at": None},
                        **kw,
                    ):
                        self.complaints.update_one(
                            {"complaint_id": comp["complaint_id"]},
                            {"$set": {"status": target_c_status}},
                            **kw,
                        )

                self._append_event(
                    asset_doc=asset_doc,
                    event_type="verification",
                    legacy_kind="note",
                    event_ref=wo_id,
                    actor_id=actor_uid,
                    actor_name=actor_name,
                    timestamp=now_dt,
                    summary=f"{wo_label} rejected and reopened. {clean_comment}".strip(),
                    session=session,
                )
                self._append_audit(
                    actor=actor,
                    action="resolution_rejected",
                    target_type="work_order",
                    target_id=wo_id,
                    area_id=asset_doc["area_id"],
                    reason=clean_comment or "Work order rejected and reopened.",
                    metadata={"next_status": next_status},
                    timestamp=now_dt,
                    session=session,
                )
                self._dispatch_queued_orders(now_dt=now_dt, session=session)
                return {"ok": True, "order_id": wo_num, "approved": False, "released_team": None}

            # Approved closure
            ver_doc = {
                "supervisor_approval_required": bool(prev_ver.get("supervisor_approval_required", False)),
                "decision": "approved",
                "verified_by": actor_uid,
                "verified_at": now_dt,
                "comment": clean_comment or None,
                "asset_replaced": replaced_bool,
                "asset_retired": False,
            }
            res = self.work_orders.update_one(
                {"work_order_id": wo_id, "status": "review"},
                {
                    "$set": {
                        "status": "closed",
                        "resolved_at": now_dt,
                        "is_active_standard_order": False,
                        "verification": ver_doc,
                    }
                },
                **kw,
            )
            if getattr(res, "modified_count", 0) == 0:
                raise service.Refused("This job is not waiting for verification.")

            if wo.get("assignee_id"):
                self.work_order_repo.adjust_technician_active_count(wo["assignee_id"], -1, session=session)

            # Resolve asset complaints (preserving coexisting standard order complaints if closing standalone make_safe)
            is_make_safe = wo.get("work_order_type") == "make_safe"
            cur_std = asset_doc.get("active_standard_order")
            has_other_std = bool(is_make_safe and cur_std and cur_std.get("work_order_id") != wo_id)
            if has_other_std and wo.get("source_complaint_ids"):
                comp_filter: dict[str, Any] = {
                    "complaint_id": {"$in": list(wo["source_complaint_ids"])},
                    "resolved_at": None,
                }
            else:
                comp_filter = {"asset_id": asset_doc["asset_id"], "resolved_at": None}
            for comp in self.complaints.find(comp_filter, **kw):
                self.complaints.update_one(
                    {"complaint_id": comp["complaint_id"]},
                    {"$set": {"status": "resolved", "resolved_at": now_dt}},
                    **kw,
                )

            interval_days, _, _, _ = risk._asset_meta(asset_doc)
            is_preventive = (wo.get("legacy_kind") == risk.KINDS[0]) or (
                wo.get("work_order_type") == "preventive_maintenance"
            )
            asset_updates: dict[str, Any] = {}
            cur_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
            cur_canonical = risk.convert_condition_rating(
                int(asset_doc["condition_rating"]),
                from_scale=cur_scale,
                to_scale=risk.CONDITION_SCALE_CANONICAL,
            )

            if replaced_bool:
                asset_updates.update(
                    {
                        "installed_on": today_dt,
                        "replaced_on": today_dt,
                        "condition_rating": 1,
                        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                        "last_inspected_at": today_dt,
                        "next_inspection_due": today_dt + timedelta(days=int(interval_days)),
                    }
                )
                maint_record_type = "replacement"
            elif not is_preventive:
                # SQLite MAX(condition, 4) -> canonical min(rating, 2) on 1=best..5=worst
                asset_updates.update(
                    {
                        "condition_rating": min(cur_canonical, 2),
                        "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
                        "last_inspected_at": today_dt,
                        "next_inspection_due": today_dt + timedelta(days=int(interval_days)),
                    }
                )
                maint_record_type = "make_safe" if is_make_safe else "repair"
            else:
                maint_record_type = "preventive_maintenance"

            # Resolve open confirmed failures on this asset on non-preventive repair or full replacement
            if replaced_bool or not is_preventive:
                for fail_doc in self.maintenance.find(
                    {
                        "asset_id": asset_doc["asset_id"],
                        "record_type": "confirmed_failure",
                        "failure_status": "open",
                    },
                    **kw,
                ):
                    self.maintenance.update_one(
                        {"maintenance_id": fail_doc["maintenance_id"]},
                        {
                            "$set": {
                                "failure_status": "resolved",
                                "resolved_by_work_order_id": wo_id,
                                "resolved_at": now_dt,
                            }
                        },
                        **kw,
                    )

            # Record maintenance_history (omit failure_id on non-failure rows for sparse unique index)
            mnt_id, _ = self.counters.next_business_id("MNT", 5)
            maint_doc = {
                "maintenance_id": mnt_id,
                "asset_id": asset_doc["asset_id"],
                "area_id": asset_doc["area_id"],
                "record_type": maint_record_type,
                "work_order_id": wo_id,
                "occurred_at": now_dt,
                "reported_by": actor_uid,
                "confirmed_by": actor_uid,
                "source_type": "work_order_closure",
                "source_ref_id": wo_id,
                "failure_category": None,
                "severity": None,
                "safety_hazard": False,
                "failure_status": None,
                "counts_toward_recurrence": False,
                "resolved_by_work_order_id": wo_id,
                "resolved_at": now_dt,
                "summary": f"{wo_label} verified and closed{' (asset replaced)' if replaced_bool else ''}. {clean_comment}".strip(),
            }
            self.maintenance.insert_one(maint_doc, **kw)
            self._track_insert(self.maintenance, {"maintenance_id": mnt_id})

            # Clear assets.active_standard_order ONLY if it points to this closed work order
            working_asset = {**asset_doc, **asset_updates}
            if cur_std and cur_std.get("work_order_id") == wo_id:
                asset_updates["active_standard_order"] = None
                working_asset["active_standard_order"] = None

            self._append_event(
                asset_doc=asset_doc,
                event_type="replacement" if replaced_bool else ("inspection" if is_preventive else "closure"),
                legacy_kind="inspection" if is_preventive else "maintenance",
                event_ref=wo_id,
                actor_id=actor_uid,
                actor_name=actor_name,
                timestamp=now_dt,
                summary=f"{wo_label} verified and closed{' (asset replaced)' if replaced_bool else ''}. {clean_comment}".strip(),
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="replacement_approved" if replaced_bool else "resolution_verified",
                target_type="work_order",
                target_id=wo_id,
                area_id=asset_doc["area_id"],
                reason=clean_comment or "Work order verified and closed.",
                metadata={"replaced": replaced_bool, "maintenance_id": mnt_id},
                timestamp=now_dt,
                session=session,
            )

            self._sync_asset_risk_and_orders(
                asset_doc=working_asset,
                asset_field_updates=asset_updates,
                trigger_type="closure",
                now_dt=now_dt,
                today_dt=today_dt,
                skip_plan=True,
                skip_dispatch=True,
                session=session,
            )
            rel_team = wo.get("legacy_team_name")
            if rel_team:
                self._mark_dirty()
                self._snapshot_cap_doc(rel_team)
                self.work_order_repo.release_team_slot(
                    rel_team, work_order_id=wo_id, session=session
                )
            return {
                "ok": True,
                "order_id": wo_num,
                "approved": True,
                "released_team": rel_team,
            }

        self._run_in_tx(_tx, asset_id=wo_pre["asset_id"])
        # After transactional closure & slot release commit, dispatch eligible queued orders cleanly
        def _dispatch_after_close(session: Any) -> list[dict[str, Any]]:
            return self._dispatch_queued_orders(now_dt=now_dt, session=session)

        self._run_in_tx(_dispatch_after_close, asset_id=wo_pre["asset_id"])
        return {"ok": True}

    # ------------------------------------------------------------------
    # Phase 3B-4C: Controlled Work-Order Upsert, Inspection Scheduling,
    # Escalation, and Deterministic Planning Cycle
    # ------------------------------------------------------------------

    _PRIORITY_ORDER = {"Low": 0, "Medium": 1, "High": 2, "Critical": 3}

    @classmethod
    def _max_priority(cls, left: str | None, right: str | None) -> str:
        l_val = left if left in cls._PRIORITY_ORDER else "Low"
        r_val = right if right in cls._PRIORITY_ORDER else "Low"
        return l_val if cls._PRIORITY_ORDER[l_val] >= cls._PRIORITY_ORDER[r_val] else r_val

    @staticmethod
    def _actor_identity(actor: Mapping[str, Any]) -> tuple[str, str, str]:
        actor_uid = str(actor.get("user_id") or actor.get("id") or "SYSTEM")
        actor_name = str(actor.get("name") or actor.get("username") or "Staff")
        actor_role = str(actor.get("role") or "").strip().lower()
        return actor_uid, actor_name, actor_role

    @staticmethod
    def _order_brief(wo: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": wo.get("legacy_order_id") if wo.get("legacy_order_id") is not None else wo.get("work_order_id"),
            "work_order_id": wo.get("work_order_id"),
            "asset_id": wo.get("asset_id"),
            "kind": wo.get("legacy_kind") or wo.get("work_order_type"),
            "work_order_type": wo.get("work_order_type"),
            "status": wo.get("status"),
            "priority": wo.get("priority"),
            "due_on": _to_iso_date(wo.get("due_date")),
            "escalated": bool(wo.get("escalated")),
            "team": wo.get("legacy_team_name"),
            "source": wo.get("source"),
            "reason": wo.get("reason"),
        }

    def upsert_work_order_from_agent(
        self,
        *,
        asset_id: Any,
        kind: Any,
        days: Any,
        reason: Any,
        actor: Mapping[str, Any],
        source: str = "ai",
    ) -> dict[str, Any]:
        """Creates or tightens an asset work order without bypassing deterministic risk, policy, or verification."""
        actor_uid, actor_name, actor_role = self._actor_identity(actor)
        if actor_role not in ("employee", "admin", "super_admin"):
            raise service.Refused("You do not have permission for that action.")

        aid = self._resolve_asset_id_for_chat(asset_id)
        req_kind = str(kind or "").strip()
        if req_kind not in risk.KINDS and req_kind != risk.MAKE_SAFE_KIND:
            raise service.Refused("Unknown task kind.")
        if isinstance(days, bool):
            raise service.Refused("days must be a positive integer.")
        try:
            req_days = int(days)
        except (TypeError, ValueError) as exc:
            raise service.Refused("days must be a positive integer.") from exc
        if req_days < 1 or req_days > 365:
            raise service.Refused("days must be between 1 and 365.")
        eff_days = min(30, req_days)

        clean_reason = str(reason or "").strip()[:600]
        if not clean_reason:
            raise service.Refused("Please fill in: reason.")

        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            asset_doc = self._get_asset_or_raise(aid, session=session)
            if asset_doc.get("status") == "retired":
                raise service.Refused("Cannot create a work order for a retired asset.")
            self._track_snapshot(self.assets, "asset_id", aid, asset_doc)
            self._mark_dirty()

            failures, open_complaints, std_order, make_safe_orders = self._load_asset_context(aid, session=session)
            cond_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
            from .policy import RiskPolicyRepo

            threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version(
                session=session
            )
            r = risk.score(
                asset_doc,
                failures,
                open_complaints,
                today=today_dt.date(),
                condition_scale=cond_scale,
                complaint_criticality_threshold=threshold,
                policy_version=policy_ver,
            )
            det_plan = risk.plan(
                asset_doc,
                r,
                open_complaints,
                today=today_dt.date(),
                has_open_standard_order=bool(std_order),
                condition_scale=cond_scale,
            )

            eff_kind = req_kind
            final_days = eff_days
            if det_plan is not None and det_plan[0] == risk.MAKE_SAFE_KIND:
                eff_kind = risk.MAKE_SAFE_KIND
                final_days = 1
            elif eff_kind == risk.MAKE_SAFE_KIND:
                final_days = min(final_days, 1)
            else:
                if r.get("recurring"):
                    eff_kind = risk.KINDS[3]
                    final_days = min(final_days, 3)
                if det_plan is not None and det_plan[0] in risk.KINDS:
                    if risk.KINDS.index(det_plan[0]) > risk.KINDS.index(eff_kind):
                        eff_kind = det_plan[0]
                    if r["band"] in ("High", "Critical") or risk.KINDS.index(det_plan[0]) >= risk.KINDS.index(eff_kind):
                        final_days = min(final_days, int(det_plan[1]))

            is_make_safe = eff_kind == risk.MAKE_SAFE_KIND
            target_due = today_dt + timedelta(days=max(1, min(30, final_days)))
            det_priority = "Critical" if is_make_safe else r["band"]
            existing = next((wo for wo in make_safe_orders if wo.get("status") != "closed"), None) if is_make_safe else std_order

            if existing is not None:
                if existing.get("status") == "review":
                    return {
                        "created": False,
                        "updated": False,
                        "duplicate_prevented": True,
                        "order": self._order_brief(existing),
                        "risk": r,
                        "policy_version": policy_ver,
                    }

                existing_kind = existing.get("legacy_kind") or (
                    risk.MAKE_SAFE_KIND if is_make_safe else risk.KINDS[0]
                )
                if not is_make_safe:
                    cur_idx = risk.KINDS.index(existing_kind) if existing_kind in risk.KINDS else 0
                    new_idx = risk.KINDS.index(eff_kind) if eff_kind in risk.KINDS else 0
                    chosen_kind = eff_kind if new_idx > cur_idx else existing_kind
                else:
                    chosen_kind = risk.MAKE_SAFE_KIND

                chosen_due = min(target_due, existing["due_date"])
                chosen_priority = self._max_priority(existing.get("priority"), det_priority)
                existing_due_date = _to_iso_date(existing.get("due_date"))
                target_due_date = _to_iso_date(chosen_due)
                no_change = (
                    chosen_kind == existing_kind
                    and existing_due_date == target_due_date
                    and chosen_priority == existing.get("priority")
                    and clean_reason == str(existing.get("reason") or "").strip()
                )
                if no_change:
                    return {
                        "created": False,
                        "updated": False,
                        "duplicate_prevented": True,
                        "order": self._order_brief(existing),
                        "risk": r,
                        "policy_version": policy_ver,
                    }

                self._track_snapshot(self.work_orders, "work_order_id", existing["work_order_id"], existing)
                chosen_type = _WORK_ORDER_KIND_MAP[chosen_kind]
                needs_sup = bool(
                    is_make_safe
                    or r["band"] in ("High", "Critical")
                    or r.get("recurring")
                    or chosen_type == "replacement_assessment"
                    or (existing.get("verification") or {}).get("supervisor_approval_required")
                )
                upd_fields = {
                    "legacy_kind": chosen_kind,
                    "work_order_type": chosen_type,
                    "priority": chosen_priority,
                    "due_date": chosen_due,
                    "reason": clean_reason,
                    "source": existing.get("source") if source == "rules" else _map_order_source(source, chosen_type),
                    "legacy_source": source,
                    "verification.supervisor_approval_required": needs_sup,
                    "updated_by_actor_id": actor_uid,
                    "updated_by_role": actor_role,
                    "updated_at": now_dt,
                }
                self.work_orders.update_one(
                    {"work_order_id": existing["work_order_id"]},
                    {"$set": upd_fields},
                    **kw,
                )
                updated_wo = self.work_orders.find_one({"work_order_id": existing["work_order_id"]}, **kw) or {
                    **existing,
                    **upd_fields,
                }
                latest_risk = self._record_risk_snapshot(
                    asset_doc=asset_doc, r=r, trigger_type="manual", now_dt=now_dt, session=session
                )
                asset_patch: dict[str, Any] = {"latest_risk": latest_risk, "updated_at": now_dt}
                if updated_wo.get("is_active_standard_order"):
                    asset_patch["active_standard_order"] = {
                        "work_order_id": updated_wo["work_order_id"],
                        "legacy_order_id": updated_wo.get("legacy_order_id"),
                        "work_order_type": updated_wo["work_order_type"],
                        "status": updated_wo["status"],
                        "due_date": updated_wo["due_date"],
                        "escalated": bool(updated_wo.get("escalated")),
                    }
                self.assets.update_one({"asset_id": aid}, {"$set": asset_patch}, **kw)
                wo_label = f"WO-{updated_wo['legacy_order_id']}" if updated_wo.get("legacy_order_id") else updated_wo["work_order_id"]
                self._append_event(
                    asset_doc=asset_doc,
                    event_type="work_order",
                    legacy_kind="note",
                    event_ref=updated_wo["work_order_id"],
                    actor_id=actor_uid,
                    actor_name=actor_name,
                    timestamp=now_dt,
                    summary=f"{wo_label} updated to {chosen_kind} ({chosen_priority}) due {_to_iso_date(chosen_due)}: {clean_reason}",
                    session=session,
                )
                self._append_audit(
                    actor=actor,
                    action="priority_overridden" if chosen_priority != existing.get("priority") else "risk_recalculated",
                    target_type="work_order",
                    target_id=updated_wo["work_order_id"],
                    area_id=asset_doc["area_id"],
                    reason=clean_reason,
                    metadata={
                        "asset_id": aid,
                        "source": source,
                        "kind": chosen_kind,
                        "priority": chosen_priority,
                        "due_on": _to_iso_date(chosen_due),
                        "policy_version": policy_ver,
                    },
                    timestamp=now_dt,
                    session=session,
                )
                self._append_agent_log(
                    f"{wo_label}: updated to {chosen_kind.lower()} ({source} by {actor_uid}).",
                    context={"asset_id": aid, "work_order_id": updated_wo["work_order_id"], "actor_id": actor_uid},
                    at=now_dt,
                    session=session,
                )
                return {
                    "created": False,
                    "updated": True,
                    "duplicate_prevented": False,
                    "order": self._order_brief(updated_wo),
                    "risk": r,
                    "policy_version": policy_ver,
                }

            # Create new order via shared helper
            created_wo = self._upsert_internal_order(
                asset_doc=asset_doc,
                r=r,
                open_complaints=open_complaints,
                std_order=std_order,
                make_safe_orders=make_safe_orders,
                plan_tuple=(eff_kind, final_days, clean_reason),
                now_dt=now_dt,
                today_dt=today_dt,
                legacy_source=source,
                session=session,
            )
            self.work_orders.update_one(
                {"work_order_id": created_wo["work_order_id"]},
                {"$set": {"requested_by_actor_id": actor_uid, "requested_by_role": actor_role}},
                **kw,
            )
            created_wo = {**created_wo, "requested_by_actor_id": actor_uid, "requested_by_role": actor_role}
            latest_risk = self._record_risk_snapshot(
                asset_doc=asset_doc, r=r, trigger_type="manual", now_dt=now_dt, session=session
            )
            open_ms_count = sum(
                1
                for wo in self.work_orders.find(
                    {"asset_id": aid, "work_order_type": "make_safe", "status": {"$ne": "closed"}}, **kw
                )
            )
            self.assets.update_one(
                {"asset_id": aid},
                {
                    "$set": {
                        "latest_risk": latest_risk,
                        "active_standard_order": asset_doc.get("active_standard_order"),
                        "open_make_safe_count": open_ms_count,
                        "updated_at": now_dt,
                    }
                },
                **kw,
            )
            self._append_audit(
                actor=actor,
                action="risk_recalculated",
                target_type="work_order",
                target_id=created_wo["work_order_id"],
                area_id=asset_doc["area_id"],
                reason=clean_reason,
                metadata={
                    "asset_id": aid,
                    "source": source,
                    "kind": eff_kind,
                    "priority": created_wo["priority"],
                    "due_on": _to_iso_date(created_wo["due_date"]),
                    "policy_version": policy_ver,
                },
                timestamp=now_dt,
                session=session,
            )
            return {
                "created": True,
                "updated": False,
                "duplicate_prevented": False,
                "order": self._order_brief(created_wo),
                "risk": r,
                "policy_version": policy_ver,
            }

        return self._run_in_tx(_tx, asset_id=aid)

    def schedule_inspection_from_agent(
        self,
        *,
        asset_id: Any,
        days: Any = None,
        due_date: Any = None,
        reason: Any = "",
        actor: Mapping[str, Any],
        source: str = "ai",
    ) -> dict[str, Any]:
        """Schedules a preventive inspection while enforcing intervals, risk/policy precedence, and duplicate guards."""
        actor_uid, actor_name, actor_role = self._actor_identity(actor)
        if actor_role not in ("employee", "admin", "super_admin"):
            raise service.Refused("You do not have permission for that action.")

        aid = self._resolve_asset_id_for_chat(asset_id)
        clean_reason = str(reason or "").strip()[:600]
        if not clean_reason:
            raise service.Refused("Please fill in: reason.")

        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            asset_doc = self._get_asset_or_raise(aid, session=session)
            if asset_doc.get("status") == "retired":
                raise service.Refused("Cannot schedule an inspection for a retired asset.")
            self._track_snapshot(self.assets, "asset_id", aid, asset_doc)
            self._mark_dirty()

            default_interval, _, _, _ = risk._asset_meta(asset_doc)
            interval_days = int(asset_doc.get("inspection_interval_days") or default_interval or 90)

            if days is not None:
                if isinstance(days, bool):
                    raise service.Refused("days must be a positive integer.")
                try:
                    sched_days = int(days)
                except (TypeError, ValueError) as exc:
                    raise service.Refused("days must be a positive integer.") from exc
                if sched_days < 1 or sched_days > interval_days:
                    raise service.Refused(
                        f"Inspection days must be between 1 and {interval_days} for this asset type."
                    )
                target_due_dt = today_dt + timedelta(days=sched_days)
            elif due_date is not None:
                raw_date = str(due_date).strip()
                try:
                    parsed_d = date.fromisoformat(raw_date)
                except ValueError as exc:
                    raise service.Refused("due_date must be a valid YYYY-MM-DD date.") from exc
                sched_days = (parsed_d - today_dt.date()).days
                if sched_days < 1 or sched_days > interval_days:
                    raise service.Refused(
                        f"Inspection due_date must be between 1 and {interval_days} days from today."
                    )
                target_due_dt = datetime(parsed_d.year, parsed_d.month, parsed_d.day, tzinfo=timezone.utc)
            else:
                raise service.Refused("Please provide inspection days or due_date.")

            failures, open_complaints, std_order, make_safe_orders = self._load_asset_context(aid, session=session)
            cond_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
            from .policy import RiskPolicyRepo

            threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version(
                session=session
            )
            r = risk.score(
                asset_doc,
                failures,
                open_complaints,
                today=today_dt.date(),
                condition_scale=cond_scale,
                complaint_criticality_threshold=threshold,
                policy_version=policy_ver,
            )
            det_plan = risk.plan(
                asset_doc,
                r,
                open_complaints,
                today=today_dt.date(),
                has_open_standard_order=bool(std_order),
                condition_scale=cond_scale,
            )

            # Reject contradictory schedules against higher-priority orders or active risk/policy requirements
            if std_order is not None:
                if std_order.get("status") == "review":
                    raise service.Refused("Asset has a work order awaiting verification; cannot schedule routine inspection.")
                if std_order.get("work_order_type") in ("repair", "replacement_assessment", "complaint_check"):
                    raise service.Refused(
                        "Asset already has an active higher-priority work order; cannot downgrade to preventive inspection."
                    )
            if make_safe_orders:
                raise service.Refused("Asset has an active Make-Safe safety task; resolve hazard before routine inspection scheduling.")
            if r.get("recurring") or r["band"] in ("High", "Critical"):
                raise service.Refused(
                    "Asset risk or recurring-failure status requires corrective/detailed maintenance rather than routine preventive scheduling."
                )
            if det_plan is not None and det_plan[0] != risk.KINDS[0]:
                raise service.Refused(
                    f"Active risk/complaint policy requires '{det_plan[0]}' rather than a routine preventive inspection."
                )

            # Overdue asset cannot postpone beyond deterministic inspection window (7 days)
            existing_next_date = risk._to_utc_date(asset_doc.get("next_inspection_due"))
            det_due = risk.due_date(asset_doc)
            is_overdue = (existing_next_date is not None and existing_next_date < today_dt.date()) or (
                det_due is not None and det_due < today_dt.date()
            )
            if is_overdue and sched_days > 7:
                raise service.Refused(
                    "Overdue inspections must be scheduled within 7 days and cannot be postponed."
                )

            # Duplicate equivalent schedule check
            if std_order is not None and std_order.get("work_order_type") == "preventive_maintenance":
                cur_due_date = risk._to_utc_date(std_order.get("due_date"))
                cur_due_iso = cur_due_date.isoformat() if cur_due_date else _to_iso_date(std_order.get("due_date"))
                target_due_iso = target_due_dt.date().isoformat()
                if cur_due_iso == target_due_iso:
                    return {
                        "created": False,
                        "updated": False,
                        "duplicate_prevented": True,
                        "asset_id": aid,
                        "due_on": target_due_iso,
                        "order": self._order_brief(std_order),
                        "policy_version": policy_ver,
                    }
                if cur_due_date is not None and target_due_dt.date() > cur_due_date:
                    raise service.Refused(
                        f"Cannot postpone existing preventive inspection due on {cur_due_iso}."
                    )

            # Never postpone an earlier existing inspection date regardless of open work order presence
            if existing_next_date is not None and today_dt.date() <= existing_next_date < target_due_dt.date():
                raise service.Refused(
                    f"Cannot postpone earlier inspection due on {existing_next_date.isoformat()}."
                )

            due_iso = _to_iso_date(target_due_dt)
            if std_order is None:
                wo_seq = self.counters.next_seq("WO")
                wo_id = f"WO-{wo_seq:05d}"
                wo_doc = {
                    "work_order_id": wo_id,
                    "legacy_order_id": wo_seq,
                    "asset_id": aid,
                    "area_id": asset_doc["area_id"],
                    "work_order_type": "preventive_maintenance",
                    "legacy_kind": risk.KINDS[0],
                    "is_active_standard_order": True,
                    "source": "ai_agent" if source == "ai" else "scheduler",
                    "legacy_source": source,
                    "source_complaint_ids": [],
                    "priority": r["band"],
                    "risk_score_at_creation": int(r["score"]),
                    "risk_band_at_creation": r["band"],
                    "reason": clean_reason,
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
                    "verification": {"supervisor_approval_required": bool(r["band"] in ("High", "Critical"))},
                    "rejection_history": [],
                    "requested_by_actor_id": actor_uid,
                    "requested_by_role": actor_role,
                    "created_at": now_dt,
                    "due_date": target_due_dt,
                    "resolved_at": None,
                }
                self.work_orders.insert_one(wo_doc, **kw)
                self._track_insert(self.work_orders, {"work_order_id": wo_id})
                created_flag, updated_flag = True, False
            else:
                self._track_snapshot(self.work_orders, "work_order_id", std_order["work_order_id"], std_order)
                self.work_orders.update_one(
                    {"work_order_id": std_order["work_order_id"]},
                    {
                        "$set": {
                            "due_date": target_due_dt,
                            "reason": clean_reason,
                            "priority": self._max_priority(std_order.get("priority"), r["band"]),
                            "legacy_source": source,
                            "updated_by_actor_id": actor_uid,
                            "updated_by_role": actor_role,
                            "updated_at": now_dt,
                        }
                    },
                    **kw,
                )
                wo_doc = self.work_orders.find_one({"work_order_id": std_order["work_order_id"]}, **kw) or std_order
                created_flag, updated_flag = False, True

            latest_risk = self._record_risk_snapshot(
                asset_doc=asset_doc, r=r, trigger_type="scheduled", now_dt=now_dt, session=session
            )
            active_summary = {
                "work_order_id": wo_doc["work_order_id"],
                "legacy_order_id": wo_doc.get("legacy_order_id"),
                "work_order_type": "preventive_maintenance",
                "status": wo_doc["status"],
                "due_date": target_due_dt,
                "escalated": bool(wo_doc.get("escalated")),
            }
            self.assets.update_one(
                {"asset_id": aid},
                {
                    "$set": {
                        "next_inspection_due": target_due_dt,
                        "inspection_interval_days": interval_days,
                        "active_standard_order": active_summary,
                        "latest_risk": latest_risk,
                        "updated_at": now_dt,
                    }
                },
                **kw,
            )
            self._append_event(
                asset_doc=asset_doc,
                event_type="inspection",
                legacy_kind="inspection",
                event_ref=wo_doc["work_order_id"],
                actor_id=actor_uid,
                actor_name=actor_name,
                timestamp=now_dt,
                summary=f"Preventive inspection scheduled for {due_iso}: {clean_reason}",
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="inspection_logged",
                target_type="work_order",
                target_id=wo_doc["work_order_id"],
                area_id=asset_doc["area_id"],
                reason=clean_reason,
                metadata={
                    "asset_id": aid,
                    "schedule_action": "scheduled",
                    "due_on": due_iso,
                    "interval_days": interval_days,
                    "source": source,
                    "policy_version": policy_ver,
                },
                timestamp=now_dt,
                session=session,
            )
            self._append_agent_log(
                f"{format_order_label(wo_doc.get('legacy_order_id'), wo_doc['work_order_id'])}: inspection scheduled for {aid} on {due_iso} ({source}).",
                context={"asset_id": aid, "work_order_id": wo_doc["work_order_id"], "actor_id": actor_uid},
                at=now_dt,
                session=session,
            )
            return {
                "created": created_flag,
                "updated": updated_flag,
                "duplicate_prevented": False,
                "asset_id": aid,
                "due_on": due_iso,
                "order": self._order_brief(wo_doc),
                "policy_version": policy_ver,
            }

        return self._run_in_tx(_tx, asset_id=aid)

    def escalate_from_agent(
        self,
        *,
        asset_id: Any = None,
        order_id: Any = None,
        reason: Any = "",
        actor: Mapping[str, Any],
        source: str = "ai",
    ) -> dict[str, Any]:
        """Evidence-based escalation of an active work order without lowering severity or bypassing review."""
        actor_uid, actor_name, actor_role = self._actor_identity(actor)
        if actor_role not in ("employee", "admin", "super_admin"):
            raise service.Refused("You do not have permission for that action.")

        clean_reason = str(reason or "").strip()[:500]
        if not clean_reason:
            raise service.Refused("Please fill in: reason.")
        if not asset_id and not order_id:
            raise service.Refused("Specify an asset_id or order_id to escalate.")

        resolved_aid = self._resolve_asset_id_for_chat(asset_id) if asset_id else None

        def _tx(session: Any) -> dict[str, Any]:
            kw = self._skw(session)
            now_dt = _utc_now()
            today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)

            wo_doc: dict[str, Any] | None = None
            if order_id is not None:
                wo_doc = self.work_order_repo.get_by_legacy_or_business_id(order_id, session=session)
                if wo_doc.get("status") == "closed":
                    raise service.Refused("Cannot escalate a closed work order.")
                if resolved_aid and wo_doc.get("asset_id") != resolved_aid:
                    raise service.Refused("Work order does not belong to the specified asset.")
                aid = wo_doc["asset_id"]
            else:
                aid = resolved_aid
                open_orders = list(self.work_orders.find({"asset_id": aid, "status": {"$ne": "closed"}}, **kw))
                wo_doc = next((w for w in open_orders if w.get("is_active_standard_order")), None) or (
                    open_orders[0] if open_orders else None
                )
                if wo_doc is None:
                    raise service.Refused("Create a work order first.")

            asset_doc = self._get_asset_or_raise(aid, session=session)
            if asset_doc.get("status") == "retired":
                raise service.Refused("Cannot escalate work on a retired asset.")

            failures, open_complaints, _, _ = self._load_asset_context(aid, session=session)
            cond_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
            from .policy import RiskPolicyRepo

            threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version(
                session=session
            )
            r = risk.score(
                asset_doc,
                failures,
                open_complaints,
                today=today_dt.date(),
                condition_scale=cond_scale,
                complaint_criticality_threshold=threshold,
                policy_version=policy_ver,
            )

            cond_canonical = risk.convert_condition_rating(
                int(asset_doc.get("condition_rating") or 1),
                from_scale=cond_scale,
                to_scale=risk.CONDITION_SCALE_CANONICAL,
            )
            has_open_failure = any(f.get("failure_status") != "resolved" for f in failures)
            has_hazard = bool(r.get("safety_hazard") or wo_doc.get("safety_hazard"))
            is_overdue = bool(wo_doc.get("due_date") and wo_doc["due_date"] < today_dt)
            has_evidence = bool(
                r["band"] in ("High", "Critical")
                or r["score"] >= 50
                or r.get("recurring")
                or has_hazard
                or has_open_failure
                or len(open_complaints) > 0
                or cond_canonical >= 4
                or is_overdue
            )
            if not has_evidence:
                raise service.Refused(
                    "Escalation requires supporting risk, safety hazard, overdue order, complaint, or failure evidence."
                )

            target_priority = (
                "Critical" if (has_hazard or r["band"] == "Critical" or r.get("recurring")) else "High"
            )
            new_priority = self._max_priority(wo_doc.get("priority"), target_priority)

            if (
                bool(wo_doc.get("escalated"))
                and wo_doc.get("priority") == new_priority
                and str(wo_doc.get("escalation_reason") or "").strip() == clean_reason
            ):
                return {
                    "escalated": True,
                    "already_escalated": True,
                    "order_id": wo_doc.get("legacy_order_id") or wo_doc["work_order_id"],
                    "work_order_id": wo_doc["work_order_id"],
                    "asset_id": aid,
                    "priority": new_priority,
                }

            self._track_snapshot(self.work_orders, "work_order_id", wo_doc["work_order_id"], wo_doc)
            self._track_snapshot(self.assets, "asset_id", aid, asset_doc)
            self._mark_dirty()

            prev_priority = wo_doc.get("priority")
            self.work_orders.update_one(
                {"work_order_id": wo_doc["work_order_id"]},
                {
                    "$set": {
                        "escalated": True,
                        "priority": new_priority,
                        "escalation_reason": clean_reason,
                        "escalated_by_actor_id": actor_uid,
                        "escalated_by_role": actor_role,
                        "escalation_source": "ai_agent" if source == "ai" else "staff",
                        "escalated_at": now_dt,
                        "verification.supervisor_approval_required": True,
                    }
                },
                **kw,
            )
            if wo_doc.get("is_active_standard_order"):
                cur_std = asset_doc.get("active_standard_order")
                if isinstance(cur_std, dict) and cur_std.get("work_order_id") == wo_doc["work_order_id"]:
                    self.assets.update_one(
                        {"asset_id": aid},
                        {"$set": {"active_standard_order.escalated": True, "updated_at": now_dt}},
                        **kw,
                    )

            wo_label = f"WO-{wo_doc['legacy_order_id']}" if wo_doc.get("legacy_order_id") else wo_doc["work_order_id"]
            self._append_event(
                asset_doc=asset_doc,
                event_type="escalation",
                legacy_kind="note",
                event_ref=wo_doc["work_order_id"],
                actor_id=actor_uid,
                actor_name=actor_name,
                timestamp=now_dt,
                summary=f"{wo_label} escalated ({new_priority}): {clean_reason}",
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="task_escalated",
                target_type="work_order",
                target_id=wo_doc["work_order_id"],
                area_id=asset_doc["area_id"],
                reason=clean_reason,
                metadata={
                    "asset_id": aid,
                    "previous_priority": prev_priority,
                    "new_priority": new_priority,
                    "source": source,
                    "policy_version": policy_ver,
                },
                timestamp=now_dt,
                session=session,
            )
            self._append_agent_log(
                f"ESCALATED {wo_label} ({aid}, {new_priority}): {clean_reason[:300]}",
                context={"asset_id": aid, "work_order_id": wo_doc["work_order_id"], "actor_id": actor_uid},
                at=now_dt,
                session=session,
            )
            return {
                "escalated": True,
                "already_escalated": False,
                "order_id": wo_doc.get("legacy_order_id") or wo_doc["work_order_id"],
                "work_order_id": wo_doc["work_order_id"],
                "asset_id": aid,
                "priority": new_priority,
            }

        return self._run_in_tx(_tx, asset_id=resolved_aid)

    def dispatch_queued_orders(self, *, actor: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        """Dispatches queued work orders inside a transaction using skills and atomic capacity slots."""
        now_dt = _utc_now()

        def _tx(session: Any) -> list[dict[str, Any]]:
            return self._dispatch_queued_orders(now_dt=now_dt, session=session)

        return [self._order_brief(o) for o in self._run_in_tx(_tx)]

    def run_deterministic_planning_cycle(
        self,
        *,
        actor: Mapping[str, Any],
        source: str = "rules",
    ) -> dict[str, Any]:
        """Evaluates active assets deterministically, raises/updates work orders, and dispatches within team capacity."""
        actor_uid, _, actor_role = self._actor_identity(actor)
        if actor_role not in ("admin", "super_admin"):
            raise service.Refused("You do not have permission for that action.")

        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()
        assets_list = list(self.assets.find({"status": {"$ne": "retired"}}).sort("asset_id", 1))

        created_orders: list[dict[str, Any]] = []
        updated_orders: list[dict[str, Any]] = []
        recurring_high_risk_assets: list[dict[str, Any]] = []
        overdue_inspections: list[dict[str, Any]] = []
        maintenance_candidates: list[dict[str, Any]] = []

        for a_item in assets_list:
            aid = a_item["asset_id"]

            def _asset_tx(session: Any) -> None:
                kw = self._skw(session)
                asset_doc = self.assets.find_one({"asset_id": aid}, **kw)
                if not asset_doc or asset_doc.get("status") == "retired":
                    return
                self._track_snapshot(self.assets, "asset_id", aid, asset_doc)
                self._mark_dirty()

                failures, open_complaints, std_order, make_safe_orders = self._load_asset_context(aid, session=session)
                cond_scale = asset_doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
                r = risk.score(
                    asset_doc,
                    failures,
                    open_complaints,
                    today=today_dt.date(),
                    condition_scale=cond_scale,
                    complaint_criticality_threshold=threshold,
                    policy_version=policy_ver,
                )
                latest_risk = self._record_risk_snapshot(
                    asset_doc=asset_doc, r=r, trigger_type="scheduled", now_dt=now_dt, session=session
                )
                asset_doc["latest_risk"] = latest_risk

                det_due = risk.due_date(asset_doc)
                if det_due is not None and det_due < today_dt.date():
                    overdue_inspections.append({
                        "asset_id": aid,
                        "name": asset_doc.get("asset_name"),
                        "due_on": det_due.isoformat(),
                    })
                if r.get("recurring") or r["band"] in ("High", "Critical"):
                    recurring_high_risk_assets.append({
                        "asset_id": aid,
                        "name": asset_doc.get("asset_name"),
                        "score": r["score"],
                        "band": r["band"],
                        "recurring": bool(r.get("recurring")),
                    })

                plan_tuple = risk.plan(
                    asset_doc,
                    r,
                    open_complaints,
                    today=today_dt.date(),
                    has_open_standard_order=bool(std_order),
                    condition_scale=cond_scale,
                )
                if plan_tuple is not None:
                    kind, days, reason_txt = plan_tuple
                    maintenance_candidates.append({
                        "asset_id": aid,
                        "recommended_kind": kind,
                        "due_days": days,
                        "reason": reason_txt,
                    })
                    is_ms = kind == risk.MAKE_SAFE_KIND
                    before_existing = (
                        next((wo for wo in make_safe_orders if wo.get("status") != "closed"), None)
                        if is_ms
                        else std_order
                    )
                    if before_existing is not None:
                        self._track_snapshot(self.work_orders, "work_order_id", before_existing["work_order_id"], before_existing)
                    wo_res = self._upsert_internal_order(
                        asset_doc=asset_doc,
                        r=r,
                        open_complaints=open_complaints,
                        std_order=std_order,
                        make_safe_orders=make_safe_orders,
                        plan_tuple=plan_tuple,
                        now_dt=now_dt,
                        today_dt=today_dt,
                        legacy_source=source,
                        session=session,
                    )
                    if before_existing is None:
                        created_orders.append(self._order_brief(wo_res))
                    elif (
                        wo_res.get("legacy_kind") != before_existing.get("legacy_kind")
                        or wo_res.get("priority") != before_existing.get("priority")
                        or _to_iso_date(wo_res.get("due_date")) != _to_iso_date(before_existing.get("due_date"))
                        or wo_res.get("reason") != before_existing.get("reason")
                    ):
                        updated_orders.append(self._order_brief(wo_res))

                open_ms_count = sum(
                    1
                    for wo in self.work_orders.find(
                        {"asset_id": aid, "work_order_type": "make_safe", "status": {"$ne": "closed"}}, **kw
                    )
                )
                self.assets.update_one(
                    {"asset_id": aid},
                    {
                        "$set": {
                            "latest_risk": latest_risk,
                            "active_standard_order": asset_doc.get("active_standard_order"),
                            "open_make_safe_count": open_ms_count,
                            "updated_at": now_dt,
                        }
                    },
                    **kw,
                )

            self._run_in_tx(_asset_tx, asset_id=aid)

        dispatched = self.dispatch_queued_orders(actor=actor)

        def _log_tx(session: Any) -> None:
            self._append_agent_log(
                f"Planning cycle ({source} by {actor_uid}): {len(created_orders)} created, "
                f"{len(updated_orders)} updated, {len(dispatched)} dispatched.",
                context={
                    "actor_id": actor_uid,
                    "source": source,
                    "created": len(created_orders),
                    "updated": len(updated_orders),
                    "dispatched": len(dispatched),
                    "policy_version": policy_ver,
                },
                at=now_dt,
                session=session,
            )
            self._append_audit(
                actor=actor,
                action="risk_recalculated",
                target_type="system",
                target_id="planning_cycle",
                area_id=None,
                reason=f"Manual planning cycle ({source}): {len(created_orders)} created, {len(dispatched)} dispatched.",
                metadata={
                    "created": len(created_orders),
                    "updated": len(updated_orders),
                    "dispatched": len(dispatched),
                    "policy_version": policy_ver,
                },
                timestamp=now_dt,
                session=session,
            )

        self._run_in_tx(_log_tx)
        return {
            "summary": (
                f"Rule check raised {len(created_orders)} new work orders, "
                f"updated {len(updated_orders)}, and dispatched {len(dispatched)}."
            ),
            "created": len(created_orders),
            "updated": len(updated_orders),
            "dispatched": len(dispatched),
            "created_orders": created_orders,
            "updated_orders": updated_orders,
            "dispatched_orders": dispatched,
            "recurring_high_risk_assets": recurring_high_risk_assets,
            "overdue_inspections": overdue_inspections,
            "recommendations": maintenance_candidates,
            "policy_version": policy_ver,
            "complaint_criticality_threshold": threshold,
        }

    _CHAT_ROLE_PERMISSIONS = {
        "public": frozenset({"list_ward_assets", "submit_complaint", "list_complaints"}),
        "citizen": frozenset({"list_ward_assets", "submit_complaint", "list_complaints"}),
        "technician": frozenset({"list_ward_assets", "submit_complaint", "list_complaints", "list_my_work_orders", "complete_work_order"}),
        "employee": frozenset({
            "list_ward_assets", "submit_complaint", "list_complaints",
            "get_asset_history", "record_inspection", "report_failure",
            "verify_work_order", "create_or_update_work_order", "schedule_inspection", "escalate", "record_triage",
        }),
        "admin": frozenset({
            "list_ward_assets", "submit_complaint", "list_complaints",
            "get_asset_history", "record_inspection", "report_failure",
            "verify_work_order", "create_or_update_work_order", "schedule_inspection", "escalate", "record_triage",
            "assign_team", "register_asset", "run_planning_cycle",
        }),
        "super_admin": frozenset({
            "list_ward_assets", "submit_complaint", "list_complaints",
            "get_asset_history", "record_inspection", "report_failure",
            "verify_work_order", "create_or_update_work_order", "schedule_inspection", "escalate", "record_triage",
            "assign_team", "register_asset", "run_planning_cycle",
        }),
    }
    _KNOWN_CHAT_TOOLS = _CHAT_ROLE_PERMISSIONS["admin"] | _CHAT_ROLE_PERMISSIONS["technician"]
    _SUPPORTED_STRUCTURED_ACTIONS = frozenset({
        "list_ward_assets",
        "list_complaints",
        "get_asset_history",
        "submit_complaint",
        "record_inspection",
        "report_failure",
        "list_my_work_orders",
        "complete_work_order",
        "verify_work_order",
        "assign_team",
        "create_or_update_work_order",
        "schedule_inspection",
        "escalate",
        "run_planning_cycle",
    })
    _FORBIDDEN_SPOOF_KEYS = frozenset({
        "role",
        "user_id",
        "technician_id",
        "assignee_id",
        "supervisor_id",
        "permissions",
        "status",
        "citizen_id",
        "submitted_by",
        "verified_by",
        "actor_id",
    })

    @staticmethod
    def _reject_spoofed_args(
        args: Mapping[str, Any], *, allow_team: bool = False, allow_approved: bool = False
    ) -> None:
        forbidden = set(MongoWorkflowService._FORBIDDEN_SPOOF_KEYS)
        if not allow_team:
            forbidden.add("team")
        if not allow_approved:
            forbidden.update({"approved", "verification", "verified", "approval"})
        bad = sorted(k for k in args if k in forbidden)
        if bad:
            raise service.Refused("Unexpected identity or status argument.")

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
                f"Chat action '{tool_name}' is not yet migrated to MongoDB (deferred to Phase 3B-4)."
            )

        self._reject_spoofed_args(
            args,
            allow_team=(tool_name == "assign_team"),
            allow_approved=(tool_name == "verify_work_order"),
        )

        if tool_name in ("list_ward_assets", "list_complaints", "get_asset_history"):
            from .agent_mongo import MongoAgentCoordinator

            return MongoAgentCoordinator(
                self.db,
                self.counters,
                tx_factory=self.tx_factory,
                workflow_service=self,
            ).execute_read_only_tool(tool=tool_name, args=args, actor=actor)

        if tool_name == "list_my_work_orders":
            orders = self.list_orders(actor=actor, include_closed=True)
            slim = [
                {
                    "id": o["id"],
                    "asset_id": o["asset_id"],
                    "asset_name": o["asset_name"],
                    "kind": o["kind"],
                    "status": o["status"],
                    "due_on": o["due_on"],
                    "escalated": o["escalated"],
                    "reason": o["reason"],
                }
                for o in orders
            ]
            return {
                "reply": f"You have {len(slim)} work orders for your team.",
                "actions": [],
                "result": slim,
            }

        if tool_name == "complete_work_order":
            oid = _parse_chat_order_id(args.get("order_id"))
            note_val = str(args.get("note") or "").strip()[:500]
            if not note_val:
                raise service.Refused("Please provide a short note describing the work done.")
            self.submit_work_order(order_id=oid, note=note_val, photo_upload=photo_upload, actor=actor)
            wo_label = format_order_label(oid if isinstance(oid, int) else None, oid)
            action_msg = f"Submitted {wo_label} for verification"
            return {
                "reply": action_msg,
                "actions": [action_msg],
                "result": {"order_id": oid, "status": "review"},
            }

        if tool_name == "verify_work_order":
            oid = _parse_chat_order_id(args.get("order_id"))
            approved_bool = parse_strict_bool(args.get("approved"), "approved")
            replaced_bool = parse_strict_bool(args.get("replaced"), "replaced", default=False)
            comment_val = str(args.get("comment") or "").strip()[:500]
            self.verify_work_order(
                order_id=oid,
                approved=approved_bool,
                replaced=replaced_bool,
                comment=comment_val,
                actor=actor,
            )
            wo_label = format_order_label(oid if isinstance(oid, int) else None, oid)
            action_msg = f"{'Approved & closed' if approved_bool else 'Sent back'} {wo_label}"
            return {
                "reply": action_msg,
                "actions": [action_msg],
                "result": {"order_id": oid, "approved": approved_bool},
            }

        if tool_name == "assign_team":
            oid = _parse_chat_order_id(args.get("order_id"))
            team_name = str(args.get("team") or "").strip()
            res = self.assign_work_order(order_id=oid, team=team_name, actor=actor)
            wo_label = format_order_label(oid if isinstance(oid, int) else None, res["work_order_id"])
            action_msg = f"Assigned {wo_label} to {res['team']}"
            return {
                "reply": action_msg,
                "actions": [action_msg],
                "result": "assigned",
            }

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

        if tool_name == "create_or_update_work_order":
            res = self.upsert_work_order_from_agent(
                asset_id=args.get("asset_id"),
                kind=args.get("kind"),
                days=args.get("days"),
                reason=args.get("reason"),
                actor=actor,
                source="ai",
            )
            self.dispatch_queued_orders(actor=actor)
            fresh = self.work_order_repo.get_by_legacy_or_business_id(res["order"]["work_order_id"])
            res["order"] = self._order_brief(fresh)
            action_msg = (
                f"Checked {format_order_label(None, res['order']['id'])} on {res['order']['asset_id']} (duplicate prevented)"
                if res.get("duplicate_prevented")
                else f"Saved {format_order_label(None, res['order']['id'])} ({res['order']['kind']}) on {res['order']['asset_id']}"
            )
            return {"reply": action_msg, "actions": [action_msg], "result": res}

        if tool_name == "schedule_inspection":
            res = self.schedule_inspection_from_agent(
                asset_id=args.get("asset_id"),
                days=args.get("days"),
                due_date=args.get("due_date") or args.get("inspection_date"),
                reason=args.get("reason"),
                actor=actor,
                source="ai",
            )
            self.dispatch_queued_orders(actor=actor)
            fresh = self.work_order_repo.get_by_legacy_or_business_id(res["order"]["work_order_id"])
            res["order"] = self._order_brief(fresh)
            action_msg = (
                f"Inspection on {res['asset_id']} already scheduled for {res['due_on']}"
                if res.get("duplicate_prevented")
                else f"Scheduled inspection on {res['asset_id']} for {res['due_on']}"
            )
            return {"reply": action_msg, "actions": [action_msg], "result": res}

        if tool_name == "escalate":
            res = self.escalate_from_agent(
                asset_id=args.get("asset_id"),
                order_id=args.get("order_id"),
                reason=args.get("reason"),
                actor=actor,
                source="ai",
            )
            action_msg = (
                f"Escalated {format_order_label(None, res['order_id'])} ({res['asset_id']}, {res['priority']})"
            )
            return {"reply": action_msg, "actions": [action_msg], "result": res}

        if tool_name == "run_planning_cycle":
            res = self.run_deterministic_planning_cycle(actor=actor, source="rules")
            action_msg = f"Ran ward cycle ({res['created']} new orders)"
            return {"reply": res["summary"], "actions": [action_msg], "result": res}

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
