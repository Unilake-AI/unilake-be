"""Tình trạng hệ thống cho admin: dịch vụ nền, Hỏi AI, nạp dữ liệu và phiên đăng nhập.

Chỉ đọc, không trả khóa bí mật. Mỗi phần có một câu kết luận bằng lời thường để admin trả lời
được ngay khi người dùng báo "nạp tệp không được" hay "Hỏi AI không trả lời".
"""

from __future__ import annotations

import asyncio
import time
import urllib.request
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

ServiceState = Literal["up", "down", "unknown"]
LOCAL_TZ = "Asia/Ho_Chi_Minh"
CHART_DAYS = 14
# Tiến trình gửi tín hiệu mỗi ~10 giây; quá 90 giây không thấy thì coi là đã dừng.
WORKER_STALE_SECONDS = 90
WAITING = ("QUEUED", "READING", "RUNNING", "RETRY_WAIT", "PENDING")
# Hàng chờ đứng quá lâu dù tiến trình còn chạy: báo để admin xem.
QUEUE_STUCK_MINUTES = 30


class ServiceStatus(BaseModel):
    key: str
    name: str
    state: ServiceState
    last_seen_at: datetime | None = None
    detail: str | None = None
    impact: str


class ModelInUse(BaseModel):
    provider: str
    model: str
    tier: str


class DailyCount(BaseModel):
    day: date
    ok: int = 0
    failed: int = 0
    other: int = 0


class AiStatus(BaseModel):
    conclusion: str
    healthy: bool
    mode: Literal["mock", "cloud"]
    models: list[ModelInUse]
    requests_per_day_limit: int
    daily_token_budget: int
    questions_today: int
    failed_today: int
    last_error_at: datetime | None = None
    last_error_code: str | None = None
    daily: list[DailyCount]


class QueueStage(BaseModel):
    key: str
    name: str
    waiting: int
    oldest_waiting_at: datetime | None = None
    failed_24h: int


class IngestionStatus(BaseModel):
    conclusion: str
    healthy: bool
    failed_24h: int
    waiting: int
    stages: list[QueueStage]
    daily: list[DailyCount]


class SessionStatus(BaseModel):
    access_token_minutes: int
    refresh_token_days: int
    active_sessions: int
    daily_logins: list[DailyCount]


class SystemStatus(BaseModel):
    checked_at: datetime
    conclusion: str
    healthy: bool
    services: list[ServiceStatus]
    services_conclusion: str
    ai: AiStatus
    sessions: SessionStatus


SERVICE_IMPACT = {
    "api": "Không mở được trang nào.",
    "database": "Toàn bộ hệ thống không dùng được.",
    "storage": "Không tải tệp lên và không đọc được tệp gốc.",
    "ingestion": "Tệp tải lên sẽ nằm chờ, chưa được đọc.",
    "silver": "Tệp mới sẽ không được làm sạch, dữ liệu trên các trang không cập nhật.",
    "gold": "Số liệu tổng hợp cho trưởng phòng và báo cáo không cập nhật.",
}
SERVICE_NAME = {
    "api": "Máy chủ API",
    "database": "Cơ sở dữ liệu",
    "storage": "Kho tệp (MinIO)",
    "ingestion": "Tiến trình đọc tệp",
    "silver": "Tiến trình làm sạch dữ liệu",
    "gold": "Tiến trình tổng hợp số liệu",
}
STAGE_NAME = {
    "ingestion": "Đọc tệp",
    "silver": "Làm sạch",
    "gold": "Tổng hợp",
}
PROVIDER_NAME = {
    "anthropic": "Claude (Anthropic)",
    "groq": "Groq",
    "gemini": "Gemini",
    "openrouter": "OpenRouter",
    "mock": "Mô hình giả lập",
}


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _hhmm(value: datetime) -> str:
    local = value.astimezone(UTC) + timedelta(hours=7)
    return local.strftime("%H:%M %d/%m")


def worker_state(last_seen: datetime | None, now: datetime) -> ServiceState:
    if last_seen is None:
        return "unknown"
    age = (now - last_seen).total_seconds()
    return "up" if age <= WORKER_STALE_SECONDS else "down"


