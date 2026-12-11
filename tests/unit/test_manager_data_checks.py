from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy.exc import ProgrammingError

from app.repositories.manager_data_checks_repo import ACADEMIC_CHECKS, run_data_checks


class _Result:
    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row

    def mappings(self) -> _Result:
        return self

    def one(self) -> dict[str, Any]:
        return self._row


class _FakeDB:
    """Trả kết quả theo phép kiểm tra; phép 'class_over_capacity' giả lập lỗi SQL."""

    def __init__(self) -> None:
        self.current = 0

    @asynccontextmanager
    async def begin_nested(self):
        yield

    async def execute(self, stmt: Any) -> _Result:
        check = ACADEMIC_CHECKS[self.current]
        self.current += 1
        if check.check_id == "class_over_capacity":
            raise ProgrammingError("SELECT", {}, Exception("missing table"))
        if check.check_id == "course_without_curriculum":
            return _Result({"total": 12, "affected": 12, "samples": ["HP1", "HP2"]})
        return _Result({"total": 10, "affected": 0, "samples": None})


class _Access:
    scopes = (("academic", 2),)

    def require_scope(self, domain: str | None = None) -> None:
        assert domain == "academic"


@pytest.mark.asyncio
async def test_checks_report_counts_and_survive_a_failing_check() -> None:
    resp = await run_data_checks(_FakeDB(), _Access(), "academic")  # type: ignore[arg-type]
    by_id = {i.check_id: i for i in resp.items}
    assert resp.supported is True
    assert len(resp.items) == len(ACADEMIC_CHECKS)
    course = by_id["course_without_curriculum"]
    assert (course.affected, course.total, course.samples) == (12, 12, ["HP1", "HP2"])
    assert course.category == "completeness"
    assert any("khoa" in i for i in course.impact)
    # Một phép lỗi thì chỉ phép đó "chưa kiểm tra được", các phép khác vẫn có kết quả.
    assert by_id["class_over_capacity"].affected is None
    assert by_id["grade_out_of_range"].affected == 0


@pytest.mark.asyncio
async def test_other_domains_have_no_checks_yet() -> None:
    class HrAccess:
        scopes = (("hr", 1),)

        def require_scope(self, domain: str | None = None) -> None:
            pass

    resp = await run_data_checks(_FakeDB(), HrAccess(), "hr")  # type: ignore[arg-type]
    assert resp.supported is False
    assert resp.items == []


def test_every_check_has_business_wording() -> None:
    ids = [c.check_id for c in ACADEMIC_CHECKS]
    assert len(ids) == len(set(ids))
    for c in ACADEMIC_CHECKS:
        assert c.title.endswith("?")
        assert c.impact
        assert c.fix_hint
        assert "count(*) FILTER" in c.sql


def test_every_academic_check_names_an_existing_dataset_to_fix() -> None:
    from app.repositories.manager_data_checks_repo import ACADEMIC_CHECKS

    known = {
        "Khung chương trình",
        "Khoa",
        "Ngành đào tạo",
        "Chương trình đào tạo",
        "Sinh viên",
        "Lớp sinh hoạt",
        "Học phần",
        "Học kỳ",
        "Lớp học phần",
        "Phân công giảng dạy",
        "Đăng ký học phần",
        "Kết quả học tập",
    }
    assert len(ACADEMIC_CHECKS) == 15
    assert {c.fix_dataset for c in ACADEMIC_CHECKS} <= known


def test_admissions_checks_have_business_wording_and_point_to_the_application_dataset() -> None:
    from app.repositories.manager_data_checks_repo import ADMISSIONS_CHECKS, CHECKS_BY_DOMAIN

    assert CHECKS_BY_DOMAIN["admissions"] is ADMISSIONS_CHECKS
    ids = [c.check_id for c in ADMISSIONS_CHECKS]
    assert len(ids) == len(set(ids)) == 10
    assert {c.category for c in ADMISSIONS_CHECKS} == {"completeness", "consistency"}
    for c in ADMISSIONS_CHECKS:
        assert c.title.endswith("?")
        assert c.impact
        assert c.fix_hint
        assert "count(*) FILTER" in c.sql
    # Kết quả xét tuyển và nhập học nằm trong hồ sơ đăng ký: sửa ở bộ này.
    assert {c.fix_dataset for c in ADMISSIONS_CHECKS} == {"Hồ sơ đăng ký xét tuyển"}


@pytest.mark.asyncio
async def test_admissions_domain_runs_its_checks() -> None:
    from app.repositories.manager_data_checks_repo import ADMISSIONS_CHECKS

    class _AdmissionsDB(_FakeDB):
        async def execute(self, stmt: Any) -> _Result:
            check = ADMISSIONS_CHECKS[self.current]
            self.current += 1
            if check.check_id == "pending_too_long":
                return _Result({"total": 44, "affected": 44, "samples": ["Thí sinh A · CNTT"]})
            return _Result({"total": 10, "affected": 0, "samples": None})

    class _AdmissionsAccess:
        def require_scope(self, domain: str | None = None) -> None:
            assert domain == "admissions"

    resp = await run_data_checks(_AdmissionsDB(), _AdmissionsAccess(), "admissions")  # type: ignore[arg-type]
    assert resp.supported is True
    pending = next(i for i in resp.items if i.check_id == "pending_too_long")
    assert (pending.affected, pending.samples) == (44, ["Thí sinh A · CNTT"])
