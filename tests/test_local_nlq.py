from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.deps import get_current_user
from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.manager import (
    access,
    ai,
    decisions,
    history,
    period_comparison,
    semester_comparison,
)
from app.modules.manager.router import router as manager_router
from app.modules.nlq.dependencies import get_business_executor, get_local_chat
from app.modules.nlq.router import router as nlq_router
from app.repositories.manager_report_repo import dataset_scope
from app.shared.reporting import ReportFilters

DEPARTMENTS = [
    {"department_id": 1, "department_code": "PNS", "department_name": "Nhân sự"},
    {"department_id": 2, "department_code": "PDT", "department_name": "Đào tạo"},
    {"department_id": 3, "department_code": "PTS", "department_name": "Tuyển sinh"},
]


@pytest.fixture
def api(monkeypatch):
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(nlq_router)
    app.include_router(manager_router)
    user = {"sub": "12", "roles": ["HR_MANAGER"]}
    db = AsyncMock()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_business_executor] = lambda: db.run_business_query
    monkeypatch.setattr(
        access, "active_roles", AsyncMock(side_effect=lambda *args: set(user["roles"]))
    )
    monkeypatch.setattr(access, "active_departments", AsyncMock(return_value=DEPARTMENTS))
    monkeypatch.setattr(access, "active_department_choices", AsyncMock(return_value=[]))
    monkeypatch.setattr(history, "record", AsyncMock(return_value="example-query"))
    return TestClient(app), user, db


@pytest.mark.parametrize(
    ("role", "allowed", "denied"),
    [
        ("HR_MANAGER", "hr", "academic"),
        ("ACADEMIC_MANAGER", "academic", "admissions"),
        ("ADMISSIONS_MANAGER", "admissions", "hr"),
    ],
)
def test_manager_cannot_expand_scope_using_payload(api, monkeypatch, role, allowed, denied):
    client, user, db = api
    user["roles"] = [role]
    plan = AsyncMock(return_value=ai.QueryPlan(action="unsupported"))
    monkeypatch.setattr(ai, "plan_query", plan)
    assert (
        client.post("/nlq/ask", json={"question": "Bao nhiêu?", "domain": denied}).status_code
        == 403
    )
    plan.assert_not_awaited()
    assert client.post("/nlq/ask", json={"question": "Bao nhiêu?"}).status_code == 422
    plan.assert_awaited_once_with("Bao nhiêu?", [allowed], chat=None)
    db.run_business_query.assert_not_awaited()


