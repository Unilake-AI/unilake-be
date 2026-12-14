from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from app.repositories.system_status_repo import (
    CHART_DAYS,
    DailyCount,
    ModelInUse,
    QueueStage,
    ServiceStatus,
    ai_conclusion,
    fill_days,
    ingestion_conclusion,
    services_conclusion,
    worker_state,
)

NOW = datetime(2026, 12, 11, 7, 5, tzinfo=UTC)


def service(key: str, state: str, seen: datetime | None = None) -> ServiceStatus:
    names = {"silver": "Tiến trình làm sạch dữ liệu", "gold": "Tiến trình tổng hợp số liệu"}
    return ServiceStatus(
        key=key,
        name=names.get(key, key),
        state=state,
        last_seen_at=seen,
        impact="Tệp mới sẽ không được làm sạch.",
    )


def stage(key: str, waiting: int = 0, failed: int = 0, oldest=None) -> QueueStage:
    return QueueStage(
        key=key, name=key, waiting=waiting, failed_24h=failed, oldest_waiting_at=oldest
    )


def test_worker_is_down_after_ninety_seconds_without_heartbeat():
    assert worker_state(NOW - timedelta(seconds=30), NOW) == "up"
    assert worker_state(NOW - timedelta(minutes=5), NOW) == "down"
    assert worker_state(None, NOW) == "unknown"


def test_services_conclusion_names_stopped_worker_with_local_time_and_impact():
    assert services_conclusion([service("api", "up")]) == "Mọi dịch vụ đang chạy."
    sentence = services_conclusion(
        [service("api", "up"), service("silver", "down", datetime(2026, 12, 11, 7, 5, tzinfo=UTC))]
    )
    assert sentence == (
        "Tiến trình làm sạch dữ liệu dừng từ 14:05 11/12, tệp mới sẽ không được làm sạch."
    )


def test_ingestion_conclusion_prioritises_queue_behind_stopped_worker():
    sentence, healthy = ingestion_conclusion(
        [stage("ingestion"), stage("silver", waiting=3)],
        [service("silver", "down", NOW)],
        NOW,
    )
    assert not healthy
    assert sentence.startswith("3 lượt đang chờ ở bước làm sạch")


def test_ingestion_conclusion_reports_failures_and_stuck_queue():
    sentence, healthy = ingestion_conclusion(
        [stage("ingestion", failed=1), stage("silver", failed=4)], [], NOW
    )
    assert (sentence, healthy) == (
        "5 lượt nạp lỗi trong 24 giờ qua, nhiều nhất ở bước làm sạch.",
        False,
    )
    stuck, _ = ingestion_conclusion(
        [stage("gold", waiting=1, oldest=NOW - timedelta(hours=2))], [], NOW
    )
    assert stuck.startswith("Có lượt chờ ở bước tổng hợp từ")
    assert ingestion_conclusion([stage("silver")], [], NOW) == (
        "Không có lượt nạp lỗi trong 24 giờ qua, hàng chờ trống.",
        True,
    )


def test_ai_conclusion_flags_mock_mode_missing_keys_and_failures():
    claude = ModelInUse(provider="anthropic", model="claude-opus-5-5", tier="premium")
    groq = ModelInUse(provider="groq", model="gpt-oss", tier="primary")
    assert ai_conclusion("mock", [], 0, 0)[1] is False
    assert ai_conclusion("cloud", [], 0, 0)[0].startswith("Chưa cấu hình khóa")
    assert ai_conclusion("cloud", [claude, groq], 0, 0) == (
        "Hỏi AI đang dùng Claude (Anthropic) (claude-opus-5-5), dự phòng 1 mô hình.",
        True,
    )
    assert ai_conclusion("cloud", [claude], 2, 2)[0] == (
        "Cả 2 câu hỏi hôm nay đều lỗi, cần kiểm tra mô hình AI."
    )


def test_fill_days_returns_every_day_of_the_chart():
    today = date(2026, 12, 11)
    days = fill_days({today: DailyCount(day=today, ok=2)}, today)
    assert len(days) == CHART_DAYS
    assert days[-1].ok == 2
    assert days[0].day == today - timedelta(days=CHART_DAYS - 1)
