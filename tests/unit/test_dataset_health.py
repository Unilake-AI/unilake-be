from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.repositories.dataset_health_repo import classify, summarize

NOW = datetime(2026, 12, 12, 8, tzinfo=UTC)


def row(name="Sinh viên", **values):
    base = {
        "dataset_id": 1,
        "dataset_code": "PDT_SINH_VIEN",
        "dataset_name": name,
        "domain": "academic",
        "status": "ACTIVE",
        "description": None,
        "created_at": NOW - timedelta(days=30),
        "department_name": "Phòng Đào tạo",
        "last_success_at": NOW - timedelta(days=2),
        "last_job_status": "SUCCESS",
        "last_job_at": NOW - timedelta(days=2),
        "last_job_error": None,
        "records": 200,
        "valid_records": 195,
        "open_issues": 0,
    }
    return base | values


def test_healthy_dataset_reports_valid_rate_and_age():
    item = classify(row(), NOW)
    assert item.health == "ok"
    assert item.valid_rate == 97.5
    assert item.days_since_success == 2


def test_open_issue_or_failed_last_job_needs_attention():
    assert classify(row(open_issues=2), NOW).health == "issues"
    assert classify(row(last_job_status="FAILED"), NOW).health == "issues"


def test_never_imported_and_stale_and_inactive():
    never = classify(
        row(last_success_at=None, last_job_status=None, records=None, valid_records=None), NOW
    )
    assert never.health == "never"
    assert never.valid_rate is None
    old = classify(row(last_success_at=NOW - timedelta(days=400)), NOW)
    assert old.health == "stale"
    assert classify(row(status="INACTIVE", open_issues=3), NOW).health == "inactive"


def test_summary_puts_problems_first_and_counts_each_state():
    items = [
        classify(row("A"), NOW),
        classify(row("B", last_success_at=None, last_job_status=None), NOW),
        classify(row("C", open_issues=1), NOW),
        classify(row("D", open_issues=4), NOW),
    ]
    result = summarize(items)
    assert [i.dataset_name for i in result.items] == ["D", "C", "B", "A"]
    assert result.counts == {
        "total": 4,
        "issues": 2,
        "stale": 0,
        "never": 1,
        "ok": 1,
        "inactive": 0,
    }
