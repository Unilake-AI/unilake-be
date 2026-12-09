"""Execute validated reporting SQL in an isolated read-only PostgreSQL transaction."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.core.exceptions import AppException
from app.infra.db.session import readonly_engine

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

DOMAIN_BITS = {"academic": 1, "admissions": 2, "hr": 4}
COLUMN_ERRORS = {"42703", "42702"}
COLUMN_ERROR_MESSAGE = re.compile(
    r'column "?([A-Za-z_][A-Za-z_0-9]{0,62}(?:\.[A-Za-z_][A-Za-z_0-9]{0,62})?)"? '
    r"(?:does not exist|is ambiguous)"
)


async def execute_business_query(
    sql: str,
    domains: tuple[str, ...],
    dataset_ids: list[int],
    views: tuple[str, ...] = (),
    *,
    parameters: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    mask = sum(DOMAIN_BITS[domain] for domain in set(domains))
    if not mask:
        raise ValueError("A business query must reference at least one domain")
    try:
        async with readonly_engine.begin() as connection:
            await _set_reporting_role(connection, mask)
            await connection.exec_driver_sql("SET LOCAL TIME ZONE 'Asia/Bangkok'")
            await connection.execute(
                text("SELECT pg_catalog.set_config('unilake.nlq_dataset_ids', :ids, true)"),
                {"ids": "{" + ",".join(map(str, dataset_ids)) + "}"},
            )
            rows = (await connection.exec_driver_sql(sql, parameters or None)).mappings().all()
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
            details: dict[str, Any] = {"sqlstate": state}
            driver_error = exc.orig.__cause__
            message = getattr(driver_error, "message", None) or ""
            if state == "42P01":
                missing = re.fullmatch(
                    r'missing FROM-clause entry for table "([A-Za-z_][A-Za-z_0-9]{0,62})"', message
                )
                if missing:
                    details["undefined_alias"] = missing[1]
            if state in COLUMN_ERRORS:
                if column := COLUMN_ERROR_MESSAGE.fullmatch(message):
                    details["column"] = column[1]
                if views:
                    details["available_columns"] = await _read_view_columns(mask, domains, views)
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


async def _set_reporting_role(connection: AsyncConnection, mask: int) -> None:
    await connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    await connection.exec_driver_sql(f"SET LOCAL ROLE unilake_nlq_{mask}")
    await connection.exec_driver_sql("SET LOCAL search_path = pg_catalog")
    await connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
    await connection.exec_driver_sql("SET LOCAL lock_timeout = '2s'")


async def _read_view_columns(
    mask: int, domains: tuple[str, ...], views: tuple[str, ...]
) -> dict[str, list[str]]:
    statement = text("""
        SELECT table_schema || '.' || table_name AS view_name, column_name
        FROM information_schema.columns
        WHERE table_schema = ANY(CAST(:schemas AS text[]))
          AND table_schema || '.' || table_name = ANY(CAST(:views AS text[]))
        ORDER BY table_schema, table_name, ordinal_position
    """)
    columns: dict[str, list[str]] = {}
    # The failed statement has rolled back. Read metadata in a new transaction with the same role.
    try:
        async with readonly_engine.begin() as connection:
            await _set_reporting_role(connection, mask)
            rows = await connection.execute(
                statement,
                {"schemas": [f"nlq_{domain}" for domain in domains], "views": list(views)},
            )
            for view_name, column in rows:
                columns.setdefault(view_name, []).append(column)
    except (OSError, SQLAlchemyError):
        return {}
    return columns
