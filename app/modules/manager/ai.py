"""Plan natural-language queries using the authorized PostgreSQL business catalog."""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Literal, Self, TypeVar, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import text

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.manager.business_semantics import (
    ADMISSION_CONFIRMATION_RATE,
    COHORT_TIME_REFERENCE,
    CONFIRMED_APPLICANTS,
    GRADE_FAILURE_RATE,
    RATIO,
    requested_letter_grades,
    rules_text,
)
from app.modules.manager.business_sql import catalog_text, out_of_scope
from app.modules.manager.period_comparison import (
    SOURCES,
    PeriodComparison,
    PeriodMetric,
    requested_periods,
)
from app.modules.manager.semester_comparison import (
    GradeComparison,
    GradeOrder,
    configured_review_semester,
    requested_comparison,
)
from app.repositories.manager_report_repo import dataset_scope
from app.shared.reporting import Domain  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.manager.access import ManagerAccess
    from app.modules.manager.schemas import ReportFilters


class DomainIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domains: list[Domain] = Field(max_length=3)


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal[
        "sql",
        "grade_review",
        "period_comparison",
        "grade_comparison",
        "unsupported",
        "out_of_scope",
    ]
    domains: list[Domain] = Field(default_factory=list, max_length=3)
    sql: str | None = Field(default=None, min_length=1, max_length=4000)
    semester_code: str | None = Field(default=None, pattern=r"^[0-9A-Za-z][0-9A-Za-z._-]{0,29}$")
    period_comparison: PeriodComparison | None = None
    grade_comparison: GradeComparison | None = None

    @model_validator(mode="after")
    def fields_match_action(self) -> Self:
        if (
            (self.sql is not None) != (self.action == "sql")
            or (self.semester_code is not None) != (self.action == "grade_review")
            or (self.period_comparison is not None) != (self.action == "period_comparison")
            or (self.grade_comparison is not None) != (self.action == "grade_comparison")
        ):
            raise ValueError("Trường dữ liệu không khớp với loại truy vấn")
        return self


class SqlDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sql: str | None = Field(default=None, min_length=1, max_length=4000)
    review_semester: str | None = Field(default=None, pattern=r"^[0-9A-Za-z][0-9A-Za-z._-]{0,29}$")


class PeriodMetricDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: PeriodMetric | None
    include_change: bool = False


class GradeComparisonDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direction: GradeOrder | None


GRADE_COMPARISON_INSTRUCTIONS = (
    "Chọn cách xếp kết quả tỷ lệ điểm chữ theo học phần. Chỉ trả JSON có khóa direction. "
    "Một học kỳ: highest nếu hỏi tỷ lệ cao nhất, lowest nếu hỏi thấp nhất, all khi chỉ hỏi tỷ lệ hoặc phân bố. "
    "Hai học kỳ: increase nếu hỏi tỷ lệ tăng, decrease nếu hỏi tỷ lệ giảm, all khi chỉ đối chiếu hoặc xem phân bố. "
    "Chênh lệch hai kỳ tính theo điểm phần trăm, lấy kỳ sau trừ kỳ trước. "
    "Điểm chữ, kỳ học, cỡ mẫu tối thiểu và giới hạn kết quả đã được đọc từ câu hỏi. "
    "Trả direction=null nếu cần lọc riêng theo ngành, khoa, lớp, khóa, một học phần cụ thể, "
    "cỡ mẫu khác nhau giữa hai kỳ, đặt điều kiện riêng về tỷ lệ hoặc mức chênh lệch, "
    "áp dụng quy định rà soát điểm F của hệ thống, hoặc dùng thước đo khác ngoài tỷ lệ điểm chữ. "
    'Ví dụ: "Học phần nào có tỷ lệ điểm B+ tăng nhiều nhất giữa hai kỳ?" => {"direction":"increase"}.'
)


