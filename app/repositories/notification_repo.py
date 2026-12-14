"""Feed sự kiện dùng cùng phạm vi với yêu cầu sửa, kiểm tra lại khi đánh dấu đọc."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    and_,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import DATA_WRITE_ROLES, MANAGER_SCOPES, UPLOAD_STAFF_DOMAINS
from app.modules.notifications.schemas import NotificationPage, NotificationRead
from app.modules.pipeline.models import DATA_QUALITY_ISSUE_EVENTS, DATA_QUALITY_ISSUES
from app.modules.users.models import Department
from app.repositories.quality_issue_repo import visible_issue_query

if TYPE_CHECKING:
    from app.modules.staff.contracts import quality_issues

READS = Table(
    "notification_read",
    MetaData(),
    Column("app_user_id", BigInteger, primary_key=True),
    Column("event_id", BigInteger, primary_key=True),
    Column("read_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    schema="app",
)
MAPPING_REQUESTS = Table(
    "value_mapping_request",
    MetaData(),
    Column("request_id", BigInteger, primary_key=True),
    Column("dataset_id", BigInteger),
    Column("source_type", String),
    Column("workflow", String),
    Column("requested_by", String),
    Column("status", String),
    Column("created_at", DateTime(timezone=True)),
    schema="app",
)
MAPPING_READS = Table(
    "value_mapping_request_read",
    MetaData(),
    Column("app_user_id", BigInteger, primary_key=True),
    Column("request_id", BigInteger, primary_key=True),
    Column("read_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    schema="app",
)
DATASETS = Table(
    "dataset",
    MetaData(),
    Column("dataset_id", BigInteger, primary_key=True),
    Column("dataset_name", String),
    Column("domain", String),
    schema="app",
)


def notification_query(actor: quality_issues.IssueActor, roles: set[str]) -> Any:
    is_admin = actor.is_admin and not DATA_WRITE_ROLES.isdisjoint(roles)
    scope: dict[str, Any] = {
        "is_admin": is_admin,
        "departments": actor.departments,
        "domains": actor.domains,
        "user_id": actor.user_id,
    }
    if is_admin:
        visible = visible_issue_query(**scope).subquery()
    else:
        staff_domains = (
            frozenset(domain for role, domain in UPLOAD_STAFF_DOMAINS.items() if role in roles)
            & actor.domains
        )
        staff = visible_issue_query(**{**scope, "domains": staff_domains})
        c = DATA_QUALITY_ISSUES.c
        pairs = [
            and_(c.domain == domain, Department.department_code == code)
            for role, (domain, code) in MANAGER_SCOPES.items()
            if role in roles and domain in actor.domains
        ]
        manager = (
            select(DATA_QUALITY_ISSUES, Department.department_name)
            .join(Department, Department.department_id == c.department_id)
            .where(Department.status == "ACTIVE", or_(*pairs) if pairs else false())
        )
        visible = union(staff, manager).subquery()
    e, r = DATA_QUALITY_ISSUE_EVENTS.c, READS.c
    quality = (
        select(
            e.event_id,
            visible.c.issue_id,
            visible.c.title,
            visible.c.domain,
            visible.c.department_name,
            e.event_type,
            e.to_status,
            e.actor_id,
            e.created_at,
            r.read_at,
            cast(literal(None), BigInteger).label("value_mapping_request_id"),
            cast(literal(None), BigInteger).label("dataset_id"),
            cast(literal(None), String).label("source_type"),
            cast(literal(None), String).label("workflow"),
        )
        .select_from(visible)
        .join(DATA_QUALITY_ISSUE_EVENTS, e.issue_id == visible.c.issue_id)
        .outerjoin(READS, and_(r.event_id == e.event_id, r.app_user_id == actor.user_id))
    )
    if not is_admin:
        return quality
    m, reads, d = MAPPING_REQUESTS.c, MAPPING_READS.c, DATASETS.c
    requests = (
        select(
            m.request_id.label("event_id"),
            cast(literal(None), e.issue_id.type).label("issue_id"),
            literal("Đề xuất ánh xạ giá trị").label("title"),
            d.domain,
            d.dataset_name.label("department_name"),
            literal("VALUE_MAPPING_REQUESTED").label("event_type"),
            m.status.label("to_status"),
            cast(m.requested_by, BigInteger).label("actor_id"),
            m.created_at,
            reads.read_at,
            m.request_id.label("value_mapping_request_id"),
            m.dataset_id,
            m.source_type,
            m.workflow,
        )
        .select_from(MAPPING_REQUESTS.join(DATASETS, d.dataset_id == m.dataset_id))
        .outerjoin(
            MAPPING_READS,
            and_(reads.request_id == m.request_id, reads.app_user_id == actor.user_id),
        )
    )
    return union_all(quality, requests)


async def list_notifications(
    db: AsyncSession,
    actor: quality_issues.IssueActor,
    roles: set[str],
    *,
    unread_only: bool,
    limit: int,
    offset: int,
) -> NotificationPage:
    base = notification_query(actor, roles).subquery()
    unread = (
        await db.execute(select(func.count()).select_from(base).where(base.c.read_at.is_(None)))
    ).scalar_one()
    query = select(base)
    if unread_only:
        query = query.where(base.c.read_at.is_(None))
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = (
        await db.execute(
            query.order_by(
                base.c.created_at.desc(),
                base.c.event_id.desc(),
                base.c.value_mapping_request_id.desc().nulls_last(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).mappings()
    return NotificationPage(
        items=[
            NotificationRead.model_validate(
                {
                    **row,
                    "href": f"/data/profiles?{urlencode({k: row[k] for k in ('dataset_id', 'source_type', 'workflow')})}#value-mapping-requests"
                    if row["value_mapping_request_id"] is not None
                    else None,
                }
            )
            for row in rows
        ],
        total=total,
        unread_count=unread,
        limit=limit,
        offset=offset,
    )


async def mark_read(
    db: AsyncSession,
    actor: quality_issues.IssueActor,
    roles: set[str],
    ids: set[int],
    request_ids: set[int] | None = None,
) -> bool:
    base = notification_query(actor, roles).subquery()
    found = set(
        (
            await db.execute(
                select(base.c.event_id).where(
                    base.c.event_id.in_(ids), base.c.value_mapping_request_id.is_(None)
                )
            )
        ).scalars()
    )
    if found != ids:
        return False
    if request_ids:
        visible = set(
            (
                await db.execute(
                    select(base.c.value_mapping_request_id).where(
                        base.c.value_mapping_request_id.in_(request_ids)
                    )
                )
            ).scalars()
        )
        if visible != request_ids:
            return False
        await db.execute(
            insert(MAPPING_READS)
            .values(
                [
                    {"app_user_id": actor.user_id, "request_id": request_id}
                    for request_id in sorted(request_ids)
                ]
            )
            .on_conflict_do_nothing()
        )
    if ids:
        await db.execute(
            insert(READS)
            .values(
                [{"app_user_id": actor.user_id, "event_id": event_id} for event_id in sorted(ids)]
            )
            .on_conflict_do_nothing()
        )
    return True
