"""Báo cáo "Chất lượng dữ liệu" cho Phòng Đào tạo.

Trả lời ba câu hỏi:
1. Bộ dữ liệu nào chưa đạt chuẩn? (lỗi, dòng bị giữ lại, chưa công bố, lâu chưa cập nhật)
2. Dữ liệu đã đủ và khớp nhau chưa? (14 phép kiểm tra của tab "Độ đầy đủ & liên kết")
3. Phiếu lỗi đang ở đâu? (đang sửa, chờ trưởng phòng xác minh, đã xong)

Báo cáo không theo học kỳ: số liệu là tình trạng tại thời điểm tạo. Quy tắc "có vấn đề" giống hệt
trang "Giám sát dữ liệu" (`datasetProblems` ở giao diện) để hai nơi không nói khác nhau.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from app.modules.manager.report_document import (
    TOP_N,
    PeriodicReport,
    ReportBand,
    ReportKpi,
    ReportSection,
    ReportTable,
    fmt_num,
    fmt_pct,
    more_text,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.modules.manager.analytics_schemas import DataCheckItem, DatasetQualitySummaryItem
    from app.modules.staff.contracts import schemas as staff_schemas


def dataset_problems(row: DatasetQualitySummaryItem) -> list[str]:
    """Các vấn đề của một bộ dữ liệu, viết bằng lời; danh sách rỗng nghĩa là đạt chuẩn."""
    problems: list[str] = []
    if row.evaluated_records is None:
        problems.append("chưa được kiểm tra chất lượng")
    if row.invalid_records:
        problems.append(f"{fmt_num(row.invalid_records)} dòng lỗi")
    if row.quarantined_records:
        problems.append(f"{fmt_num(row.quarantined_records)} dòng bị giữ lại")
    if row.open_issues:
        problems.append(f"{fmt_num(row.open_issues)} phiếu lỗi đang mở")
    if not row.gold_updated:
        problems.append("chưa công bố cho báo cáo và AI")
    if row.is_stale and row.days_since_evaluation is not None:
        problems.append(
            f"{row.days_since_evaluation} ngày chưa cập nhật (mốc {row.stale_after_days} ngày)"
        )
    return problems


def _valid_rate(row: DatasetQualitySummaryItem) -> float | None:
    if not row.evaluated_records:
        return None
    return round((row.valid_records or 0) * 100 / row.evaluated_records, 1)


def build_quality_report(
    *,
    datasets: Sequence[DatasetQualitySummaryItem],
    checks: Sequence[DataCheckItem],
    issues: staff_schemas.IssueStats,
    department: str,
    now: datetime | None = None,
) -> PeriodicReport:
    generated = now or datetime.now(UTC)
    with_problems = [(d, dataset_problems(d)) for d in datasets]
    with_problems = [(d, p) for d, p in with_problems if p]
    # Bộ có dòng lỗi hoặc phiếu mở xếp trước: đó là việc cần làm ngay.
    with_problems.sort(
        key=lambda x: (-(x[0].invalid_records or 0) - x[0].open_issues, x[0].dataset_name)
    )
    clean = len(datasets) - len(with_problems)
    stale = sum(1 for d in datasets if d.is_stale)
    failing = [c for c in checks if (c.affected or 0) > 0]
    unchecked = [c for c in checks if c.affected is None]
    open_issues = issues.assigned + issues.pending_verification

    # --- Kết luận ---------------------------------------------------------------------------------
    conclusion = [
        f"{fmt_num(clean)}/{fmt_num(len(datasets))} bộ dữ liệu đạt chuẩn"
        + (
            f"; {fmt_num(len(with_problems))} bộ cần xử lý, nhiều việc nhất là "
            f"{with_problems[0][0].dataset_name}."
            if with_problems
            else "."
        ),
        (
            f"{fmt_num(len(failing))}/{fmt_num(len(checks))} phép kiểm tra độ đầy đủ và liên kết "
            f"còn chỗ thiếu; nặng nhất: {failing_sorted(failing)[0].problem_label}."
            if failing
            else f"Cả {fmt_num(len(checks))} phép kiểm tra độ đầy đủ và liên kết đều đạt."
        ),
        (
            f"{fmt_num(issues.pending_verification)} phiếu lỗi đã sửa xong đang chờ xác minh; "
            f"{fmt_num(issues.assigned)} phiếu đang được sửa."
            if open_issues
            else "Không còn phiếu lỗi nào đang mở."
        ),
    ]

    kpis = [
        ReportKpi(
            label="Bộ dữ liệu đạt chuẩn",
            value=f"{fmt_num(clean)}/{fmt_num(len(datasets))}",
            context=f"{fmt_num(stale)} bộ lâu chưa cập nhật",
        ),
        ReportKpi(
            label="Dòng lỗi chưa xử lý",
            value=fmt_num(sum(d.invalid_records or 0 for d in datasets)),
            context=f"{fmt_num(sum(d.quarantined_records or 0 for d in datasets))} dòng bị giữ lại",
        ),
        ReportKpi(
            label="Kiểm tra đủ & khớp",
            value=f"{fmt_num(len(checks) - len(failing) - len(unchecked))}/{fmt_num(len(checks))}",
            context=f"{fmt_num(len(failing))} phép còn chỗ thiếu",
        ),
        ReportKpi(
            label="Phiếu lỗi đang mở",
            value=fmt_num(open_issues),
            context=f"{fmt_num(issues.pending_verification)} chờ xác minh",
        ),
    ]

    sections = [
        ReportSection(
            key="datasets",
            title="Bộ dữ liệu nào chưa đạt chuẩn?",
            takeaway=conclusion[0],
            table=ReportTable(
                title="Bộ dữ liệu cần xử lý",
                columns=["Bộ dữ liệu", "Dòng hợp lệ", "Cần làm"],
                rows=[
                    [d.dataset_name, fmt_pct(_valid_rate(d)), "; ".join(p)]
                    for d, p in with_problems[:TOP_N]
                ],
                note=more_text(len(with_problems) - TOP_N, "bộ dữ liệu"),
                empty_text="Tất cả bộ dữ liệu đều đạt chuẩn.",
            ),
        ),
        ReportSection(
            key="checks",
            title="Dữ liệu đã đủ và khớp nhau chưa?",
            takeaway=conclusion[1],
            table=ReportTable(
                title="Chỗ còn thiếu hoặc không khớp",
                columns=["Vấn đề", "Bị ảnh hưởng", "Ảnh hưởng tới", "Cách sửa"],
                rows=[
                    [
                        c.problem_label[:1].upper() + c.problem_label[1:],
                        f"{fmt_num(c.affected or 0)}/{fmt_num(c.total or 0)} {c.unit}",
                        "; ".join(c.impact) or "—",
                        c.fix_hint,
                    ]
                    for c in failing_sorted(failing)[:TOP_N]
                ],
                note=more_text(len(failing) - TOP_N, "vấn đề"),
                empty_text="Không có chỗ thiếu hay không khớp.",
            ),
        ),
        ReportSection(
            key="issues",
            title="Phiếu lỗi đang ở đâu?",
            takeaway=conclusion[2],
            bands=[
                ReportBand(label="Đang sửa", count=issues.assigned, unit="phiếu"),
                ReportBand(
                    label="Chờ xác minh",
                    count=issues.pending_verification,
                    unit="phiếu",
                    tone="bad",
                ),
                ReportBand(label="Đã xác minh", count=issues.verified, unit="phiếu"),
            ],
        ),
    ]

    warnings = [f"Chưa chạy được phép kiểm tra: {c.title}" for c in unchecked]
    return PeriodicReport(
        kind="quality",
        title="Báo cáo chất lượng dữ liệu",
        department=department,
        period_label=f"Tính đến {generated:%d/%m/%Y}",
        faculty_label=None,
        published_at=None,
        generated_at=generated,
        conclusion=conclusion,
        kpis=kpis,
        sections=sections,
        data_warnings=warnings,
        thresholds_note=(
            "Bộ dữ liệu đạt chuẩn khi đã kiểm tra, không còn dòng lỗi, không có phiếu mở, đã công "
            "bố và còn trong mốc cập nhật (danh mục 180 ngày, dữ liệu khác 30 ngày). Các mốc đang "
            "ở mức thử nghiệm."
        ),
    )


def failing_sorted(failing: Sequence[DataCheckItem]) -> list[DataCheckItem]:
    """Phép kiểm tra lỗi, tỷ lệ bị ảnh hưởng cao nhất trước."""
    return sorted(
        failing,
        key=lambda c: (-(c.affected or 0) / (c.total or 1), c.check_id),
    )
