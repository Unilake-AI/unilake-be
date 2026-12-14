"""Tự giao dòng bị cách ly cho đúng người đã nạp file, không chờ quản trị duyệt.

Chạy ngay sau khi lần làm sạch lưu hồ sơ quarantine, trong cùng giao dịch. Các kiểm tra
giữ nguyên như luồng quản trị duyệt trả: file gốc phải là lần tải lên thành công của người
dùng, người nạp còn hoạt động và còn quyền lĩnh vực, phòng phụ trách còn hoạt động. Khi
không đủ điều kiện, hồ sơ vẫn nằm trong quarantine để quản trị xử lý như trước.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import insert, select

from app.core.config import settings
from app.core.roles import RoleCode
from app.modules.auth.models import Role, UserRole
from app.modules.datasources.models import Dataset
from app.modules.ingestion.models import IngestionJob
from app.modules.pipeline.models import (
    CLEANING_RUNS,
    DATA_QUALITY_ISSUE_EVENTS,
    DATA_QUALITY_ISSUE_RECORDS,
    DATA_QUALITY_ISSUES,
    QUARANTINE_RECORDS,
)
from app.modules.users.models import Department, User

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

AUTO_RETURN_EVENT = "AUTO_RETURNED"
AUTO_RETURN_UPDATE_EVENT = "AUTO_RETURN_UPDATED"
RETURN_DEPARTMENT_CODES = {"hr": "PNS", "academic": "PDT", "admissions": "PTS"}
RETURN_DOMAIN_ROLES = {
    "admissions": {RoleCode.ADMISSIONS_MANAGER, RoleCode.ADMISSIONS_STAFF},
    "academic": {RoleCode.ACADEMIC_MANAGER, RoleCode.ACADEMIC_STAFF},
    "hr": {RoleCode.HR_MANAGER, RoleCode.HR_STAFF},
}
DESCRIPTION_SAMPLE = 20

R, Q, ISSUE, L = (
    CLEANING_RUNS.c,
    QUARANTINE_RECORDS.c,
    DATA_QUALITY_ISSUES.c,
    DATA_QUALITY_ISSUE_RECORDS.c,
)


def _skip(reason: str, **details: Any) -> dict[str, Any]:
    return {"status": "SKIPPED", "reason": reason, **details}


def _row_label(locator: str) -> str:
    # "sheet:Học phần:row:5001" -> "sheet Học phần, dòng 5001"; CSV giữ nguyên định danh.
    parts = locator.split(":")
    if len(parts) == 4 and parts[0] == "sheet" and parts[2] == "row":
        return f"sheet {parts[1]}, dòng {parts[3]}"
    if len(parts) == 3 and parts[1] == "record":
        return f"bản ghi {parts[2]}"
    return locator


def _description(
    source_table: str, run_id: str, records: list[dict[str, Any]], summary: str | None = None
) -> str:
    lines = [
        f"Hệ thống tự trả về sau khi kiểm tra chất lượng file {source_table} (lần chạy {run_id}).",
        summary
        or f"Có {len(records)} dòng bị giữ lại, các dòng hợp lệ khác được xử lý bình thường.",
    ]
    for record in records[:DESCRIPTION_SAMPLE]:
        details = []
        for issue in record["issues"] or []:
            field = issue.get("column") or issue.get("field")
            value = issue.get("value")
            text = issue.get("code", "")
            if field:
                text += f" ở cột {field}"
            if value is not None:
                text += f" (giá trị: {value})"
            details.append(text)
        lines.append(f"- {_row_label(record['locator'])}: {'; '.join(details) or 'lỗi dữ liệu'}")
    if len(records) > DESCRIPTION_SAMPLE:
        lines.append(f"... và {len(records) - DESCRIPTION_SAMPLE} dòng khác.")
    return "\n".join(lines)


def _uploader_eligible(connection: Connection, user_id: int, domain: str) -> bool:
    roles = set(
        connection.scalars(
            select(Role.role_code)
            .join(UserRole, UserRole.role_id == Role.role_id)
            .join(User, User.app_user_id == UserRole.app_user_id)
            .where(User.app_user_id == user_id, User.is_active.is_(True))
        )
    )
    return not RETURN_DOMAIN_ROLES[domain].isdisjoint(roles)


def _return_department(connection: Connection, dataset_id: int, domain: str) -> int | None:
    owner = connection.scalar(
        select(Dataset.owner_department_id).where(Dataset.dataset_id == dataset_id)
    )
    return connection.scalar(
        select(Department.department_id).where(
            Department.status == "ACTIVE",
            Department.department_id == owner
            if owner is not None
            else Department.department_code == RETURN_DEPARTMENT_CODES[domain],
        )
    )


def _actor(connection: Connection, requested_by: str | None, fallback: int) -> int:
    # Ghi người đã chạy lần làm sạch; lượt tự động không có tài khoản thì ghi người nạp.
    if requested_by and requested_by.isdecimal():
        found = connection.scalar(
            select(User.app_user_id).where(User.app_user_id == int(requested_by))
        )
        if found is not None:
            return int(found)
    return fallback


def _job(connection: Connection, job_id: int, *, lock: bool = False) -> Any:
    query = select(IngestionJob.__table__).where(IngestionJob.ingestion_job_id == job_id)
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    return SimpleNamespace(**row) if row is not None else None


def _route(connection: Connection, run_id: str) -> dict[str, Any]:
    run = connection.execute(select(CLEANING_RUNS).where(R.run_id == run_id)).mappings().one()
    records = [
        dict(row)
        for row in connection.execute(
            select(Q.record_id, Q.locator, Q.issues)
            .where(Q.cleaning_run_id == run_id)
            .order_by(Q.record_position, Q.record_id)
        ).mappings()
    ]
    if not records:
        return _skip("NO_QUARANTINED_RECORDS")
    domain = run["domain"]
    if domain not in RETURN_DEPARTMENT_CODES:
        return _skip("DOMAIN_NOT_SUPPORTED")
    job = _job(connection, run["ingestion_job_id"])
    if job is None or job.job_type != "UPLOAD_V1" or job.status != "SUCCESS":
        return _skip("NOT_A_USER_UPLOAD")
    # Khóa job gốc để hai lần chạy cùng file không tạo hai yêu cầu song song.
    root = _job(connection, job.root_job_id or job.ingestion_job_id, lock=True)
    if (
        root is None
        or root.job_type != "UPLOAD_V1"
        or any(
            getattr(root, key) != getattr(job, key)
            for key in ("dataset_id", "data_source_id", "source_table")
        )
        or not root.requested_by
        or not root.requested_by.isdecimal()
        or not root.source_table
    ):
        return _skip("UPLOAD_ORIGIN_UNKNOWN")
    if any((item.upload_input or {}).get("quality_issue_id") for item in (job, root)):
        # File sửa lỗi đã gắn với một yêu cầu; bước xác minh của yêu cầu đó tự giao lại.
        return _skip("RESOLUTION_UPLOAD")
    uploader = int(root.requested_by)
    if not _uploader_eligible(connection, uploader, domain):
        return _skip("UPLOADER_UNAVAILABLE", uploader_user_id=uploader)
    department = _return_department(connection, run["dataset_id"], domain)
    if department is None:
        return _skip("DEPARTMENT_UNAVAILABLE")
    return {
        "run": run,
        "records": records,
        "domain": domain,
        "root": root,
        "uploader": uploader,
        "department": department,
    }


def _link_to_existing(
    connection: Connection, route: dict[str, Any], issues: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    if len(issues) != 1 or issues[0]["status"] != "ASSIGNED":
        # Đang chờ xác minh hoặc đã xử lý: không tự mở thêm việc trùng cho cùng file.
        return _skip("EXISTING_REQUEST_IN_PROGRESS")
    issue = issues[0]
    if (
        issue["assignee_user_id"] != route["uploader"]
        or issue["department_id"] != route["department"]
    ):
        return _skip("EXISTING_REQUEST_REASSIGNED", issue_id=issue["issue_id"])
    linked = set(
        connection.scalars(
            select(Q.locator)
            .join(DATA_QUALITY_ISSUE_RECORDS, L.record_id == Q.record_id)
            .where(L.issue_id == issue["issue_id"])
        )
    )
    added = [record for record in route["records"] if record["locator"] not in linked]
    if not added:
        return {"status": "ALREADY_RETURNED", "issue_id": issue["issue_id"]}
    connection.execute(
        insert(DATA_QUALITY_ISSUE_RECORDS),
        [{"issue_id": issue["issue_id"], "record_id": r["record_id"]} for r in added],
    )
    connection.execute(
        DATA_QUALITY_ISSUES.update()
        .where(ISSUE.issue_id == issue["issue_id"])
        .values(updated_at=now)
    )
    connection.execute(
        insert(DATA_QUALITY_ISSUE_EVENTS).values(
            issue_id=issue["issue_id"],
            actor_id=_actor(connection, route["run"]["requested_by"], route["uploader"]),
            event_type=AUTO_RETURN_UPDATE_EVENT,
            from_status="ASSIGNED",
            to_status="ASSIGNED",
            details={
                "cleaning_run_id": route["run"]["run_id"],
                "added_record_ids": sorted(r["record_id"] for r in added),
            },
            created_at=now,
        )
    )
    return {"status": "LINKED", "issue_id": issue["issue_id"], "records": len(added)}


def _return(connection: Connection, run_id: str, summary: str | None = None) -> dict[str, Any]:
    route = _route(connection, run_id)
    if route.get("status") == "SKIPPED":
        return route
    root, run, records = route["root"], route["run"], route["records"]
    now = datetime.now(UTC)
    existing = [
        dict(row)
        for row in connection.execute(
            select(DATA_QUALITY_ISSUES).where(
                ISSUE.origin_upload_job_id == root.ingestion_job_id,
                ISSUE.assignment_mode == "SOURCE_UPLOADER",
            )
        ).mappings()
    ]
    if existing:
        return _link_to_existing(connection, route, existing, now)
    issue_id = str(uuid4())
    assignment = {
        "assignee_user_id": route["uploader"],
        "assignment_mode": "SOURCE_UPLOADER",
        "origin_upload_job_id": root.ingestion_job_id,
    }
    actor = _actor(connection, run["requested_by"], route["uploader"])
    connection.execute(
        insert(DATA_QUALITY_ISSUES).values(
            issue_id=issue_id,
            dataset_id=run["dataset_id"],
            department_id=route["department"],
            domain=route["domain"],
            title=f"Cần sửa {len(records)} dòng trong file {root.source_table}"[:200],
            description=_description(root.source_table, run_id, records, summary),
            status="ASSIGNED",
            created_by=actor,
            resolution_job_id=None,
            verification_run_id=None,
            created_at=now,
            updated_at=now,
            **assignment,
        )
    )
    connection.execute(
        insert(DATA_QUALITY_ISSUE_RECORDS),
        [{"issue_id": issue_id, "record_id": r["record_id"]} for r in records],
    )
    connection.execute(
        insert(DATA_QUALITY_ISSUE_EVENTS).values(
            issue_id=issue_id,
            actor_id=actor,
            event_type=AUTO_RETURN_EVENT,
            from_status=None,
            to_status="ASSIGNED",
            details={**assignment, "cleaning_run_id": run_id, "automatic": True},
            created_at=now,
        )
    )
    return {
        "status": "RETURNED",
        "issue_id": issue_id,
        "assignee_user_id": route["uploader"],
        "records": len(records),
    }


def auto_return_quarantine(
    connection: Connection, run_id: str, *, summary: str | None = None
) -> dict[str, Any]:
    """Giao hồ sơ quarantine của lần chạy cho người nạp; lỗi ở đây không làm hỏng lần chạy."""
    if not settings.quality_auto_return_enabled:
        return _skip("DISABLED")
    savepoint = connection.begin_nested()
    try:
        result = _return(connection, run_id, summary)
    except Exception:
        savepoint.rollback()
        logger.exception("Không tự trả được hồ sơ lỗi của lần chạy %s", run_id)
        return {"status": "FAILED", "reason": "AUTO_RETURN_FAILED"}
    savepoint.commit()
    if result["status"] == "SKIPPED":
        logger.info("Bỏ qua tự trả hồ sơ lỗi của lần chạy %s: %s", run_id, result["reason"])
    return result