def services_conclusion(services: list[ServiceStatus]) -> str:
    down = [service for service in services if service.state != "up"]
    if not down:
        return "Mọi dịch vụ đang chạy."
    first = down[0]
    since = (
        f" từ {_hhmm(first.last_seen_at)}"
        if first.state == "down" and first.last_seen_at is not None
        else ""
    )
    verb = "dừng" if first.state == "down" else "chưa từng báo hoạt động"
    sentence = f"{first.name} {verb}{since}, {first.impact[0].lower()}{first.impact[1:]}"
    if len(down) > 1:
        sentence += f" Thêm {len(down) - 1} dịch vụ khác cũng không chạy."
    return sentence


def ai_conclusion(
    mode: str, models: list[ModelInUse], questions_today: int, failed_today: int
) -> tuple[str, bool]:
    if mode == "mock":
        return (
            "Hỏi AI đang ở chế độ thử: câu trả lời là mẫu, không gọi mô hình thật.",
            False,
        )
    if not models:
        return ("Chưa cấu hình khóa cho mô hình nào, Hỏi AI sẽ không trả lời được.", False)
    if questions_today and failed_today == questions_today:
        return (f"Cả {questions_today} câu hỏi hôm nay đều lỗi, cần kiểm tra mô hình AI.", False)
    first = models[0]
    backup = f", dự phòng {len(models) - 1} mô hình" if len(models) > 1 else ""
    failed = f" {failed_today}/{questions_today} câu hỏi hôm nay bị lỗi." if failed_today else ""
    return (
        f"Hỏi AI đang dùng {PROVIDER_NAME.get(first.provider, first.provider)} "
        f"({first.model}){backup}.{failed}",
        failed_today == 0,
    )


def ingestion_conclusion(
    stages: list[QueueStage], services: list[ServiceStatus], now: datetime
) -> tuple[str, bool]:
    service_by_key = {service.key: service for service in services}
    for stage in stages:
        service = service_by_key.get(stage.key)
        if stage.waiting and service is not None and service.state != "up":
            return (
                f"{stage.waiting} lượt đang chờ ở bước {STAGE_NAME[stage.key].lower()} "
                f"nhưng {service.name.lower()} không chạy, sẽ không được xử lý.",
                False,
            )
    stuck = [
        stage
        for stage in stages
        if stage.oldest_waiting_at is not None
        and (now - stage.oldest_waiting_at) > timedelta(minutes=QUEUE_STUCK_MINUTES)
    ]
    if stuck:
        stage = stuck[0]
        return (
            f"Có lượt chờ ở bước {STAGE_NAME[stage.key].lower()} từ "
            f"{_hhmm(stage.oldest_waiting_at or now)}, lâu hơn bình thường.",
            False,
        )
    failed = sum(stage.failed_24h for stage in stages)
    waiting = sum(stage.waiting for stage in stages)
    if failed:
        worst = max(stages, key=lambda stage: stage.failed_24h)
        return (
            f"{failed} lượt nạp lỗi trong 24 giờ qua, nhiều nhất ở bước "
            f"{STAGE_NAME[worst.key].lower()}.",
            False,
        )
    if waiting:
        return (f"Không có lỗi trong 24 giờ qua, {waiting} lượt đang được xử lý.", True)
    return ("Không có lượt nạp lỗi trong 24 giờ qua, hàng chờ trống.", True)


def overall_conclusion(services: list[ServiceStatus], ai: AiStatus) -> tuple[str, bool]:
    problems = []
    if any(service.state != "up" for service in services):
        problems.append("dịch vụ nền")
    if not ai.healthy:
        problems.append("Hỏi AI")
    if not problems:
        return ("Hệ thống đang chạy bình thường.", True)
    return (f"Cần xem: {', '.join(problems)}.", False)


def fill_days(rows: dict[date, DailyCount], today: date) -> list[DailyCount]:
    days = [today - timedelta(days=offset) for offset in range(CHART_DAYS - 1, -1, -1)]
    return [rows.get(day, DailyCount(day=day)) for day in days]


def configured_models() -> list[ModelInUse]:
    from app.modules.ai.providers.llm_provider import ProviderRegistry

    if settings.llm_provider.lower() == "mock":
        return [ModelInUse(provider="mock", model="mock", tier="primary")]
    return [
        ModelInUse(provider=spec.provider_id, model=spec.model_id, tier=str(spec.tier))
        for spec in ProviderRegistry.from_settings().get_candidates(require_function_calling=False)
    ]


def _probe_storage() -> bool:
    url = f"{settings.minio_endpoint_url}/minio/health/live"
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return 200 <= response.status < 300
    except OSError:
        return False


