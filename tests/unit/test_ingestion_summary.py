"""Tổng hợp Hoạt động nhập liệu: lần lỗi nào đã khắc phục, lần nào còn treo."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.modules.manager.ingestion_summary import (
    DEFAULT_ERROR,
    Attempt,
    DatasetRef,
    as_utc,
    build_summary,
    explain_error,
)

NOW = datetime(2026, 12, 11, 3, 0, tzinfo=UTC)


def _try(job_id, dataset_id, name, days_ago, status, error=None, rows=None) -> Attempt:
    return Attempt(
        job_id=job_id,
        file_name=f"{name}.xlsx",
        dataset_id=dataset_id,
        dataset_name=name,
        uploaded_by="duc",
        uploaded_at=NOW - timedelta(days=days_ago),
        status=status,
        error_code=error,
        synced_records=rows,
    )


DATASETS = [
    DatasetRef(1, "MAJOR", "Ngành đào tạo"),
    DatasetRef(2, "ENROLLMENT", "Đăng ký học phần"),
    DatasetRef(3, "GRADE", "Kết quả học tập"),
]


def test_failure_fixed_by_later_upload_is_not_open() -> None:
    attempts = [
        _try(1, 1, "Ngành đào tạo", 3, "FAILED", "IMPORT_FACULTY_REIMPORT_REQUIRED"),
        _try(2, 1, "Ngành đào tạo", 2, "COMPLETED", rows=3),
        _try(3, 2, "Đăng ký học phần", 6, "COMPLETED", rows=300),
        _try(4, 2, "Đăng ký học phần", 3, "FAILED", "AUTO_PIPELINE_PROCESSING_FAILED"),
        _try(5, 2, "Đăng ký học phần", 2, "FAILED", "AUTO_PIPELINE_PROCESSING_FAILED"),
        _try(6, 3, "Kết quả học tập", 1, "COMPLETED", rows=300),
    ]
    summary = build_summary(attempts, DATASETS, now=NOW)

    # Chỉ Đăng ký học phần còn lỗi treo, và chỉ giữ lần lỗi mới nhất.
    assert [f.job_id for f in summary.open_failures] == [5]
    failure = summary.open_failures[0]
    assert failure.error_text == "Bước xử lý tự động bị lỗi giữa chừng."
    assert failure.fallback_at == NOW - timedelta(days=6)

    assert summary.conclusion[0] == (
        "2/3 bộ dữ liệu nhập thành công ở lần gần nhất; Đăng ký học phần nhập lỗi ngày 09/12, "
        "hệ thống vẫn dùng dữ liệu ngày 05/12."
    )
    assert summary.conclusion[1] == (
        "7 ngày qua có 6 lượt nhập, 3 lượt thành công, 3 lượt lỗi (1 lượt đã được sửa bằng lần "
        "nhập sau)."
    )
    # Bộ có lỗi treo đứng đầu bảng tình trạng.
    assert summary.datasets[0].dataset_name == "Đăng ký học phần"
    assert summary.datasets[0].has_open_failure
    assert summary.datasets[0].last_success_rows == 300
    assert (summary.uploads_recent, summary.failed_recent, summary.uploaders_recent) == (6, 3, 1)


def test_dataset_never_uploaded_is_stale_and_named() -> None:
    attempts = [
        _try(1, 1, "Ngành đào tạo", 1, "COMPLETED", rows=3),
        _try(2, 2, "Đăng ký học phần", 1, "FAILED"),
        _try(3, 3, "Kết quả học tập", 2, "FAILED"),
    ]
    summary = build_summary(attempts, DATASETS, now=NOW)
    # Lỗi mới nhất nêu trước, bộ còn lại được nêu tên.
    assert summary.conclusion[0].endswith(
        "bộ này chưa có dữ liệu nào trong hệ thống. Kết quả học tập cũng đang lỗi."
    )
    # Hai bộ này đã được nêu là đang lỗi, chưa có dữ liệu: không nhắc lại là "lâu chưa cập nhật".
    assert len(summary.conclusion) == 2
    never = [d for d in summary.datasets if d.last_success_at is None]
    assert len(never) == 2
    assert all(d.is_stale for d in never)


def test_never_uploaded_dataset_is_not_called_successful_or_stale() -> None:
    attempts = [
        _try(1, 1, "Ngành đào tạo", 1, "COMPLETED", rows=3),
        _try(2, 2, "Đăng ký học phần", 40, "COMPLETED", rows=30),
    ]
    summary = build_summary(attempts, DATASETS, now=NOW)
    assert summary.conclusion[0] == (
        "2/3 bộ dữ liệu đã nhập thành công; Kết quả học tập chưa từng được nhập."
    )
    # Chỉ bộ đã có dữ liệu mà quá mốc mới là "lâu chưa cập nhật".
    assert summary.conclusion[-1] == "1 bộ lâu chưa được cập nhật: Đăng ký học phần."


def test_all_good_and_naive_timestamps() -> None:
    naive = Attempt(
        job_id=1,
        file_name="a.xlsx",
        dataset_id=1,
        dataset_name="Ngành đào tạo",
        uploaded_by=None,
        uploaded_at=as_utc(datetime(2026, 12, 10)),
        status="COMPLETED",
        error_code=None,
        synced_records=3,
    )
    summary = build_summary([naive], DATASETS[:1], now=NOW)
    assert summary.conclusion == [
        "Cả 1 bộ dữ liệu đều nhập thành công ở lần gần nhất.",
        "7 ngày qua có 1 lượt nhập, 1 lượt thành công.",
    ]
    assert as_utc(datetime(2026, 1, 1)).tzinfo is UTC


def test_unknown_error_code_has_default_text() -> None:
    assert explain_error("SOMETHING_NEW") == DEFAULT_ERROR
    assert explain_error(None) == DEFAULT_ERROR
