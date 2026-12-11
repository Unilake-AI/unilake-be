"""Nhật ký quản trị tài khoản viết thành câu dễ đọc cho admin."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import LoginSession, Role
from app.modules.users.models import Department, Employee, Position, User
from app.repositories.account_configuration_repo import IAM_EVENTS

LOCAL = ZoneInfo("Asia/Ho_Chi_Minh")
SUMMARY_DAYS = 7

ERROR_REASONS = {
    "ACCOUNT_CONFIGURATION_CONFLICT": "dữ liệu bị trùng hoặc đã được người khác sửa trước",
    "ACCOUNT_ROLE_UNAVAILABLE": "vai trò được chọn không còn dùng được",
    "INVALID_PASSWORD": "mật khẩu không đạt yêu cầu",
    "ASSIGNMENT_INVALID": "thông tin phân công không hợp lệ",
    "FORBIDDEN": "không được phép thao tác này trên chính tài khoản của mình",
    "ACCOUNT_NOT_FOUND": "không tìm thấy tài khoản",
    "ACCOUNT_EMPLOYEE_NOT_FOUND": "không tìm thấy hồ sơ nhân sự",
}
ACTION_LABELS = {
    "ACCOUNT_CREATED": "Tạo tài khoản",
    "ROLES_UPDATED": "Đổi vai trò",
    "ACCOUNT_LOCKED": "Khóa tài khoản",
    "ACCOUNT_UNLOCKED": "Mở khóa tài khoản",
    "ACCOUNT_ACCESS_UPDATED": "Đổi quyền truy cập",
    "EMPLOYEE_LINKED": "Gắn hồ sơ nhân sự",
    "ASSIGNMENT_CREATED": "Phân công phòng ban",
}


class AuditEntry(BaseModel):
    id: str
    occurred_at: datetime
    actor: str
    action: str
    action_label: str
    summary: str
    outcome: Literal["SUCCESS", "REJECTED"]
    reason: str | None = None


class AuditSummary(BaseModel):
    days: int
    logins: int
    login_users: int
    changes: int
    rejected: int
    conclusion: str


class Lookups(BaseModel):
    users: dict[int, str] = {}
    employees: dict[int, str] = {}
    departments: dict[int, str] = {}
    positions: dict[int, str] = {}
    roles: dict[str, str] = {}


def _local(value: datetime) -> datetime:
    """Giờ trong CSDL lưu theo giờ Việt Nam, không kèm múi giờ."""
    return value.replace(tzinfo=LOCAL) if value.tzinfo is None else value.astimezone(LOCAL)


def _day(value: Any) -> str:
    return date.fromisoformat(str(value)[:10]).strftime("%d/%m/%Y")


def _roles(codes: Any, lookups: Lookups) -> str:
    names = [lookups.roles.get(code, code) for code in codes or []]
    return ", ".join(names) if names else "không có vai trò"


def describe(action: str, target_id: int | None, changes: Any, lookups: Lookups) -> str:
    """Một câu mô tả thay đổi, dùng tên thay cho mã số."""
    changes = changes if isinstance(changes, dict) else {}
    account = lookups.users.get(target_id or 0, f"tài khoản #{target_id}")
    if action == "ACCOUNT_CREATED":
        employee = (changes.get("employee_id") or {}).get("after")
        person = lookups.employees.get(employee) if employee else None
        text = f"Tạo tài khoản {account}, vai trò {_roles(changes.get('roles'), lookups)}"
        return text + (f", gắn hồ sơ {person}" if person else "")
    if action == "ROLES_UPDATED":
        roles = changes.get("roles") or {}
        return (
            f"Đổi vai trò của {account} từ {_roles(roles.get('before'), lookups)} "
            f"sang {_roles(roles.get('after'), lookups)}"
        )
    if action == "ACCOUNT_LOCKED":
        return f"Khóa tài khoản {account}"
    if action == "ACCOUNT_UNLOCKED":
        return f"Mở khóa tài khoản {account}"
    if action == "EMPLOYEE_LINKED":
        employee = (changes.get("employee_id") or {}).get("after")
        person = (
            lookups.employees.get(employee, f"hồ sơ #{employee}") if employee else "không hồ sơ"
        )
        return f"Gắn tài khoản {account} với {person}"
    if action == "ASSIGNMENT_CREATED":
        person = lookups.employees.get(changes.get("employee_id") or 0, "nhân viên")
        department = lookups.departments.get(changes.get("department_id") or 0, "phòng ban")
        position = lookups.positions.get(changes.get("position_id") or 0)
        text = f"Phân công {person} vào {department}"
        if position:
            text += f", chức vụ {position}"
        if changes.get("start_date"):
            text += f", từ {_day(changes['start_date'])}"
        if changes.get("end_date"):
            text += f" đến {_day(changes['end_date'])}"
        return text
    return ACTION_LABELS.get(action, action)


async def _lookups(db: AsyncSession) -> Lookups:
    return Lookups(
        users=dict((await db.execute(select(User.app_user_id, User.username))).tuples().all()),
        employees=dict(
            (await db.execute(select(Employee.employee_id, Employee.full_name))).tuples().all()
        ),
        departments=dict(
            (await db.execute(select(Department.department_id, Department.department_name)))
            .tuples()
            .all()
        ),
        positions=dict(
            (await db.execute(select(Position.position_id, Position.position_name))).tuples().all()
        ),
        roles=dict((await db.execute(select(Role.role_code, Role.role_name))).tuples().all()),
    )


async def changes_timeline(
    db: AsyncSession, limit: int, offset: int, *, rejected_only: bool = False
) -> list[AuditEntry]:
    stmt = select(IAM_EVENTS, User.username).join(User, User.app_user_id == IAM_EVENTS.c.actor_id)
    if rejected_only:
        stmt = stmt.where(IAM_EVENTS.c.outcome == "REJECTED")
    rows = (
        await db.execute(
            stmt.order_by(IAM_EVENTS.c.occurred_at.desc(), IAM_EVENTS.c.event_id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).mappings()
    lookups = await _lookups(db)
    return [
        AuditEntry(
            id=f"iam-{row['event_id']}",
            occurred_at=_local(row["occurred_at"]),
            actor=row["username"],
            action=row["action"],
            action_label=ACTION_LABELS.get(row["action"], row["action"]),
            summary=describe(row["action"], row["target_id"], row["changes"], lookups),
            outcome=row["outcome"],
            reason=ERROR_REASONS.get(row["error_code"] or "", row["error_code"])
            if row["outcome"] == "REJECTED"
            else None,
        )
        for row in rows
    ]


def _device(user_agent: str | None) -> str:
    agent = user_agent or ""
    browser = (
        "Ứng dụng Claude"
        if "Claude/" in agent
        else "Edge"
        if "Edg/" in agent
        else "Chrome"
        if "Chrome/" in agent
        else "Firefox"
        if "Firefox/" in agent
        else "Safari"
        if "Safari/" in agent
        else "trình duyệt khác"
    )
    system = (
        "macOS"
        if "Mac OS" in agent
        else "Windows"
        if "Windows" in agent
        else "Android"
        if "Android" in agent
        else "iOS"
        if "iPhone" in agent or "iPad" in agent
        else "Linux"
        if "Linux" in agent
        else ""
    )
    return f"{browser} trên {system}" if system else browser


async def login_timeline(db: AsyncSession, limit: int, offset: int) -> list[AuditEntry]:
    rows = await db.execute(
        select(LoginSession, User.username)
        .join(User, User.app_user_id == LoginSession.app_user_id)
        .order_by(LoginSession.login_at.desc(), LoginSession.login_session_id.desc())
        .limit(limit)
        .offset(offset)
    )
    entries = []
    for session, username in rows.tuples():
        summary = f"{username} đăng nhập bằng {_device(session.user_agent)}"
        if session.ip_address and session.ip_address not in {"::1", "127.0.0.1"}:
            summary += f", địa chỉ {session.ip_address}"
        if session.logout_at:
            summary += f", đăng xuất lúc {_local(session.logout_at).strftime('%H:%M %d/%m')}"
        entries.append(
            AuditEntry(
                id=f"login-{session.login_session_id}",
                occurred_at=_local(session.login_at),
                actor=username,
                action="LOGIN",
                action_label="Đăng nhập",
                summary=summary,
                outcome="SUCCESS",
            )
        )
    return entries


def summary_conclusion(changes: int, rejected: int, logins: int, users: int, days: int) -> str:
    parts = [
        f"{days} ngày qua có {logins} lần đăng nhập của {users} người",
        f"{changes} thay đổi tài khoản và quyền" if changes else "không có thay đổi tài khoản nào",
    ]
    text = ", ".join(parts)
    if rejected:
        return f"{text}. Có {rejected} thao tác bị từ chối, nên xem lại."
    return f"{text}, không có thao tác nào bị từ chối."


async def audit_summary(db: AsyncSession, days: int = SUMMARY_DAYS) -> AuditSummary:
    since = datetime.now(LOCAL).replace(tzinfo=None) - timedelta(days=days)
    changes, rejected = (
        await db.execute(
            select(
                func.count().filter(IAM_EVENTS.c.outcome == "SUCCESS"),
                func.count().filter(IAM_EVENTS.c.outcome == "REJECTED"),
            ).where(IAM_EVENTS.c.occurred_at >= since)
        )
    ).one()
    logins, users = (
        await db.execute(
            select(func.count(), func.count(LoginSession.app_user_id.distinct())).where(
                LoginSession.login_at >= since
            )
        )
    ).one()
    return AuditSummary(
        days=days,
        logins=logins,
        login_users=users,
        changes=changes,
        rejected=rejected,
        conclusion=summary_conclusion(changes, rejected, logins, users, days),
    )
