"""Role manager hiện hành xác định trực tiếp phòng phụ trách."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES
from app.modules.manager.schemas import ManagerContext
from app.modules.staff.contracts import schemas as staff_schemas
from app.repositories.department_access_repo import active_departments, active_roles

DOMAIN_NAMES = {"hr": "Nhân sự", "academic": "Đào tạo", "admissions": "Tuyển sinh"}


@dataclass(frozen=True)
class ManagerAccess:
    context: ManagerContext
    # Ghép lĩnh vực/phòng theo role, không ghép chéo quyền khi có nhiều role.
    scopes: tuple[tuple[str, int], ...]

    def require_scope(self, domain: str | None = None) -> None:
        if not self.scopes or (domain is not None and domain not in dict(self.scopes)):
            raise AppException(
                "Cần role manager phù hợp và phòng phụ trách đang hoạt động",
                code="MANAGER_SCOPE_REQUIRED",
                status_code=403,
            )


async def manager_access(db: AsyncSession, user: dict[str, Any]) -> ManagerAccess:
    user_id = int(user["sub"])
    try:
        roles = (await active_roles(db, user_id)).intersection(user.get("roles", []))
        managers = {role: spec for role, spec in MANAGER_SCOPES.items() if role in roles}
        if not managers:
            raise AppException(
                "Chỉ trưởng phòng được xem báo cáo này", code="FORBIDDEN", status_code=403
            )
        departments = await active_departments(db)
    except SQLAlchemyError:
        raise AppException(
            "Không thể đọc quyền quản lý phòng ban", code="MANAGER_UNAVAILABLE", status_code=503
        ) from None
    scopes = tuple(
        (domain, row["department_id"])
        for domain, code in managers.values()
        for row in departments
        if row["department_code"] == code
    )
    allowed_ids = {department for _, department in scopes}
    allowed_domains = tuple(dict.fromkeys(domain for domain, _ in scopes))
    return ManagerAccess(
        ManagerContext(
            user_id=user_id,
            roles=sorted(roles),
            domains=[
                staff_schemas.DomainChoice(domain=domain, name=DOMAIN_NAMES[domain])
                for domain in allowed_domains
            ],
            departments=[
                staff_schemas.DepartmentChoice(**row)
                for row in departments
                if row["department_id"] in allowed_ids
            ],
            default_domain=allowed_domains[0] if len(allowed_domains) == 1 else None,
            needs_department_assignment=False,
            needs_department_configuration=len({domain for domain, _ in scopes}) < len(managers),
            note="Báo cáo chỉ hiển thị các bộ dữ liệu đang hoạt động thuộc phòng phụ trách.",
        ),
        scopes,
    )