PERIOD_METRIC_INSTRUCTIONS = (
    "Chọn chỉ tiêu đếm tổng số theo từng khoảng ngày đã xác định. Chỉ trả JSON với metric và include_change. "
    "employee_hires: tổng số người mới vào làm, theo ngày vào làm, tính mọi trạng thái. "
    "Cụm 'kể cả người đã nghỉ' vẫn là đếm người vào làm, bao gồm mọi trạng thái. "
    "admission_preferences: tổng số nguyện vọng theo ngày nộp, mỗi nguyện vọng tính một lần. "
    "course_registrations: tổng số lượt đăng ký học phần theo ngày đăng ký, mỗi lượt đăng ký tính một lần. "
    "Đặt include_change=true nếu người dùng yêu cầu số người hoặc số lượt tăng giảm so với năm trước. "
    "Trả metric=null nếu người dùng hỏi chỉ tiêu khác, tính phần trăm, dự báo, "
    "đếm theo nhóm phụ hoặc lọc thêm điều kiện như ngành, phòng, phương thức hay trạng thái. "
    'Ví dụ: "Đếm số người vào làm từng năm, kể cả người đã nghỉ, cho biết tăng giảm so với năm trước" '
    '=> {"metric":"employee_hires","include_change":true}. '
    '"Đếm số người vào làm từng năm, chỉ tính nhân viên đang làm" => {"metric":null,"include_change":false}.'
)


SQL_REPAIR_HINTS = {
    "42P01": "A table reference or alias is undefined. Every qualifier must match its exact FROM or JOIN alias.",
    "42703": "A column is undefined. Check each column against the source view in the catalog.",
    "42702": "A column is ambiguous. Qualify it with the correct FROM or JOIN alias.",
    "42803": "A grouping expression is invalid. Group by each selected non-aggregate column.",
    "42804": "Some expressions have incompatible data types. Check the filters or UNION branches.",
    "42883": "A function or operator does not support the operand types used. Check PostgreSQL types and casts.",
}


def provider_configured() -> bool:
    provider = settings.llm_provider.lower()
    return bool(
        settings.llm_model
        and (
            (provider == "ollama" and settings.ollama_base_url.startswith(("http://", "https://")))
            or (provider == "openai" and settings.llm_api_key)
        )
    )


def unsupported() -> AppException:
    return AppException(
        "UniLake chưa có dữ liệu hoặc ngữ cảnh để trả lời câu hỏi này",
        code="NLQ_UNSUPPORTED",
        status_code=422,
    )


def unavailable() -> AppException:
    return AppException(
        "Dịch vụ AI chưa sẵn sàng. Kiểm tra cấu hình, kết nối và model.",
        code="NLQ_UNAVAILABLE",
        status_code=503,
    )


def _invalid_plan() -> AppException:
    return AppException(
        "Model trả về kế hoạch truy vấn không hợp lệ", code="NLQ_INVALID_PLAN", status_code=422
    )


DOMAIN_INSTRUCTIONS = (
    "Phân loại các nguồn dữ liệu mà người dùng yêu cầu. Chỉ trả JSON có khóa domains. "
    "academic = Đào tạo: sinh viên đang học, lớp, khoa, học phần, học kỳ, bảng điểm. "
    "admissions = Tuyển sinh: thí sinh, nguyện vọng, hồ sơ xét tuyển, điểm THPT/học bạ/SAT, trúng tuyển, xác nhận nhập học. "
    "hr = Nhân sự: cán bộ, nhân viên, biên chế, phân công làm việc, học vị giảng viên. "
    "Chọn nguồn theo đối tượng cần đếm hoặc tính. Ngành và khóa có thể xuất hiện ở cả Đào tạo và Tuyển sinh. "
    'Ví dụ: Có bao nhiêu nhân viên đang làm việc? => {"domains":["hr"]}. '
    'Khóa này, ngành Công nghệ thông tin có bao nhiêu sinh viên từng lớp sinh hoạt? => {"domains":["academic"]}. '
    'Theo từng ngành, khóa này có bao nhiêu thí sinh nộp nguyện vọng? => {"domains":["admissions"]}. '
    'So sánh số thí sinh trúng tuyển và số sinh viên từng ngành => {"domains":["admissions","academic"]}. '
    'Đếm sinh viên và cán bộ => {"domains":["academic","hr"]}. '
    'Chỉ chọn các nguồn cần để tính kết quả, kể cả câu hỏi kết hợp. Trả {"domains":[]} khi câu hỏi không có nghiệp vụ trên.'
)

