"""Đọc dữ liệu cho trang Tổng quan của nhân viên (xem app/modules/staff/workboard.py)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, true

from app.modules.datasources.models import Dataset
from app.modules.manager.contracts import ingestion_summary
from app.modules.pipeline.models import DATA_QUALITY_ISSUES
from app.modules.staff.workboard import StaffWorkboard, WorkboardIssue, build_workboard
from app.repositories import manager_analytics_repo, manager_data_checks_repo
from app.repositories.staff_business_repo import scope

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

# Phiếu còn việc: ASSIGNED (nhân viên cần sửa), PENDING_VERIFICATION (đã sửa, chờ xác minh).
OPEN_ISSUE_STATUSES = ("ASSIGNED", "PENDING_VERIFICATION")


async def read_workboard(db: AsyncSession, user: dict, domain: str) -> StaffWorkboard:
    # Các phòng nhân viên được phân công trong mảng này; None = quyền toàn hệ thống.
    departments = await scope(db, user, domain)
    owned = Dataset.owner_department_id.in_(departments) if departments is not None else true()

    datasets = [
        ingestion_summary.DatasetRef(int(r[0]), str(r[1]), str(r[2]))
        for r in (
            await db.execute(
                select(Dataset.dataset_id, Dataset.dataset_code, Dataset.dataset_name).where(
                    Dataset.status == "ACTIVE", Dataset.domain == domain, owned
                )
            )
        ).all()
    ]
    # Mọi lần nạp của các bộ này, kể cả do đồng nghiệp nạp: lỗi của bộ dữ liệu là việc chung.
    attempts = await manager_analytics_repo.ingestion_attempts(db, owned, domain)
    checks = await manager_data_checks_repo.run_checks(db, domain)

    issue = DATA_QUALITY_ISSUES.c
    issue_rows = (
        await db.execute(
            select(
                issue.issue_id, issue.title, issue.status, issue.created_at, Dataset.dataset_name
            )
            .outerjoin(Dataset, Dataset.dataset_id == issue.dataset_id)
            .where(
                issue.domain == domain,
                issue.assignee_user_id == int(user["sub"]),
                issue.status.in_(OPEN_ISSUE_STATUSES),
            )
            .order_by(issue.created_at.desc())
        )
    ).mappings()
    issues = [
        WorkboardIssue(
            issue_id=str(r["issue_id"]),
            title=r["title"],
            dataset_name=r["dataset_name"],
            status=r["status"],
            created_at=r["created_at"],
        )
        for r in issue_rows
    ]
    return build_workboard(domain, attempts, datasets, checks, issues)
