"""MongoDB repositories for Phase 3B-1: counters, users/auth, areas, and assets.

All queries and writes operate against the existing MongoDB schema without altering validators
or indexes. Boundary DTO mappers convert canonical MongoDB conventions (role='citizen',
condition_rating 1=best..5=worst, GeoJSON [lng, lat]) to the existing WardSense API contract.
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any, Callable, Mapping

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError
import secrets
import string
from werkzeug.security import check_password_hash, generate_password_hash

from . import risk, service

_ALLOWED_API_ROLES = frozenset({"public", "employee", "technician", "admin", "super_admin"})
_ALLOWED_ASSET_STATUSES = frozenset({"active", "under_maintenance", "inactive", "retired"})
_LEGACY_TO_CANONICAL_ROLE = {
    "public": "citizen",
    "citizen": "citizen",
    "employee": "employee",
    "technician": "technician",
    "admin": "admin",
    "super_admin": "super_admin",
}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email_value(raw: Any) -> str:
    email = str(raw or "").strip().lower()
    if not email or len(email) > 120 or not _EMAIL_RE.match(email):
        raise service.Refused("Enter a valid email address.")
    return email


def validate_phone_value(raw: Any) -> str:
    text = str(raw or "").strip()
    digits = re.sub(r"\D", "", text)
    if not 7 <= len(digits) <= 15 or len(text) > 25:
        raise service.Refused("Enter a valid phone number.")
    return text


def validate_password_strength(password: Any) -> str:
    pw = str(password or "")
    if len(pw) < 8 or not any(ch.isalpha() for ch in pw) or not any(ch.isdigit() for ch in pw):
        raise service.Refused("Password must be at least 8 characters and include both a letter and a number.")
    return pw


def generate_temp_password(length: int = 12) -> str:
    length = max(10, int(length))
    chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
    ]
    pool = string.ascii_letters + string.digits
    chars.extend(secrets.choice(pool) for _ in range(length - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _to_iso_date(val: Any) -> str | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val)[:10]


def _validate_coordinates(lng: Any, lat: Any) -> dict[str, Any]:
    if isinstance(lng, bool) or isinstance(lat, bool):
        raise service.Refused("Coordinates must be numeric.")
    try:
        lng_f = float(lng)
        lat_f = float(lat)
    except (TypeError, ValueError) as exc:
        raise service.Refused("Coordinates must be numeric.") from exc
    if not (math.isfinite(lng_f) and math.isfinite(lat_f)):
        raise service.Refused("Coordinates must be finite numbers.")
    if not (-180.0 <= lng_f <= 180.0 and -90.0 <= lat_f <= 90.0):
        raise service.Refused("Coordinates are out of geographic range.")
    if lng_f == 0.0 and lat_f == 0.0:
        raise service.Refused("Valid non-zero GPS coordinates are required.")
    return {"type": "Point", "coordinates": [lng_f, lat_f]}


def _normalize_skill_token(skill: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(skill or "").strip().lower()).strip("_")


_SKILL_SYNONYMS: dict[str, frozenset[str]] = {
    "electrical": frozenset({"electrical", "lighting", "electronics", "cctv"}),
    "roads": frozenset({"roads", "civil"}),
    "drainage": frozenset({"drainage", "pumps"}),
    "water": frozenset({"water", "pumps", "mechanical"}),
}


def skill_matches_required(candidate_skill: str, required_skill: str) -> bool:
    """Matches exact skill or Visakhapatnam technician specialty synonyms without loosening cross-trade safety."""
    cand = _normalize_skill_token(candidate_skill)
    req = _normalize_skill_token(required_skill)
    if not cand or not req:
        return False
    if cand == req:
        return True
    return cand in _SKILL_SYNONYMS.get(req, frozenset())


def resolve_legacy_or_skill_teams(db: Any, *, session: Any = None) -> list[dict[str, Any]]:
    """Returns configured legacy_teams or synthesizes canonical skill teams from Visakhapatnam technicians and risk.TYPES."""
    kw = {"session": session} if session is not None else {}
    policy = db["risk_policies"].find_one({"policy_id": "POLICY-DEFAULT"}, {"legacy_teams": 1}, **kw)
    raw_teams = list((policy or {}).get("legacy_teams") or [])
    if not raw_teams:
        area = db["areas"].find_one({"active": True}, {"legacy_teams": 1}, **kw)
        raw_teams = list((area or {}).get("legacy_teams") or [])
    if raw_teams:
        catalog: list[dict[str, Any]] = []
        for t in raw_teams:
            name = t.get("legacy_team_name")
            if name:
                skill_raw = str(t.get("skill") or "")
                can_skill = str(t.get("canonical_skill") or _normalize_skill_token(skill_raw))
                catalog.append(
                    {
                        "name": name,
                        "skill": skill_raw,
                        "canonical_skill": can_skill,
                        "capacity": int(t.get("capacity", 3)),
                        "source": "legacy",
                    }
                )
        catalog.sort(key=lambda item: item["name"])
        return catalog

    # Visakhapatnam dataset fallback: synthesize deterministic teams from asset risk skills + technician skills
    skill_displays: dict[str, str] = {}
    for meta in risk.TYPES.values():
        sk_label = str(meta[2])
        skill_displays[_normalize_skill_token(sk_label)] = sk_label

    cap_by_skill: dict[str, int] = {}
    tech_cursor = db["users"].find(
        {"role": "technician"},
        {"_id": 0, "skills": 1, "status": 1, "workload_capacity": 1},
        **kw,
    )
    for u in tech_cursor:
        is_active = str(u.get("status") or "").strip().lower() == "active"
        cap_val = max(1, int(u.get("workload_capacity") or 3))
        for raw_sk in u.get("skills") or []:
            tok = _normalize_skill_token(raw_sk)
            if not tok:
                continue
            skill_displays.setdefault(tok, tok.replace("_", " ").title())
            if is_active:
                cap_by_skill[tok] = cap_by_skill.get(tok, 0) + cap_val

    out: list[dict[str, Any]] = []
    for tok, disp in sorted(skill_displays.items(), key=lambda kv: kv[1]):
        out.append(
            {
                "name": f"{disp} Team",
                "skill": disp,
                "canonical_skill": tok,
                "capacity": max(3, cap_by_skill.get(tok, 5)),
                "source": "skills",
            }
        )
    return out


def format_tech_team_label(doc: Mapping[str, Any]) -> str | None:
    """Formats a technician team display label from legacy_team_name or canonical skills."""
    legacy = doc.get("legacy_team_name")
    if legacy:
        return str(legacy)
    skills = [str(s).strip() for s in (doc.get("skills") or []) if str(s).strip()]
    if skills and str(doc.get("role") or "").strip().lower() == "technician":
        first = _normalize_skill_token(skills[0]).replace("_", " ").title()
        return f"{first} Team" if first else None
    return None


def _api_role_from_doc(doc: Mapping[str, Any]) -> str:
    """Maps canonical stored MongoDB role back to existing frontend/API contract."""
    stored = str(doc.get("role") or "").strip().lower()
    if stored == "citizen":
        return "public"
    return stored


def _display_asset_type(canonical_type: str) -> str:
    key = str(canonical_type or "").strip().lower()
    if key in risk._ASSET_TYPE_ALIASES:
        return risk._ASSET_TYPE_ALIASES[key][0]
    return canonical_type


def _canonical_asset_type(raw_type: str) -> tuple[str, str]:
    key = str(raw_type or "").strip().lower()
    if key not in risk._ASSET_TYPE_ALIASES:
        raise service.Refused("Choose an asset type.")
    return risk._ASSET_TYPE_ALIASES[key]


def _user_dto(doc: Mapping[str, Any], *, include_admin_fields: bool = False) -> dict[str, Any]:
    dto = {
        "id": doc.get("legacy_user_id") if doc.get("legacy_user_id") is not None else doc["user_id"],
        "user_id": doc["user_id"],
        "username": doc["username"],
        "name": doc["full_name"],
        "email": doc.get("email"),
        "phone": doc.get("phone"),
        "role": _api_role_from_doc(doc),
        "team": format_tech_team_label(doc),
        "is_active": doc.get("status", "active") == "active",
        "must_change_password": bool(doc.get("must_change_password", False)),
    }
    if include_admin_fields:
        dto["status"] = doc.get("status", "active")
        dto["assigned_area_ids"] = list(doc.get("assigned_area_ids") or [])
        dto["skills"] = list(doc.get("skills") or [])
    return dto


def _area_dto(doc: Mapping[str, Any]) -> dict[str, Any]:
    coords = ((doc.get("center") or {}).get("coordinates") or [None, None])
    return {
        "area_id": doc["area_id"],
        "ward_code": doc["ward_code"],
        "name": doc["name"],
        "lng": coords[0],
        "lat": coords[1],
        "dispatch_radius_meters": int(doc.get("dispatch_radius_meters", 5000)),
        "supervisor_ids": list(doc.get("supervisor_ids") or []),
        "technician_ids": list(doc.get("technician_ids") or []),
        "active": bool(doc.get("active", True)),
    }


def _order_dto(doc: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": doc.get("legacy_order_id") if doc.get("legacy_order_id") is not None else doc["work_order_id"],
        "work_order_id": doc["work_order_id"],
        "asset_id": doc["asset_id"],
        "kind": doc.get("legacy_kind") or doc.get("work_order_type"),
        "reason": doc.get("reason", ""),
        "source": doc.get("legacy_source") or doc.get("source"),
        "due_on": _to_iso_date(doc.get("due_date")),
        "status": doc.get("status"),
        "team": doc.get("legacy_team_name"),
        "note": (doc.get("completion_evidence") or {}).get("notes") or (doc.get("verification") or {}).get("comment"),
        "photo": None,
        "ai_check": None,
        "escalated": 1 if doc.get("escalated") else 0,
        "created_on": _to_iso_date(doc.get("created_at")),
        "closed_on": _to_iso_date(doc.get("resolved_at")),
    }


def _factor_to_api(factor: Mapping[str, Any]) -> dict[str, Any]:
    return dict(factor)


class CounterRepo:
    """Atomic sequence allocator backed by MongoDB `counters` ($inc)."""

    def __init__(self, db: Any):
        self.col = db["counters"]

    def next_seq(self, name: str) -> int:
        doc = self.col.find_one_and_update(
            {"_id": name},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc["seq"])

    def next_business_id(self, name: str, width: int = 5) -> tuple[str, int]:
        seq = self.next_seq(name)
        return f"{name}-{seq:0{width}d}", seq


class UserRepo:
    """MongoDB persistence for authentication, session lookup, and user administration."""

    def __init__(self, db: Any, counters: CounterRepo | None = None, *, tx_factory: Callable[[], Any] | None = None):
        self.db = db
        self.users = db["users"]
        self.areas = db["areas"]
        self.policies = db["risk_policies"]
        self.audit = db["audit_logs"]
        self.counters = counters or CounterRepo(db)
        self.tx_factory = tx_factory

    def _find_by_uid(self, uid: Any) -> dict[str, Any] | None:
        if uid is None:
            return None
        if isinstance(uid, int) and not isinstance(uid, bool):
            doc = self.users.find_one({"legacy_user_id": uid})
            if doc is not None:
                return doc
        if isinstance(uid, str):
            text = uid.strip()
            if text.isdigit():
                doc = self.users.find_one({"legacy_user_id": int(text)})
                if doc is not None:
                    return doc
            return self.users.find_one({"user_id": text})
        return None

    def get_active_session_user(self, uid: Any, *, expected_session_version: int | None = None) -> dict[str, Any] | None:
        doc = self._find_by_uid(uid)
        if not doc or doc.get("status") != "active":
            return None
        doc_sv = int(doc.get("session_version") or 0)
        if expected_session_version is not None and int(expected_session_version) != doc_sv:
            return None
        return _user_dto(doc)

    def get_session_version(self, uid: Any) -> int:
        doc = self._find_by_uid(uid)
        if not doc:
            return 0
        return int(doc.get("session_version") or 0)

    def authenticate(self, identifier: str, password: str) -> tuple[dict[str, Any], int] | None:
        normalized = str(identifier or "").strip().lower()
        if not normalized:
            return None
        doc = self.users.find_one({"$or": [{"username": normalized}, {"email": normalized}]})
        if not doc:
            return None
        if doc.get("status") != "active":
            return None
        if not check_password_hash(str(doc.get("password_hash") or ""), str(password or "")):
            return None
        return _user_dto(doc), int(doc.get("session_version") or 0)

    def change_password(
        self,
        uid: Any,
        current_password: str,
        new_password: str,
        *,
        actor: Mapping[str, Any] | None = None,
    ) -> int:
        doc = self._find_by_uid(uid)
        if not doc or doc.get("status") != "active":
            raise service.Refused("Account not found.")
        if not check_password_hash(str(doc.get("password_hash") or ""), str(current_password or "")):
            raise service.Refused("Current password is incorrect.")
        raw_new = validate_password_strength(new_password)
        now_dt = _utc_now()
        new_sv = int(doc.get("session_version") or 0) + 1
        new_hash = generate_password_hash(raw_new)
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": str((actor or {}).get("user_id") or doc["user_id"]),
            "actor_role": str((actor or {}).get("role") or _api_role_from_doc(doc)),
            "action": "config_updated",
            "target_type": "user",
            "target_id": doc["user_id"],
            "area_id": None,
            "reason": f"Password changed by {doc['username']}.",
            "metadata": {"must_change_password": False},
            "timestamp": now_dt,
        }

        def _apply(session: Any = None) -> None:
            kw = {"session": session} if session is not None else {}
            self.users.update_one(
                {"user_id": doc["user_id"]},
                {
                    "$set": {
                        "password_hash": new_hash,
                        "must_change_password": False,
                        "session_version": new_sv,
                        "updated_at": now_dt,
                    }
                },
                **kw,
            )
            self.audit.insert_one(audit_doc, **kw)

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                _apply(session)
        else:
            _apply()
        return new_sv

    def list_users(
        self,
        *,
        q: str | None = None,
        role: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        docs = self.users.find(
            {},
            {
                "_id": 0,
                "user_id": 1,
                "legacy_user_id": 1,
                "username": 1,
                "full_name": 1,
                "email": 1,
                "phone": 1,
                "role": 1,
                "legacy_team_name": 1,
                "skills": 1,
                "status": 1,
                "assigned_area_ids": 1,
                "must_change_password": 1,
            },
        )
        dtos = [_user_dto(doc, include_admin_fields=True) for doc in docs]
        if q:
            needle = str(q).strip().lower()
            dtos = [
                u for u in dtos
                if needle in str(u.get("username") or "").lower()
                or needle in str(u.get("name") or "").lower()
                or needle in str(u.get("email") or "").lower()
                or needle in str(u.get("phone") or "").lower()
            ]
        if role:
            target_role = str(role).strip().lower()
            if target_role == "citizen":
                target_role = "public"
            dtos = [u for u in dtos if u["role"] == target_role]
        if status:
            target_status = str(status).strip().lower()
            dtos = [u for u in dtos if u.get("status") == target_status]
        dtos.sort(key=lambda u: (u["role"], u["username"]))
        return dtos

    def resolve_team(self, team_name: str) -> dict[str, Any] | None:
        target = str(team_name or "").strip()
        if not target:
            return None
        target_low = target.lower()
        target_tok = _normalize_skill_token(target)
        for item in resolve_legacy_or_skill_teams(self.db):
            name_low = item["name"].strip().lower()
            skill_tok = _normalize_skill_token(item["skill"])
            can_tok = _normalize_skill_token(item["canonical_skill"])
            if name_low == target_low or (target_tok and target_tok in (skill_tok, can_tok)):
                return {
                    "name": item["name"],
                    "skill": item["canonical_skill"] or _normalize_skill_token(item["skill"]),
                    "capacity": int(item["capacity"]),
                }
        return None

    def _default_area_ids(self, canonical_role: str) -> list[str]:
        if canonical_role in ("admin", "super_admin"):
            return ["ALL"]
        demo = self.areas.find_one({"area_id": "AREA-WARD-DEMO", "active": True}, {"area_id": 1})
        if demo:
            return [demo["area_id"]]
        first = self.areas.find_one({"active": True}, {"area_id": 1})
        return [first["area_id"]] if first else []

    def _derive_unique_username(self, *, base_hint: str) -> str:
        stem = re.sub(r"[^a-z0-9._-]+", "", str(base_hint or "").split("@", 1)[0].lower())[:24] or "user"
        cand = stem[:30]
        idx = 1
        while self.users.find_one({"username": cand}, {"_id": 1}):
            suffix = f"_{idx}"
            cand = f"{stem[:30 - len(suffix)]}{suffix}"
            idx += 1
        return cand

    def create_user(
        self,
        *,
        username: str | None = None,
        name: str,
        password: str | None = None,
        role: str,
        team: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        must_change_password: bool = False,
        created_by: str | None = "SELF_REGISTER",
        actor_role: str | None = None,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()[:60]
        if not clean_name:
            raise service.Refused("Please fill in: name.")

        norm_email = validate_email_value(email) if (email is not None and str(email).strip()) else None
        norm_phone = validate_phone_value(phone) if (phone is not None and str(phone).strip()) else None

        raw_username = str(username or "").strip().lower()[:30]
        if not raw_username:
            if not norm_email:
                raise service.Refused("Please fill in: username.")
            norm_username = self._derive_unique_username(base_hint=norm_email)
        else:
            norm_username = raw_username

        raw_pw = str(password) if password is not None else ""
        if raw_pw:
            raw_pw = validate_password_strength(raw_pw)
        else:
            raise service.Refused("Password must be at least 8 characters and include both a letter and a number.")

        raw_role = str(role or "").strip().lower()
        if raw_role not in _ALLOWED_API_ROLES:
            raise service.Refused("Choose a role.")
        if self.users.find_one({"username": norm_username}, {"_id": 1}):
            raise service.Refused("That username is taken.")
        if norm_email and self.users.find_one({"email": norm_email}, {"_id": 1}):
            raise service.Refused("An account with that email already exists.")

        canonical_role = _LEGACY_TO_CANONICAL_ROLE[raw_role]
        if canonical_role == "super_admin" and str(actor_role or "").strip().lower() not in ("super_admin", "system_cli"):
            raise PermissionError("Only super_admin can provision super_admin accounts.")
        skills: list[str] = []
        capacity = 0
        team_label: str | None = None
        supervisor_id: str | None = None

        if canonical_role == "technician":
            resolved_team = self.resolve_team(team or "")
            if resolved_team is None:
                raise service.Refused("Choose a team for the technician.")
            team_label = resolved_team["name"]
            if resolved_team["skill"]:
                skills = [resolved_team["skill"]]
            capacity = resolved_team["capacity"]
            sup = self.users.find_one({"role": "employee", "status": "active"}, {"user_id": 1})
            supervisor_id = sup["user_id"] if sup else None

        user_id, seq = self.counters.next_business_id("USR", 5)
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        now_dt = _utc_now()
        doc = {
            "user_id": user_id,
            "legacy_user_id": seq,
            "username": norm_username,
            "full_name": clean_name,
            "password_hash": generate_password_hash(raw_pw),
            "email": norm_email,
            "phone": norm_phone,
            "must_change_password": bool(must_change_password),
            "session_version": 0,
            "role": canonical_role,
            "source_role": raw_role,
            "status": "active",
            "supervisor_id": supervisor_id,
            "assigned_area_ids": self._default_area_ids(canonical_role),
            "skills": skills,
            "availability_status": "available",
            "workload_capacity": capacity,
            "active_order_count": 0,
            "legacy_team_name": team_label,
            "created_by": created_by,
            "created_at": now_dt,
            "updated_at": now_dt,
        }
        is_self_reg = not created_by or created_by == "SELF_REGISTER"
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": user_id if is_self_reg else str(created_by),
            "actor_role": canonical_role if is_self_reg else actor_role,
            "action": "user_created",
            "target_type": "user",
            "target_id": user_id,
            "area_id": None,
            "reason": f"User account created ({canonical_role}).",
            "metadata": {"username": norm_username, "role": canonical_role},
            "timestamp": now_dt,
        }

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                kw = {"session": session} if session is not None else {}
                try:
                    self.users.insert_one(doc, **kw)
                except DuplicateKeyError as exc:
                    raise service.Refused("That username or email is already in use.") from exc
                self.audit.insert_one(audit_doc, **kw)
        else:
            try:
                self.users.insert_one(doc)
            except DuplicateKeyError as exc:
                raise service.Refused("That username or email is already in use.") from exc
            try:
                self.audit.insert_one(audit_doc)
            except Exception:
                self.users.delete_one({"user_id": user_id})
                raise
        return _user_dto(doc)

    def update_user(
        self,
        uid: Any,
        updates: Mapping[str, Any],
        *,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        doc = self._find_by_uid(uid)
        if not doc:
            raise service.Refused("Account not found.")
        actor_uid = str(actor.get("user_id") or actor.get("id") or "")
        actor_role = str(actor.get("role") or "").strip().lower()
        target_cur_role = _api_role_from_doc(doc)
        if target_cur_role == "super_admin" and actor_role != "super_admin":
            raise PermissionError("Only super_admin may modify super_admin accounts.")

        patch: dict[str, Any] = {}
        if "name" in updates:
            clean_n = str(updates.get("name") or "").strip()[:60]
            if not clean_n:
                raise service.Refused("Please fill in: name.")
            patch["full_name"] = clean_n

        if "email" in updates:
            raw_e = str(updates.get("email") or "").strip()
            if raw_e:
                norm_e = validate_email_value(raw_e)
                dup = self.users.find_one({"email": norm_e}, {"user_id": 1})
                if dup and dup["user_id"] != doc["user_id"]:
                    raise service.Refused("Another account already uses this email address.")
                patch["email"] = norm_e
            else:
                patch["email"] = None

        if "phone" in updates:
            raw_p = str(updates.get("phone") or "").strip()
            patch["phone"] = validate_phone_value(raw_p) if raw_p else None

        if "role" in updates and updates.get("role") is not None:
            new_role = str(updates.get("role") or "").strip().lower()
            if new_role not in _ALLOWED_API_ROLES:
                raise service.Refused("Choose a valid role.")
            if new_role == "super_admin" and actor_role != "super_admin":
                raise PermissionError("Only super_admin may assign super_admin privileges.")
            if str(doc["user_id"]) == actor_uid and new_role != target_cur_role:
                raise service.Refused("You cannot change your own role.")
            new_can = _LEGACY_TO_CANONICAL_ROLE[new_role]
            patch["role"] = new_can
            patch["source_role"] = new_role
        else:
            new_can = str(doc.get("role") or "")

        if new_can == "technician" and ("team" in updates or patch.get("role") == "technician"):
            team_val = updates.get("team") if "team" in updates else doc.get("legacy_team_name")
            resolved_team = self.resolve_team(str(team_val or ""))
            if resolved_team is None:
                raise service.Refused("Choose a valid team for the technician.")
            patch["legacy_team_name"] = resolved_team["name"]
            patch["skills"] = [resolved_team["skill"]] if resolved_team["skill"] else []
            patch["workload_capacity"] = resolved_team["capacity"]
        elif "role" in patch and new_can != "technician":
            patch["legacy_team_name"] = None
            patch["skills"] = []

        if "is_active" in updates or "status" in updates:
            if "is_active" in updates:
                want_active = bool(updates.get("is_active"))
                new_status = "active" if want_active else "disabled"
            else:
                new_status = str(updates.get("status") or "").strip().lower()
                if new_status not in ("active", "disabled"):
                    raise service.Refused("status must be active or disabled.")
            if str(doc["user_id"]) == actor_uid and new_status != "active":
                raise service.Refused("You cannot deactivate your own account.")
            if target_cur_role == "super_admin" and new_status != "active":
                raise service.Refused("Super Admin accounts cannot be deactivated here.")
            patch["status"] = new_status
            if new_status != "active":
                patch["session_version"] = int(doc.get("session_version") or 0) + 1

        if not patch:
            return _user_dto(doc, include_admin_fields=True)

        now_dt = _utc_now()
        patch["updated_at"] = now_dt
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": actor_uid or "ADMIN",
            "actor_role": actor_role or "admin",
            "action": "config_updated",
            "target_type": "user",
            "target_id": doc["user_id"],
            "area_id": None,
            "reason": f"Updated user account {doc['username']}.",
            "metadata": {"updated_fields": sorted(k for k in patch if k != "updated_at")},
            "timestamp": now_dt,
        }

        def _apply(session: Any = None) -> dict[str, Any]:
            kw = {"session": session} if session is not None else {}
            try:
                self.users.update_one({"user_id": doc["user_id"]}, {"$set": patch}, **kw)
            except DuplicateKeyError as exc:
                raise service.Refused("Another account already uses that email address.") from exc
            self.audit.insert_one(audit_doc, **kw)
            fresh = self.users.find_one({"user_id": doc["user_id"]}, **kw) or {**doc, **patch}
            return _user_dto(fresh, include_admin_fields=True)

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                return _apply(session)
        return _apply()

    def reset_user_password(
        self,
        uid: Any,
        *,
        actor: Mapping[str, Any],
    ) -> tuple[dict[str, Any], str]:
        doc = self._find_by_uid(uid)
        if not doc:
            raise service.Refused("Account not found.")
        actor_uid = str(actor.get("user_id") or actor.get("id") or "")
        actor_role = str(actor.get("role") or "").strip().lower()
        if str(doc["user_id"]) == actor_uid:
            raise service.Refused("Use Change Password to update your own password.")
        if _api_role_from_doc(doc) == "super_admin" and actor_role != "super_admin":
            raise PermissionError("Only super_admin may reset super_admin passwords.")

        temp_pw = generate_temp_password()
        new_sv = int(doc.get("session_version") or 0) + 1
        now_dt = _utc_now()
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": actor_uid or "ADMIN",
            "actor_role": actor_role or "admin",
            "action": "config_updated",
            "target_type": "user",
            "target_id": doc["user_id"],
            "area_id": None,
            "reason": f"Issued temporary password reset for {doc['username']}.",
            "metadata": {"must_change_password": True},
            "timestamp": now_dt,
        }

        def _apply(session: Any = None) -> dict[str, Any]:
            kw = {"session": session} if session is not None else {}
            self.users.update_one(
                {"user_id": doc["user_id"]},
                {
                    "$set": {
                        "password_hash": generate_password_hash(temp_pw),
                        "must_change_password": True,
                        "session_version": new_sv,
                        "updated_at": now_dt,
                    }
                },
                **kw,
            )
            self.audit.insert_one(audit_doc, **kw)
            fresh = self.users.find_one({"user_id": doc["user_id"]}, **kw) or doc
            return _user_dto(fresh, include_admin_fields=True)

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                dto = _apply(session)
        else:
            dto = _apply()
        return dto, temp_pw


class AreaAssetRepo:
    """MongoDB persistence for areas, catalog places, and asset CRUD/scoring."""

    def __init__(self, db: Any, counters: CounterRepo | None = None, *, tx_factory: Callable[[], Any] | None = None):
        self.db = db
        self.areas = db["areas"]
        self.assets = db["assets"]
        self.complaints = db["complaints"]
        self.maintenance = db["maintenance_history"]
        self.work_orders = db["work_orders"]
        self.events = db["asset_events"]
        self.risk_assessments = db["risk_assessments"]
        self.audit = db["audit_logs"]
        self.counters = counters or CounterRepo(db)
        self.tx_factory = tx_factory

    def _allocate_asset_id(self) -> str:
        """Allocates a collision-free AS-### ID synchronized above any existing AS-* records."""
        max_existing = 0
        for row in self.assets.find({"asset_id": {"$regex": r"^AS-\d+$"}}, {"_id": 0, "asset_id": 1}):
            try:
                num = int(str(row["asset_id"]).split("-", 1)[1])
                if num > max_existing:
                    max_existing = num
            except (IndexError, ValueError):
                continue
        if max_existing > 0:
            self.counters.col.find_one_and_update(
                {"_id": "AS"},
                {"$max": {"seq": max_existing}},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        for _ in range(10):
            _, seq = self.counters.next_business_id("AS", 3)
            candidate = f"AS-{seq:03d}"
            if not self.assets.find_one({"asset_id": candidate}, {"_id": 1}):
                return candidate
        raise service.Refused("Could not allocate a unique asset ID.")

    def list_areas(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        query = {} if include_inactive else {"active": True}
        docs = self.areas.find(query, {"_id": 0}).sort("ward_code", ASCENDING)
        return [_area_dto(doc) for doc in docs]

    def list_places(self, *, area_id: str | None = None) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if area_id:
            query["area_id"] = area_id
        docs = self.assets.find(
            query,
            {"_id": 0, "asset_id": 1, "asset_type": 1, "asset_name": 1, "location_name": 1, "ward": 1, "area_id": 1},
        ).sort("asset_name", ASCENDING)
        return [
            {
                "id": d["asset_id"],
                "type": _display_asset_type(d["asset_type"]),
                "name": d["asset_name"],
                "place": d.get("location_name") or d.get("ward") or "",
                "ward": d.get("ward"),
                "area_id": d.get("area_id"),
            }
            for d in docs
        ]

    def list_geo_assets(self, *, area_id: str | None = None) -> list[dict[str, Any]]:
        """Lightweight registered asset list with coordinates for spatial proximity lookup."""
        query: dict[str, Any] = {"status": {"$ne": "retired"}}
        if area_id:
            query["area_id"] = area_id
        docs = self.assets.find(
            query,
            {
                "_id": 0,
                "asset_id": 1,
                "asset_type": 1,
                "asset_name": 1,
                "location_name": 1,
                "ward": 1,
                "location": 1,
                "coordinate_provenance": 1,
            },
        )
        out: list[dict[str, Any]] = []
        for d in docs:
            coords = (d.get("location") or {}).get("coordinates") or [None, None]
            out.append(
                {
                    "id": d["asset_id"],
                    "type": _display_asset_type(d["asset_type"]),
                    "name": d["asset_name"],
                    "place": d.get("location_name") or d.get("ward") or "",
                    "lat": coords[1],
                    "lng": coords[0],
                    "provenance": d.get("coordinate_provenance") or "registered",
                }
            )
        return out

    def _batch_context(self, asset_ids: list[str] | None = None) -> tuple[dict[str, list], dict[str, list], dict[str, dict]]:
        if asset_ids is not None and len(asset_ids) == 0:
            return {}, {}, {}
        scope = {"asset_id": {"$in": asset_ids}} if asset_ids is not None else {}

        fail_query = {**scope, "record_type": "confirmed_failure"}
        failures_by_asset: dict[str, list[dict[str, Any]]] = {}
        for f in self.maintenance.find(fail_query):
            failures_by_asset.setdefault(f["asset_id"], []).append(f)

        comp_query = {**scope, "status": {"$ne": "resolved"}, "resolved_at": None}
        complaints_by_asset: dict[str, list[dict[str, Any]]] = {}
        for c in self.complaints.find(comp_query):
            complaints_by_asset.setdefault(c["asset_id"], []).append(c)

        wo_query = {**scope, "status": {"$ne": "closed"}}
        open_orders_by_asset: dict[str, dict[str, Any]] = {}
        for wo in self.work_orders.find(wo_query):
            aid = wo["asset_id"]
            if wo.get("is_active_standard_order") or aid not in open_orders_by_asset:
                open_orders_by_asset[aid] = wo

        return failures_by_asset, complaints_by_asset, open_orders_by_asset

    def _build_persisted_risk_snapshot(
        self,
        *,
        asset_doc: Mapping[str, Any],
        failures: list[dict[str, Any]],
        complaints: list[dict[str, Any]],
        ref_date: date,
        now_dt: datetime,
        rs_id: str,
        trigger_type: str = "manual",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Computes active-policy risk snapshot and historical risk_assessments doc without duplication."""
        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()
        cond_scale = asset_doc.get("condition_rating_scale", risk.CONDITION_SCALE_CANONICAL)
        r = risk.score(
            asset_doc,
            failures,
            complaints,
            today=ref_date,
            condition_scale=cond_scale,
            complaint_criticality_threshold=threshold,
            policy_version=policy_ver,
        )
        top_factors = sorted(r["factors"], key=lambda f: -f["contribution"])[:2]
        explanation = f"{r['band']} risk ({r['score']}/100): " + ", ".join(
            f"{f['label']}={f['contribution']}" for f in top_factors
        )
        latest_risk = {
            "score": int(r["score"]),
            "band": r["band"],
            "recurring_failure": bool(r["recurring"]),
            "criticality_floor_applied": bool(r["criticality_floor_applied"]),
            "policy_version": int(policy_ver),
            "complaint_criticality_threshold": int(threshold),
            "calculated_at": now_dt,
            "explanation": explanation,
        }
        risk_doc = {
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
            "policy_version": int(policy_ver),
            "complaint_criticality_threshold": int(threshold),
            "explanation": explanation,
        }
        return latest_risk, risk_doc

    def _build_asset_dto(
        self,
        doc: Mapping[str, Any],
        failures: list[dict[str, Any]],
        complaints: list[dict[str, Any]],
        open_wo: Mapping[str, Any] | None,
        ref_date: date,
        *,
        complaint_criticality_threshold: int | None = None,
        policy_version: int | None = None,
    ) -> dict[str, Any]:
        cond_scale = doc.get("condition_rating_scale") or risk.CONDITION_SCALE_CANONICAL
        r = risk.score(
            doc,
            failures,
            complaints,
            today=ref_date,
            condition_scale=cond_scale,
            complaint_criticality_threshold=complaint_criticality_threshold,
            policy_version=policy_version,
        )
        r["factors"] = [_factor_to_api(f) for f in r["factors"]]
        p = risk.plan(
            doc,
            r,
            complaints,
            today=ref_date,
            has_open_standard_order=bool(open_wo and open_wo.get("is_active_standard_order")),
            condition_scale=cond_scale,
        )
        coords = (doc.get("location") or {}).get("coordinates") or [None, None]
        due = risk.due_date(doc)
        next_due = due.isoformat() if due is not None else _to_iso_date(doc.get("next_inspection_due"))
        display_condition = risk.convert_condition_rating(
            int(doc["condition_rating"]),
            from_scale=cond_scale,
            to_scale=risk.CONDITION_SCALE_LEGACY,
        )
        return {
            "id": doc["asset_id"],
            "asset_id": doc["asset_id"],
            "type": _display_asset_type(doc["asset_type"]),
            "asset_type": doc["asset_type"],
            "name": doc["asset_name"],
            "place": doc.get("location_name") or doc.get("ward") or "",
            "ward": doc["ward"],
            "area_id": doc["area_id"],
            "status": doc.get("status", "active"),
            "map_x": doc.get("legacy_map_x", 400),
            "map_y": doc.get("legacy_map_y", 240),
            "lat": coords[1],
            "lng": coords[0],
            "coordinate_provenance": doc.get("coordinate_provenance", "synthetic_grid"),
            "installed_on": _to_iso_date(doc.get("installed_on")),
            "replaced_on": _to_iso_date(doc.get("replaced_on")),
            "criticality": int(doc["criticality"]),
            "exposed": 1 if doc.get("exposed_location") else 0,
            "condition": display_condition,
            "condition_rating": int(doc["condition_rating"]),
            "condition_rating_scale": cond_scale,
            "last_inspected": _to_iso_date(doc.get("last_inspected_at") or doc.get("installed_on")),
            "next_inspection": next_due,
            "risk": r,
            "recommendation": {"kind": p[0], "reason": p[2]} if p else None,
            "order": _order_dto(open_wo) if open_wo else None,
        }

    def list_assets(
        self,
        *,
        area_id: str | None = None,
        ward: str | None = None,
        asset_type: str | None = None,
        band: str | None = None,
        status: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if area_id:
            query["area_id"] = area_id
        if ward:
            query["ward"] = ward
        if status:
            if status not in _ALLOWED_ASSET_STATUSES:
                raise service.Refused("Unsupported asset status filter.")
            query["status"] = status
        if asset_type:
            _, canonical = _canonical_asset_type(asset_type)
            query["asset_type"] = canonical
        if search:
            pat = re.escape(search.strip())
            query["$or"] = [
                {"asset_id": {"$regex": pat, "$options": "i"}},
                {"asset_name": {"$regex": pat, "$options": "i"}},
                {"location_name": {"$regex": pat, "$options": "i"}},
                {"ward": {"$regex": pat, "$options": "i"}},
            ]

        docs = list(self.assets.find(query))
        if not docs:
            return []

        asset_ids = [d["asset_id"] for d in docs]
        failures_map, complaints_map, orders_map = self._batch_context(asset_ids)
        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()
        ref_date = _utc_today()

        items = [
            self._build_asset_dto(
                d,
                failures_map.get(d["asset_id"], []),
                complaints_map.get(d["asset_id"], []),
                orders_map.get(d["asset_id"]),
                ref_date,
                complaint_criticality_threshold=threshold,
                policy_version=policy_ver,
            )
            for d in docs
        ]
        if band:
            target_band = band.strip().lower()
            items = [item for item in items if item["risk"]["band"].lower() == target_band]

        items.sort(key=lambda a: (-a["risk"]["score"], a["id"]))
        start = max(0, int(offset))
        if limit is not None:
            return items[start : start + max(0, int(limit))]
        return items[start:]

    def get_asset_detail(self, asset_id: str) -> dict[str, Any]:
        doc = self.assets.find_one({"asset_id": asset_id})
        if not doc:
            raise service.Refused("That asset does not exist.")
        failures_map, complaints_map, orders_map = self._batch_context([asset_id])
        from .policy import RiskPolicyRepo

        threshold, policy_ver = RiskPolicyRepo(self.db, self.counters).get_active_threshold_and_version()
        dto = self._build_asset_dto(
            doc,
            failures_map.get(asset_id, []),
            complaints_map.get(asset_id, []),
            orders_map.get(asset_id),
            _utc_today(),
            complaint_criticality_threshold=threshold,
            policy_version=policy_ver,
        )
        history_docs = self.events.find(
            {"asset_id": asset_id},
            {"_id": 0, "timestamp": 1, "event_type": 1, "legacy_event_kind": 1, "summary": 1, "actor_name": 1},
        ).sort([("timestamp", DESCENDING), ("legacy_event_id", DESCENDING)])
        dto["history"] = [
            {
                "on_date": _to_iso_date(ev.get("timestamp")),
                "kind": ev.get("legacy_event_kind") or ev.get("event_type"),
                "text": ev.get("summary", ""),
                "actor": ev.get("actor_name", "System"),
            }
            for ev in history_docs
        ]
        return dto

    def _resolve_target_area(self, area_id: str | None) -> dict[str, Any]:
        if area_id:
            area = self.areas.find_one({"area_id": area_id})
            if not area:
                raise service.Refused("Selected area does not exist.")
            return area
        demo = self.areas.find_one({"area_id": "AREA-WARD-DEMO"})
        if demo:
            return demo
        first = self.areas.find_one({"active": True})
        if not first:
            raise service.Refused("Configure at least one active area before registering assets.")
        return first

    def create_asset(
        self,
        *,
        asset_type: str,
        name: str,
        place: str,
        criticality: int,
        exposed: bool,
        map_x: int | None = None,
        map_y: int | None = None,
        lat: float | None = None,
        lng: float | None = None,
        area_id: str | None = None,
        actor: Mapping[str, Any],
    ) -> str:
        legacy_kind, canonical_type = _canonical_asset_type(asset_type)
        clean_name = str(name or "").strip()[:120]
        clean_place = str(place or "").strip()[:120]
        if not clean_name:
            raise service.Refused("Please fill in: name.")
        if not clean_place:
            raise service.Refused("Please fill in: place.")
        if isinstance(criticality, bool) or not isinstance(criticality, int) or not 1 <= criticality <= 5:
            raise service.Refused("criticality must be between 1 and 5.")

        if lat is not None and lng is not None:
            geo_pt = _validate_coordinates(lng, lat)
            provenance = "gps"
            grid_x = int(map_x) if map_x is not None else 400
            grid_y = int(map_y) if map_y is not None else 240
        else:
            if map_x is None or map_y is None:
                raise service.Refused("Provide valid map_x/map_y or lat/lng coordinates.")
            if not 0 <= int(map_x) <= 800 or not 0 <= int(map_y) <= 480:
                raise service.Refused("map_x must be 0..800 and map_y must be 0..480.")
            grid_x, grid_y = int(map_x), int(map_y)
            calc_lat, calc_lng = service.to_geo(grid_x, grid_y)
            geo_pt = _validate_coordinates(calc_lng, calc_lat)
            provenance = "synthetic_grid"

        area = self._resolve_target_area(area_id)
        interval_days, life_years, _ = risk.TYPES[legacy_kind]
        now_dt = _utc_now()
        today_dt = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
        initial_cond_canonical = risk.convert_condition_rating(
            5, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL
        )
        loc_risk_factor = 1.0 if exposed else 0.0

        # Allocate unique AS-### and child record IDs cleanly before entering tx
        asset_id = self._allocate_asset_id()
        rs_id, _ = self.counters.next_business_id("RS", 5)
        hist_id, _ = self.counters.next_business_id("HIST", 5)
        aud_id, _ = self.counters.next_business_id("AUD", 5)

        doc: dict[str, Any] = {
            "asset_id": asset_id,
            "asset_type": canonical_type,
            "poc_deep_focus": canonical_type in risk.POC_DEEP_FOCUS_TYPES,
            "asset_name": clean_name,
            "location_name": clean_place,
            "ward": area["ward_code"],
            "area_id": area["area_id"],
            "location": geo_pt,
            "coordinate_provenance": provenance,
            "legacy_map_x": grid_x,
            "legacy_map_y": grid_y,
            "installed_on": today_dt,
            "replaced_on": None,
            "expected_life_years": int(life_years),
            "criticality": int(criticality),
            "exposed_location": bool(exposed),
            "location_risk_factor": loc_risk_factor,
            "status": "active",
            "condition_rating": initial_cond_canonical,
            "condition_rating_scale": risk.CONDITION_SCALE_CANONICAL,
            "last_inspected_at": today_dt,
            "next_inspection_due": today_dt + timedelta(days=int(interval_days)),
            "open_make_safe_count": 0,
            "created_at": now_dt,
            "updated_at": now_dt,
        }
        doc["latest_risk"], risk_doc = self._build_persisted_risk_snapshot(
            asset_doc=doc,
            failures=[],
            complaints=[],
            ref_date=today_dt.date(),
            now_dt=now_dt,
            rs_id=rs_id,
            trigger_type="manual",
        )
        doc["active_standard_order"] = None
        event_doc = {
            "history_id": hist_id,
            "asset_id": asset_id,
            "area_id": area["area_id"],
            "event_type": "registration",
            "event_ref": asset_id,
            "actor_id": str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
            "actor_name": str(actor.get("name") or "Administrator"),
            "timestamp": now_dt,
            "summary": "Asset registered",
        }
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
            "actor_role": actor.get("role"),
            "action": "asset_created",
            "target_type": "asset",
            "target_id": asset_id,
            "area_id": area["area_id"],
            "reason": "New infrastructure asset registered.",
            "metadata": {"asset_type": canonical_type, "criticality": int(criticality)},
            "timestamp": now_dt,
        }

        if self.tx_factory is not None:
            with self.tx_factory() as session:
                kw = {"session": session} if session is not None else {}
                try:
                    self.assets.insert_one(doc, **kw)
                except DuplicateKeyError as exc:
                    raise service.Refused(f"Asset {asset_id} already exists.") from exc
                self.risk_assessments.insert_one(risk_doc, **kw)
                self.events.insert_one(event_doc, **kw)
                self.audit.insert_one(audit_doc, **kw)
        else:
            inserted_stage = 0
            try:
                try:
                    self.assets.insert_one(doc)
                except DuplicateKeyError as exc:
                    raise service.Refused(f"Asset {asset_id} already exists.") from exc
                inserted_stage = 1
                self.risk_assessments.insert_one(risk_doc)
                inserted_stage = 2
                self.events.insert_one(event_doc)
                inserted_stage = 3
                self.audit.insert_one(audit_doc)
            except Exception:
                if inserted_stage >= 3:
                    self.events.delete_one({"history_id": hist_id})
                if inserted_stage >= 2:
                    self.risk_assessments.delete_one({"risk_score_id": rs_id})
                if inserted_stage >= 1:
                    self.assets.delete_one({"asset_id": asset_id})
                raise
        return asset_id

    def update_asset(
        self,
        asset_id: str,
        updates: Mapping[str, Any],
        *,
        actor: Mapping[str, Any],
    ) -> dict[str, Any]:
        doc = self.assets.find_one({"asset_id": asset_id})
        if not doc:
            raise service.Refused("That asset does not exist.")

        patch: dict[str, Any] = {}
        if "name" in updates or "asset_name" in updates:
            val = str(updates.get("asset_name") if "asset_name" in updates else updates.get("name") or "").strip()[:120]
            if not val:
                raise service.Refused("Please fill in: name.")
            patch["asset_name"] = val

        if "place" in updates or "location_name" in updates:
            val = str(
                updates.get("location_name") if "location_name" in updates else updates.get("place") or ""
            ).strip()[:120]
            if not val:
                raise service.Refused("Please fill in: place.")
            patch["location_name"] = val

        if "criticality" in updates and updates["criticality"] is not None:
            try:
                crit = int(updates["criticality"])
            except (TypeError, ValueError) as exc:
                raise service.Refused("criticality must be a number.") from exc
            if isinstance(updates["criticality"], bool) or not 1 <= crit <= 5:
                raise service.Refused("criticality must be between 1 and 5.")
            patch["criticality"] = crit

        if "exposed" in updates or "exposed_location" in updates:
            raw_exp = updates["exposed_location"] if "exposed_location" in updates else updates["exposed"]
            exp_bool = bool(raw_exp)
            patch["exposed_location"] = exp_bool
            patch["location_risk_factor"] = 1.0 if exp_bool else 0.0

        if "status" in updates and updates["status"] is not None:
            st = str(updates["status"]).strip().lower()
            if st not in _ALLOWED_ASSET_STATUSES:
                raise service.Refused("Unsupported asset status.")
            patch["status"] = st

        if "area_id" in updates and updates["area_id"] is not None:
            area = self._resolve_target_area(str(updates["area_id"]).strip())
            patch["area_id"] = area["area_id"]
            patch["ward"] = area["ward_code"]

        if "lat" in updates or "lng" in updates:
            if updates.get("lat") is None or updates.get("lng") is None:
                raise service.Refused("Provide both lat and lng when updating GPS coordinates.")
            patch["location"] = _validate_coordinates(updates["lng"], updates["lat"])
            patch["coordinate_provenance"] = "gps"

        if "condition" in updates and updates["condition"] is not None:
            if isinstance(updates["condition"], bool):
                raise service.Refused("condition must be a number.")
            try:
                legacy_cond = int(updates["condition"])
            except (TypeError, ValueError) as exc:
                raise service.Refused("condition must be a number.") from exc
            try:
                patch["condition_rating"] = risk.convert_condition_rating(
                    legacy_cond, from_scale=risk.CONDITION_SCALE_LEGACY, to_scale=risk.CONDITION_SCALE_CANONICAL
                )
            except ValueError as exc:
                raise service.Refused("condition must be between 1 and 5.") from exc
            patch["condition_rating_scale"] = risk.CONDITION_SCALE_CANONICAL

        if not patch:
            raise service.Refused("No valid asset fields supplied for update.")

        now_dt = _utc_now()
        patch["updated_at"] = now_dt
        updated_doc = {**doc, **patch}

        failures_map, complaints_map, orders_map = self._batch_context([asset_id])
        rs_id, _ = self.counters.next_business_id("RS", 5)
        hist_id, _ = self.counters.next_business_id("HIST", 5)
        aud_id, _ = self.counters.next_business_id("AUD", 5)
        patch["latest_risk"], risk_doc = self._build_persisted_risk_snapshot(
            asset_doc=updated_doc,
            failures=failures_map.get(asset_id, []),
            complaints=complaints_map.get(asset_id, []),
            ref_date=now_dt.date(),
            now_dt=now_dt,
            rs_id=rs_id,
            trigger_type="manual",
        )
        updated_doc["latest_risk"] = patch["latest_risk"]
        is_retired = patch.get("status") == "retired"
        event_doc = {
            "history_id": hist_id,
            "asset_id": asset_id,
            "area_id": updated_doc["area_id"],
            "event_type": "retirement" if is_retired else "risk_update",
            "legacy_event_kind": "note",
            "event_ref": aud_id,
            "actor_id": str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
            "actor_name": str(actor.get("name") or "Administrator"),
            "timestamp": now_dt,
            "summary": "Asset retired" if is_retired else "Asset updated",
        }
        audit_doc = {
            "audit_id": aud_id,
            "actor_id": str(actor.get("user_id") or actor.get("id") or "SYSTEM"),
            "actor_role": actor.get("role"),
            "action": "asset_retired" if is_retired else "config_updated",
            "target_type": "asset",
            "target_id": asset_id,
            "area_id": updated_doc["area_id"],
            "reason": "Asset attributes updated.",
            "metadata": {"updated_fields": sorted(patch.keys())},
            "timestamp": now_dt,
        }

        prior_set = {k: doc[k] for k in patch if k in doc}
        prior_unset = {k: "" for k in patch if k not in doc}
        if self.tx_factory is not None:
            with self.tx_factory() as session:
                kw = {"session": session} if session is not None else {}
                self.assets.update_one({"asset_id": asset_id}, {"$set": patch}, **kw)
                self.risk_assessments.insert_one(risk_doc, **kw)
                self.events.insert_one(event_doc, **kw)
                self.audit.insert_one(audit_doc, **kw)
        else:
            stage = 0
            try:
                self.assets.update_one({"asset_id": asset_id}, {"$set": patch})
                stage = 1
                self.risk_assessments.insert_one(risk_doc)
                stage = 2
                self.events.insert_one(event_doc)
                stage = 3
                self.audit.insert_one(audit_doc)
            except Exception:
                if stage >= 3:
                    self.events.delete_one({"history_id": hist_id})
                if stage >= 2:
                    self.risk_assessments.delete_one({"risk_score_id": rs_id})
                if stage >= 1 and (prior_set or prior_unset):
                    rollback_op = {}
                    if prior_set:
                        rollback_op["$set"] = prior_set
                    if prior_unset:
                        rollback_op["$unset"] = prior_unset
                    self.assets.update_one({"asset_id": asset_id}, rollback_op)
                raise

        return self._build_asset_dto(
            updated_doc,
            failures_map.get(asset_id, []),
            complaints_map.get(asset_id, []),
            orders_map.get(asset_id),
            now_dt.date(),
            complaint_criticality_threshold=patch["latest_risk"]["complaint_criticality_threshold"],
            policy_version=patch["latest_risk"]["policy_version"],
        )


from .work_order_mongo import WorkOrderRepo  # noqa: E402,F401
from .workflow_mongo import (  # noqa: E402,F401
    AttachmentRepo,
    ComplaintRepo,
    InspectionFailureRepo,
    MongoWorkflowService,
)