Plan = TypeVar("Plan", bound=BaseModel)


def _sql_instructions(
    domains: list[str], question: str, *, view_columns: dict[str, list[str]] | None = None
) -> str:
    academic_example = (
        "Example for khóa 2025 theo ngành: SELECT major_name, COUNT(*) AS so_sinh_vien FROM nlq_academic.students "
        "WHERE admission_year = '2025-2026' GROUP BY major_name. "
        if domains == ["academic"]
        else ""
    )
    multi_domain = (
        "Example shape for separate totals: SELECT 'sinh_vien' AS chi_tieu, COUNT(*) AS so_luong FROM nlq_academic.students "
        "UNION ALL SELECT 'nguyen_vong', COUNT(*) FROM nlq_admissions.applications "
        "UNION ALL SELECT 'nhan_vien', COUNT(*) FROM nlq_hr.employees. "
        if len(domains) == 3
        else ""
    )
    return (
        f"You translate natural Vietnamese business questions into read-only PostgreSQL. "
        f"Authorized domains: {', '.join(domains)}. "
        "Use only the fully qualified reporting views and columns below. "
        "Generate one SELECT with clear output aliases. Prefer the smallest set of views containing the requested columns. "
        "When a view has an alias, use that exact alias consistently for every qualified column. "
        "For tỷ lệ or phần trăm calculate a decimal percentage using numerator and denominator. "
        "Use UNION ALL with a metric label per branch for independent totals from several departments. "
        "For a single intake or tuyển sinh year such as 2026, admission_year is the text '2026-2027'. "
        "Use only fields present in the views. Do not invent data.\n"
        + rules_text(domains)
        + "\n"
        + academic_example
        + multi_domain
        + "\nViews in scope:\n"
        + catalog_text(domains, view_columns=view_columns)
        + "\n"
        + _rate_instructions(question, domains)
    )


