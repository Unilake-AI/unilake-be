"""Nội dung các báo cáo định kỳ mới: Tổ chức giảng dạy, Quy mô đào tạo, Chất lượng dữ liệu.

Hàm dựng báo cáo là hàm thuần nên test bằng dữ liệu dựng tay, không cần cơ sở dữ liệu.
"""

from __future__ import annotations

from datetime import UTC, datetime

from tests.unit.test_semester_report import _check

from app.modules.manager.analytics_schemas import (
    BreakdownItem,
    CurriculumProgramItem,
    DatasetQualitySummaryItem,
    ManagerChart,
    ManagerDashboardResponse,
    ManagerMetricValue,
    TeachingCourseItem,
    TeachingFillSummary,
    TeachingLecturerItem,
    TeachingSectionItem,
)
from app.modules.manager.quality_report import build_quality_report, dataset_problems
from app.modules.manager.report_document import render_pdf
from app.modules.manager.scale_report import build_scale_report, cohort_trend
from app.modules.manager.teaching_report import build_teaching_report
from app.modules.staff.contracts import schemas as staff_schemas

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)


# --- Tổ chức giảng dạy -------------------------------------------------------------------------


def _section(code: str, enrolled: int, capacity: int, lecturer: str | None = "GV A"):
    return TeachingSectionItem(
        class_id=1,
        class_code=code,
        course_code="HP1",
        course_name="Cơ sở dữ liệu",
        faculty_code="CNTT",
        faculty_name="Khoa CNTT",
        lecturer_name=lecturer,
        enrolled_count=enrolled,
        max_capacity=capacity,
        semester_label="HK1",
        academic_year="2026-2027",
        class_status="OPEN",
        fill_rate=round(enrolled * 100 / capacity, 1),
    )


def _fill(low=0, mid=0, full=0, over=0, attention=(), enrolled=0, capacity=0, no_capacity=0):
    return TeachingFillSummary(
        low_threshold=50,
        full_threshold=90,
        class_count=low + mid + full + over + no_capacity,
        no_capacity_count=no_capacity,
        enrolled_total=enrolled,
        capacity_total=capacity,
        avg_fill_rate=round(enrolled * 100 / capacity, 1) if capacity else None,
        low_count=low,
        mid_count=mid,
        full_count=full,
        over_count=over,
        attention=list(attention),
        attention_total=len(attention),
    )


def _lecturer(name: str, classes: int) -> TeachingLecturerItem:
    return TeachingLecturerItem(
        lecturer_id=classes,
        employee_code=None,
        lecturer_name=name,
        classes_count=classes,
        assigned_enrollments_count=classes * 30,
    )


def _teaching(**overrides):
    args = {
        "fill": _fill(full=4, enrolled=150, capacity=160),
        "unassigned": [],
        "unassigned_total": 0,
        "lecturers": [_lecturer("GV A", 2), _lecturer("GV B", 2)],
        "lecturer_total": 2,
        "courses": [
            TeachingCourseItem(
                course_code="HP1",
                course_name="Cơ sở dữ liệu",
                section_count=4,
                enrollment_count=150,
                unique_students=150,
            )
        ],
        "course_total": 1,
        "checks": [],
        "department": "Phòng Đào tạo",
        "period_label": "HK1 · 2026-2027",
        "now": NOW,
    }
    return build_teaching_report(**(args | overrides))


