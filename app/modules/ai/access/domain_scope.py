"""Phạm vi lĩnh vực & phòng ban có cấu trúc (Structured Domain Scope) cho AI.

Mỗi `AuthorizedScope` gắn chặt (role, domain, department_id, dataset_ids, capabilities)
để người dùng có nhiều role KHÔNG THỂ kết hợp quyền trái phạm vi giữa các domain.
Lưu ý: mã phòng ban (PDT, PTS, PNS) là phạm vi sở hữu dữ liệu (department ownership scope),
KHÔNG phải khóa join nghiệp vụ cross-domain.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.roles import RoleCode
from app.modules.ai.access.role_policy import AICapability


@dataclass(frozen=True)
class AuthorizedScope:
    """Phạm vi quyền gắn kết theo từng (role, domain, department_id)."""

    role: RoleCode
    domain: str
    department_id: int | None
    dataset_ids: frozenset[int]
    capabilities: frozenset[AICapability]


async def load_authorized_dataset_ids(
    db: AsyncSession,
    scopes: tuple[tuple[str, int], ...],
) -> frozenset[int]:
    """Nạp danh sách dataset_id đang hoạt động thuộc đúng cặp (domain, department_id)."""
    if not scopes:
        return frozenset()
    domains = sorted({domain for domain, _ in scopes})
    dept_ids = sorted({dept_id for _, dept_id in scopes})
    try:
        result = await db.execute(
            text(
                """
                SELECT dataset_id, domain, owner_department_id
                FROM app.dataset
                WHERE status = 'ACTIVE'
                  AND domain = ANY(:domains)
                  AND owner_department_id = ANY(:dept_ids)
                """
            ),
            {"domains": domains, "dept_ids": dept_ids},
        )
        scope_set = set(scopes)
        return frozenset(
            int(row["dataset_id"])
            for row in result.mappings()
            if (row["domain"], int(row["owner_department_id"])) in scope_set
        )
    except SQLAlchemyError:
        raise AppException(
            "Không thể xác minh phạm vi dataset được phép cho AI.",
            code="AI_AUTH_UNAVAILABLE",
            status_code=503,
        ) from None


async def load_all_active_dataset_ids_by_domain(
    db: AsyncSession,
    domains: tuple[str, ...],
) -> dict[str, frozenset[int]]:
    """Nạp dataset_id đang hoạt động theo từng domain (dùng cho VIEWER)."""
    if not domains:
        return {}
    try:
        result = await db.execute(
            text(
                """
                SELECT dataset_id, domain
                FROM app.dataset
                WHERE status = 'ACTIVE'
                  AND domain = ANY(:domains)
                """
            ),
            {"domains": list(domains)},
        )
        grouped: dict[str, set[int]] = {d: set() for d in domains}
        for row in result.mappings():
            grouped.setdefault(str(row["domain"]), set()).add(int(row["dataset_id"]))
        return {d: frozenset(ids) for d, ids in grouped.items()}
    except SQLAlchemyError:
        raise AppException(
            "Không thể xác minh danh sách dataset cho AI.",
            code="AI_AUTH_UNAVAILABLE",
            status_code=503,
        ) from None