async def plan_query(
    question: str, domains: list[str], *, chat: Callable[..., str] | None = None
) -> QueryPlan:
    if settings.llm_provider.lower() != "ollama":
        try:
            return QueryPlan(action="sql", sql=await generate_sql(question, domains))
        except ValidationError:
            raise _invalid_plan() from None
    if not provider_configured() or chat is None:
        raise unavailable()
    # Cohort years constrain the SQL, while the requested entities determine the domain.
    scope_question = COHORT_TIME_REFERENCE.sub(r"\1", question)
    intent = await _ollama_json(chat, scope_question, DOMAIN_INSTRUCTIONS, DomainIntent)
    if set(intent.domains).difference(domains):
        return QueryPlan(action="out_of_scope", domains=intent.domains)
    query_domains = intent.domains or domains
    if "academic" in query_domains and len(intent.domains) <= 1:
        if review_semester := configured_review_semester(question):
            return QueryPlan(
                action="grade_review", domains=["academic"], semester_code=review_semester
            )
        grade_settings = requested_comparison(question)
        if grade_settings is not None:
            grade_draft = await _ollama_json(
                chat, question, GRADE_COMPARISON_INSTRUCTIONS, GradeComparisonDraft
            )
            directions = (
                {"increase", "decrease", "all"}
                if grade_settings.baseline_semester
                else {"highest", "lowest", "all"}
            )
            if grade_draft.direction is not None and grade_draft.direction in directions:
                return QueryPlan(
                    action="grade_comparison",
                    domains=["academic"],
                    grade_comparison=GradeComparison(grade_settings, grade_draft.direction),
                )
    periods = requested_periods(question) if len(intent.domains) <= 1 else ()
    if periods:
        comparison = await _ollama_json(
            chat, question, PERIOD_METRIC_INSTRUCTIONS, PeriodMetricDraft
        )
        if comparison.metric is not None:
            metric_domain = SOURCES[comparison.metric].domain
            if metric_domain not in domains:
                return QueryPlan(action="out_of_scope", domains=[metric_domain])
            if not intent.domains or metric_domain in intent.domains:
                return QueryPlan(
                    action="period_comparison",
                    domains=[metric_domain],
                    period_comparison=PeriodComparison(
                        comparison.metric, periods, comparison.include_change
                    ),
                )
    expected = ", ".join(intent.domains)
    mode = (
        f"The question needs data from these authorized domains: {expected}. "
        "Use a separate SELECT per metric combined with UNION ALL for independent totals. "
        if len(intent.domains) > 1
        else ""
    )
    review = (
        "Set review_semester only if asked for the configured system grade-review policy. "
        "For a user-specified minimum sample size or top N, use sql and apply the requested value. "
        'For example: {"review_semester":"HK1-2026-2027"}. '
        if "academic" in query_domains
        else ""
    )
    instructions = (
        'Return JSON as {"sql":"a PostgreSQL SELECT"} for questions answerable from the views. '
        'If a required field is missing use {"sql":null}. '
        + mode
        + review
        + _sql_instructions(query_domains, question)
    )
    draft = await _ollama_json(chat, question, instructions, SqlDraft)
    if draft.sql is not None:
        return QueryPlan(action="sql", sql=draft.sql, domains=intent.domains)
    if draft.review_semester is not None:
        return QueryPlan(
            action="grade_review", semester_code=draft.review_semester, domains=intent.domains
        )
    return QueryPlan(action="unsupported", domains=intent.domains)


async def repair_sql(
    question: str,
    domains: list[str],
    sql: str,
    error: AppException,
    *,
    chat: Callable[..., str] | None,
) -> str | None:
    if settings.llm_provider.lower() != "ollama" or chat is None:
        return None
    state = str(error.details.get("sqlstate"))
    view_columns = error.details.get("available_columns")
    catalog = "Use only the following qualified views and their columns:\n" + catalog_text(
        domains, view_columns=view_columns
    )
    hint = SQL_REPAIR_HINTS.get(
        state,
        "Check PostgreSQL syntax and use only the allowed views, columns and read-only SELECT operations.",
    )
    repair_input = json.dumps({"question": question, "previous_sql": sql}, ensure_ascii=False)
    correction = "Make the smallest correction to the draft. Preserve the question's filters, measures and grouping. "
    if error.details.get("semantic_issue"):
        correction = (
            "Generate a fresh query using the original question and the business formula below. "
        )
        hint = (
            "The draft did not compute the requested percentage over the correct population. "
            "Rebuild the calculation from the question, including the requested counts, sample-size cutoff and ranking. "
            + (_rate_instructions(question, domains) or rules_text(domains))
        )
    if alias := error.details.get("undefined_alias"):
        hint += (
            f' The specific missing alias is "{alias}". Replace each wrong qualifier '
            "with the existing alias of the view owning that column. Keep the FROM and JOIN relations."
        )
    if state == "42703":
        # A fresh translation avoids anchoring the model on the invalid column in its own draft.
        repair_input = question
        correction = (
            "Generate a new SELECT from the question using only column names in the verified schema. "
            "Use COUNT(*) when counting rows. Use COUNT(DISTINCT key) when counting unique entities. "
            "Use ASCII snake_case output aliases such as row_count, with no spaces. "
        )
        if column := error.details.get("column"):
            hint = f'PostgreSQL rejected the nonexistent column "{column}". Replace that reference with a valid expression. '
        catalog = _sql_instructions(domains, question, view_columns=view_columns)
    if state == "42702" and (column := error.details.get("column")):
        hint += f' PostgreSQL found "{column}" in more than one source. Use the appropriate source alias.'
    instructions = (
        'Repair rejected PostgreSQL SQL. Return JSON as {"sql":"corrected SELECT"} or {"sql":null}. '
        + correction
        + catalog
        + "\nQuery validation feedback: "
        + hint
    )
    try:
        draft = await _ollama_json(
            chat,
            repair_input,
            instructions,
            SqlDraft,
        )
    except AppException:
        # Keep the original rejection if the optional repair cannot produce a draft.
        return None
    return draft.sql


