from __future__ import annotations

from app.repositories.iam_audit_repo import Lookups, _device, describe, summary_conclusion

LOOKUPS = Lookups(
    users={9: "hieutruong", 4: "duc"},
    employees={8: "Phan Quốc Việt", 6: "Bùi Thị Kim Oanh"},
    departments={1: "Phòng Tuyển sinh"},
    positions={1: "Trưởng phòng"},
    roles={"VIEWER": "Ban Giám hiệu", "ACADEMIC_STAFF": "Nhân viên Đào tạo"},
)


def test_describe_uses_names_instead_of_ids():
    assert describe(
        "ACCOUNT_CREATED",
        9,
        {"roles": ["VIEWER"], "employee_id": {"before": None, "after": 8}},
        LOOKUPS,
    ) == ("Tạo tài khoản hieutruong, vai trò Ban Giám hiệu, gắn hồ sơ Phan Quốc Việt")
    assert describe(
        "ASSIGNMENT_CREATED",
        77,
        {
            "employee_id": 6,
            "department_id": 1,
            "position_id": 1,
            "start_date": "2026-12-02",
            "end_date": "2027-06-30",
        },
        LOOKUPS,
    ) == (
        "Phân công Bùi Thị Kim Oanh vào Phòng Tuyển sinh, chức vụ Trưởng phòng, "
        "từ 02/12/2026 đến 30/06/2027"
    )
    assert describe(
        "ROLES_UPDATED", 4, {"roles": {"before": [], "after": ["ACADEMIC_STAFF"]}}, LOOKUPS
    ) == ("Đổi vai trò của duc từ không có vai trò sang Nhân viên Đào tạo")
    assert describe("ACCOUNT_LOCKED", 4, None, LOOKUPS) == "Khóa tài khoản duc"


def test_device_and_summary_are_plain_text():
    assert (
        _device("Mozilla/5.0 (Windows NT 10.0) AppleWebKit Chrome/150 Safari/537")
        == "Chrome trên Windows"
    )
    assert summary_conclusion(0, 0, 78, 9, 7) == (
        "7 ngày qua có 78 lần đăng nhập của 9 người, không có thay đổi tài khoản nào, "
        "không có thao tác nào bị từ chối."
    )
    assert summary_conclusion(3, 2, 10, 4, 7).endswith("Có 2 thao tác bị từ chối, nên xem lại.")
