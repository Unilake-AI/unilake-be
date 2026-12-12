"""HR scope EXISTS must stay valid when callers join assignment onto the query."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql

from app.modules.users import models as m
from app.repositories import staff_business_repo as business


def test_lecturer_scope_survives_assignment_join() -> None:
    query, _, _, _ = business.query_for("hr", "lecturers", (3,), None, staff_output=True)
    joined = query.join(m.Assignment, m.Assignment.employee_id == m.Lecturer.employee_id)

    sql = str(joined.compile(dialect=postgresql.dialect()))

    # Without explicit correlation the subquery loses its FROM and compiling raises.
    assert "EXISTS (SELECT 1 \nFROM app.assignment" in sql