def test_teaching_report_names_problems_and_busy_lecturer() -> None:
    over = _section("L1", 50, 40)
    empty = _section("L2", 5, 40, lecturer=None)
    report = _teaching(
        fill=_fill(low=3, full=1, over=1, attention=[over, empty], enrolled=120, capacity=200),
        unassigned=[empty],
        unassigned_total=1,
        lecturers=[_lecturer("GV Bận", 6), _lecturer("GV B", 1), _lecturer("GV C", 1)],
        lecturer_total=3,
        checks=[_check("class_without_capacity", 2, 7)],
    )
    assert report.kind == "teaching"
    # Quá nửa số lớp vắng nên có gợi ý việc cần làm.
    assert report.conclusion[0] == (
        "Trung bình lớp lấp 60% sức chứa (120/200 chỗ); 1 lớp vượt sức chứa, 3/5 lớp lấp dưới "
        "50%. Nên xem có gộp lớp hoặc giảm sức chứa khai báo được không."
    )
    assert report.conclusion[1] == "1/5 lớp chưa có giảng viên."
    # Trung bình (6+1+1)/3 = 2,7 lớp; 6 lớp ≥ 1,5 lần nên nêu tên.
    assert report.conclusion[2].startswith("GV Bận dạy 6 lớp, gấp 2,2 lần trung bình (2,7")
    fill = report.sections[0]
    assert [b.count for b in fill.bands] == [3, 0, 1, 1]
    assert fill.table
    assert fill.table.rows[0][1] == "GV A"
    assert report.sections[1].table
    assert report.sections[1].table.rows[0][1] == "Khoa CNTT"
    # Giảng viên chưa gắn khoa nên bảng không in cột "Khoa".
    assert report.sections[2].table
    assert report.sections[2].table.columns[-1] == "Lượt sinh viên"
    assert len(report.data_warnings) == 1


def test_teaching_report_all_good() -> None:
    report = _teaching()
    assert report.conclusion == [
        "Trung bình lớp lấp 93,8% sức chứa (150/160 chỗ); không lớp nào vắng hay vượt.",
        "Cả 4 lớp đều đã có giảng viên.",
        "2 giảng viên, trung bình 2,0 lớp mỗi người; phân công khá đều.",
    ]
    assert report.sections[3].takeaway.startswith("Đông nhất là Cơ sở dữ liệu với 150 lượt")


def test_teaching_report_without_capacity() -> None:
    report = _teaching(fill=_fill(no_capacity=3))
    assert report.conclusion[0].startswith("Chưa lớp nào khai báo sức chứa")
    assert "3 lớp chưa khai báo sức chứa" in report.data_warnings[-1]


# --- Quy mô đào tạo ----------------------------------------------------------------------------


def _metric(key: str, value: int | None) -> ManagerMetricValue:
    return ManagerMetricValue(
        metric_key=key,
        business_label=key,
        business_definition="",
        counting_unit="",
        unit_label="",
        data_source="",
        aggregation_formula="",
        supported_filters=[],
        required_permissions=[],
        value=value,
        availability_status="AVAILABLE" if value is not None else "NO_DATA",
    )


def _chart(chart_id: str, items: dict[str, int]) -> ManagerChart:
    return ManagerChart(
        chart_id=chart_id,
        label=chart_id,
        counting_unit="",
        unit_label="",
        data_source="",
        items=[BreakdownItem(key=k, label=k, value=v) for k, v in items.items()],
    )


def _dashboard(cohorts: dict[str, int]) -> ManagerDashboardResponse:
    return ManagerDashboardResponse(
        domain="academic",
        dataset_id=None,
        data_freshness=None,
        filters=[],
        metrics=[
            _metric("unique_students", 100),
            _metric("active_students", 90),
            _metric("enrolled_students_in_period", None),
        ],
        charts=[
            _chart("students_by_faculty", {"Khoa CNTT": 80, "Khoa Kinh tế": 20}),
            _chart("students_by_major", {"KTPM": 50, "HTTT": 30, "Kế toán": 20}),
            _chart("students_by_cohort", cohorts),
        ],
    )


def _program(code: str, students: int) -> CurriculumProgramItem:
    return CurriculumProgramItem(
        program_code=code,
        program_name=f"Chương trình {code}",
        faculty_name="Khoa CNTT",
        status="ACTIVE",
        curriculum_count=1,
        current_curriculum="2026",
        course_count=0,
        required_course_count=0,
        total_credits=0,
        student_count=students,
        active_student_count=students,
    )


