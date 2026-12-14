from __future__ import annotations

from datetime import date

from app.modules.manager.admissions_insights import build_insights

TODAY = date(2026, 7, 1)


def row(admission_id, year, major="CNTT", **values):
    base = {
        "admission_id": admission_id,
        "applicant_id": admission_id,
        "year_label": year,
        "major_code": major,
        "major_name": {"CNTT": "Công nghệ thông tin", "KTPM": "Kỹ thuật phần mềm"}[major],
        "method_code": "THPT",
        "method_name": "Điểm thi THPT",
        "preference_rank": 1,
        "application_date": date(int(year[:4]), 6, 1),
        "admission_score": None,
        "admission_status": "APPLIED",
        "enrollment_status": None,
        "enrollment_date": None,
        "full_name": f"Thí sinh {admission_id}",
        "province": None,
        "last_sync": None,
    }
    return base | values


def accepted(admission_id, year, score, enrollment=None, enrolled=None, **values):
    return row(
        admission_id,
        year,
        admission_status="ACCEPTED",
        admission_score=score,
        enrollment_status=enrollment,
        enrollment_date=enrolled,
        **values,
    )


ROWS = [
    # Năm trước: 2 hồ sơ CNTT, điểm trúng thấp nhất 20, xác nhận 1/1.
    accepted(1, "2025-2026", 20.0, "CONFIRMED", date(2025, 8, 10)),
    row(2, "2025-2026", admission_status="REJECTED", admission_score=15.5),
    # Năm nay
    accepted(3, "2026-2027", 22.4, "CONFIRMED", date(2026, 8, 5), province="Đồng Nai"),
    accepted(4, "2026-2027", 21.0, "DECLINED", province="Đồng Nai", preference_rank=2),
    accepted(5, "2026-2027", 24.0, province="TP. Hồ Chí Minh"),
    row(6, "2026-2027", "KTPM", admission_status="REJECTED", admission_score=17.2),
    row(
        7,
        "2026-2027",
        "KTPM",
        application_date=date(2026, 5, 20),
        method_code="HB",
        method_name="Xét học bạ",
    ),
    # Trùng lineage: cùng hồ sơ 3 xuất hiện hai lần, chỉ đếm một.
    accepted(3, "2026-2027", 22.4, "CONFIRMED", date(2026, 8, 5), province="Đồng Nai"),
]


def test_defaults_to_latest_year_and_compares_with_previous():
    result = build_insights(ROWS, None, TODAY)
    assert (result.selected_year, result.previous_year) == ("2026-2027", "2025-2026")
    t = result.totals
    assert (t.applications, t.decided, t.admitted, t.rejected, t.pending) == (5, 4, 3, 1, 1)
    assert (t.confirmed, t.declined, t.awaiting, t.first_choice) == (1, 1, 1, 4)
    assert result.previous_totals.applications == 2
    # Năm nay hồ sơ mới nhất 01/06 nên so với hồ sơ năm trước tới 01/06.
    assert (result.compare_until, result.previous_same_period) == (date(2026, 6, 1), 2)

    cntt = next(m for m in result.majors if m.major_code == "CNTT")
    assert (cntt.applications, cntt.previous_applications) == (3, 2)
    assert (cntt.min_admitted_score, cntt.previous_min_admitted_score) == (21.0, 20.0)
    assert cntt.previous_confirmation_rate == 100.0


def test_methods_provinces_scores_and_case_lists():
    result = build_insights(ROWS, "2026-2027", TODAY)
    assert [(m.method_code, m.applications, m.admitted) for m in result.methods] == [
        ("THPT", 4, 3),
        ("HB", 1, 0),
    ]
    assert [(p.province, p.applicants) for p in result.provinces] == [
        ("Đồng Nai", 2),
        ("TP. Hồ Chí Minh", 1),
    ]
    assert result.province_missing == 2
    # Chỉ THPT có hồ sơ đã có kết quả; điểm 17 → 24 liên tục, kể cả khoảng không có hồ sơ.
    assert [m.method_code for m in result.score_methods] == ["THPT"]
    thpt = result.score_methods[0]
    assert (thpt.bin_width, thpt.decided, thpt.admitted, thpt.min_admitted_score) == (1, 4, 3, 21.0)
    bins = {int(b.score_from): b for b in thpt.bins}
    assert sorted(bins) == list(range(17, 25))
    assert all(b.score_to == b.score_from + 1 for b in thpt.bins)
    assert (bins[17].rejected, bins[21].declined, bins[22].confirmed, bins[24].admitted) == (
        1,
        1,
        1,
        1,
    )
    assert [c.admission_id for c in result.pending_cases] == [7]
    assert result.pending_cases[0].days_waiting == 42
    assert [c.admission_id for c in result.awaiting_cases] == [5]
    assert [
        (s.year_label, [p.cumulative for p in s.points]) for s in result.confirmation_season
    ] == [
        ("2025-2026", [1]),
        ("2026-2027", [1]),
    ]


