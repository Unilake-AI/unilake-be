from __future__ import annotations

from app.repositories.business_distribution_repo import (
    OTHER,
    UNKNOWN,
    assess,
    score_bins,
    single,
    stacked,
)


def test_single_translates_merges_and_folds_tail_into_other():
    chart = single(
        "k",
        "T",
        "người",
        "horizontal",
        [("ACTIVE", 5), (None, 1), ("", 2), *[(f"P{i}", 10 - i) for i in range(9)]],
        top=3,
    )
    labels = [row.label for row in chart.rows]
    assert labels[:3] == ["P0", "P1", "P2"]
    assert labels[-2:] == [OTHER, UNKNOWN]
    assert chart.total == 5 + 3 + sum(10 - i for i in range(9))
    # "Chưa ghi" gom cả None lẫn chuỗi rỗng trước khi xếp hạng.
    assert UNKNOWN not in labels[:3]


def test_stacked_keeps_row_order_and_series_order():
    chart = stacked(
        "k",
        "T",
        "hồ sơ",
        "vertical",
        [("2024", "REJECTED", 2), ("2024", "ACCEPTED", 3), ("2025", "NEW", 1)],
        ["ACCEPTED", "APPLIED", "REJECTED"],
    )
    assert [row.label for row in chart.rows] == ["2024", "2025"]
    assert [series.key for series in chart.series] == ["ACCEPTED", "REJECTED", "NEW"]
    assert chart.series[0].label == "Trúng tuyển"
    assert chart.rows[0].values == {"REJECTED": 2, "ACCEPTED": 3}
    assert chart.total == 6


def test_score_bins_cover_zero_to_ten():
    bins = dict(score_bins([0, 7.4, 7.9, 10, None, 9.99]))
    assert bins["0-1"] == 1
    assert bins["7-8"] == 2
    assert bins["9-10"] == 2
    assert bins[None] == 1
    assert len(bins) == 11


def test_single_keeps_unknown_apart_from_other():
    chart = single(
        "k",
        "T",
        "thí sinh",
        "horizontal",
        [(None, 1), *[(f"P{i}", 9 - i) for i in range(4)]],
        top=2,
    )
    assert [row.label for row in chart.rows] == ["P0", "P1", OTHER, UNKNOWN]


def test_assess_flags_missing_coverage_and_concentration():
    chart = assess(
        single("k", "Phổ điểm", "lượt", "vertical", [*score_bins([8.2] * 30 + [5.0]), (None, 4)]),
        "điểm tổng kết",
        base=50,
        subject="lượt đăng ký",
        varied=True,
    )
    assert chart.missing == 4
    assert chart.warnings == [
        "4 lượt chưa có điểm tổng kết",
        "Chỉ 35/50 lượt đăng ký có điểm tổng kết",
        "97% lượt dồn vào nhóm “8-9”, kiểm tra lại cột nguồn",
    ]


def test_assess_is_quiet_on_clean_data():
    chart = assess(single("k", "T", "người", "horizontal", [("A", 10), ("B", 12)]), "khoa", base=22)
    assert chart.warnings == []
    assert chart.missing == 0
