"""Role dashboards with authenticated scope and an isolated read-only transaction."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user
from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES, UPLOAD_STAFF_DOMAINS
from app.dependencies import get_db
from app.modules.dashboard.role_catalog import REPORTS
from app.modules.dashboard.role_schemas import RoleDashboardFilters, RoleDashboardResponse
from app.repositories import role_dashboard_repo
from app.repositories.department_access_repo import active_department_choices, active_departments

router = APIRouter(tags=["role-dashboards"])
User = Annotated[dict[str, Any], Depends(get_current_user)]


async def dashboard_db(
    # use_cache=False: a session separate from authentication, so SET TRANSACTION
    # is the first statement of its transaction.
    db: Annotated[AsyncSession, Depends(get_db, use_cache=False)],
):
    try:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await db.execute(text("SET LOCAL statement_timeout = '8000ms'"))
        yield db
    except SQLAlchemyError:
        raise AppException("Không thể đọc dữ liệu dashboard", code="DASHBOARD_UNAVAILABLE", status_code=503) from None
    finally:
        await db.rollback()


DB = Annotated[AsyncSession, Depends(dashboard_db)]


async def authorize(db, user, audience, domain):
    roles = set(user.get("roles", []))
    if audience == "viewer":
        if "VIEWER" in roles:
            return "VIEWER", None
    else:
        role = f"{domain.upper()}_{audience.upper()}"
        if role in roles:
            code = {"hr": "PNS", "academic": "PDT", "admissions": "PTS"}[domain]
            if audience == "manager" and role in MANAGER_SCOPES:
                rows = await active_departments(db)
            elif audience == "staff" and role in UPLOAD_STAFF_DOMAINS:
                rows = await active_department_choices(db, int(user["sub"]))
            else:
                rows = []
            ids = tuple(r["department_id"] for r in rows if r["department_code"] == code)
            if ids:
                return role, ids
    raise AppException("Không có quyền dashboard của phòng ban này", code="DASHBOARD_SCOPE_REQUIRED", status_code=403)


def make_handler(audience, domain, report):
    async def handler(
        user: User, db: DB, response: Response,
        filters: Annotated[RoleDashboardFilters, Query()],
    ) -> RoleDashboardResponse:
        role, departments = await authorize(db, user, audience, domain)
        response.headers["Cache-Control"] = "no-store"
        return await role_dashboard_repo.read(
            db, audience=audience, domain=domain, report=report, role=role,
            departments=departments, filters=filters,
        )
    handler.__name__ = f"{audience}_{domain}_{report.replace('-', '_')}"
    return handler


for (audience, domain), reports in REPORTS.items():
    for report in reports:
        path = f"/{audience}/dashboard/{report}" if audience == "viewer" else f"/{audience}/{domain}/dashboard/{report}"
        router.add_api_route(path, make_handler(audience, domain, report), methods=["GET"], response_model=RoleDashboardResponse)