def _rate_instructions(question: str, domains: list[str]) -> str:
    if not RATIO.search(question):
        return ""
    requested = requested_letter_grades(question).labels if "academic" in domains else ()
    if requested == ("F",):
        return (
            "For this question apply the following formula and the requested minimum and ranking. "
            + GRADE_FAILURE_RATE
        )
    if requested:
        return (
            f"Use the requested letter-grade labels {', '.join(requested)}. "
            "Count the selected labels in the numerator and count all attempts with a letter grade in the denominator. "
            "Apply the minimum sample size to the denominator for each requested semester. "
        )
    if (
        "admissions" in domains
        and CONFIRMED_APPLICANTS.search(question)
        and "thí sinh" in question.casefold()
    ):
        return ADMISSION_CONFIRMATION_RATE
    return ""


async def _ollama_json(
    chat: Callable[..., str], question: str, instructions: str, schema: type[Plan]
) -> Plan:
    try:
        output = await asyncio.to_thread(
            chat,
            base_url=settings.ollama_base_url,
            model=settings.llm_model,
            instructions=instructions,
            question=question,
            schema=schema.model_json_schema(),
            timeout=settings.llm_timeout_seconds,
        )
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError):
        raise unavailable() from None
    try:
        return schema.model_validate_json(output)
    except ValidationError:
        raise _invalid_plan() from None


async def generate_sql(question: str, domains: list[str]) -> str:
    if settings.llm_provider.lower() != "openai" or not provider_configured():
        raise unavailable()
    instructions = (
        _sql_instructions(domains, question)
        + " Return only SQL without markdown. Return OUT_OF_SCOPE if any requested domain is outside "
        "Authorized domains; otherwise return UNSUPPORTED if the data is not available."
    )

    def call() -> str:
        request = urllib.request.Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(
                {
                    "model": settings.llm_model,
                    "instructions": instructions,
                    "input": question,
                    "store": False,
                    "max_output_tokens": 2000,
                }
            ).encode(),
            headers={
                "Authorization": "Bearer " + settings.llm_api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=settings.llm_timeout_seconds) as response:
                payload = json.load(response)
            output = "".join(
                part.get("text", "")
                for item in payload.get("output", [])
                if item.get("type") == "message"
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            ).strip()
            if output == "OUT_OF_SCOPE":
                raise out_of_scope()
            if not output or output == "UNSUPPORTED":
                raise unsupported()
            return output
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
            raise unavailable() from None

    return await asyncio.to_thread(call)


async def dataset_domain(
    db: AsyncSession, manager: ManagerAccess, filters: ReportFilters
) -> Domain | None:
    if filters.dataset_id is None:
        return None
    clause, params = dataset_scope(manager, filters)
    domain = await db.scalar(text("SELECT d.domain FROM app.dataset d WHERE " + clause), params)
    if domain is None:
        raise AppException(
            "Không tìm thấy bộ dữ liệu trong phạm vi được hỏi",
            code="DATASET_NOT_FOUND",
            status_code=404,
        )
    return cast("Domain", domain)


async def query_dataset_ids(
    db: AsyncSession, manager: ManagerAccess, filters: ReportFilters, domains: tuple[str, ...]
) -> list[int]:
    clause, params = dataset_scope(manager, filters)
    rows = await db.execute(
        text("SELECT d.dataset_id, d.domain FROM app.dataset d WHERE " + clause), params
    )
    return sorted({dataset_id for dataset_id, domain in rows if domain in domains})
