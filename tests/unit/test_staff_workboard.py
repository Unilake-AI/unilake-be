"""Trang Tổng quan của nhân viên: việc cần làm, không lặp lỗi đã sửa."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.modules.manager.analytics_schemas import DataCheckItem
from app.modules.manager.ingestion_summary import Attempt, DatasetRef
from app.modules.staff.workboard import WorkboardIssue, build_workboard, failing_gaps

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)
DATASETS = [
    DatasetRef(1, "MAJOR", "Ngành đào tạo"),
    DatasetRef(2, "ENROLLMENT", "Đăng ký học phần"),
]


def _try(job_id, dataset_id, name, days_ago, status, error=None) -> Attempt:
    return Attempt(
        job_id=job_id,
        file_name=f"{name}.xlsx",
        dataset_id=dataset_id,
        dataset_name=name,
        uploaded_by="duc",
        uploaded_at=NOW - timedelta(days=days_ago),
        status=status,
        error_code=error,
        synced_records=10,
    )


def _check(check_id, affected, total, label) -> DataCheckItem:
    return DataCheckItem(
        check_id=check_id,
        category="completeness",
        title=label,
        problem_label=label,
        unit="mục",
        affected=affected,
        total=total,
        fix_hint="Sửa đi.",
    )


def test_only_unfixed_failures_become_tasks_with_staff_wording() -> None:
    attempts = [
        # Ngành lỗi hai lần rồi được nạp lại thành công: không còn là việc.
        _try(1, 1, "Ngành đào tạo", 3, "FAILED", "IMPORT_FACULTY_REIMPORT_REQUIRED"),
        _try(2, 1, "Ngành đào tạo", 3, "FAILED", "IMPORT_FACULTY_REIMPORT_REQUIRED"),
        _try(3, 1, "Ngành đào tạo", 2, "COMPLETED"),
        _try(4, 2, "Đăng ký học phần", 5, "COMPLETED"),
        _try(5, 2, "Đăng ký học phần", 1, "FAILED", "AUTO_PIPELINE_PROCESSING_FAILED"),
    ]
    board = build_workboard("academic", attempts, DATASETS, [], [], now=NOW)

    assert [f.job_id for f in board.open_failures] == [5]
    assert board.open_failures[0].action == "Báo quản trị viên kiểm tra, sau đó nạp lại tệp."
    assert board.conclusion[0] == "1 bộ dữ liệu đang lỗi cần nạp lại: Đăng ký học phần."


def test_issues_gaps_and_all_clear_conclusion() -> None:
    attempts = [
        _try(1, 1, "Ngành đào tạo", 1, "COMPLETED"),
        _try(2, 2, "Đăng ký học phần", 1, "COMPLETED"),
    ]
    clear = build_workboard("academic", attempts, DATASETS, [_check("a", 0, 5, "x")], [], now=NOW)
    assert clear.conclusion == [
        "Không có việc cần xử lý: cả 2 bộ dữ liệu đều nạp thành công và còn trong mốc cập nhật."
    ]

    issues = [
        WorkboardIssue(
            issue_id="i1",
            title="Sai mã",
            dataset_name=None,
            status="PENDING_VERIFICATION",
            created_at=NOW,
        ),
        WorkboardIssue(
            issue_id="i2", title="Thiếu điểm", dataset_name=None, status="ASSIGNED", created_at=NOW
        ),
    ]
    checks = [
        _check("a", 2, 10, "nhẹ"),
        _check("b", 9, 10, "nặng"),
        _check("c", None, None, "lỗi chạy"),
    ]
    board = build_workboard("academic", attempts, DATASETS, checks, issues, now=NOW)

    assert board.issues_assigned == 1
    assert board.issues_waiting == 1
    assert [i.issue_id for i in board.issues] == ["i2", "i1"]  # phiếu cần sửa trước
    assert [g.check_id for g in board.gaps] == ["b", "a"]  # nặng nhất trước
    assert board.checks_total == 2  # phép không chạy được không tính
    assert board.conclusion == [
        "Cả 2 bộ dữ liệu đều nạp thành công lần gần nhất.",
        "Bạn có 1 phiếu lỗi cần sửa.",
        "2/2 phép kiểm tra còn thiếu dữ liệu; nặng nhất: nặng (9/10).",
        "1 phiếu bạn đã sửa đang chờ trưởng phòng xác minh.",
    ]


def test_failing_gaps_skips_clean_and_unknown_checks() -> None:
    assert failing_gaps([_check("a", 0, 3, "x"), _check("b", None, None, "y")]) == []


def test_workboard_returns_passing_checks_too() -> None:
    checks = [_check("ok", 0, 5, "x"), _check("bad", 2, 5, "y")]
    board = build_workboard("academic", [], DATASETS, checks, [], now=NOW)
    assert [c.check_id for c in board.checks] == ["ok", "bad"]
    assert [g.check_id for g in board.gaps] == ["bad"]
