"""Chính sách vai trò (Role Policy) cho 9 roles của UniLake AI.

Mọi quyền chưa được khai báo rõ ràng đều bị từ chối mặc định (deny by default).
"""

from __future__ import annotations

from enum import StrEnum

from app.core.roles import RoleCode


class AICapability(StrEnum):
    BUSINESS_ANALYTICS = "BUSINESS_ANALYTICS"
    OPERATIONAL_ASSISTANCE = "OPERATIONAL_ASSISTANCE"
    DOMAIN_DECISION_SUPPORT = "DOMAIN_DECISION_SUPPORT"
    CROSS_DOMAIN_ANALYTICS = "CROSS_DOMAIN_ANALYTICS"
    EXECUTIVE_DECISION_SUPPORT = "EXECUTIVE_DECISION_SUPPORT"
    DATA_GOVERNANCE = "DATA_GOVERNANCE"
    DATA_QUALITY_ANALYSIS = "DATA_QUALITY_ANALYSIS"
    SCHEMA_MAPPING = "SCHEMA_MAPPING"
    LINEAGE_ANALYSIS = "LINEAGE_ANALYSIS"
    SYSTEM_MONITORING = "SYSTEM_MONITORING"


class DataSourceClass(StrEnum):
    BUSINESS_GOLD = "BUSINESS_GOLD"
    GOVERNANCE_METADATA = "GOVERNANCE_METADATA"
    SYSTEM_METRICS = "SYSTEM_METRICS"


# Ánh xạ 9 RoleCode thực tế sang tập Capability được cấp (deny by default).
ROLE_CAPABILITIES: dict[RoleCode, frozenset[AICapability]] = {
    # Staff: có BUSINESS_ANALYTICS trong phạm vi domain & dataset của mình + tác nghiệp + chất lượng dữ liệu.
    RoleCode.ACADEMIC_STAFF: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.OPERATIONAL_ASSISTANCE,
            AICapability.DATA_QUALITY_ANALYSIS,
        }
    ),
    RoleCode.ADMISSIONS_STAFF: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.OPERATIONAL_ASSISTANCE,
            AICapability.DATA_QUALITY_ANALYSIS,
        }
    ),
    RoleCode.HR_STAFF: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.OPERATIONAL_ASSISTANCE,
            AICapability.DATA_QUALITY_ANALYSIS,
        }
    ),
    # Manager: phân tích nghiệp vụ & hỗ trợ ra quyết định trong đúng domain của phòng ban.
    RoleCode.ACADEMIC_MANAGER: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.DOMAIN_DECISION_SUPPORT,
        }
    ),
    RoleCode.ADMISSIONS_MANAGER: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.DOMAIN_DECISION_SUPPORT,
        }
    ),
    RoleCode.HR_MANAGER: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.DOMAIN_DECISION_SUPPORT,
        }
    ),
    # Viewer (Hiệu trưởng): phân tích Gold tổng hợp cả 3 domain & cross-domain.
    RoleCode.VIEWER: frozenset(
        {
            AICapability.BUSINESS_ANALYTICS,
            AICapability.CROSS_DOMAIN_ANALYTICS,
            AICapability.EXECUTIVE_DECISION_SUPPORT,
        }
    ),
    # Data Admin: chỉ quản trị dữ liệu/metadata, KHÔNG mặc định cấp Business Analytics.
    RoleCode.DATA_ADMIN: frozenset(
        {
            AICapability.DATA_GOVERNANCE,
            AICapability.DATA_QUALITY_ANALYSIS,
            AICapability.SCHEMA_MAPPING,
            AICapability.LINEAGE_ANALYSIS,
        }
    ),
    # System Admin: chỉ giám sát kỹ thuật, KHÔNG đọc dữ liệu nghiệp vụ hay PII.
    RoleCode.ADMIN: frozenset(
        {
            AICapability.SYSTEM_MONITORING,
        }
    ),
}

# Ánh xạ RoleCode -> nhóm nguồn dữ liệu được phép truy cập.
ROLE_DATA_SOURCES: dict[RoleCode, frozenset[DataSourceClass]] = {
    RoleCode.ACADEMIC_STAFF: frozenset(
        {DataSourceClass.BUSINESS_GOLD, DataSourceClass.GOVERNANCE_METADATA}
    ),
    RoleCode.ADMISSIONS_STAFF: frozenset(
        {DataSourceClass.BUSINESS_GOLD, DataSourceClass.GOVERNANCE_METADATA}
    ),
    RoleCode.HR_STAFF: frozenset(
        {DataSourceClass.BUSINESS_GOLD, DataSourceClass.GOVERNANCE_METADATA}
    ),
    RoleCode.ACADEMIC_MANAGER: frozenset({DataSourceClass.BUSINESS_GOLD}),
    RoleCode.ADMISSIONS_MANAGER: frozenset({DataSourceClass.BUSINESS_GOLD}),
    RoleCode.HR_MANAGER: frozenset({DataSourceClass.BUSINESS_GOLD}),
    RoleCode.VIEWER: frozenset({DataSourceClass.BUSINESS_GOLD}),
    RoleCode.DATA_ADMIN: frozenset({DataSourceClass.GOVERNANCE_METADATA}),
    RoleCode.ADMIN: frozenset({DataSourceClass.SYSTEM_METRICS}),
}

AI_ALLOWED_ROLES = frozenset(ROLE_CAPABILITIES.keys())

STAFF_ROLE_DOMAINS: dict[RoleCode, tuple[str, str]] = {
    RoleCode.ACADEMIC_STAFF: ("academic", "PDT"),
    RoleCode.ADMISSIONS_STAFF: ("admissions", "PTS"),
    RoleCode.HR_STAFF: ("hr", "PNS"),
}
