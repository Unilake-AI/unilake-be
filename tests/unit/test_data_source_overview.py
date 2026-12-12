from __future__ import annotations

from datetime import UTC, datetime

from app.repositories.data_source_overview_repo import summarize, to_item

NOW = datetime(2026, 12, 12, tzinfo=UTC)


def row(source_id, statuses=("SUCCESS",), system_type="UPLOAD", **values):
    base = {
        "data_source_id": source_id,
        "source_name": f"UPLOAD_{source_id}_EXCEL",
        "source_type": "EXCEL",
        "connection_type": "UPLOAD",
        "location": None,
        "is_active": True,
        "ingestion_count": len(statuses),
        "created_at": NOW,
        "source_system_id": 1,
        "system_name": "Tệp tải lên - Đào tạo",
        "system_type": system_type,
        "dataset_id": source_id,
        "dataset_name": f"Bộ {source_id}",
        "dataset_code": f"PDT_{source_id}",
        "domain": "academic",
        "department_name": "Phòng Đào tạo",
        "recent_statuses": list(statuses),
        "last_run_at": NOW,
        "last_error": None,
    }
    return base | values


def test_upload_and_connection_kinds_and_failing_flag():
    upload = to_item(row(1))
    assert upload.kind == "upload"
    assert not upload.failing
    db = to_item(row(2, ("FAILED", "SUCCESS"), system_type="POSTGRESQL"))
    assert db.kind == "connection"
    assert db.failing
    # Lần gần nhất thành công thì không tính là hỏng dù trước đó có lỗi.
    assert not to_item(row(3, ("SUCCESS", "FAILED"))).failing
    never = to_item(row(4, (), recent_statuses=None))
    assert never.recent_statuses == []
    assert not never.failing


def test_summary_counts_and_puts_failing_then_inactive_last():
    items = [
        to_item(row(1, dataset_name="B")),
        to_item(row(2, is_active=False, dataset_name="A")),
        to_item(row(3, ("FAILED",), system_type="REST_API", dataset_name="C")),
    ]
    result = summarize(items)
    assert [i.data_source_id for i in result.items] == [3, 1, 2]
    assert result.counts == {
        "systems": 1,
        "total": 3,
        "active": 2,
        "inactive": 1,
        "failing": 1,
        "connection": 1,
        "upload": 2,
    }
