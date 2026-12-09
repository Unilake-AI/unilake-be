"""NLQ thực thi trên Gold đã lọc quyền, lưu lịch sử từng tài khoản."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import AppException
from app.core.responses import COMMON_ERROR_RESPONSES
from app.modules.manager.contracts import (
    DB,
    Domain,
    QueryReader,
    ReportFilters,
    ai,
    business_sql,
    decisions,
    history,
    period_comparison,
    semester_comparison,
)
from app.modules.nlq.dependencies import LocalChat as LocalChat  # noqa: TC001
from app.modules.nlq.dependencies import PostgresReader as PostgresReader  # noqa: TC001

router = APIRouter(prefix="/nlq", tags=["nlq"], responses=COMMON_ERROR_RESPONSES)
POSTGRES_NOTE = "Kết quả từ dữ liệu nghiệp vụ PostgreSQL trong phạm vi bạn được cấp quyền."


class ManagerQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    domain: Domain | None = None
    dataset_id: int | None = Field(default=None, gt=0)


class ManagerQueryResponse(BaseModel):
    query_id: str
    sql: str
    rows: list[dict[str, Any]]
    truncated: bool = False
    note: str = POSTGRES_NOTE


@router.post("/ask", response_model=ManagerQueryResponse)
async def ask_nlq(
    payload: ManagerQueryRequest,
    db: DB,
    manager: QueryReader,
    local_chat: LocalChat,
    pg_query: PostgresReader,
) -> ManagerQueryResponse:
    domain = payload.domain
    manager.require_scope(domain)
    filters = ReportFilters(domain=domain, dataset_id=payload.dataset_id)
    dataset_domain = await ai.dataset_domain(db, manager, filters)
    domain = domain or dataset_domain
    filters = filters.model_copy(update={"domain": domain})
    started = time.perf_counter()
    ids: list[int] = []
    note = POSTGRES_NOTE
    allowed_domains = [domain] if domain else list(manager.domains)
    try:
        plan = await ai.plan_query(payload.question, allowed_domains, chat=local_chat)
        if plan.action == "out_of_scope" or set(plan.domains).difference(allowed_domains):
            raise business_sql.out_of_scope()
        if plan.action == "grade_review" and plan.semester_code is not None:
            if "academic" not in allowed_domains:
                raise business_sql.out_of_scope()
            domain = "academic"
            result, ids, truncated, note = await decisions.grade_review(
                db, manager, plan.semester_code, payload.dataset_id
            )
            sql = ""
        elif plan.action == "period_comparison" and plan.period_comparison is not None:
            period_query = period_comparison.build_query(plan.period_comparison)
            domain = period_query.domain
            if domain not in allowed_domains:
                raise business_sql.out_of_scope()
            ids = await ai.query_dataset_ids(db, manager, filters, (domain,))
            sql = period_query.sql
            result = await pg_query(
                sql, (domain,), ids, (period_query.view,), parameters=period_query.parameters
            )
            truncated = False
        elif plan.action == "grade_comparison" and plan.grade_comparison is not None:
            domain = "academic"
            if domain not in allowed_domains:
                raise business_sql.out_of_scope()
            comparison = semester_comparison.build_query(plan.grade_comparison)
            ids = await ai.query_dataset_ids(db, manager, filters, (domain,))
            sql = comparison.sql
            rows = await pg_query(
                sql,
                (domain,),
                ids,
                (semester_comparison.GRADE_DISTRIBUTION_VIEW,),
                parameters=comparison.parameters,
            )
            result = rows[: business_sql.MAX_RESULT_ROWS]
            truncated = len(rows) > business_sql.MAX_RESULT_ROWS
            if plan.grade_comparison.settings.baseline_semester:
                note += " Chênh lệch là tỷ lệ kỳ sau trừ kỳ trước, tính theo điểm phần trăm."
        elif plan.action == "sql" and plan.sql is not None:
            sql = plan.sql
            for allow_repair in (True, False):
                try:
                    query = business_sql.validate_sql(
                        sql, allowed_domains, question=payload.question
                    )
                    sql = query.sql
                    ids = await ai.query_dataset_ids(db, manager, filters, query.domains)
                    rows = await pg_query(sql, query.domains, ids, query.views)
                except AppException as error:
                    if not allow_repair or error.code != "INVALID_SQL":
                        raise
                    repaired = await ai.repair_sql(
                        payload.question, allowed_domains, sql, error, chat=local_chat
                    )
                    if repaired is None or repaired == sql:
                        raise
                    sql = repaired
                else:
                    break
            result = rows[: business_sql.MAX_RESULT_ROWS]
            truncated = len(rows) > business_sql.MAX_RESULT_ROWS
        else:
            raise ai.unsupported()
    except AppException as exc:
        await history.record(
            db,
            manager,
            payload.question,
            domain,
            ids,
            {},
            int((time.perf_counter() - started) * 1000),
            exc.code,
        )
        # Duy trì lịch sử thất bại dù response là 4xx/5xx.
        await db.commit()
        raise
    output = {"sql": sql, "rows": result, "truncated": truncated, "note": note}
    query_id = await history.record(
        db,
        manager,
        payload.question,
        domain,
        ids,
        output,
        int((time.perf_counter() - started) * 1000),
    )
    return ManagerQueryResponse(query_id=query_id, **output)