@pytest.mark.parametrize("action", ["out_of_scope", "sql"])
def test_outside_department_is_rejected_without_querying_postgres(api, monkeypatch, action):
    client, _, db = api
    sql = "SELECT COUNT(*) FROM nlq_academic.students" if action == "sql" else None
    plan = AsyncMock(return_value=ai.QueryPlan(action=action, sql=sql, domains=["academic"]))
    monkeypatch.setattr(ai, "plan_query", plan)
    repair = AsyncMock()
    monkeypatch.setattr(ai, "repair_sql", repair)
    response = client.post("/nlq/ask", json={"question": "Trường có bao nhiêu sinh viên?"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "NLQ_SCOPE_REQUIRED"
    db.run_business_query.assert_not_awaited()
    repair.assert_not_awaited()


@pytest.mark.parametrize(
    ("replacement", "expected_status", "executions"),
    [
        ("SELECT s.cohort_code FROM nlq_academic.students AS s", 200, 2),
        ("SELECT COUNT(*) FROM nlq_hr.employees", 403, 1),
        ("SELECT wrong.cohort_code FROM nlq_academic.students AS s", 422, 2),
    ],
)
def test_repair_runs_once_and_rechecks_scope(
    api, monkeypatch, replacement, expected_status, executions
):
    client, user, db = api
    user["roles"] = ["ACADEMIC_MANAGER"]
    sql = "SELECT c.cohort_code FROM nlq_academic.students AS s"
    monkeypatch.setattr(
        ai, "plan_query", AsyncMock(return_value=ai.QueryPlan(action="sql", sql=sql))
    )
    repair = AsyncMock(return_value=replacement)
    monkeypatch.setattr(ai, "repair_sql", repair)
    error = AppException(
        "Query rejected", status_code=422, code="INVALID_SQL", details={"sqlstate": "42P01"}
    )
    db.execute.return_value = [(51, "academic")]
    outcome = [{"cohort_code": "K32"}] if expected_status == 200 else error
    db.run_business_query.side_effect = [error, outcome]

    question = "Có những lớp sinh hoạt nào?"
    response = client.post("/nlq/ask", json={"question": question})

    assert response.status_code == expected_status
    repair.assert_awaited_once_with(question, ["academic"], sql + " LIMIT 201", error, chat=None)
    assert db.run_business_query.await_count == executions
    if expected_status == 200:
        assert response.json()["rows"] == outcome
        db.run_business_query.assert_awaited_with(
            replacement + " LIMIT 201", ("academic",), [51], ("nlq_academic.students",)
        )


def test_staff_role_requires_matching_active_assignment(api):
    client, user, _ = api
    user["roles"] = ["ACADEMIC_STAFF"]
    assignments = access.active_department_choices
    assignments.return_value = [DEPARTMENTS[0]]
    assert client.get("/manager/ai-capabilities").status_code == 403
    assignments.return_value = [DEPARTMENTS[0], DEPARTMENTS[1]]
    assert client.get("/manager/ai-capabilities").json()["domains"] == ["academic"]
    assert (
        client.post("/nlq/ask", json={"question": "Bao nhiêu?", "domain": "hr"}).status_code == 403
    )


HIRING_COMPARISON = (
    "Trong cùng giai đoạn từ ngày 1/1 đến hết ngày 30/11 của các năm 2024, 2025 và 2026, "
    "trường có bao nhiêu người bắt đầu làm việc mỗi năm? Tính theo ngày vào làm, "
    "kể cả người hiện đã nghỉ, và cho biết mức tăng hoặc giảm so với năm trước."
)


def test_nlq_compares_repeated_periods_with_bound_dates(api, monkeypatch):
    client, _, db = api
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(
        side_effect=['{"domains":["hr"]}', '{"metric":"employee_hires","include_change":true}']
    )
    client.app.dependency_overrides[get_local_chat] = lambda: chat
    db.execute.return_value = [(51, "hr")]
    db.run_business_query.return_value = [
        {"year": 2024, "total": 5, "change_from_previous_year": None}
    ]

    response = client.post("/nlq/ask", json={"question": HIRING_COMPARISON})

    assert response.status_code == 200
    assert chat.call_count == 2
    sql = response.json()["sql"]
    assert "r.hire_date >= p.start_date AND r.hire_date < p.end_date + 1" in sql
    assert "employee_status" not in sql
    assert "change_from_previous_year" in sql
    db.run_business_query.assert_awaited_once_with(
        sql,
        ("hr",),
        [51],
        ("nlq_hr.employees",),
        parameters=(
            [2024, 2025, 2026],
            [date(year, 1, 1) for year in range(2024, 2027)],
            [date(year, 11, 30) for year in range(2024, 2027)],
        ),
    )


def test_period_comparison_cannot_expand_scope(api, monkeypatch):
    client, _, db = api
    periods = period_comparison.requested_periods(HIRING_COMPARISON)
    plan = ai.QueryPlan(
        action="period_comparison",
        period_comparison=period_comparison.PeriodComparison(
            "admission_preferences", periods, True
        ),
    )
    monkeypatch.setattr(ai, "plan_query", AsyncMock(return_value=plan))

    response = client.post("/nlq/ask", json={"question": HIRING_COMPARISON})

    assert response.status_code == 403
    db.run_business_query.assert_not_awaited()


@pytest.mark.asyncio
async def test_period_comparison_with_additional_filters_can_use_normal_sql(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    question = (
        "Từ 1/1 đến 30/11 các năm 2024 đến 2026, đếm số người vào làm chỉ trong nhóm đang làm việc."
    )
    sql = "SELECT COUNT(*) FROM nlq_hr.employees WHERE employee_status = 'ACTIVE'"
    chat = Mock(side_effect=['{"domains":["hr"]}', '{"metric":null}', '{"sql":"' + sql + '"}'])

    plan = await ai.plan_query(question, ["hr"], chat=chat)

    assert plan.action == "sql"
    assert plan.sql == sql


@pytest.mark.parametrize("years", ["2024 đến 2026", "2024, 2025, và 2026", "2024\u20132026"])
def test_repeated_periods_preserve_all_requested_years(years):
    periods = period_comparison.requested_periods(
        f"Từ ngày 01/01 tới hết ngày 30/11 của các năm {years}"
    )
    assert [period.year for period in periods] == [2024, 2025, 2026]
    assert all((period.end_date.month, period.end_date.day) == (11, 30) for period in periods)


def test_repeated_periods_reject_invalid_calendar_date():
    with pytest.raises(AppException) as exc:
        period_comparison.requested_periods("Từ 1/1 đến 30/2 trong các năm 2024 và 2025")
    assert exc.value.code == "INVALID_NLQ_PERIOD"


GRADE_COMPARISON_QUESTION = (
    "So sánh tỷ lệ điểm F theo học phần giữa học kỳ 1 năm học 2025-2026 và học kỳ 1 năm học 2026-2027. "
    "Chỉ xét học phần có ít nhất 50 lượt đã có điểm chữ ở mỗi kỳ. "
    "Cho tôi 5 học phần có tỷ lệ F tăng nhiều nhất, kèm tỷ lệ từng kỳ và mức tăng theo điểm phần trăm."
)


def test_nlq_compares_grade_rates_in_both_semesters(api, monkeypatch):
    client, user, db = api
    user["roles"] = ["ACADEMIC_MANAGER"]
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(side_effect=['{"domains":["academic"]}', '{"direction":"increase"}'])
    client.app.dependency_overrides[get_local_chat] = lambda: chat
    db.execute.return_value = [(51, "academic")]
    db.run_business_query.return_value = [
        {"course_code": "ACC 202", "change_percentage_points": "10.39"}
    ]

    response = client.post("/nlq/ask", json={"question": GRADE_COMPARISON_QUESTION})

    assert response.status_code == 200
    assert chat.call_count == 2
    sql = response.json()["sql"]
    assert "baseline.graded_count >= $3::bigint" in sql
    assert "recent.graded_count >= $3::bigint" in sql
    assert "baseline.course_code = recent.course_code" in sql
    assert "WHERE change_pp > 0 ORDER BY change_pp DESC, course_code" in sql
    db.run_business_query.assert_awaited_once_with(
        sql,
        ("academic",),
        [51],
        ("nlq_academic.course_grade_distribution",),
        parameters=("HK1-2025-2026", "HK1-2026-2027", 50, 5, ["F"]),
    )


def test_grade_comparison_cannot_expand_scope(api, monkeypatch):
    client, _, db = api
    settings = semester_comparison.requested_comparison(GRADE_COMPARISON_QUESTION)
    assert settings is not None
    plan = ai.QueryPlan(
        action="grade_comparison",
        grade_comparison=semester_comparison.GradeComparison(settings, "increase"),
    )
    monkeypatch.setattr(ai, "plan_query", AsyncMock(return_value=plan))

    response = client.post("/nlq/ask", json={"question": GRADE_COMPARISON_QUESTION})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "NLQ_SCOPE_REQUIRED"
    db.run_business_query.assert_not_awaited()


def test_grade_comparison_reads_changed_semesters_threshold_and_limit():
    settings = semester_comparison.requested_comparison(
        "So sánh tỷ lệ điểm F theo học phần giữa HK2-2025-2026 và học kỳ 2 năm 2024-2025. "
        "Xét học phần có tối thiểu 80 lượt có điểm chữ mỗi kỳ và lấy top 3 có tỷ lệ giảm nhiều nhất."
    )
    assert settings is not None
    assert settings == ("HK2-2024-2025", "HK2-2025-2026", 80, 3, ("F",), False)
    query = semester_comparison.build_query(
        semester_comparison.GradeComparison(settings, "decrease")
    )
    assert "WHERE change_pp < 0 ORDER BY change_pp ASC, course_code" in query.sql


def test_grade_comparison_does_not_ignore_other_sample_constraints():
    question = GRADE_COMPARISON_QUESTION + " Chỉ tính học phần có ít nhất 10 lượt điểm F."
    assert semester_comparison.requested_comparison(question) is None


@pytest.mark.parametrize(
    ("wording", "labels", "combined"),
    [
        ("tỷ lệ A+", ("A+",), False),
        ("tỷ lệ điểm chữ b+ và D", ("B+", "D"), False),
        ("tỷ lệ điểm A hoặc B+", ("A", "B+"), True),
        ("tỷ lệ từng điểm chữ A và D+", ("A", "D+"), False),
        ("phân bố điểm chữ", (), False),
    ],
)
def test_grade_rates_take_labels_from_the_question(wording, labels, combined):
    settings = semester_comparison.requested_comparison(
        f"Cho tôi {wording} theo học phần trong HK1-2026-2027."
    )
    assert settings is not None
    assert settings.baseline_semester is None
    assert settings.grades == labels
    assert settings.combine_grades is combined
    query = semester_comparison.build_query(semester_comparison.GradeComparison(settings, "all"))
    assert query.parameters[-1] == list(labels)
    assert "COALESCE((c.current_counts ->> grade)::bigint, 0)" in query.sql
    assert "NULLIF(c.current_graded_count, 0)" in query.sql


@pytest.mark.asyncio
async def test_grade_comparison_can_fall_back_for_disaggregated_questions(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(side_effect=['{"domains":["academic"]}', '{"direction":null}', '{"sql":null}'])
    question = GRADE_COMPARISON_QUESTION + " Chỉ tính sinh viên ngành Công nghệ thông tin."

    plan = await ai.plan_query(question, ["academic"], chat=chat)

    assert plan.action == "unsupported"
    assert chat.call_count == 3


def test_viewer_queries_all_domains_without_gaining_other_manager_endpoints(api, monkeypatch):
    client, user, db = api
    user["roles"] = ["VIEWER"]
    sql = " UNION ALL ".join(
        f"SELECT '{domain}' AS domain, COUNT(*) AS total FROM nlq_{domain}.{view}"
        for domain, view in (
            ("hr", "employees"),
            ("academic", "students"),
            ("admissions", "applications"),
        )
    )
    plan = AsyncMock(return_value=ai.QueryPlan(action="sql", sql=sql))
    monkeypatch.setattr(ai, "plan_query", plan)
    db.execute.return_value = [(1, "hr"), (2, "academic"), (3, "admissions")]
    db.run_business_query.return_value = [
        {"domain": domain, "total": 42} for _, domain in db.execute.return_value
    ]
    assert client.get("/manager/context").status_code == 403
    assert client.get("/manager/ai-capabilities").json()["domains"] == [
        "hr",
        "academic",
        "admissions",
    ]
    response = client.post("/nlq/ask", json={"question": "Tổng hợp theo phòng"})
    assert response.status_code == 200
    assert {row["domain"] for row in response.json()["rows"]} == {"hr", "academic", "admissions"}
    plan.assert_awaited_once_with(
        "Tổng hợp theo phòng", ["hr", "academic", "admissions"], chat=None
    )
    db.run_business_query.assert_awaited_once_with(
        response.json()["sql"],
        ("academic", "admissions", "hr"),
        [1, 2, 3],
        ("nlq_academic.students", "nlq_admissions.applications", "nlq_hr.employees"),
    )
    query = str(db.execute.await_args.args[0])
    assert "d.status='ACTIVE'" in query
    assert "owner_department_id" not in query


def test_forbidden_dataset_cannot_reach_model(api, monkeypatch):
    client, _, db = api
    db.scalar.return_value = None
    plan = AsyncMock()
    monkeypatch.setattr(ai, "plan_query", plan)
    response = client.post("/nlq/ask", json={"question": "Bao nhiêu?", "dataset_id": 90})
    assert response.status_code == 404
    query, bindings = db.scalar.await_args.args
    assert "d.owner_department_id=:department_0" in str(query)
    assert bindings["department_0"] == 1
    assert bindings["dataset"] == 90
    plan.assert_not_awaited()


def test_grade_plan_cannot_read_academic_data_as_hr(api, monkeypatch):
    client, user, _ = api
    plan = AsyncMock(
        return_value=ai.QueryPlan(action="grade_review", semester_code="HK1-2026-2027")
    )
    report = AsyncMock(
        return_value=([{"course_code": "CS 226", "needs_review": True}], [91], False, "Quy tắc mẫu")
    )
    monkeypatch.setattr(ai, "plan_query", plan)
    monkeypatch.setattr(decisions, "grade_review", report)
    payload = {"question": "Môn nào có tỷ lệ F cao trong HK1-2026-2027?"}
    assert client.post("/nlq/ask", json=payload).status_code == 403
    report.assert_not_awaited()

    user["roles"] = ["ACADEMIC_MANAGER"]
    response = client.post("/nlq/ask", json=payload)
    assert response.status_code == 200
    assert response.json()["sql"] == ""
    assert response.json()["rows"][0]["needs_review"]
    assert history.record.await_args.args[3:5] == ("academic", [91])


@pytest.mark.asyncio
async def test_ollama_uses_structured_plan_and_rejects_extra_fields(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    intent = '{"domains":["academic"]}'
    chat = Mock(side_effect=[intent, '{"review_semester":"HK1-2026-2027"}'])
    question = "Xem danh sách học phần cần rà soát trong HK1-2026-2027"
    plan = await ai.plan_query(question, ["academic"], chat=chat)
    assert plan.semester_code == "HK1-2026-2027"
    assert chat.call_args.kwargs["schema"]["additionalProperties"] is False
    assert "nlq_academic.students" in chat.call_args.kwargs["instructions"]
    assert "nlq_hr.employees" not in chat.call_args.kwargs["instructions"]
    assert "nlq_admissions.applications" not in chat.call_args.kwargs["instructions"]
    chat.side_effect = [
        intent,
        '{"review_semester":"HK1-2026-2027","min_count":1}',
    ]
    with pytest.raises(AppException) as error:
        await ai.plan_query(question, ["academic"], chat=chat)
    assert error.value.code == "NLQ_INVALID_PLAN"


@pytest.mark.asyncio
async def test_configured_f_policy_remains_distinct_from_generic_grade_analysis(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(return_value='{"domains":["academic"]}')
    question = "Áp dụng ngưỡng rà soát điểm F của hệ thống và đánh dấu môn cần rà soát trong HK1-2026-2027."

    plan = await ai.plan_query(question, ["academic"], chat=chat)

    assert plan.action == "grade_review"
    assert plan.semester_code == "HK1-2026-2027"
    assert (
        semester_comparison.configured_review_semester(question.replace("điểm F", "điểm B+"))
        is None
    )


@pytest.mark.asyncio
async def test_ollama_classifies_mixed_department_question_before_receiving_catalog(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(return_value='{"domains":["academic","hr"]}')
    plan = await ai.plan_query("Cho tôi tổng số sinh viên và nhân viên", ["academic"], chat=chat)
    assert plan.action == "out_of_scope"
    chat.assert_called_once()
    assert "nlq_academic.students" not in chat.call_args.kwargs["instructions"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cohort", ["2024", "tuyển sinh 2025", "tuyển sinh năm 2026", "2025\u20132026"]
)
async def test_cohort_time_reference_does_not_change_routing_or_lose_sql_filter(
    monkeypatch, cohort
):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(
        side_effect=['{"domains":["academic"]}', '{"sql":"SELECT * FROM nlq_academic.students"}']
    )
    question = (
        f"Khóa {cohort}, ngành Công nghệ thông tin có bao nhiêu sinh viên trong từng lớp sinh hoạt?"
    )

    plan = await ai.plan_query(question, ["academic"], chat=chat)

    assert plan.action == "sql"
    routing, draft = chat.call_args_list
    assert (
        routing.kwargs["question"]
        == "Khóa, ngành Công nghệ thông tin có bao nhiêu sinh viên trong từng lớp sinh hoạt?"
    )
    assert draft.kwargs["question"] == question


@pytest.mark.asyncio
async def test_cohort_normalization_keeps_explicit_admissions_requests_outside_academic_scope(
    monkeypatch,
):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    chat = Mock(return_value='{"domains":["admissions"]}')
    plan = await ai.plan_query(
        "Khóa tuyển sinh 2025 có bao nhiêu thí sinh trúng tuyển?", ["academic"], chat=chat
    )

    assert plan.action == "out_of_scope"
    chat.assert_called_once()
    assert chat.call_args.kwargs["question"] == "Khóa có bao nhiêu thí sinh trúng tuyển?"


@pytest.mark.asyncio
async def test_repair_prompt_uses_scoped_catalog_and_sqlstate_hint(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    chat = Mock(return_value='{"sql":"SELECT s.cohort_code FROM nlq_academic.students s"}')
    error = AppException(
        "Raw server detail",
        code="INVALID_SQL",
        details={"sqlstate": "42P01", "undefined_alias": "c"},
    )
    sql = await ai.repair_sql(
        "Danh sách lớp sinh hoạt?", ["academic"], "SELECT c.cohort_code", error, chat=chat
    )

    assert sql == "SELECT s.cohort_code FROM nlq_academic.students s"
    instructions = chat.call_args.kwargs["instructions"]
    assert "alias is undefined" in instructions
    assert 'missing alias is "c"' in instructions
    assert "nlq_academic.cohort_classes" in instructions
    assert "nlq_hr.employees" not in instructions
    assert "Raw server detail" not in instructions


@pytest.mark.asyncio
async def test_column_repair_uses_actual_view_columns_and_ignores_other_departments(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    chat = Mock(return_value='{"sql":"SELECT COUNT(*) FROM nlq_admissions.applications"}')
    error = AppException(
        "Raw server detail",
        code="INVALID_SQL",
        details={
            "sqlstate": "42703",
            "column": "a.application_id",
            "available_columns": {
                "nlq_admissions.applications": ["admission_id", "applicant_id", "method_name"],
                "nlq_hr.employees": ["employee_id"],
            },
        },
    )

    await ai.repair_sql(
        "Có bao nhiêu nguyện vọng?",
        ["admissions"],
        "SELECT COUNT(a.application_id) FROM nlq_admissions.applications a",
        error,
        chat=chat,
    )

    instructions = chat.call_args.kwargs["instructions"]
    assert 'nonexistent column "a.application_id"' in instructions
    assert chat.call_args.kwargs["question"] == "Có bao nhiêu nguyện vọng?"
    assert "nlq_admissions.applications(admission_id, applicant_id, method_name)" in instructions
    assert "preference_rank" not in instructions
    assert "nlq_hr.employees" not in instructions
    assert "Raw server detail" not in instructions


@pytest.mark.asyncio
async def test_postgres_query_scopes_datasets_to_authorized_department(monkeypatch):
    db = AsyncMock()
    monkeypatch.setattr(ai.settings, "llm_provider", "ollama")
    monkeypatch.setattr(ai.settings, "llm_model", "qwen2.5-coder:7b")
    monkeypatch.setattr(access, "active_roles", AsyncMock(return_value={"HR_MANAGER"}))
    monkeypatch.setattr(access, "active_departments", AsyncMock(return_value=DEPARTMENTS))
    reader = await access.query_access(db, {"sub": "12", "roles": ["HR_MANAGER"]})
    db.execute.return_value = [(5, "hr"), (6, "academic")]
    assert await ai.query_dataset_ids(db, reader, ReportFilters(), ("hr",)) == [5]
    query, params = db.execute.await_args.args
    assert "d.owner_department_id=:department_0" in str(query)
    assert params["domain_0"] == "hr"


@pytest.mark.asyncio
async def test_viewer_history_hides_old_datasets_after_viewer_role_is_removed(monkeypatch):
    db = AsyncMock()
    current_roles = AsyncMock(return_value={"VIEWER", "HR_MANAGER"})
    monkeypatch.setattr(access, "active_roles", current_roles)
    monkeypatch.setattr(access, "active_departments", AsyncMock(return_value=DEPARTMENTS))
    user = {"sub": "12", "roles": ["VIEWER", "HR_MANAGER"]}
    viewer_scope, viewer_params = history.history_scope(
        await access.query_access(db, user), ReportFilters()
    )
    assert "h.app_user_id=:user" in viewer_scope
    assert "owner_department_id" not in viewer_scope
    assert viewer_params["user"] == 12

    current_roles.return_value = {"HR_MANAGER"}
    reader = await access.query_access(db, user)
    restricted_scope, restricted_params = history.history_scope(reader, ReportFilters())
    assert "d.owner_department_id=:department_0" in restricted_scope
    assert restricted_params["department_0"] == 1
    assert dataset_scope(reader, ReportFilters())[1]["domain_0"] == "hr"
