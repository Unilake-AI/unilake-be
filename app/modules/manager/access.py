"""Role manager hiện hành xác định trực tiếp phòng phụ trách."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES, UPLOAD_STAFF_DOMAINS, RoleCode
from app.modules.manager.schemas import ManagerContext
from app.modules.staff.contracts import schemas as staff_schemas
from app.repositories.department_access_repo import (
    active_department_choices,
    active_departments,
    active_roles,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

DOMAIN_NAMES = {"hr": "Nhân sự", "academic": "Đào tạo", "admissions": "Tuyển sinh"}
DEPARTMENT_BY_DOMAIN = dict(MANAGER_SCOPES.values())


@dataclass(frozen=True)
class ManagerAccess:
    context: ManagerContext
    # Ghép lĩnh vực/phòng theo role, không ghép chéo quyền khi có nhiều role.
    scopes: tuple[tuple[str, int], ...]
    all_datasets: bool = False

    @property
    def domains(self) -> tuple[str, ...]:
        if self.all_datasets:
            return tuple(DOMAIN_NAMES)
        return tuple(dict.fromkeys(domain for domain, _ in self.scopes))

    def require_scope(self, domain: str | None = None) -> None:
        if not self.domains or (domain is not None and domain not in self.domains):
            raise AppException(
                "Cần vai trò đọc dữ liệu phù hợp với phòng phụ trách",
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
    scopes = _department_scopes(managers.values(), departments)
    return _build_access(user_id, roles, departments, scopes, len(managers))


def _department_scopes(
    specs: Iterable[tuple[str, str]], departments: Iterable[dict[str, Any]]
) -> tuple[tuple[str, int], ...]:
    by_code = {row["department_code"]: row["department_id"] for row in departments}
    return tuple((domain, by_code[code]) for domain, code in specs if code in by_code)


def _build_access(
    user_id: int,
    roles: set[str],
    departments: Iterable[dict[str, Any]],
    scopes: tuple[tuple[str, int], ...],
    expected_domains: int,
    *,
    all_datasets: bool = False,
) -> ManagerAccess:
    allowed_ids = {department for _, department in scopes}
    allowed_domains = (
        tuple(DOMAIN_NAMES)
        if all_datasets
        else tuple(dict.fromkeys(domain for domain, _ in scopes))
    )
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
            needs_department_configuration=len(allowed_domains) < expected_domains,
            note="Báo cáo chỉ hiển thị các bộ dữ liệu đang hoạt động thuộc phòng phụ trách.",
        ),
        scopes,
        all_datasets=all_datasets,
    )


async def query_access(db: AsyncSession, user: dict[str, Any]) -> ManagerAccess:
    """Scope NLQ using current roles and active staff assignments."""
    user_id = int(user["sub"])
    roles = (await active_roles(db, user_id)).intersection(user.get("roles", []))
    if RoleCode.VIEWER in roles:
        return _build_access(user_id, roles, [], (), 0, all_datasets=True)

    manager_specs = [spec for role, spec in MANAGER_SCOPES.items() if role in roles]
    staff_specs = [
        (domain, DEPARTMENT_BY_DOMAIN[domain])
        for role, domain in UPLOAD_STAFF_DOMAINS.items()
        if role in roles
    ]
    manager_departments = await active_departments(db) if manager_specs else []
    staff_departments = await active_department_choices(db, user_id) if staff_specs else []
    scopes = tuple(
        dict.fromkeys(
            _department_scopes(manager_specs, manager_departments)
            + _department_scopes(staff_specs, staff_departments)
        )
    )
    departments = {row["department_id"]: row for row in [*manager_departments, *staff_departments]}
    access = _build_access(
        user_id, roles, departments.values(), scopes, len(set(manager_specs + staff_specs))
    )
    access.require_scope()
    return access
