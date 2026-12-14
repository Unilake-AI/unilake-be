"""Trang "Tổng quan" của nhân viên nhập liệu: hôm nay tôi cần làm gì?

Khác với trang của trưởng phòng (xem số liệu), nhân viên cần biết việc của mình:
1. Lần nạp nào đang lỗi mà chưa được sửa bằng lần nạp sau (mỗi bộ dữ liệu một dòng).
2. Phiếu lỗi nào đang giao cho mình.
3. Dữ liệu còn thiếu hoặc không khớp ở đâu (cùng bộ kiểm tra với tab "Độ đầy đủ & liên kết").
4. Từng bộ dữ liệu mình phụ trách đã cập nhật lúc nào, còn trong mốc cập nhật không.

Quy tắc "lỗi đã khắc phục" và "lâu chưa cập nhật" dùng chung với tab "Hoạt động nhập liệu" của trưởng
phòng (manager ingestion_summary) để hai bên luôn thấy cùng một con số.

Hàm ở đây là hàm thuần để dễ kiểm thử; phần đọc cơ sở dữ liệu nằm ở staff_workboard_repo.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from app.modules.manager.contracts import analytics_schemas, ingestion_summary

if TYPE_CHECKING:
    from collections.abc import Sequence

TOP_N = 10  # số dòng tối đa của mỗi danh sách; phần còn lại báo "và N khác"


class WorkboardFailure(BaseModel):
    """Một bộ dữ liệu có lần nạp mới nhất bị lỗi và chưa được sửa."""

    job_id: int
    file_name: str
    dataset_id: int
    dataset_name: str
    uploaded_by: str | None
    uploaded_at: datetime | None
    error_code: str | None
    error_text: str  # lý do bằng lời thường
    action: str  # việc nhân viên cần làm
    fallback_at: datetime | None  # hệ thống vẫn dùng dữ liệu của lần thành công này


class WorkboardIssue(BaseModel):
    issue_id: str
    title: str
    dataset_name: str | None
    status: str  # ASSIGNED: mình cần sửa; PENDING_VERIFICATION: đã sửa, chờ trưởng phòng xác minh
    created_at: datetime | None


class WorkboardGap(BaseModel):
    """Một phép kiểm tra đủ & khớp còn chỗ thiếu."""

    check_id: str
    problem_label: str
    affected: int
    total: int
    unit: str
    fix_hint: str
    impact: list[str] = Field(default_factory=list)


class StaffWorkboard(BaseModel):
    domain: str
    conclusion: list[str]
    open_failures: list[WorkboardFailure]
    issues: list[WorkboardIssue]  # tối đa TOP_N, phiếu cần sửa trước
    issues_assigned: int  # phiếu mình đang phải sửa
    issues_waiting: int  # phiếu đã sửa, chờ xác minh
    gaps: list[WorkboardGap]  # chỉ phép kiểm tra còn chỗ thiếu, nặng nhất trước
    checks_total: int  # số phép kiểm tra chạy được
    checks: list[analytics_schemas.DataCheckItem] = Field(default_factory=list)  # cả phép đạt
    datasets: list[analytics_schemas.IngestionDatasetStatus]
    stale_datasets: int


def failing_gaps(checks: Sequence[analytics_schemas.DataCheckItem]) -> list[WorkboardGap]:
    """Phép kiểm tra còn chỗ thiếu, xếp theo tỷ lệ bị ảnh hưởng (nặng nhất trước)."""
    failing = [c for c in checks if c.affected and c.total]
    failing.sort(key=lambda c: (-(c.affected or 0) / (c.total or 1), c.problem_label))
    return [
        WorkboardGap(
            check_id=c.check_id,
            problem_label=c.problem_label,
            affected=c.affected or 0,
            total=c.total or 0,
            unit=c.unit,
            fix_hint=c.fix_hint,
            impact=c.impact,
        )
        for c in failing
    ]


def _count(n: int, unit: str) -> str:
    return f"{n} {unit}"


def build_workboard(
    domain: str,
    attempts: Sequence[ingestion_summary.Attempt],
    datasets: Sequence[ingestion_summary.DatasetRef],
    checks: Sequence[analytics_schemas.DataCheckItem],
    issues: Sequence[WorkboardIssue],
    *,
    now: datetime | None = None,
) -> StaffWorkboard:
    # Lỗi treo và tình trạng từng bộ: tính đúng như tab "Hoạt động nhập liệu" của trưởng phòng.
    summary = ingestion_summary.build_summary(attempts, datasets, now=now)
    failures = [
        WorkboardFailure(
            **f.model_dump(exclude={"action"}),
            action=ingestion_summary.staff_action(f.error_code),
        )
        for f in summary.open_failures
    ]
    gaps = failing_gaps(checks)
    checks_total = sum(1 for c in checks if c.total is not None)
    assigned = [i for i in issues if i.status == "ASSIGNED"]
    waiting = [i for i in issues if i.status == "PENDING_VERIFICATION"]
    stale = [d for d in summary.datasets if d.is_stale]

    # --- Kết luận: việc phải làm trước, rồi tình trạng chung --------------------------------------
    conclusion: list[str] = []
    if failures:
        names = ", ".join(f.dataset_name for f in failures[:3])
        more = f" và {len(failures) - 3} bộ khác" if len(failures) > 3 else ""
        conclusion.append(f"{len(failures)} bộ dữ liệu đang lỗi cần nạp lại: {names}{more}.")
    if assigned:
        conclusion.append(f"Bạn có {_count(len(assigned), 'phiếu lỗi')} cần sửa.")
    if stale:
        names = ", ".join(d.dataset_name for d in stale[:3])
        more = f" và {len(stale) - 3} bộ khác" if len(stale) > 3 else ""
        conclusion.append(f"{len(stale)} bộ lâu chưa cập nhật: {names}{more}.")
    if gaps:
        conclusion.append(
            f"{len(gaps)}/{checks_total} phép kiểm tra còn thiếu dữ liệu; "
            f"nặng nhất: {gaps[0].problem_label} ({gaps[0].affected}/{gaps[0].total})."
        )
    if not conclusion:
        conclusion.append(
            f"Không có việc cần xử lý: cả {len(summary.datasets)} bộ dữ liệu đều nạp thành công "
            "và còn trong mốc cập nhật."
        )
    elif not failures:
        conclusion.insert(
            0, f"Cả {len(summary.datasets)} bộ dữ liệu đều nạp thành công lần gần nhất."
        )
    if waiting:
        conclusion.append(
            f"{_count(len(waiting), 'phiếu')} bạn đã sửa đang chờ trưởng phòng xác minh."
        )

    ordered = sorted(issues, key=lambda i: (i.status != "ASSIGNED", i.created_at is None))
    return StaffWorkboard(
        domain=domain,
        conclusion=conclusion,
        open_failures=failures,
        issues=ordered[:TOP_N],
        issues_assigned=len(assigned),
        issues_waiting=len(waiting),
        gaps=gaps,
        checks_total=checks_total,
        checks=list(checks),
        datasets=summary.datasets,
        stale_datasets=len(stale),
    )
