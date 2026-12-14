"""VIEWER (Ban Giám hiệu) phải được AI đọc dữ liệu của mọi phòng ban.

Mart Gold lọc theo owner_department_id. Trước đây VIEWER chỉ mang một phòng bất kỳ, nên AI
báo "chưa có dữ liệu sinh viên" trong khi dashboard toàn trường vẫn có số liệu.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.core.roles import RoleCode
from app.modules.ai.access import authorization


@pytest.mark.asyncio
async def test_viewer_scope_covers_every_active_department(monkeypatch) -> None:
    departments = [
        {"department_id": 1, "department_code": "PTS"},
        {"department_id": 2, "department_code": "PDT"},
        {"department_id": 3, "department_code": "PNS"},
    ]
    monkeypatch.setattr(authorization, "active_roles", AsyncMock(return_value={"VIEWER"}))
    monkeypatch.setattr(authorization, "active_departments", AsyncMock(return_value=departments))
    monkeypatch.setattr(
        authorization,
        "load_all_active_dataset_ids_by_domain",
        AsyncMock(
            return_value={
                "academic": frozenset({10}),
                "admissions": frozenset({20}),
                "hr": frozenset({30}),
            }
        ),
    )

    auth = await authorization.build_ai_auth_context(AsyncMock(), {"sub": "9", "roles": ["VIEWER"]})

    assert auth.roles == frozenset({RoleCode.VIEWER})
    assert auth.department_ids == frozenset({1, 2, 3})
    assert auth.allowed_domains == frozenset({"academic", "admissions", "hr"})
    # Dataset vẫn tách theo phân hệ dù có nhiều phòng ban.
    assert auth.dataset_ids_for_domain("academic") == frozenset({10})
    assert auth.dataset_ids_for_domain("hr") == frozenset({30})
