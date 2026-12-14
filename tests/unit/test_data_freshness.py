from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.data_freshness import days_since, stale_after_days
from app.repositories.manager_analytics_repo import _with_freshness


def _row(code: str, last: datetime | None) -> dict:
    return {
        "dataset_id": 1,
        "dataset_code": code,
        "dataset_name": code,
        "domain": "academic",
        "evaluated_records": 10,
        "valid_records": 10,
        "invalid_records": 0,
        "quarantined_records": 0,
        "open_issues": 0,
        "verified_issues": 0,
        "last_evaluation_time": last,
        "publication_status": "PUBLISHED",
        "gold_sync_status": "GOLD_UPDATED",
        "gold_updated": True,
    }


def test_reference_data_gets_longer_window() -> None:
    assert stale_after_days("PDT_KHOA") == 180
    assert stale_after_days("pdt_ket_qua_hoc_tap") == 30
    assert stale_after_days("HR_UNKNOWN") == 30


def test_days_since_handles_naive_and_none() -> None:
    now = datetime(2026, 12, 11, tzinfo=UTC)
    assert days_since(None, now) is None
    assert days_since(datetime(2026, 12, 1), now) == 10


def test_item_marks_stale_or_never_checked() -> None:
    now = datetime.now(UTC)
    fresh = _with_freshness(_row("PDT_KET_QUA_HOC_TAP", now - timedelta(days=5)))
    old = _with_freshness(_row("PDT_KET_QUA_HOC_TAP", now - timedelta(days=45)))
    catalog = _with_freshness(_row("PDT_KHOA", now - timedelta(days=45)))
    never = _with_freshness(_row("PDT_SINH_VIEN", None))
    assert (fresh.is_stale, fresh.days_since_evaluation) == (False, 5)
    assert old.is_stale is True
    assert catalog.is_stale is False
    assert never.is_stale is True
