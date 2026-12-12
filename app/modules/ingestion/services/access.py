"""Giới hạn lĩnh vực nhân viên được tải file và xem kết quả nạp."""

from __future__ import annotations

from typing import Any

from app.core.exceptions import AppException
from app.core.roles import DATA_WRITE_ROLES, UPLOAD_STAFF_DOMAINS, UPLOAD_WRITE_ROLES


def upload_domains(user: dict[str, Any]) -> frozenset[str] | None:
    """Xác định lĩnh vực được tải file; quản trị có thể dùng mọi lĩnh vực."""
    roles = user.get("roles", [])
    roles = [roles] if isinstance(roles, str) else roles
    if not isinstance(roles, list | tuple | set):
        raise AppException("Không có quyền tải file", code="FORBIDDEN", status_code=403)
    role_set = set(roles)
    if not UPLOAD_WRITE_ROLES.isdisjoint(role_set):
        if not DATA_WRITE_ROLES.isdisjoint(role_set):
            return None
        return frozenset(
            domain for role, domain in UPLOAD_STAFF_DOMAINS.items() if role in role_set
        )
    raise AppException("Không có quyền tải file", code="FORBIDDEN", status_code=403)


def submit_domains(user: dict[str, Any]) -> frozenset[str]:
    """Lĩnh vực được nộp dữ liệu nghiệp vụ MỚI: chỉ nhân viên của phòng ban sở hữu.

    Quản trị dữ liệu vận hành nền tảng (ánh xạ, kiểm tra, nạp lại từ bản gốc) nhưng không tự đưa
    dữ liệu mới vào, để phòng ban chịu trách nhiệm nội dung và người kiểm tra không đồng thời là
    người nạp. Tài khoản kiêm nhân viên phòng ban chỉ nộp được lĩnh vực của phòng đó.
    """
    domains = upload_domains(user)
    if domains is None:
        roles = user.get("roles", [])
        roles = [roles] if isinstance(roles, str) else roles
        domains = frozenset(
            domain for role, domain in UPLOAD_STAFF_DOMAINS.items() if role in set(roles)
        )
    if not domains:
        raise AppException(
            "Quản trị dữ liệu không nạp dữ liệu nghiệp vụ mới. Phòng ban sở hữu dữ liệu nạp tệp; "
            "quản trị dữ liệu có thể nạp lại từ bản gốc của một lần nạp đã có.",
            code="UPLOAD_OWNER_REQUIRED",
            status_code=403,
        )
    return domains


def ingestion_read_domains(user: dict[str, Any]) -> frozenset[str] | None:
    """Xác định lĩnh vực được xem lần nạp; quản trị dữ liệu được xem toàn bộ."""
    roles = user.get("roles", [])
    roles = [roles] if isinstance(roles, str) else roles
    if not isinstance(roles, list | tuple | set):
        raise AppException("Không có quyền xem tác vụ ingestion", code="FORBIDDEN", status_code=403)
    role_set = set(roles)
    if not DATA_WRITE_ROLES.isdisjoint(role_set):
        return None
    domains = frozenset(domain for role, domain in UPLOAD_STAFF_DOMAINS.items() if role in role_set)
    if domains:
        return domains
    raise AppException("Không có quyền xem tác vụ ingestion", code="FORBIDDEN", status_code=403)