def test_scale_report_concludes_from_dashboard() -> None:
    report = build_scale_report(
        dashboard=_dashboard({"2025": 60, "2026": 40}),
        programs=[_program("P1", 100), _program("P2", 0)],
        checks=[],
        department="Phòng Đào tạo",
        period_label="HK1 · 2026-2027",
        now=NOW,
    )
    assert report.conclusion == [
        "Phòng đang quản lý 100 sinh viên, 90 đang học (90%).",
        "Khoa CNTT đông nhất với 80 sinh viên (80%); 2 khoa có sinh viên.",
        "Khóa 2026 có 40 sinh viên, giảm 20 (33,3%) so với khóa 2025.",
        "1/2 chương trình đào tạo chưa có sinh viên nào.",
    ]
    # Chỉ số chưa tính được thì ghi "—", không đoán là 0.
    assert report.kpis[1].value == "—"
    assert report.sections[0].table
    assert report.sections[0].table.rows[0] == [
        "Khoa CNTT",
        "80",
        "80%",
    ]
    idle = report.sections[3].table
    assert idle
    assert idle.rows[0][0] == "Chương trình P2 (P2)"


def test_cohort_trend_edge_cases() -> None:
    one = [BreakdownItem(key="2026", label="2026", value=10)]
    assert cohort_trend([]) == "Chưa có số liệu khóa tuyển sinh."
    assert "chưa so sánh được" in cohort_trend(one)
    same = [*one, BreakdownItem(key="2025", label="2025", value=10)]
    assert cohort_trend(same) == "Khóa 2026 bằng khóa 2025: 10 sinh viên."


# --- Chất lượng dữ liệu ------------------------------------------------------------------------


def _dataset(name: str, **kw) -> DatasetQualitySummaryItem:
    base = {
        "dataset_id": 1,
        "dataset_code": name,
        "dataset_name": name,
        "domain": "academic",
        "evaluated_records": 100,
        "valid_records": 100,
        "invalid_records": 0,
        "quarantined_records": 0,
        "open_issues": 0,
        "verified_issues": 0,
        "last_evaluation_time": NOW,
        "publication_status": "PUBLISHED",
        "gold_sync_status": "SYNCED",
        "gold_updated": True,
    }
    return DatasetQualitySummaryItem(**(base | kw))


def test_dataset_problems_match_supervision_rules() -> None:
    assert dataset_problems(_dataset("Sạch")) == []
    row = _dataset(
        "Bẩn",
        invalid_records=3,
        open_issues=1,
        gold_updated=False,
        is_stale=True,
        days_since_evaluation=40,
    )
    assert dataset_problems(row) == [
        "3 dòng lỗi",
        "1 phiếu lỗi đang mở",
        "chưa công bố cho báo cáo và AI",
        "40 ngày chưa cập nhật (mốc 30 ngày)",
    ]


def test_quality_report_puts_urgent_work_first() -> None:
    report = build_quality_report(
        datasets=[
            _dataset("Sạch"),
            _dataset("Cũ", is_stale=True, days_since_evaluation=40),
            _dataset("Lỗi", invalid_records=5, valid_records=95),
        ],
        checks=[_check("course_without_curriculum", 12, 12), _check("grade_out_of_range", 0, 9)],
        issues=staff_schemas.IssueStats(total=4, assigned=1, pending_verification=2, verified=1),
        department="Phòng Đào tạo",
        now=NOW,
    )
    assert report.kind == "quality"
    assert report.period_label == "Tính đến 11/12/2026"
    assert report.conclusion == [
        "1/3 bộ dữ liệu đạt chuẩn; 2 bộ cần xử lý, nhiều việc nhất là Lỗi.",
        "1/2 phép kiểm tra độ đầy đủ và liên kết còn chỗ thiếu; nặng nhất: học phần chưa gắn "
        "chương trình đào tạo.",
        "2 phiếu lỗi đã sửa xong đang chờ xác minh; 1 phiếu đang được sửa.",
    ]
    rows = report.sections[0].table.rows if report.sections[0].table else []
    assert [r[0] for r in rows] == ["Lỗi", "Cũ"]
    assert rows[0][1] == "95%"
    assert [b.count for b in report.sections[2].bands] == [1, 2, 1]


def test_new_reports_render_pdf() -> None:
    quality = build_quality_report(
        datasets=[_dataset("Sinh viên")],
        checks=[],
        issues=staff_schemas.IssueStats(total=0, assigned=0, pending_verification=0, verified=0),
        department="Phòng Đào tạo",
        now=NOW,
    )
    for report in (_teaching(), quality):
        content = render_pdf(report)
        assert content.startswith(b"%PDF")
        assert len(content) > 5_000
