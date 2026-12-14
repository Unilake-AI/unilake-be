from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import AppException
from app.repositories import manager_report_export_repo as repo


class Access:
    def __init__(self, user_id=7, domains=("admissions",)):
        self.context = SimpleNamespace(user_id=user_id)
        self.domains = domains

    def require_scope(self, domain: str | None = None) -> None:
        if domain not in self.domains:
            raise AppException("no", status_code=403, code="FORBIDDEN")


class Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self._rows


class Db:
    def __init__(self, rows=()):
        self.calls: list[tuple[str, dict]] = []
        self.rows = list(rows)

    async def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return Result(self.rows)


async def test_record_keeps_only_filled_params():
    db = Db()
    await repo.record(
        db,  # type: ignore[arg-type]
        Access(),  # type: ignore[arg-type]
        domain="admissions",
        kind="list",
        code="awaiting",
        title="Trúng tuyển chưa trả lời",
        file_format="xlsx",
        params={"year_label": "2026-2027", "major_code": None, "method_code": ""},
        scope_label="Năm 2026-2027 · Tất cả ngành, phương thức",
        row_count=20,
    )
    sql, params = db.calls[0]
    assert "INSERT INTO app.manager_report_export" in sql
    assert json.loads(params["params"]) == {"year_label": "2026-2027"}
    assert params["user"] == 7
    assert params["rows"] == 20


async def test_record_requires_scope():
    with pytest.raises(AppException):
        await repo.record(
            Db(),  # type: ignore[arg-type]
            Access(domains=("academic",)),  # type: ignore[arg-type]
            domain="admissions",
            kind="report",
            code="season",
            title="Báo cáo mùa tuyển sinh",
            file_format="pdf",
            params={},
            scope_label=None,
            row_count=None,
        )


async def test_recent_marks_own_exports():
    row = {
        "export_id": 3,
        "export_kind": "report",
        "code": "enrollment",
        "title": "Báo cáo nhập học",
        "file_format": "pdf",
        "params": {"year_label": "2026-2027"},
        "scope_label": "Năm 2026-2027 · so với năm 2025-2026",
        "row_count": None,
        "created_at": datetime(2026, 12, 11, 7, tzinfo=UTC),
        "exported_by": "Trần Tú",
    }
    db = Db([{**row, "app_user_id": 7}, {**row, "export_id": 2, "app_user_id": 9}])
    history = await repo.recent(db, Access(), "admissions")  # type: ignore[arg-type]
    assert [(i.export_id, i.mine) for i in history.items] == [(3, True), (2, False)]
    assert db.calls[0][1] == {"domain": "admissions", "limit": 10}