def test_compares_applications_with_same_period_last_year():
    rows = [
        row(1, "2025-2026", application_date=date(2025, 5, 1)),
        row(2, "2025-2026", application_date=date(2025, 7, 1)),
        row(3, "2026-2027", application_date=date(2026, 6, 15)),
    ]
    result = build_insights(rows, None, TODAY)
    assert result.previous_same_period == 1
    assert result.majors[0].previous_applications == 1
    assert result.previous_totals.applications == 2


def test_compare_year_can_be_any_other_year():
    rows = [
        row(1, "2024-2025", application_date=date(2024, 6, 1)),
        row(2, "2024-2025", application_date=date(2024, 6, 2)),
        row(3, "2025-2026", application_date=date(2025, 6, 1)),
        row(4, "2026-2027", application_date=date(2026, 6, 1)),
    ]
    result = build_insights(rows, "2026-2027", TODAY, compare_year="2024-2025")
    assert result.previous_year == "2024-2025"
    assert result.previous_totals.applications == 2
    # Năm so sánh trùng năm đang xem hoặc không tồn tại: quay về năm liền trước.
    assert build_insights(rows, "2026-2027", TODAY, "2026-2027").previous_year == "2025-2026"
    assert build_insights(rows, "2026-2027", TODAY, "1999-2000").previous_year == "2025-2026"


def test_major_years_cover_every_year():
    result = build_insights(ROWS, "2026-2027", TODAY)
    assert [
        (m.year_label, m.major_code, m.admitted, m.confirmed, m.declined)
        for m in result.major_years
    ] == [
        ("2025-2026", "CNTT", 1, 1, 0),
        ("2026-2027", "CNTT", 3, 1, 1),
    ]


def test_earliest_year_has_no_previous_and_empty_input_is_safe():
    result = build_insights(ROWS, "2025-2026", TODAY)
    assert result.previous_year is None
    assert result.previous_totals is None
    assert result.majors[0].previous_applications is None
    empty = build_insights([], None, TODAY)
    assert (empty.selected_year, empty.totals.applications, empty.score_methods) == (None, 0, [])


def test_score_bins_are_split_by_method_with_scale_based_width():
    """ĐGNL thang 1200 không được trộn với THPT thang 30 trên cùng một trục điểm."""
    dgnl = {"method_code": "DGNL", "method_name": "Đánh giá năng lực", "max_score": 1200}
    thpt = {"max_score": 30}
    rows = [
        accepted(1, "2026-2027", 18.25, "CONFIRMED", date(2026, 8, 1), **thpt),
        row(2, "2026-2027", admission_status="REJECTED", admission_score=15.0, **thpt),
        accepted(7, "2026-2027", 30.0, **thpt),  # điểm tối đa vào khoảng 29-30
        accepted(3, "2026-2027", 912.0, "DECLINED", **dgnl),
        accepted(4, "2026-2027", 987.0, "CONFIRMED", date(2026, 8, 2), **dgnl),
        row(5, "2026-2027", admission_status="REJECTED", admission_score=640.0, **dgnl),
        row(6, "2026-2027", admission_status="REJECTED", **dgnl),  # chưa có điểm
    ]
    result = build_insights(rows, None, TODAY)
    by_code = {m.method_code: m for m in result.score_methods}
    # ĐGNL nhiều hồ sơ có kết quả hơn nên đứng trước.
    assert [m.method_code for m in result.score_methods] == ["DGNL", "THPT"]  # 4 > 3 hồ sơ

    d = by_code["DGNL"]
    assert (d.max_score, d.bin_width, d.decided, d.admitted, d.score_missing) == (1200, 50, 4, 2, 1)
    assert d.min_admitted_score == 912.0
    assert [(b.score_from, b.score_to) for b in d.bins][:2] == [(600, 650), (650, 700)]
    assert (d.bins[-1].score_from, d.bins[-1].confirmed) == (950, 1)
    assert next(b for b in d.bins if b.score_from == 900).declined == 1
    assert next(b for b in d.bins if b.score_from == 600).rejected == 1

    t = by_code["THPT"]
    assert t.bin_width == 1
    assert [(b.score_from, b.score_to) for b in t.bins][-1] == (29, 30)
    assert [b.score_from for b in t.bins] == list(range(15, 30))
    assert (t.bins[3].confirmed, t.bins[-1].admitted) == (1, 1)
