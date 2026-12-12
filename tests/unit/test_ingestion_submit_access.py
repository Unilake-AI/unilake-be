from __future__ import annotations

import pytest

from app.core.exceptions import AppException
from app.modules.ingestion.services.access import submit_domains, upload_domains


@pytest.mark.parametrize("roles", [["DATA_ADMIN"], ["ADMIN", "DATA_ADMIN"]])
def test_data_admin_keeps_operating_access_but_cannot_submit(roles):
    user = {"sub": "1", "roles": roles}
    assert upload_domains(user) is None  # vẫn xem, cấu hình ánh xạ, nạp lại từ bản gốc
    with pytest.raises(AppException) as error:
        submit_domains(user)
    assert error.value.code == "UPLOAD_OWNER_REQUIRED"
    assert error.value.status_code == 403


def test_staff_submit_their_own_department_only():
    assert submit_domains({"sub": "2", "roles": ["HR_STAFF"]}) == frozenset({"hr"})
    assert submit_domains({"sub": "3", "roles": ["DATA_ADMIN", "ADMISSIONS_STAFF"]}) == frozenset(
        {"admissions"}
    )


@pytest.mark.parametrize("roles", [["VIEWER"], ["HR_MANAGER"], []])
def test_other_roles_cannot_submit(roles):
    with pytest.raises(AppException) as error:
        submit_domains({"sub": "4", "roles": roles})
    assert error.value.code == "FORBIDDEN"