def _silver_last_seen() -> datetime | None:
    from app.modules.pipeline.repositories.management_db import management_engine
    from app.modules.pipeline.repositories.object_metadata import worker_heartbeats

    engines = management_engine()
    engine = next(engines)
    try:
        rows = worker_heartbeats(engine)
    finally:
        engines.close()
        engine.dispose()
    return _utc(rows[0]["last_heartbeat_at"]) if rows else None


async def _services(db: AsyncSession, now: datetime) -> list[ServiceStatus]:
    started = time.perf_counter()
    database_up = True
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        database_up = False
    database_ms = round((time.perf_counter() - started) * 1000)
    storage_up = await asyncio.to_thread(_probe_storage)

    ingestion_seen = gold_seen = None
    if database_up:
        ingestion_seen = _utc(
            await db.scalar(
                text("SELECT max(last_heartbeat_at) FROM app.ingestion_worker_heartbeat")
            )
        )
        gold_seen = _utc(await db.scalar(text("SELECT max(heartbeat_at) FROM app.gold_worker")))
    silver_seen = None
    if storage_up:
        try:
            silver_seen = await asyncio.to_thread(_silver_last_seen)
        except Exception:
            silver_seen = None

    def service(key: str, state: ServiceState, seen=None, detail=None) -> ServiceStatus:
        return ServiceStatus(
            key=key,
            name=SERVICE_NAME[key],
            state=state,
            last_seen_at=seen,
            detail=detail,
            impact=SERVICE_IMPACT[key],
        )

    return [
        service("api", "up", now),
        service(
            "database",
            "up" if database_up else "down",
            detail=f"Phản hồi {database_ms} ms" if database_up else None,
        ),
        service("storage", "up" if storage_up else "down"),
        service("ingestion", worker_state(ingestion_seen, now), ingestion_seen),
        service("silver", worker_state(silver_seen, now), silver_seen),
        service("gold", worker_state(gold_seen, now), gold_seen),
    ]


async def _stages(db: AsyncSession) -> list[QueueStage]:
    waiting = ", ".join(f"'{status}'" for status in WAITING)
    rows = (
        await db.execute(
            text(f"""
            SELECT 'ingestion' AS key,
                   count(*) FILTER (WHERE status IN ({waiting})) AS waiting,
                   min(created_at AT TIME ZONE 'UTC') FILTER (WHERE status IN ({waiting})) AS oldest,
                   count(*) FILTER (WHERE status = 'FAILED'
                       AND finished_at AT TIME ZONE 'UTC' > now() - interval '24 hours') AS failed
            FROM app.ingestion_job
            UNION ALL
            SELECT 'silver',
                   count(*) FILTER (WHERE status IN ({waiting})),
                   min(created_at) FILTER (WHERE status IN ({waiting})),
                   count(*) FILTER (WHERE status = 'FAILED'
                       AND finished_at > now() - interval '24 hours')
            FROM app.auto_pipeline_job
            UNION ALL
            SELECT 'gold',
                   count(*) FILTER (WHERE status IN ({waiting})),
                   min(created_at) FILTER (WHERE status IN ({waiting})),
                   count(*) FILTER (WHERE status = 'FAILED'
                       AND finished_at > now() - interval '24 hours')
            FROM app.gold_job
            """)
        )
    ).mappings()
    return [
        QueueStage(
            key=row["key"],
            name=STAGE_NAME[row["key"]],
            waiting=row["waiting"],
            oldest_waiting_at=_utc(row["oldest"]),
            failed_24h=row["failed"],
        )
        for row in rows
    ]


async def _upload_days(db: AsyncSession) -> dict[date, DailyCount]:
    rows = await db.execute(
        text(f"""
        WITH latest AS (
            SELECT DISTINCT ON (ingestion_job_id) ingestion_job_id, status
            FROM app.auto_pipeline_job ORDER BY ingestion_job_id, job_id DESC
        )
        SELECT (j.created_at AT TIME ZONE 'UTC' AT TIME ZONE '{LOCAL_TZ}')::date AS day,
               count(*) FILTER (WHERE j.status = 'FAILED' OR l.status = 'FAILED') AS failed,
               count(*) FILTER (WHERE j.status = 'SUCCESS'
                   AND coalesce(l.status, 'SUCCESS') = 'SUCCESS') AS ok,
               count(*) AS total
        FROM app.ingestion_job j LEFT JOIN latest l ON l.ingestion_job_id = j.ingestion_job_id
        WHERE j.created_at AT TIME ZONE 'UTC' >= now() - interval '{CHART_DAYS} days'
        GROUP BY 1
        """)
    )
    return {
        row.day: DailyCount(
            day=row.day, ok=row.ok, failed=row.failed, other=row.total - row.ok - row.failed
        )
        for row in rows
    }


