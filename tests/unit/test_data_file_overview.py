from __future__ import annotations

from datetime import datetime, timedelta

from app.repositories.data_file_overview_repo import group, summarize

START = datetime(2026, 12, 8, 9)


def row(job_id, dataset_id, status, minutes, **values):
    return {
        "job_id": job_id,
        "filename": f"tep_{job_id}.xlsx",
        "uploader": "duc",
        "uploaded_at": START + timedelta(minutes=minutes),
        "processing_status": status,
        "processing_error": "IMPORT_REQUIRED_FIELD" if status == "FAILED" else None,
        "error_message": None,
        "dataset_id": dataset_id,
        "dataset_name": f"Bộ {dataset_id}",
        "domain": "academic",
        "department_name": "Phòng Đào tạo",
        "rows": 3,
        "valid_rows": 3,
        "rows_to_fix": 0,
    } | values


def test_failures_fold_into_the_next_upload_of_the_same_dataset():
    rows = [
        row(1, 10, "FAILED", 0),
        row(2, 10, "FAILED", 5),
        row(3, 20, "FAILED", 6),  # bộ khác, không gộp
        row(4, 10, "COMPLETED", 10),
        row(5, 10, "COMPLETED", 20),
    ]
    items = group(rows)
    assert [i.job_id for i in items] == [5, 4, 3]
    success = items[1]
    assert [e.job_id for e in success.earlier] == [2, 1]
    assert not success.unresolved
    assert items[0].earlier == []
    assert items[2].unresolved


def test_trailing_failures_make_one_unresolved_row():
    rows = [
        row(1, 10, "COMPLETED", 0),
        row(2, 10, "FAILED", 5),
        row(3, 10, "FAILED", 9),
    ]
    items = group(rows)
    assert [i.job_id for i in items] == [3, 1]
    assert items[0].unresolved
    assert [e.job_id for e in items[0].earlier] == [2]
    assert items[0].error_code == "IMPORT_REQUIRED_FIELD"


def test_counts():
    rows = [
        row(1, 10, "FAILED", 0),
        row(2, 10, "NEEDS_FIX", 5, rows_to_fix=2),
        row(3, 20, "FAILED", 6),
    ]
    result = summarize(rows, 7)
    assert result.days == 7
    assert result.counts == {"files": 3, "failed": 2, "needs_fix": 1, "unresolved": 1}
