"""Execute validated reporting SQL in an isolated read-only PostgreSQL transaction."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.core.exceptions import AppException
from app.infra.db.session import readonly_engine

DOMAIN_BITS = {"academic": 1, "admissions": 2, "hr": 4}


async def execute_business_query(
    sql: str, domains: tuple[str, ...], dataset_ids: list[int]
) -> list[dict[str, Any]]:
    mask = sum(DOMAIN_BITS[domain] for domain in set(domains))
    if not mask:
        raise ValueError("A business query must reference at least one domain")
    try:
        async with readonly_engine.begin() as connection:
            await connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            await connection.exec_driver_sql(f"SET LOCAL ROLE unilake_nlq_{mask}")
            await connection.exec_driver_sql("SET LOCAL search_path = pg_catalog")
            await connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
            await connection.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
            await connection.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Bangkok'")
            await connection.execute(
                text("SELECT pg_catalog.set_config('unilake.nlq_dataset_ids', :ids, true)"),
                {"ids": "{" + ",".join(map(str, dataset_ids)) + "}"},
            )
            rows = (await connection.exec_driver_sql(sql)).mappings().all()
            return [dict(row) for row in rows]
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state == "57014":
            raise AppException(
                "Truy vấn hết thời gian xử lý. Hãy thu hẹp kỳ hoặc nhóm cần xem.",
                code="NLQ_TIMEOUT",
                status_code=422,
            ) from None
        if state == "42501":
            raise AppException(
                "Truy vấn vượt quyền đọc PostgreSQL của yêu cầu này",
                code="NLQ_SCOPE_REQUIRED",
                status_code=403,
            ) from None
        if state in {
            "42703",
            "42702",
            "42803",
            "42804",
            "42883",
            "42P01",
            "42601",
            "22P02",
            "22012",
            "22007",
        }:
            details = {"sqlstate": state}
            if state == "42P01":
                message = getattr(exc.orig.__cause__, "message", "")
                missing = re.fullmatch(
                    r'missing FROM-clause entry for table "([A-Za-z_][A-Za-z_0-9]{0,62})"', message
                )
                if missing:
                    details["undefined_alias"] = missing[1]
            raise AppException(
                "PostgreSQL không thực thi được truy vấn trên bảng nghiệp vụ đã công bố",
                code="INVALID_SQL",
                status_code=422,
                details=details,
            ) from None
        raise AppException(
            "Không thể mở phiên đọc PostgreSQL dành cho AI",
            code="NLQ_UNAVAILABLE",
            status_code=503,
        ) from None
    except SQLAlchemyError:
        raise AppException(
            "Không thể mở phiên đọc PostgreSQL dành cho AI",
            code="NLQ_UNAVAILABLE",
            status_code=503,
        ) from None