async def _ai(db: AsyncSession, today: date) -> AiStatus:
    rows = await db.execute(
        text(f"""
        SELECT (created_at AT TIME ZONE '{LOCAL_TZ}')::date AS day,
               count(*) FILTER (WHERE status = 'COMPLETED') AS ok,
               count(*) FILTER (WHERE status = 'FAILED') AS failed,
               count(*) AS total
        FROM app.manager_query_history
        WHERE created_at >= now() - interval '{CHART_DAYS} days'
        GROUP BY 1
        """)
    )
    days = {
        row.day: DailyCount(
            day=row.day, ok=row.ok, failed=row.failed, other=row.total - row.ok - row.failed
        )
        for row in rows
    }
    last_error = (
        await db.execute(
            text(
                "SELECT created_at, error_code FROM app.manager_query_history "
                "WHERE status = 'FAILED' ORDER BY created_at DESC LIMIT 1"
            )
        )
    ).first()
    today_row = days.get(today, DailyCount(day=today))
    mode: Literal["mock", "cloud"] = "mock" if settings.llm_provider.lower() == "mock" else "cloud"
    models = configured_models()
    questions_today = today_row.ok + today_row.failed + today_row.other
    conclusion, healthy = ai_conclusion(mode, models, questions_today, today_row.failed)
    return AiStatus(
        conclusion=conclusion,
        healthy=healthy,
        mode=mode,
        models=models,
        requests_per_day_limit=settings.llm_rpd_limit,
        daily_token_budget=settings.llm_daily_token_budget,
        questions_today=questions_today,
        failed_today=today_row.failed,
        last_error_at=_utc(last_error.created_at) if last_error else None,
        last_error_code=last_error.error_code if last_error else None,
        daily=fill_days(days, today),
    )


async def _sessions(db: AsyncSession, today: date) -> SessionStatus:
    # login_at lưu giờ Việt Nam không kèm múi giờ.
    rows = await db.execute(
        text("""
        SELECT login_at::date AS day, count(DISTINCT app_user_id) AS users
        FROM app.login_session
        WHERE login_at >= (now() AT TIME ZONE 'Asia/Ho_Chi_Minh') - interval '14 days'
        GROUP BY 1
        """)
    )
    days = {row.day: DailyCount(day=row.day, ok=row.users) for row in rows}
    active = await db.scalar(
        text("""
        SELECT count(*) FROM app.login_session
        WHERE session_status = 'ACTIVE' AND logout_at IS NULL
          AND login_at >= (now() AT TIME ZONE 'Asia/Ho_Chi_Minh') - interval '7 days'
        """)
    )
    return SessionStatus(
        access_token_minutes=settings.jwt_access_token_expire_minutes,
        refresh_token_days=7,
        active_sessions=active or 0,
        daily_logins=fill_days(days, today),
    )


async def ingestion_status(db: AsyncSession) -> IngestionStatus:
    """Hàng chờ, lỗi 24 giờ và lượt nạp theo ngày: dành cho quản trị dữ liệu."""
    now = datetime.now(UTC)
    today = (now + timedelta(hours=7)).date()
    services = await _services(db, now)
    stages = await _stages(db)
    conclusion, healthy = ingestion_conclusion(stages, services, now)
    return IngestionStatus(
        conclusion=conclusion,
        healthy=healthy,
        failed_24h=sum(stage.failed_24h for stage in stages),
        waiting=sum(stage.waiting for stage in stages),
        stages=stages,
        daily=fill_days(await _upload_days(db), today),
    )


async def system_status(db: AsyncSession) -> SystemStatus:
    """Dịch vụ nền, Hỏi AI và phiên đăng nhập: dành cho quản trị hệ thống."""
    now = datetime.now(UTC)
    today = (now + timedelta(hours=7)).date()
    services = await _services(db, now)
    ai = await _ai(db, today)
    overall, overall_healthy = overall_conclusion(services, ai)
    return SystemStatus(
        checked_at=now,
        conclusion=overall,
        healthy=overall_healthy,
        services=services,
        services_conclusion=services_conclusion(services),
        ai=ai,
        sessions=await _sessions(db, today),
    )
