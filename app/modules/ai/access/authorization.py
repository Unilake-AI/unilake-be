"""Unified AI Authorization Engine cho toàn bộ 9 roles của UniLake AI.

- Tái sử dụng live authentication (`get_current_user`), `active_roles`, `active_departments`,
  `active_department_choices` hiện có.
- Biểu diễn quyền dưới dạng `AuthorizedScope` có cấu trúc để ngăn ghép chéo quyền ở multi-role user.
- Không tin tưởng role/domain/dataset do client hoặc LLM cung cấp.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES, RoleCode
from app.dependencies import get_db
from app.modules.ai.access.domain_scope import (
    AuthorizedScope,
    load_all_active_dataset_ids_by_domain,
    load_authorized_dataset_ids,
)
from app.modules.ai.access.role_policy import (
    AI_ALLOWED_ROLES,
    ROLE_CAPABILITIES,
    ROLE_DATA_SOURCES,
    STAFF_ROLE_DOMAINS,
    AICapability,
    DataSourceClass,
)
from app.modules.ai.access.tool_permission import get_allowed_tools
from app.repositories.department_access_repo import (
    active_department_choices,
    active_departments,
    active_roles,
)

ALL_BUSINESS_DOMAINS = ("academic", "admissions", "hr")


@dataclass(frozen=True)
class AIAuthContext:
    """Ngữ cảnh phân quyền AI thống nhất đã được Backend xác thực cho cả 9 roles."""

    user_id: int
    roles: frozenset[RoleCode]
    allowed_domains: frozenset[str]
    department_ids: frozenset[int]
    allowed_dataset_ids: frozenset[int]
    authorized_scopes: tuple[AuthorizedScope, ...] = field(default_factory=tuple)
    allowed_capabilities: frozenset[AICapability] = field(default_factory=frozenset)
    allowed_data_sources: frozenset[DataSourceClass] = field(default_factory=frozenset)
    allowed_tools: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        # Tương thích ngược với Phase 1/2 unit tests khởi tạo AIAuthContext trực tiếp
        if not self.allowed_capabilities and self.roles:
            caps: set[AICapability] = set()
            sources: set[DataSourceClass] = set()
            for r in self.roles:
                caps.update(ROLE_CAPABILITIES.get(r, frozenset()))
                sources.update(ROLE_DATA_SOURCES.get(r, frozenset()))
            object.__setattr__(self, "allowed_capabilities", frozenset(caps))
            object.__setattr__(self, "allowed_data_sources", frozenset(sources))
        if not self.authorized_scopes and self.roles and self.allowed_domains:
            synthesized: list[AuthorizedScope] = []
            for r in self.roles:
                r_caps = ROLE_CAPABILITIES.get(r, frozenset())
                for d in sorted(self.allowed_domains):
                    synthesized.append(
                        AuthorizedScope(
                            role=r,
                            domain=d,
                            department_id=next(iter(self.department_ids), None),
                            dataset_ids=self.allowed_dataset_ids,
                            capabilities=r_caps,
                        )
                    )
            object.__setattr__(self, "authorized_scopes", tuple(synthesized))
        if not self.allowed_tools and self.roles:
            object.__setattr__(self, "allowed_tools", get_allowed_tools(self))

    def require_domain(self, domain: str) -> None:
        """Chặn truy vấn nếu domain nằm ngoài phạm vi được cấp quyền."""
        if domain not in self.allowed_domains:
            raise AppException(
                f"Bạn không có quyền truy cập dữ liệu AI thuộc lĩnh vực '{domain}'.",
                code="FORBIDDEN",
                status_code=403,
            )

    def require_dataset(self, dataset_id: int | None) -> None:
        """Chặn truy vấn nếu dataset_id không thuộc phạm vi được cấp quyền."""
        if dataset_id is not None and dataset_id not in self.allowed_dataset_ids:
            raise AppException(
                f"Bạn không có quyền truy cập dataset_id={dataset_id}.",
                code="FORBIDDEN",
                status_code=403,
            )

    def dataset_ids_for_domain(self, domain: str) -> frozenset[int]:
        """Lấy đúng tập dataset_id được cấp quyền riêng cho domain yêu cầu."""
        ids: set[int] = set()
        for scope in self.authorized_scopes:
            if scope.domain == domain:
                ids.update(scope.dataset_ids)
        return frozenset(ids) if ids else self.allowed_dataset_ids


async def build_ai_auth_context(
    db: AsyncSession,
    user: dict[str, Any],
) -> AIAuthContext:
    """Xây dựng AIAuthContext từ trạng thái xác thực live trên DB cho toàn bộ 9 roles."""
    user_id = int(user["sub"])
    try:
        live_roles = (await active_roles(db, user_id)).intersection(user.get("roles", []))
        departments = await active_departments(db)
    except SQLAlchemyError:
        raise AppException(
            "Không thể xác minh quyền AI từ cơ sở dữ liệu.",
            code="AI_AUTH_UNAVAILABLE",
            status_code=503,
        ) from None

    role_enums = frozenset(
        RoleCode(role) for role in live_roles if role in {r.value for r in AI_ALLOWED_ROLES}
    )
    if not role_enums:
        raise AppException(
            "Tài khoản không có vai trò hợp lệ để sử dụng UniLake AI.",
            code="FORBIDDEN",
            status_code=403,
        )

    dept_id_by_code = {row["department_code"]: int(row["department_id"]) for row in departments}
    scopes: list[AuthorizedScope] = []
    capabilities: set[AICapability] = set()
    data_sources: set[DataSourceClass] = set()

    # 1. Manager roles: gắn cứng theo (domain, department_code) trong MANAGER_SCOPES
    for role in role_enums:
        capabilities.update(ROLE_CAPABILITIES.get(role, frozenset()))
        data_sources.update(ROLE_DATA_SOURCES.get(role, frozenset()))

        if role in MANAGER_SCOPES:
            domain, dept_code = MANAGER_SCOPES[role]
            dept_id = dept_id_by_code.get(dept_code)
            if dept_id is not None:
                ds_ids = await load_authorized_dataset_ids(db, ((domain, dept_id),))
                scopes.append(
                    AuthorizedScope(
                        role=role,
                        domain=domain,
                        department_id=dept_id,
                        dataset_ids=ds_ids,
                        capabilities=ROLE_CAPABILITIES[role],
                    )
                )

    # 2. Staff roles: yêu cầu có active Assignment thuộc đúng phòng ban
    staff_roles = [r for r in role_enums if r in STAFF_ROLE_DOMAINS]
    if staff_roles:
        try:
            staff_depts = await active_department_choices(db, user_id)
        except SQLAlchemyError:
            raise AppException(
                "Không thể xác minh phòng ban công tác của nhân viên.",
                code="AI_AUTH_UNAVAILABLE",
                status_code=503,
            ) from None
        staff_dept_codes = {d["department_code"]: int(d["department_id"]) for d in staff_depts}
        for role in staff_roles:
            domain, dept_code = STAFF_ROLE_DOMAINS[role]
            dept_id = staff_dept_codes.get(dept_code)
            if dept_id is not None:
                ds_ids = await load_authorized_dataset_ids(db, ((domain, dept_id),))
                scopes.append(
                    AuthorizedScope(
                        role=role,
                        domain=domain,
                        department_id=dept_id,
                        dataset_ids=ds_ids,
                        capabilities=ROLE_CAPABILITIES[role],
                    )
                )

    # 3. VIEWER (Hiệu trưởng): được đọc published Gold của cả 3 domain
    if RoleCode.VIEWER in role_enums:
        by_domain = await load_all_active_dataset_ids_by_domain(db, ALL_BUSINESS_DOMAINS)
        # Mart Gold được lọc theo owner_department_id, nên VIEWER phải mang đủ mọi phòng ban.
        # Trước đây chỉ lấy một phòng bất kỳ, khiến AI báo "chưa có dữ liệu" cho phân hệ
        # thuộc phòng khác (ví dụ sinh viên của Phòng Đào tạo).
        all_dept_ids = sorted({int(row["department_id"]) for row in departments})
        for domain in ALL_BUSINESS_DOMAINS:
            for dept_id in all_dept_ids or [None]:
                scopes.append(
                    AuthorizedScope(
                        role=RoleCode.VIEWER,
                        domain=domain,
                        department_id=dept_id,
                        dataset_ids=by_domain.get(domain, frozenset()),
                        capabilities=ROLE_CAPABILITIES[RoleCode.VIEWER],
                    )
                )

    allowed_domains = frozenset(s.domain for s in scopes)
    department_ids = frozenset(s.department_id for s in scopes if s.department_id is not None)
    allowed_dataset_ids = (
        frozenset().union(*(s.dataset_ids for s in scopes)) if scopes else frozenset()
    )

    ctx = AIAuthContext(
        user_id=user_id,
        roles=role_enums,
        allowed_domains=allowed_domains,
        department_ids=department_ids,
        allowed_dataset_ids=allowed_dataset_ids,
        authorized_scopes=tuple(scopes),
        allowed_capabilities=frozenset(capabilities),
        allowed_data_sources=frozenset(data_sources),
    )
    return AIAuthContext(
        user_id=ctx.user_id,
        roles=ctx.roles,
        allowed_domains=ctx.allowed_domains,
        department_ids=ctx.department_ids,
        allowed_dataset_ids=ctx.allowed_dataset_ids,
        authorized_scopes=ctx.authorized_scopes,
        allowed_capabilities=ctx.allowed_capabilities,
        allowed_data_sources=ctx.allowed_data_sources,
        allowed_tools=get_allowed_tools(ctx),
    )


async def get_ai_auth_context(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(get_current_user),
) -> AIAuthContext:
    """FastAPI dependency trả về AIAuthContext đã xác thực cho cả 9 roles."""
    return await build_ai_auth_context(db, user)
