"""Manager V1: boundaries, metadata reads and SQL execution without an external AI call."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core.exceptions import AppException
from app.modules.manager import ai, business_sql, exploration, history
from app.modules.manager.access import ManagerAccess
from app.modules.manager.schemas import ManagerContext, ReportFilters
from tests.test_manager_api import environment as manager_environment

environment = manager_environment


def manager():
    return ManagerAccess(
        ManagerContext(
            user_id=11,
            roles=["HR_MANAGER"],
            domains=[],
            departments=[],
            default_domain="hr",
            note="",
        ),
        (("hr", 7),),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE nlq_hr.employees",
        "SELECT * FROM nlq_hr.employees; SELECT 1",
        "SELECT * FROM employees",
        "SELECT * FROM app.app_user",
        "SELECT * INTO copy FROM nlq_hr.employees",
        "SELECT * FROM nlq_hr.employees FOR UPDATE",
        "SELECT * FROM nlq_hr.employees WHERE pg_sleep(5) IS NULL",
        "SELECT set_config('unilake.nlq_dataset_ids', '{}', true) FROM nlq_hr.employees",
    ],
)
def test_reject_unsafe_or_unscoped_sql(sql):
    with pytest.raises(AppException):
        business_sql.validate_sql(sql, ["hr"])


def test_accepts_in_scope_postgres_joins_and_ctes():
    query = business_sql.validate_sql(
        "WITH by_unit AS (SELECT a.department_name, COUNT(DISTINCT e.employee_id) AS staff "
        "FROM nlq_hr.employees e JOIN nlq_hr.assignments a ON a.employee_id = e.employee_id "
        "GROUP BY a.department_name) SELECT * FROM by_unit ORDER BY staff DESC",
        ["hr"],
    )
    assert query.domains == ("hr",)
    assert query.views == ("nlq_hr.assignments", "nlq_hr.employees")
    assert query.sql.endswith("LIMIT 201")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM nlq_hr.employees UNION ALL SELECT * FROM nlq_academic.students",
        "WITH employees AS (SELECT * FROM nlq_academic.students) SELECT * FROM employees",
        "SELECT (SELECT COUNT(*) FROM nlq_academic.students) FROM nlq_hr.employees",
    ],
)
def test_checks_department_in_all_query_scopes(sql):
    with pytest.raises(AppException) as exc:
        business_sql.validate_sql(sql, ["hr"])
    assert exc.value.code == "NLQ_SCOPE_REQUIRED"


@pytest.mark.parametrize(
    ("limit", "expected"), [("", 201), (" LIMIT 99999", 201), (" LIMIT 10", 10)]
)
def test_result_bound(limit, expected):
    query = business_sql.validate_sql("SELECT * FROM nlq_hr.employees" + limit, ["hr"])
    assert query.sql.endswith(f"LIMIT {expected}")


@pytest.mark.parametrize(
    ("question", "sql", "domain", "issue"),
    [
        (
            "5 học phần có tỷ lệ điểm F cao nhất, ít nhất 50 lượt có điểm chữ?",
            "SELECT course_name, COUNT(*) FROM nlq_academic.grades WHERE letter_grade = 'F' "
            "GROUP BY course_name HAVING COUNT(*) >= 50 LIMIT 5",
            "academic",
            "grade_population",
        ),
        (
            "Tỷ lệ điểm F theo học phần?",
            "SELECT course_code, COUNT(*) / COUNT(letter_grade) FROM nlq_academic.grades "
            "WHERE semester_code = 'HK1-2026-2027' AND ('F' = letter_grade) GROUP BY course_code",
            "academic",
            "grade_population",
        ),
        (
            "Tỷ lệ điểm F theo học phần, chỉ tính học phần có ít nhất 50 lượt đã có điểm chữ?",
            "SELECT course_code, 100.0 * COUNT(*) FILTER (WHERE letter_grade = 'F') / COUNT(letter_grade) "
            "FROM nlq_academic.grades GROUP BY course_code HAVING COUNT(*) >= 50",
            "academic",
            "grade_sample_size",
        ),
        (
            "Tỷ lệ điểm F theo học phần, chỉ tính học phần có ít nhất 50 lượt đã có điểm chữ?",
            "SELECT course_code, fail_rate_percent FROM nlq_academic.course_grade_statistics WHERE failed_count >= 50",
            "academic",
            "grade_sample_size",
        ),
        (
            "Cho tôi số lượt điểm F và tỷ lệ điểm F theo học phần?",
            "SELECT course_code, COUNT(*) AS failed_count, 100.0 * COUNT(*) FILTER (WHERE letter_grade = 'F') "
            "/ COUNT(letter_grade) AS fail_rate_percent FROM nlq_academic.grades GROUP BY course_code",
            "academic",
            "grade_numerator",
        ),
        (
            "Tỷ lệ điểm A hoặc B+ theo học phần?",
            "SELECT course_code, 100.0 * COUNT(*) / COUNT(letter_grade) FROM nlq_academic.grades "
            "WHERE letter_grade IN ('A', 'B+') GROUP BY course_code",
            "academic",
            "grade_population",
        ),
        (
            "Tỷ lệ thí sinh xác nhận nhập học?",
            "SELECT COUNT(DISTINCT applicant_id) FROM nlq_admissions.applications WHERE enrollment_status = 'CONFIRMED'",
            "admissions",
            "missing_ratio",
        ),
        (
            "Phần trăm nhân viên đang làm việc?",
            "SELECT COUNT(*) FROM nlq_hr.employees WHERE employee_status = 'ACTIVE'",
            "hr",
            "missing_ratio",
        ),
    ],
)
def test_rate_query_rejects_counts_and_truncated_denominators(question, sql, domain, issue):
    with pytest.raises(AppException) as exc:
        business_sql.validate_sql(sql, [domain], question=question)
    assert exc.value.code == "INVALID_SQL"
    assert exc.value.details["semantic_issue"] == issue


def test_failure_count_is_valid_when_count_is_requested():
    query = business_sql.validate_sql(
        "SELECT course_code, COUNT(*) FROM nlq_academic.grades WHERE letter_grade = 'F' GROUP BY course_code",
        ["academic"],
        question="Có bao nhiêu lượt điểm F theo từng học phần?",
    )
    assert query.domains == ("academic",)


def test_failure_rate_keeps_all_graded_attempts_and_requested_minimum():
    query = business_sql.validate_sql(
        "SELECT course_code, 100.0 * COUNT(*) FILTER (WHERE letter_grade = 'F') "
        "/ NULLIF(COUNT(letter_grade), 0) AS rate FROM nlq_academic.grades "
        "GROUP BY course_code HAVING COUNT(letter_grade) >= 50 ORDER BY rate DESC LIMIT 5",
        ["academic"],
        question="5 học phần có tỷ lệ điểm F cao nhất, ít nhất 50 lượt có điểm chữ?",
    )
    assert "HAVING COUNT(letter_grade) >= 50" in query.sql
    assert query.sql.endswith("LIMIT 5")


def test_failure_rate_can_read_the_predefined_measure_with_dynamic_filters():
    query = business_sql.validate_sql(
        "SELECT course_code, failed_count, graded_count, fail_rate_percent "
        "FROM nlq_academic.course_grade_statistics WHERE semester_code = 'HK1-2026-2027' "
        "AND graded_count >= 50 ORDER BY fail_rate_percent DESC, course_code LIMIT 5",
        ["academic"],
        question="5 học phần có tỷ lệ điểm F cao nhất, ít nhất 50 lượt có điểm chữ?",
    )
    assert query.domains == ("academic",)
    assert query.sql.endswith("LIMIT 5")


def test_explicit_minimum_f_attempts_is_distinct_from_minimum_graded_attempts():
    query = business_sql.validate_sql(
        "SELECT course_code, fail_rate_percent FROM nlq_academic.course_grade_statistics WHERE failed_count >= 10",
        ["academic"],
        question="Tỷ lệ điểm F của học phần có ít nhất 10 lượt có điểm F?",
    )
    assert "failed_count >= 10" in query.sql


def test_history_rechecks_current_dataset_ownership_and_user():
    clause, params = history.history_scope(manager(), ReportFilters(domain="hr"))
    assert "h.app_user_id=:user" in clause
    assert "jsonb_array_elements_text(h.dataset_ids)" in clause
    assert "d.status='ACTIVE'" in clause
    assert "owner_department_id" in clause
    assert params["user"] == 11
    assert params["department_0"] == 7
    with pytest.raises(AppException):
        history.history_scope(manager(), ReportFilters(domain="academic"))


@pytest.mark.parametrize(
    "path",
    [
        "catalog?domain=academic",
        "query-history?domain=academic",
        "analysis-options?domain=academic",
        "publication-trend?domain=academic",
    ],
)
def test_metadata_cannot_expand_domain(environment, path):
    client, *_, db = environment
    assert client.get("/api/v1/manager/" + path).status_code == 403
    db.execute.assert_not_called()


@pytest.mark.parametrize(
    "path",
    [
        "catalog",
        "catalog/1",
        "catalog/1/lineage",
        "catalog/1/summary",
        "query-history",
        "query-history/" + str(uuid4()),
    ],
)
def test_new_manager_routes_require_manager_role(environment, path):
    client, user, *_ = environment
    user["roles"] = ["HR_STAFF"]
    assert client.get("/api/v1/manager/" + path).status_code == 403


@pytest.mark.parametrize("path", ["lineage", "summary"])
def test_unknown_dataset_cannot_leak_details(environment, path):
    client, *_, db = environment
    result = Mock()
    result.scalar_one.return_value = 0
    result.mappings.return_value.all.return_value = []
    db.execute.return_value = result

    response = client.get(f"/api/v1/manager/catalog/999/{path}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "DATASET_NOT_FOUND"
    assert db.execute.await_count == 2


@pytest.mark.asyncio
async def test_catalog_query_scopes_metadata_before_reading_fields():
    db = AsyncMock()
    result = Mock()
    result.scalar_one.return_value = 0
    result.mappings.return_value.all.return_value = []
    db.execute.return_value = result
    page = await exploration.catalog(db, manager(), ReportFilters())
    assert page.items == []
    for call in db.execute.await_args_list:
        assert call.args[1]["department_0"] == 7
        assert "d.status='ACTIVE'" in str(call.args[0])


@pytest.mark.asyncio
async def test_ai_missing_configuration_is_explicit(monkeypatch):
    monkeypatch.setattr(ai.settings, "llm_provider", "mock")
    with pytest.raises(AppException) as exc:
        await ai.generate_sql("Số nhân viên?", ["hr"])
    assert exc.value.code == "NLQ_UNAVAILABLE"
