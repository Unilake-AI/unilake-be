"""Quản lý quy tắc nguồn dùng cho bước làm sạch và chuẩn hóa."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine

from app.core.config import settings
from app.core.deps import require_role
from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES, RoleCode
from app.modules.pipeline.repositories.management_db import management_engine
from app.modules.pipeline.repositories.object_metadata import configuration, edit_configuration
from app.modules.pipeline.services.profile_storage import save_profile
from app.modules.pipeline.services.source_profiles import SourceProfile
from app.repositories.silver_governance_repo import (
    account_names,
    approved_evidence,
    eligible_managers,
    lock_profile,
    manager_authorized,
    reject,
    require_manager,
    review_dataset,
)

router = APIRouter(prefix="/pipeline/profiles", tags=["silver-profiles"])
DB = Annotated[Engine, Depends(management_engine)]
Admin = Annotated[dict[str, Any], Depends(require_role(RoleCode.DATA_ADMIN))]
SystemAdmin = Annotated[dict[str, Any], Depends(require_role(RoleCode.ADMIN))]
Reviewer = Annotated[
    dict[str, Any],
    Depends(
        require_role(
            RoleCode.DATA_ADMIN,
            RoleCode.ADMISSIONS_MANAGER,
            RoleCode.ACADEMIC_MANAGER,
            RoleCode.HR_MANAGER,
        )
    ),
]
ProfileID = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")]


class ProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    definition: SourceProfile


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0)
    definition: SourceProfile


class ProfileRead(BaseModel):
    profile_id: str
    definition: SourceProfile
    fingerprint: str
    revision: int
    storage: str
    approval_status: str = "NEEDS_DOMAIN_OWNER_APPROVAL"


def available_profiles(engine: Engine) -> dict[str, ProfileRead]:
    path = Path(settings.silver_profiles_path)
    payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(payload, dict):
        raise ValueError("INVALID_PROFILE_FILE")
    result = {}
    for name, definition in payload.items():
        profile = SourceProfile.model_validate(definition)
        result[name] = ProfileRead(
            profile_id=name,
            definition=profile,
            fingerprint=profile.fingerprint,
            revision=0,
            storage="file",
        )
    with engine.connect() as connection:
        for row in configuration(connection)["profiles"].values():
            result[row["profile_id"]] = ProfileRead(
                **dict(row), storage="database" if connection.dialect.name == "sqlite" else "minio"
            )
    for name, item in result.items():
        if item.storage != "file":
            try:
                with engine.begin() as connection:
                    approved_evidence(connection, name, item.fingerprint)
                item.approval_status = "APPROVED"
            except AppException:
                pass
    return result


@router.get("", response_model=list[ProfileRead], summary="Danh sách cấu hình nguồn Silver")
def list_profiles(
    db: DB,
    _admin: Admin,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    dataset_id: Annotated[int | None, Query(gt=0)] = None,
) -> list[ProfileRead]:
    profiles = available_profiles(db)
    # Lọc trước khi chia trang để giao diện chỉ chọn cách xử lý thuộc đúng bộ dữ liệu.
    matched = [
        profiles[name]
        for name in sorted(profiles)
        if dataset_id is None or profiles[name].definition.dataset_id == dataset_id
    ]
    return matched[offset : offset + limit]


class ReviewGrant(BaseModel):
    grant_id: UUID
    domain: str


class DomainOwnerGrant(ReviewGrant):
    user_id: int


class DomainOwnerAuditEvent(DomainOwnerGrant):
    actor_id: str
    action: Literal["GRANTED", "REVOKED"]
    occurred_at: datetime
    outcome: Literal["SUCCESS"] = "SUCCESS"
    reason: str | None = None
    actor_name: str | None = None
    user_name: str | None = None


class ReviewProfile(BaseModel):
    profile_id: str
    definition: SourceProfile
    revision: int
    fingerprint: str
    status: str
    can_approve: bool
    can_revoke: bool
    dataset_name: str | None = None
    proposed_by: str | None = None
    proposed_at: datetime | None = None
    decided_at: datetime | None = None


class ReviewQueue(BaseModel):
    grants: list[ReviewGrant]
    items: list[ReviewProfile]


def reviewer_grants(state: dict[str, Any], reviewer: dict[str, Any]) -> list[ReviewGrant]:
    actor = str(reviewer["sub"])
    domains = {MANAGER_SCOPES[role][0] for role in reviewer["roles"] if role in MANAGER_SCOPES}
    return [
        ReviewGrant(grant_id=grant["grant_id"], domain=grant["domain"])
        for grant in state["grants"].values()
        if str(grant["user_id"]) == actor
        and grant["revoked_at"] is None
        and grant["domain"] in domains
    ]


@router.get("/review-queue", response_model=ReviewQueue, response_model_exclude_none=True)
def review_queue(
    db: DB,
    reviewer: Reviewer,
    response: Response,
    history: bool = False,
    pending_only: bool = False,
) -> ReviewQueue:
    """Chỉ trả các cấu hình đã đăng ký thuộc domain có grant còn hiệu lực."""
    response.headers["Cache-Control"] = "no-store"
    with db.begin() as connection:
        state = configuration(connection)
        candidates = reviewer_grants(state, reviewer)
        domains = {
            domain
            for domain in sorted({grant.domain for grant in candidates})
            if manager_authorized(connection, str(reviewer["sub"]), domain)
        }
        grants = [grant for grant in candidates if grant.domain in domains]
        profiles = state["profiles"]
        entries = (
            [
                (row["profile_id"], row)
                for key, row in state["revisions"].items()
                if key in state["approvals"]
            ]
            if history
            else list(profiles.items())
        )

        def proposer(row):
            return str(row.get("created_by") if history else row.get("updated_by"))

        actors = {
            int(proposer(row))
            for _, row in entries
            if row["definition"]["domain"] in domains and proposer(row).isdecimal()
        }
        names = account_names(connection, actors)
        items = []
        for name, current in entries:
            if current["definition"]["domain"] not in domains:
                continue
            dataset_name = review_dataset(connection, current["definition"])
            if dataset_name is None:
                continue
            approval = state["approvals"].get(f"{name}:{current['revision']}")
            if history:
                latest = profiles.get(name)
                if (
                    not latest
                    or latest["definition"]["domain"] != current["definition"]["domain"]
                    or review_dataset(connection, latest["definition"]) is None
                ):
                    continue
            status = (
                "PENDING"
                if approval is None
                else "REVOKED"
                if approval["revoked_at"] is not None
                else "APPROVED"
            )
            if not history and pending_only and status != "PENDING":
                continue
            items.append(
                ReviewProfile(
                    profile_id=name,
                    definition=current["definition"],
                    revision=current["revision"],
                    fingerprint=current["fingerprint"],
                    dataset_name=dataset_name,
                    proposed_by=names.get(int(proposer(current)))
                    if proposer(current).isdecimal()
                    else None,
                    proposed_at=current.get("created_at" if history else "updated_at"),
                    decided_at=(approval.get("revoked_at") or approval.get("approved_at"))
                    if approval
                    else None,
                    status=status,
                    can_approve=approval is None
                    and str(current["updated_by"]) != str(reviewer["sub"]),
                    can_revoke=status == "APPROVED"
                    and str(approval["approved_by"]) == str(reviewer["sub"]),
                )
            )
    if history:
        items.sort(
            key=lambda item: item.decided_at.isoformat() if item.decided_at else "", reverse=True
        )
    return ReviewQueue(grants=grants, items=items)


class ApprovalOverviewItem(BaseModel):
    profile_id: str
    dataset_name: str | None
    domain: str
    revision: int
    status: Literal["UNREGISTERED", "PENDING", "APPROVED", "REVOKED"]
    approvers: list[str]
    updated_at: datetime


class ApprovalOverview(BaseModel):
    pending: int
    total: int
    items: list[ApprovalOverviewItem]


@router.get("/approval-overview", response_model=ApprovalOverview)
def approval_overview(
    db: DB,
    _admin: Admin,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ApprovalOverview:
    response.headers["Cache-Control"] = "no-store"
    with db.connect() as connection:
        state = configuration(connection)
        actors = {
            str(grant["user_id"])
            for grant in state["grants"].values()
            if grant["revoked_at"] is None and str(grant["user_id"]).isdecimal()
        }
        names = account_names(connection, {int(actor) for actor in actors})
        approvers: dict[str, set[str]] = {}
        for grant in state["grants"].values():
            actor, domain = str(grant["user_id"]), grant["domain"]
            if (
                grant["revoked_at"] is None
                and actor.isdecimal()
                and int(actor) in names
                and manager_authorized(connection, actor, domain)
            ):
                approvers.setdefault(domain, set()).add(names[int(actor)])
        items = []
        for name, profile in state["profiles"].items():
            definition = profile["definition"]
            domain = definition["domain"]
            dataset = review_dataset(connection, definition)
            decision = state["approvals"].get(f"{name}:{profile['revision']}")
            status = (
                "UNREGISTERED"
                if dataset is None
                else "PENDING"
                if not decision
                else "REVOKED"
                if decision["revoked_at"]
                else "APPROVED"
            )
            items.append(
                ApprovalOverviewItem(
                    profile_id=name,
                    dataset_name=dataset,
                    domain=domain,
                    revision=profile["revision"],
                    status=status,
                    approvers=sorted(approvers.get(domain, set())) if dataset else [],
                    updated_at=profile["updated_at"],
                )
            )
    items.sort(key=lambda item: item.updated_at, reverse=True)
    return ApprovalOverview(
        pending=sum(item.status == "PENDING" for item in items),
        total=len(items),
        items=items[offset : offset + limit],
    )


@router.get(
    "/{profile_id}", response_model=ProfileRead, summary="Xem quy tắc làm sạch và chuẩn hóa"
)
def get_profile(profile_id: ProfileID, db: DB, _admin: Admin) -> ProfileRead:
    profile = available_profiles(db).get(profile_id)
    if profile is None:
        raise AppException(
            "Không tìm thấy cấu hình nguồn", code="SILVER_SOURCE_PROFILE_NOT_FOUND", status_code=404
        )
    return profile


def _save(
    db: Engine, name: str, definition: SourceProfile, actor: str, revision: int | None
) -> ProfileRead:
    return ProfileRead(**save_profile(db, name, definition, actor, revision))


@router.post("", response_model=ProfileRead, status_code=201, summary="Tạo cấu hình nguồn Silver")
def create_profile(request: ProfileCreate, db: DB, admin: Admin) -> ProfileRead:
    if request.profile_id in available_profiles(db):
        raise AppException(
            "Mã cấu hình đã tồn tại", code="SILVER_PROFILE_CONFLICT", status_code=409
        )
    return _save(db, request.profile_id, request.definition, str(admin.get("sub", "")), None)


@router.put("/{profile_id}", response_model=ProfileRead, summary="Sửa cấu hình nguồn Silver")
def update_profile(
    profile_id: ProfileID, request: ProfileUpdate, db: DB, admin: Admin
) -> ProfileRead:
    current = get_profile(profile_id, db, admin)
    if current.revision != request.expected_revision:
        raise AppException(
            "Cấu hình đã thay đổi, hãy tải lại trước khi sửa",
            code="SILVER_PROFILE_REVISION_CONFLICT",
            status_code=409,
        )
    # Cấu hình từ file được lưu thành bản PostgreSQL khi quản trị viên sửa lần đầu.
    revision = None if current.storage == "file" else current.revision
    return _save(db, profile_id, request.definition, str(admin.get("sub", "")), revision)


class OwnerGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    domain: str = Field(pattern=r"^(admissions|academic|hr)$")
    user_id: int = Field(gt=0)
    reason: str = Field(min_length=10, max_length=2000)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int = Field(gt=0)
    expected_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    grant_id: UUID
    evidence: str = Field(min_length=10, max_length=2000)
    allow_partial_publication: bool  # Explicit decision; no permissive default.


class RevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=10, max_length=2000)


@router.get("/owners/grants", response_model=list[DomainOwnerGrant])
def list_owner_grants(
    db: DB,
    _user: Annotated[dict[str, Any], Depends(require_role(RoleCode.ADMIN, RoleCode.DATA_ADMIN))],
) -> list[DomainOwnerGrant]:
    with db.connect() as connection:
        grants = configuration(connection)["grants"]
    return [
        DomainOwnerGrant(
            grant_id=grant["grant_id"], domain=grant["domain"], user_id=grant["user_id"]
        )
        for grant in grants.values()
        if grant["revoked_at"] is None
    ]


@router.get("/owners/management")
def manage_owner_grants(db: DB, _admin: SystemAdmin, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    with db.connect() as connection:
        grants = configuration(connection)["grants"].values()
        revoked = {
            (str(grant["user_id"]), grant["domain"])
            for grant in grants
            if grant["revoked_at"] is not None
        }
        candidates = [
            {
                "user_id": user_id,
                "username": username,
                "department": department_name,
                "domain": domain,
                "role": role,
                "previously_revoked": (str(user_id), domain) in revoked,
            }
            for role, (domain, department_code) in MANAGER_SCOPES.items()
            for user_id, username, department_name in connection.execute(
                eligible_managers(role, department_code).distinct().order_by("username")
            )
        ]
        active = [grant for grant in grants if grant["revoked_at"] is None]
        keys = {(str(row["user_id"]), row["domain"]) for row in candidates}
        names = account_names(
            connection,
            {
                int(grant[key])
                for grant in active
                for key in ("user_id", "granted_by")
                if str(grant[key]).isdecimal()
            },
        )
        return {
            "candidates": candidates,
            "grants": [
                {
                    "grant_id": grant["grant_id"],
                    "user_id": int(grant["user_id"]),
                    "domain": grant["domain"],
                    "username": names.get(int(grant["user_id"])),
                    "granted_by_name": names.get(int(grant["granted_by"]))
                    if str(grant["granted_by"]).isdecimal()
                    else None,
                    "granted_at": grant["granted_at"],
                    "reason": grant["reason"],
                    "effective": (str(grant["user_id"]), grant["domain"]) in keys,
                }
                for grant in active
            ],
        }


@router.post("/owners/grants", status_code=201)
def grant_owner(request: OwnerGrant, db: DB, admin: SystemAdmin) -> dict[str, str]:
    grant_id = str(uuid4())
    with db.begin() as connection, edit_configuration(connection) as state:
        require_manager(connection, str(request.user_id), request.domain)
        existing = next(
            (
                grant
                for grant in state["grants"].values()
                if str(grant["user_id"]) == str(request.user_id)
                and grant["domain"] == request.domain
                and grant["revoked_at"] is None
            ),
            None,
        )
        if existing is not None:
            return {"grant_id": str(existing["grant_id"])}
        state["grants"][grant_id] = {
            "grant_id": grant_id,
            "domain": request.domain,
            "user_id": str(request.user_id),
            "granted_by": str(admin["sub"]),
            "granted_at": datetime.now(UTC),
            "reason": request.reason,
            "revoked_by": None,
            "revoked_at": None,
            "revocation_reason": None,
        }
    return {"grant_id": grant_id}


@router.get(
    "/owners/grants/audit",
    response_model=list[DomainOwnerAuditEvent],
    response_model_exclude_none=True,
)
def domain_owner_audit(
    db: DB,
    _admin: SystemAdmin,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    include_details: bool = False,
) -> list[DomainOwnerAuditEvent]:
    response.headers["Cache-Control"] = "no-store"
    with db.connect() as connection:
        grants = configuration(connection)["grants"]
        names = (
            account_names(
                connection,
                {
                    int(g[key])
                    for g in grants.values()
                    for key in ("user_id", "granted_by", "revoked_by")
                    if str(g.get(key)).isdecimal()
                },
            )
            if include_details
            else {}
        )
    events = [
        DomainOwnerAuditEvent(
            grant_id=grant["grant_id"],
            domain=grant["domain"],
            user_id=grant["user_id"],
            actor_id=grant[f"{change}_by"],
            action=action,
            occurred_at=grant[f"{change}_at"],
            reason=grant.get("reason" if change == "granted" else "revocation_reason")
            if include_details
            else None,
            actor_name=names.get(int(grant[f"{change}_by"]))
            if str(grant.get(f"{change}_by")).isdecimal()
            else None,
            user_name=names.get(int(grant["user_id"])),
        )
        for grant in grants.values()
        for change, action in (("granted", "GRANTED"), ("revoked", "REVOKED"))
        if grant[f"{change}_at"] is not None
    ]
    events.sort(
        key=lambda event: (
            event.occurred_at
            if event.occurred_at.tzinfo
            else event.occurred_at.replace(tzinfo=UTC),
            event.grant_id,
            event.action,
        ),
        reverse=True,
    )
    return events[offset : offset + limit]


@router.post("/owners/grants/{grant_id}/revoke")
def revoke_owner(
    grant_id: UUID, request: RevokeRequest, db: DB, admin: SystemAdmin
) -> dict[str, str]:
    with db.begin() as connection, edit_configuration(connection) as state:
        grant = state["grants"].get(str(grant_id))
        if grant is None or grant["revoked_at"] is not None:
            reject("SILVER_OWNER_GRANT_NOT_ACTIVE")
        grant.update(
            revoked_by=str(admin["sub"]),
            revoked_at=datetime.now(UTC),
            revocation_reason=request.reason,
        )
    return {"status": "REVOKED"}


@router.get("/{profile_id}/revisions")
def profile_history(profile_id: ProfileID, db: DB, reviewer: Reviewer) -> dict[str, Any]:
    with db.begin() as connection:
        current = lock_profile(connection, profile_id)
        state = configuration(connection)
        manager_only = RoleCode.DATA_ADMIN not in reviewer["roles"]
        if manager_only:
            domain = current["definition"]["domain"]
            require_manager(connection, str(reviewer["sub"]), domain)
            if review_dataset(connection, current["definition"]) is None or not any(
                grant.domain == domain for grant in reviewer_grants(state, reviewer)
            ):
                reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
        revisions = sorted(
            (
                r
                for r in state["revisions"].values()
                if r["profile_id"] == profile_id
                and (
                    not manager_only
                    or (
                        r["definition"]["domain"] == domain
                        and review_dataset(connection, r["definition"]) is not None
                    )
                )
            ),
            key=lambda r: r["revision"],
        )
        visible_revisions = {r["revision"] for r in revisions}
        approvals = [
            r
            for r in state["approvals"].values()
            if r["profile_id"] == profile_id
            and (not manager_only or r["revision"] in visible_revisions)
        ]
    return {
        "revisions": [dict(row) for row in revisions],
        "approvals": [dict(row) for row in approvals],
        "default_status": "NEEDS_DOMAIN_OWNER_APPROVAL",
    }


@router.post("/{profile_id}/approve", status_code=201)
def approve_profile(
    profile_id: ProfileID, request: ReviewRequest, db: DB, reviewer: Reviewer
) -> dict[str, str]:
    actor = str(reviewer["sub"])
    with db.begin() as connection, edit_configuration(connection) as state:
        current = state["profiles"].get(profile_id)
        if current is None:
            reject("SILVER_REGISTERED_PROFILE_REQUIRED")
        require_manager(connection, actor, current["definition"]["domain"])
        if review_dataset(connection, current["definition"]) is None:
            reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
        if (
            current["revision"] != request.expected_revision
            or current["fingerprint"] != request.expected_fingerprint
        ):
            reject("SILVER_PROFILE_REVISION_CONFLICT")
        if current["updated_by"] == actor:
            reject("SILVER_SELF_APPROVAL_FORBIDDEN", 403)
        key = f"{profile_id}:{request.expected_revision}"
        if key in state["approvals"]:
            reject("SILVER_REVISION_ALREADY_REVIEWED")
        grant = state["grants"].get(str(request.grant_id))
        if (
            grant is None
            or grant["revoked_at"] is not None
            or grant["user_id"] != actor
            or grant["domain"] != current["definition"]["domain"]
            or not any(
                item.grant_id == request.grant_id for item in reviewer_grants(state, reviewer)
            )
        ):
            reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
        state["approvals"][key] = {
            "profile_id": profile_id,
            "revision": request.expected_revision,
            "grant_id": str(request.grant_id),
            "approved_by": actor,
            "approved_at": datetime.now(UTC),
            "evidence": request.evidence,
            "allow_partial_publication": request.allow_partial_publication,
            "revoked_by": None,
            "revoked_at": None,
            "revocation_reason": None,
        }
    return {"status": "APPROVED"}


@router.post("/{profile_id}/revisions/{revision}/revoke")
def revoke_approval(
    profile_id: ProfileID, revision: int, request: RevokeRequest, db: DB, reviewer: Reviewer
) -> dict[str, str]:
    actor = str(reviewer["sub"])
    with db.begin() as connection, edit_configuration(connection) as state:
        current = state["profiles"].get(profile_id)
        if current is None:
            reject("SILVER_REGISTERED_PROFILE_REQUIRED")
        approval = state["approvals"].get(f"{profile_id}:{revision}")
        if approval is None or approval["revoked_at"] is not None:
            reject("SILVER_APPROVAL_NOT_ACTIVE")
        if RoleCode.DATA_ADMIN not in reviewer["roles"]:
            domain = current["definition"]["domain"]
            require_manager(connection, actor, domain)
            revision_row = state["revisions"].get(f"{profile_id}:{revision}")
            if (
                revision_row is None
                or revision_row["definition"]["domain"] != domain
                or review_dataset(connection, revision_row["definition"]) is None
                or review_dataset(connection, current["definition"]) is None
                or approval["approved_by"] != actor
                or not any(grant.domain == domain for grant in reviewer_grants(state, reviewer))
            ):
                reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
        approval.update(
            revoked_by=actor, revoked_at=datetime.now(UTC), revocation_reason=request.reason
        )
    return {"status": "REVOKED"}
