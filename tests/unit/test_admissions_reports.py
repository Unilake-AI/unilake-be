from __future__ import annotations

from datetime import UTC, datetime

from tests.unit.test_admissions_insights import ROWS, TODAY

from app.modules.manager import admissions_reports as reports
from app.modules.manager.admissions_insights import build_insights
from app.modules.manager.report_document import render_pdf

NOW = datetime(2026, 7, 1, 8, tzinfo=UTC)


def insights(year=None, compare=None):
    return build_insights(ROWS, year, TODAY, compare)


def test_season_report_compares_with_same_period_and_lists_majors():
    report = reports.build_season_report(
        insights(), department="Phòng Tuyển sinh", filter_label=None, now=NOW
    )
    assert report.title == "Báo cáo mùa tuyển sinh"
    assert report.period_label == "Năm 2026-2027 · so với năm 2025-2026"
    assert report.conclusion[0].startswith("Năm 2026-2027: 5 hồ sơ của 5 thí sinh")
    assert "cùng kỳ năm 2025-2026" in report.conclusion[0]
    majors = report.sections[0].table
    assert [r[0] for r in majors.rows] == ["Công nghệ thông tin", "Kỹ thuật phần mềm"]
    assert majors.rows[0][1:4] == ["3", "2", "+50%"]
    assert report.sections[2].bands[0].label == "Đồng Nai"
    assert render_pdf(report).startswith(b"%PDF")


def test_results_report_counts_decided_pending_and_cutoff_change():
    report = reports.build_results_report(insights(), department="Phòng Tuyển sinh", now=NOW)
    assert report.conclusion[0] == "Đã có kết quả 4/5 hồ sơ (80%)."
    assert report.conclusion[1] == "Trúng tuyển 3, tỷ lệ 75% (năm 2025-2026: 50%)."
    assert report.conclusion[2].startswith("Còn 1 hồ sơ chưa có kết quả")
    cutoff = report.sections[1].table
    cntt = next(r for r in cutoff.rows if r[0] == "Công nghệ thông tin")
    assert cntt[1:] == ["20", "21", "▲ 1 điểm"]
    assert report.sections[3].table.rows[0][0] == "Thí sinh 7"


def test_enrollment_report_rates_and_awaiting_list():
    report = reports.build_enrollment_report(insights(), department="Phòng Tuyển sinh", now=NOW)
    assert report.conclusion[0] == (
        "3 thí sinh trúng tuyển; 1 đã xác nhận nhập học (33,3%, năm 2025-2026: 100%)."
    )
    majors = report.sections[0].table
    assert majors.rows[0][0] == "Công nghệ thông tin"
    assert majors.rows[0][-1] == "▼ 66,7 điểm %"
    assert [r[0] for r in report.sections[2].table.rows] == ["Thí sinh 5"]
    assert render_pdf(report).startswith(b"%PDF")


def test_reports_without_data_say_so():
    empty = build_insights([], None, TODAY)
    for build in reports.BUILDERS.values():
        report = build(empty, department="Phòng Tuyển sinh", now=NOW)
        assert report.conclusion == ["Chưa có hồ sơ tuyển sinh đã công bố trong phạm vi đang chọn."]
        assert report.sections == []
        assert render_pdf(report).startswith(b"%PDF")


def test_lists_pick_rows_of_one_year_without_duplicates():
    year = reports.list_year(ROWS, None)
    assert year == "2026-2027"
    counts = {kind: reports.build_list(ROWS, kind, year)[1] for kind in reports.LIST_TITLES}
    assert counts == {
        "applications": 5,
        "results": 4,
        "enrollment": 3,
        "pending": 1,
        "awaiting": 1,
    }
    rows, _ = reports.build_list(ROWS, "enrollment", year)
    assert len(rows[0]) == len(reports.LIST_COLUMNS)
    declined = next(r for r in rows if r[0] == "Thí sinh 4")
    assert declined[6:8] == ["Trúng tuyển", "Từ chối"]
    assert reports.build_list(ROWS, "applications", "2025-2026")[1] == 2
    assert reports.list_year(ROWS, "1999-2000") == "2026-2027"


def test_change_helpers():
    assert reports.change_pct(12, 10) == "+20%"
    assert reports.change_pct(8, 10) == "-20%"
    assert reports.change_pct(5, None) == "—"
    assert reports.change_points(62.07, 75.24, "điểm %") == "▼ 13,2 điểm %"
    assert reports.change_points(21.41, 20.0, "điểm") == "▲ 1,41 điểm"
    assert reports.change_points(20, 20, "điểm") == "Không đổi"
