from __future__ import annotations

from app.repositories.manager_teaching_repo import fill_band, summarize_fill


def _row(code: str, enrolled: int, capacity: int | None) -> dict:
    return {
        "class_id": hash(code) % 10_000,
        "class_code": code,
        "course_code": "CS101",
        "course_name": "Nhập môn",
        "faculty_code": None,
        "faculty_name": None,
        "lecturer_name": None,
        "enrolled_count": enrolled,
        "max_capacity": capacity,
        "semester_label": "HK1",
        "academic_year": "2026-2027",
        "class_status": "OPEN",
        "fill_rate": None if not capacity else enrolled * 100.0 / capacity,
    }


def test_fill_band_edges() -> None:
    assert fill_band(None) == "no_capacity"
    assert fill_band(49.9) == "low"
    assert fill_band(50) == "mid"
    assert fill_band(90) == "full"
    assert fill_band(100) == "full"
    assert fill_band(100.1) == "over"


def test_summary_counts_bands_and_orders_attention() -> None:
    rows = [
        _row("A", 10, 40),  # 25% vắng
        _row("B", 18, 40),  # 45% vắng
        _row("C", 30, 40),  # 75%
        _row("D", 38, 40),  # 95% vừa đủ
        _row("E", 44, 40),  # 110% vượt
        _row("F", 5, None),  # chưa có sức chứa
    ]
    s = summarize_fill(rows)
    assert (s.low_count, s.mid_count, s.full_count, s.over_count) == (2, 1, 1, 1)
    assert s.no_capacity_count == 1
    assert s.class_count == 6
    # Lớp chưa có sức chứa không tính vào tỷ lệ chung: 140 / 200.
    assert s.avg_fill_rate == 70.0
    assert [i.class_code for i in s.attention] == ["E", "A", "B"]
    assert s.attention_total == 3
    assert s.attention[0].fill_rate == 110.0
