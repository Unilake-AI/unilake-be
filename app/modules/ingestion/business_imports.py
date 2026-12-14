"""Versioned input contracts shared by upload, Silver and the Gold database writer."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.roles import SYSTEM_DEPARTMENT_CODES
from app.modules.ingestion.mapping_engine import normalized_name, resolve


def packed(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def fingerprint(value: Any) -> str:
    return hashlib.sha256(packed(value).encode()).hexdigest()


def header(value: str) -> str:
    return normalized_name(value)


class ImportOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    import_type: str
    version: Literal["1"] = "1"
    field_mapping: dict[str, str] = Field(default_factory=dict)
    ignored_columns: list[str] = Field(default_factory=list)
    date_format: Literal["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"] = "%Y-%m-%d"
    blank_update: Literal["preserve"] = "preserve"
    context: dict[str, str] = Field(default_factory=dict, max_length=3)
    mapping_revision: int | None = Field(default=None, ge=0)
    workbook_step: bool = False
    write_mode: Literal["INSERT", "UPDATE", "UPSERT"] | None = None
    reference_confirmations: dict[str, str] = Field(default_factory=dict, max_length=32)
    unmapped_policy: Literal["review", "bronze"] = "review"
    processing_mode: Literal["business", "bronze_only", "quality_review"] = "business"

    def metadata(self) -> dict[str, Any]:
        # Keep historical v1 job signatures unchanged when no context was supplied.
        excluded = set()
        if not self.context:
            excluded.add("context")
        if self.mapping_revision is None:
            excluded.add("mapping_revision")
        if self.write_mode is None:
            excluded.add("write_mode")
        if not self.workbook_step:
            excluded.add("workbook_step")
        if not self.reference_confirmations:
            excluded.add("reference_confirmations")
        if self.unmapped_policy == "review":
            excluded.add("unmapped_policy")
        if self.processing_mode == "business":
            excluded.add("processing_mode")
        return self.model_dump(mode="json", exclude=excluded)

    def intake_defaults(self) -> ImportOptions:
        if "unmapped_policy" in self.model_fields_set:
            return self
        return self.model_copy(update={"unmapped_policy": "bronze"})


ROW_VALUE_ISSUE_CODES = frozenset(
    {
        "IMPORT_VALUE_INVALID",
        "IMPORT_VALUE_OUT_OF_RANGE",
        "IMPORT_VALUE_REQUIRED",
        "IMPORT_CONTEXT_MISMATCH",
        "IMPORT_FIXED_VALUE_CONFLICT",
        "IMPORT_FACULTY_SYSTEM_CODE",
    }
)


CONTEXT_FIELDS = {
    "admissions_registration": ("program_code", "year_label", "method_code"),
    "academic_curriculum": ("program_code", "version"),
}


@dataclass(frozen=True)
class ImportField:
    name: str
    aliases: tuple[str, ...] = ()
    kind: str = "string"
    private: bool = False
    values: dict[str, str] | None = None

    validation_values: dict[str, str] | None = None
    minimum: int | None = None
    maximum: int | None = None
    additional_aliases: tuple[str, ...] = ()
    header_v2_aliases: tuple[str, ...] = ()
    label: str | None = None
    classification: Literal[
        "business_key", "required_on_create", "optional", "derived", "system_managed"
    ] | None = None
    default_value: Any = None
    derived_from: str | None = None

    @property
    def business_label(self) -> str:
        return self.label or (self.aliases[0] if self.aliases else self.name)

    @property
    def input_aliases(self) -> tuple[str, ...]:
        return (*self.aliases, *self.additional_aliases)

    @property
    def accepted_values(self) -> dict[str, str]:
        if self.validation_values is not None:
            return self.validation_values
        return self.values if self.values is not None else VALUE_ALIASES.get(self.name, {})


@dataclass(frozen=True)
class WorkbookKey:
    entity: str
    fields: tuple[tuple[str, str], ...]
    namespaced: bool = False


ADMISSION_WORKBOOK_KEY = WorkbookKey(
    "admission",
    (
        ("applicant_code", "applicant"),
        ("program_code", "program"),
        ("year_label", "admission_year"),
        ("method_code", "admission_method"),
    ),
    namespaced=True,
)
ENROLLMENT_WORKBOOK_KEY = WorkbookKey(
    "enrollment",
    (("student_code", "student"), ("class_code", "class")),
)


@dataclass(frozen=True)
class ImportContract:
    name: str
    domain: str
    label: str
    fields: tuple[ImportField, ...]
    anchors: tuple[str, ...]
    writes: tuple[str, ...]
    lookups: tuple[str, ...] = ()
    enabled: bool = True
    workbook_after: tuple[str, ...] = ()
    workbook_provides: WorkbookKey | None = None
    workbook_requires: WorkbookKey | None = None
    write_mode_entity: str | None = None
    default_write_mode: Literal["INSERT", "UPDATE", "UPSERT"] = "UPSERT"
    allowed_write_modes: tuple[str, ...] = ("INSERT", "UPDATE", "UPSERT")
    workbook_reference_exclusions: tuple[str, ...] = ()
    workbook_superseded_by: tuple[str, ...] = ()
    storage_version: int = 1
    fixed_values: tuple[tuple[str, str], ...] = ()
    required_on_intake: tuple[str, ...] = ()
    required_on_create: tuple[str, ...] = ()
    discovery_fields: tuple[str, ...] = ()
    approved_defaults: tuple[tuple[str, Any], ...] = ()
    system_managed_fields: tuple[str, ...] = ()
    validate_values: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None

    @property
    def sheet_signature(self) -> tuple[str, ...]:
        return self.discovery_fields or self.anchors

    def synonyms_for(self, field: str) -> tuple[str, ...]:
        return tuple(
            name
            for ref in self.lookups
            for target, names in REFERENCE_HEADERS.get(ref, {}).items()
            if target == field
            for name in names
        )

    @property
    def entity(self) -> str:
        return f"import_{self.name}_v{self.storage_version}"

    def field_classification(self, field: ImportField) -> str:
        if field.classification is not None:
            return field.classification
        if field.name in self.anchors:
            return "business_key"
        if field.name in self.required_on_create or field.name in self.required_on_intake:
            return "required_on_create"
        return "optional"

    def describe(self, *, include_validation: bool = False) -> dict[str, Any]:
        # Mapping revisions are scoped to the input shape. Publish accepted targets
        # separately for the Profiles editor without changing pinned fingerprints.
        fixed = dict(self.fixed_values)
        defaults = dict(self.approved_defaults)
        required_create = tuple(
            dict.fromkeys((*self.required_on_create, *self.required_on_intake))
        )
        base: dict[str, Any] = {
            "import_type": self.name,
            "version": "1",
            "domain": self.domain,
            "label": self.label,
            "enabled": self.enabled,
            "entity": self.entity,
            "write_tables": self.writes,
            "lookup_tables": self.lookups,
            "identity_fields": self.anchors,
            **({"fixed_values": fixed} if include_validation and fixed else {}),
            "fields": [
                {
                    "name": f.name,
                    "aliases": (*f.input_aliases, *f.header_v2_aliases)
                    if include_validation
                    else f.aliases,
                    "kind": f.kind,
                    "private": f.private,
                    "accepted_values": (
                        {
                            label: value
                            for label, value in f.accepted_values.items()
                            if value == fixed[f.name]
                        }
                        if include_validation and f.name in fixed
                        else f.accepted_values
                        if include_validation or f.validation_values is None
                        else f.values
                        if f.values is not None
                        else VALUE_ALIASES.get(f.name, {})
                    ),
                    **(
                        {
                            "label": f.business_label,
                            "classification": self.field_classification(f),
                            "required_on_create": (
                                f.name in required_create or f.name in self.anchors
                            ),
                            "optional": self.field_classification(f) == "optional",
                            "derived": self.field_classification(f) == "derived",
                            **(
                                {"default_value": defaults[f.name]}
                                if f.name in defaults
                                else (
                                    {"default_value": f.default_value}
                                    if f.default_value is not None
                                    else {}
                                )
                            ),
                            **({"derived_from": f.derived_from} if f.derived_from else {}),
                            **(
                                {"synonyms": self.synonyms_for(f.name)}
                                if self.synonyms_for(f.name)
                                else {}
                            ),
                        }
                        if include_validation
                        else {}
                    ),
                }
                for f in self.fields
            ],
        }
        if include_validation:
            optional_fields = tuple(
                f.name for f in self.fields if self.field_classification(f) == "optional"
            )
            derived_fields = tuple(
                f.name for f in self.fields if self.field_classification(f) == "derived"
            )
            base.update(
                {
                    "business_labels": {f.name: f.business_label for f in self.fields},
                    "required_on_create": required_create,
                    "optional_fields": optional_fields,
                    "derived_fields": derived_fields,
                    "system_managed_fields": self.system_managed_fields,
                    "supported_column_aliases": {
                        f.name: (*f.input_aliases, *f.header_v2_aliases, *self.synonyms_for(f.name))
                        for f in self.fields
                    },
                    "supported_value_aliases": {
                        f.name: (
                            {
                                label: value
                                for label, value in f.accepted_values.items()
                                if value == fixed[f.name]
                            }
                            if f.name in fixed
                            else f.accepted_values
                        )
                        for f in self.fields
                        if f.accepted_values
                    },
                    "approved_defaults": defaults,
                    "dependencies": self.lookups,
                    "update_policy": {
                        "blank_update": "preserve",
                        "omit_preserves_existing": True,
                        "apply_create_defaults_on_update": False,
                        "allowed_write_modes": self.allowed_write_modes,
                        "default_write_mode": self.default_write_mode,
                    },
                    "error_guidance": {
                        "IMPORT_COLUMN_REQUIRED": "Bổ sung hoặc ánh xạ cột khóa định danh nghiệp vụ bắt buộc.",
                        "IMPORT_VALUE_REQUIRED": "Bổ sung giá trị cho trường bắt buộc khi tạo mới bản ghi.",
                        "IMPORT_VALUE_INVALID": "Kiểm tra lại kiểu dữ liệu hoặc giá trị nằm ngoài danh mục cho phép.",
                        "IMPORT_REFERENCE_MISSING": "Đảm bảo mã tham chiếu đã tồn tại ở danh mục nguồn trước khi đồng bộ.",
                    },
                }
            )
        return base


# Canonical categories from the department data contract. PostgreSQL stores them as text.
DEPARTMENT_TYPES = {
    "Trường": "University",
    "Ban giám hiệu": "Board",
    "Phòng": "Office",
    "Khoa": "Faculty",
    "Bộ môn": "Division",
}


def validate_faculty_values(row: dict[str, Any]) -> list[dict[str, Any]]:
    code = row.get("faculty_code")
    if isinstance(code, str) and code.upper() in SYSTEM_DEPARTMENT_CODES:
        return [issue("IMPORT_FACULTY_SYSTEM_CODE", "faculty_code")]
    return []


REFERENCE_HEADERS = {
    "department": {"department_code": ("Tên phòng ban", "Đơn vị", "Tên đơn vị")},
    "faculty": {"faculty_code": ("Tên khoa", "Khoa quản lý", "Khoa", "Đơn vị quản lý")},
    "major": {"major_code": ("Ngành", "Tên ngành")},
    "position": {"position_code": ("Chức vụ", "Tên chức vụ", "Tên vị trí")},
    "program": {"program_code": ("Chương trình", "Tên chương trình")},
    "course": {
        "course_code": ("Học phần", "Tên học phần", "Tên môn học"),
        "prerequisite_course_code": ("Tên học phần tiên quyết",),
    },
    "semester": {"semester_code": ("Học kỳ", "Tên học kỳ")},
    "employee": {"employee_code": ("Tên nhân viên",)},
    "lecturer": {"employee_code": ("Giảng viên", "Tên giảng viên")},
    "student": {"student_code": ("Tên sinh viên",)},
    "admission_method": {"method_code": ("Tên phương thức", "Tên phương thức xét tuyển")},
}

F = ImportField
PERSON_DETAILS = (
    F("full_name", ("Họ Và Tên", "Họ Tên", "Họ và tên", "Full Name"), private=True),
    F("date_of_birth", ("Ngày sinh",), "date", True),
    F("gender", ("Giới tính",)),
)
PERSON = (
    *PERSON_DETAILS,
    F("email", ("Email", "Thư điện tử"), private=True),
    F("phone", ("Số điện thoại", "Điện thoại", "SĐT"), private=True),
)
EMPLOYEE_CODE = F("employee_code", ("Mã NV", "Mã nhân viên"))
APPLICANT_CODE = F("applicant_code", ("Mã thí sinh", "Mã TS"))
PROGRAM_CODE = F("program_code", ("Mã chương trình",))
YEAR = F("year_label", ("Năm tuyển sinh", "Niên khóa"))
METHOD = F("method_code", ("Mã phương thức", "Phương thức xét tuyển"))
POSITION_CODE = F("position_code", ("Mã chức vụ", "Mã vị trí"))
QUALIFICATION_NAME = F("qualification_name", ("Tên bằng cấp", "Tên chứng chỉ"))
QUALIFICATION_TYPE = F("qualification_type", ("Loại bằng cấp", "Loại chứng chỉ"))
REVISION = F(
    "expected_revision", ("Phiên bản hiện tại", "Phiên bản bản ghi", "Revision"), "integer"
)
REGISTRATION_KEYS = (APPLICANT_CODE, PROGRAM_CODE, YEAR, METHOD)
STUDENT_CODE = F("student_code", ("Mã sinh viên", "Mã SV", "MSSV"))
COHORT_CODE = F("cohort_code", ("Mã lớp sinh hoạt",))
CLASS_CODE = F("class_code", ("Mã lớp học phần", "Mã lớp"))
COURSE_CODE = F(
    "course_code", ("Mã học phần", "Mã môn", "Mã môn học"), header_v2_aliases=("Mã HP",)
)
SEMESTER_CODE = F("semester_code", ("Mã học kỳ",))
CLASS_REGISTRATION_KEYS = ("student_code", "class_code")
ACADEMIC_RECORD_IMPORTS = frozenset(
    {"academic_student", "academic_class", "academic_enrollment", "academic_enrollment_grade"}
)
CATALOG_IMPORTS = frozenset(
    {
        "hr_position_catalog",
        "hr_qualification_catalog",
        "admissions_year_catalog",
        "admissions_method_catalog",
        "academic_faculty",
        "academic_major",
        "academic_program",
        "academic_cohort_class",
        "academic_course",
        "academic_semester",
        "academic_class_lecturer",
        "academic_curriculum_catalog",
    }
)
EXPLICIT_IMPORTS = (
    ACADEMIC_RECORD_IMPORTS | CATALOG_IMPORTS | {"admissions_results", "admissions_enrollment"}
)
ACADEMIC_STATUS_VALUES = {
    "draft": "DRAFT",
    "active": "ACTIVE",
    "retired": "RETIRED",
    "dự thảo": "DRAFT",
    "đang hoạt động": "ACTIVE",
    "ngừng hoạt động": "RETIRED",
}

LEGACY_CONTRACT_SHAPES = {
    "academic_faculty": {
        "status_values": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
    },
    "academic_major": {
        "status_aliases": ("Trạng thái đào tạo", "Trạng thái"),
        "status_values": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
    },
    "academic_program": {
        "identity_fields": ("program_code", "program_name", "major_code", "degree_level"),
        "status_values": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
    },
    "academic_cohort_class": {
        "identity_fields": ("cohort_code", "cohort_name", "program_code", "year_label"),
    },
    "academic_curriculum_catalog": {
        "identity_fields": ("program_code", "version", "curriculum_code", "curriculum_name"),
        "status_values": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
    },
    "academic_curriculum": {
        "status_values": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
    },
    "academic_student": {
        "identity_fields": ("student_code", "program_code", "year_label"),
    },
    "academic_class": {
        "identity_fields": ("class_code", "course_code", "semester_code"),
    },
}

CONTRACTS = {
    c.name: c
    for c in (
        ImportContract(
            "hr_employee",
            "hr",
            "Hồ sơ nhân viên kèm giảng viên",
            (
                EMPLOYEE_CODE,
                *PERSON,
                F("hire_date", ("Ngày vào làm", "Ngày tuyển dụng"), "date"),
                F("employee_status", ("Trạng thái nhân viên", "Tình trạng nhân viên")),
                F("is_lecturer", ("Là giảng viên",), "boolean"),
                F("academic_degree", ("Học vị",)),
                F("academic_title", ("Học hàm",)),
                F("research_field", ("Lĩnh vực nghiên cứu",)),
            ),
            ("employee_code", "is_lecturer"),
            ("employee", "lecturer"),
        ),
        ImportContract(
            "hr_assignment",
            "hr",
            "Phân công công tác",
            (
                F("assignment_code", ("Mã phân công",)),
                EMPLOYEE_CODE,
                F("department_code", ("Mã phòng", "Mã phòng ban")),
                POSITION_CODE,
                F("start_date", ("Ngày bắt đầu",), "date"),
                F("end_date", ("Ngày kết thúc",), "date"),
                F("is_primary", ("Là phân công chính",), "boolean"),
                F("assignment_status", ("Trạng thái phân công",)),
            ),
            ("assignment_code", "employee_code", "department_code", "position_code"),
            ("assignment",),
            ("employee", "department", "position"),
        ),
        ImportContract(
            "hr_qualification",
            "hr",
            "Bằng cấp nhân viên",
            (
                EMPLOYEE_CODE,
                QUALIFICATION_NAME,
                QUALIFICATION_TYPE,
                F("institution", ("Cơ sở cấp", "Nơi cấp")),
                F("year_obtained", ("Năm cấp",), "integer"),
            ),
            ("employee_code", "qualification_name"),
            ("employee_qualification",),
            ("employee", "qualification"),
        ),
        ImportContract(
            "hr_position_catalog",
            "hr",
            "Danh mục chức vụ",
            (
                POSITION_CODE,
                F("position_name", ("Tên chức vụ", "Tên vị trí")),
                F(
                    "position_level",
                    ("Cấp chức vụ", "Cấp bậc"),
                    values={
                        "leadership": "Leadership",
                        "management": "Management",
                        "staff": "Staff",
                        "lãnh đạo": "Leadership",
                        "quản lý": "Management",
                        "nhân viên": "Staff",
                    },
                ),
            ),
            ("position_code",),
            ("position",),
        ),
        ImportContract(
            "hr_qualification_catalog",
            "hr",
            "Danh mục văn bằng, chứng chỉ",
            (
                F("qualification_name", (*QUALIFICATION_NAME.aliases, "Tên văn bằng")),
                F("qualification_type", (*QUALIFICATION_TYPE.aliases, "Loại văn bằng")),
            ),
            ("qualification_name",),
            ("qualification",),
        ),
        ImportContract(
            "admissions_registration",
            "admissions",
            "Hồ sơ đăng ký tuyển sinh",
            (
                *REGISTRATION_KEYS,
                *PERSON,
                F("national_id", ("CCCD", "CMND"), private=True),
                F("high_school_name", ("Trường THPT",)),
                F("province", ("Tỉnh", "Tỉnh thành")),
                F("preference_rank", ("Thứ tự nguyện vọng", "Nguyện vọng"), "integer"),
                F("application_date", ("Ngày đăng ký",), "date"),
                F("admission_status", ("Trạng thái đăng ký",)),
                REVISION,
            ),
            tuple(f.name for f in REGISTRATION_KEYS),
            ("applicant", "admission"),
            ("program", "admission_year", "admission_method"),
            workbook_provides=ADMISSION_WORKBOOK_KEY,
            write_mode_entity="admission",
        ),
        ImportContract(
            "admissions_results",
            "admissions",
            "Cập nhật kết quả xét tuyển",
            (
                *REGISTRATION_KEYS,
                F("admission_score", ("Điểm xét tuyển",), "decimal"),
                F("admission_status", ("Kết quả xét tuyển",)),
                REVISION,
            ),
            (*tuple(f.name for f in REGISTRATION_KEYS), "expected_revision", "admission_status"),
            ("admission",),
            ("applicant", "admission"),
            default_write_mode="UPDATE",
            allowed_write_modes=("UPDATE",),
            workbook_after=("admissions_registration",),
            workbook_requires=ADMISSION_WORKBOOK_KEY,
        ),
        ImportContract(
            "admissions_enrollment",
            "admissions",
            "Cập nhật trạng thái nhập học",
            (
                *REGISTRATION_KEYS,
                F("enrollment_status", ("Trạng thái nhập học",)),
                F("enrollment_date", ("Ngày xác nhận nhập học", "Ngày nhập học"), "date"),
                REVISION,
            ),
            (*tuple(f.name for f in REGISTRATION_KEYS), "expected_revision", "enrollment_status"),
            ("admission",),
            ("admission",),
            default_write_mode="UPDATE",
            allowed_write_modes=("UPDATE",),
            workbook_after=("admissions_registration", "admissions_results"),
            workbook_requires=ADMISSION_WORKBOOK_KEY,
        ),
        ImportContract(
            "admissions_year_catalog",
            "admissions",
            "Danh mục năm tuyển sinh",
            (
                YEAR,
                F("start_date", ("Ngày bắt đầu", "Ngày mở tuyển sinh"), "date"),
                F("end_date", ("Ngày kết thúc", "Ngày đóng tuyển sinh"), "date"),
                F(
                    "status",
                    ("Trạng thái năm tuyển sinh", "Trạng thái"),
                    values={
                        "upcoming": "UPCOMING",
                        "open": "OPEN",
                        "closed": "CLOSED",
                        "sắp mở": "UPCOMING",
                        "đang mở": "OPEN",
                        "đã đóng": "CLOSED",
                    },
                ),
            ),
            ("year_label",),
            ("admission_year",),
        ),
        ImportContract(
            "admissions_method_catalog",
            "admissions",
            "Danh mục phương thức xét tuyển",
            (
                METHOD,
                F("method_name", ("Tên phương thức", "Tên phương thức xét tuyển")),
                F("max_score", ("Điểm tối đa", "Thang điểm"), "decimal", minimum=0),
                F("description", ("Mô tả",)),
                F("is_active", ("Đang áp dụng", "Đang sử dụng", "Hoạt động"), "boolean"),
            ),
            ("method_code",),
            ("admission_method",),
            ("admission",),
            workbook_reference_exclusions=("admission",),
        ),
        ImportContract(
            "academic_faculty",
            "academic",
            "Danh mục Khoa",
            (
                F("faculty_code", ("Mã khoa",)),
                F("faculty_name", ("Tên khoa",)),
                ImportField(
                    "faculty_type",
                    ("Loại đơn vị",),
                    validation_values=DEPARTMENT_TYPES,
                    classification="system_managed",
                    default_value="Faculty",
                    derived_from="fixed:Faculty",
                ),
                F("status", ("Trạng thái",), values=ACADEMIC_STATUS_VALUES),
            ),
            ("faculty_code",),
            ("faculty",),
            storage_version=2,
            fixed_values=(("faculty_type", "Faculty"),),
            required_on_create=("faculty_name",),
            discovery_fields=("faculty_code", "faculty_name"),
            approved_defaults=(("status", "ACTIVE"), ("faculty_type", "Faculty")),
            system_managed_fields=("faculty_id", "faculty_type", "created_at"),
            validate_values=validate_faculty_values,
            workbook_superseded_by=("academic_program",),
        ),
        ImportContract(
            "academic_major",
            "academic",
            "Ngành đào tạo",
            (
                F("major_code", ("Mã ngành",)),
                F("major_name", ("Tên ngành", "Tên ngành đào tạo")),
                F("faculty_code", ("Mã khoa",)),
                F(
                    "status",
                    ("Trạng thái ngành", "Trạng thái đào tạo", "Trạng thái"),
                    values=ACADEMIC_STATUS_VALUES,
                ),
            ),
            ("major_code",),
            ("major",),
            ("faculty",),
            storage_version=2,
            required_on_create=("major_name", "faculty_code"),
            discovery_fields=("major_code", "faculty_code"),
            approved_defaults=(("status", "ACTIVE"),),
            system_managed_fields=("major_id", "faculty_id", "department_id"),
            workbook_superseded_by=("academic_program",),
        ),
        ImportContract(
            "academic_program",
            "academic",
            "Danh mục chương trình đào tạo",
            (
                PROGRAM_CODE,
                F("program_name", ("Tên chương trình", "Tên chương trình đào tạo")),
                F("major_code", ("Mã ngành",)),
                F(
                    "degree_level",
                    ("Trình độ", "Bậc đào tạo"),
                    values={
                        "bachelor": "Bachelor",
                        "đại học": "Bachelor",
                        "engineer": "Engineer",
                        "kỹ sư": "Engineer",
                        "master": "Master",
                        "thạc sĩ": "Master",
                    },
                ),
                F("duration_years", ("Thời gian (năm)", "Thời lượng (năm)"), "decimal"),
                F("tuition_fee_per_credit", ("Học phí mỗi tín chỉ",), "decimal"),
                F(
                    "faculty_code",
                    ("Mã khoa",),
                    classification="derived",
                    derived_from="major_code",
                ),
                F("status", ("Trạng thái",), values=ACADEMIC_STATUS_VALUES),
            ),
            ("program_code",),
            ("program",),
            ("major", "faculty"),
            required_on_create=("program_name", "major_code", "degree_level"),
            discovery_fields=("program_code", "program_name", "major_code", "degree_level"),
            system_managed_fields=("program_id", "major_id"),
        ),
        ImportContract(
            "academic_cohort_class",
            "academic",
            "Lớp sinh hoạt",
            (
                COHORT_CODE,
                F("cohort_name", ("Tên lớp", "Tên lớp sinh hoạt")),
                PROGRAM_CODE,
                F("year_label", (*YEAR.aliases, "Khóa tuyển sinh")),
                F("advisor_employee_code", ("Mã cố vấn học tập", "Mã giảng viên cố vấn")),
                F("status", ("Trạng thái",), values=ACADEMIC_STATUS_VALUES),
            ),
            ("cohort_code",),
            ("cohort_class",),
            ("program", "admission_year", "lecturer"),
            required_on_create=("cohort_name", "program_code", "year_label"),
            discovery_fields=("cohort_code", "cohort_name", "program_code", "year_label"),
            system_managed_fields=(
                "cohort_class_id",
                "program_id",
                "admission_year_id",
                "advisor_lecturer_id",
            ),
        ),
        ImportContract(
            "academic_course",
            "academic",
            "Học phần",
            (
                COURSE_CODE,
                F("course_name", ("Tên học phần", "Tên môn", "Tên môn học")),
                F("credit_hours", ("Số tín chỉ", "Tín chỉ"), "integer"),
                F(
                    "status",
                    ("Trạng thái",),
                    validation_values={
                        "dự thảo": "DRAFT",
                        "đang hoạt động": "ACTIVE",
                        "ngừng hoạt động": "RETIRED",
                    },
                ),
            ),
            ("course_code",),
            ("course",),
            required_on_create=("course_name", "credit_hours"),
            approved_defaults=(("status", "ACTIVE"),),
            system_managed_fields=("course_id",),
        ),
        ImportContract(
            "academic_semester",
            "academic",
            "Học kỳ",
            (
                SEMESTER_CODE,
                F("semester_name", ("Tên học kỳ",)),
                F("academic_year", ("Năm học",)),
                F("start_date", ("Ngày bắt đầu",), "date"),
                F("end_date", ("Ngày kết thúc",), "date"),
                F("status", ("Trạng thái",)),
            ),
            ("semester_code",),
            ("semester",),
        ),
        ImportContract(
            "academic_class_lecturer",
            "academic",
            "Phân công giảng dạy",
            (
                CLASS_CODE,
                EMPLOYEE_CODE,
                F("teaching_role", ("Vai trò giảng dạy",)),
                F("is_primary", ("Giảng viên chính",), "boolean"),
                F("assigned_from", ("Từ ngày",), "date"),
                F("assigned_to", ("Đến ngày",), "date"),
            ),
            ("class_code", "employee_code"),
            ("class_lecturer",),
            ("class", "lecturer"),
        ),
        ImportContract(
            "academic_curriculum",
            "academic",
            "Khung chương trình kèm học phần",
            (
                PROGRAM_CODE,
                F("version", ("Phiên bản",)),
                F("curriculum_code", ("Mã khung", "Mã khung chương trình")),
                F("curriculum_name", ("Tên khung", "Tên khung chương trình")),
                F("effective_from", ("Hiệu lực từ",), "date"),
                F("effective_to", ("Hiệu lực đến",), "date"),
                F("status", ("Trạng thái khung",), values=ACADEMIC_STATUS_VALUES),
                COURSE_CODE,
                F("semester_no", ("Học kỳ", "Học kỳ dự kiến"), "integer"),
                F("course_type", ("Loại học phần",)),
                F("is_required", ("Bắt buộc",), "boolean"),
                F("prerequisite_course_code", ("Mã học phần tiên quyết", "Mã môn tiên quyết")),
            ),
            ("program_code", "version", "course_code"),
            ("curriculum", "curriculum_course"),
            ("program", "course"),
            required_on_create=("curriculum_code", "curriculum_name"),
            system_managed_fields=(
                "curriculum_id",
                "curriculum_course_id",
                "program_id",
                "course_id",
                "prerequisite_course_id",
            ),
        ),
        ImportContract(
            "academic_curriculum_catalog",
            "academic",
            "Danh mục khung chương trình",
            (
                PROGRAM_CODE,
                F("version", ("Phiên bản",)),
                F("curriculum_code", ("Mã khung", "Mã khung chương trình")),
                F("curriculum_name", ("Tên khung", "Tên khung chương trình")),
                F("effective_from", ("Hiệu lực từ",), "date"),
                F("effective_to", ("Hiệu lực đến",), "date"),
                F("status", ("Trạng thái khung", "Trạng thái"), values=ACADEMIC_STATUS_VALUES),
            ),
            ("program_code", "version"),
            ("curriculum",),
            ("program",),
            required_on_create=("curriculum_code", "curriculum_name"),
            discovery_fields=("program_code", "version", "curriculum_code", "curriculum_name"),
            system_managed_fields=("curriculum_id", "program_id"),
            workbook_superseded_by=("academic_curriculum",),
        ),
        ImportContract(
            "academic_student",
            "academic",
            "Hồ sơ sinh viên",
            (
                STUDENT_CODE,
                *PERSON_DETAILS,
                PROGRAM_CODE,
                F("year_label", (*YEAR.aliases, "Khóa tuyển sinh", "Năm nhập học")),
                COHORT_CODE,
                F(
                    "student_status",
                    ("Trạng thái sinh viên", "Tình trạng sinh viên"),
                    values={
                        "active": "Active",
                        "graduated": "Graduated",
                        "suspended": "Suspended",
                        "dropped": "Dropped",
                        "đang học": "Active",
                        "đã tốt nghiệp": "Graduated",
                        "tạm dừng học": "Suspended",
                        "đã thôi học": "Dropped",
                    },
                ),
            ),
            ("student_code",),
            ("student",),
            ("program", "admission_year", "cohort_class"),
            required_on_create=("full_name", "program_code", "year_label", "student_status"),
            discovery_fields=("student_code", "program_code", "year_label"),
            system_managed_fields=(
                "student_id",
                "cohort_class_id",
                "program_id",
                "admission_year_id",
                "applicant_id",
                "admission_id",
                "created_at",
            ),
        ),
        ImportContract(
            "academic_class",
            "academic",
            "Danh sách lớp học phần",
            (
                CLASS_CODE,
                COURSE_CODE,
                SEMESTER_CODE,
                F("max_capacity", ("Sĩ số tối đa",), "integer", minimum=1, maximum=200),
                F("room", ("Phòng học",)),
                F(
                    "class_status",
                    ("Trạng thái lớp học phần", "Trạng thái lớp"),
                    values={
                        "open": "Open",
                        "inprogress": "InProgress",
                        "completed": "Completed",
                        "cancelled": "Cancelled",
                        "đang mở": "Open",
                        "đang học": "InProgress",
                        "đã hoàn thành": "Completed",
                        "đã hủy": "Cancelled",
                    },
                ),
            ),
            ("class_code",),
            ("class",),
            ("course", "semester"),
            required_on_create=("course_code", "semester_code", "class_status"),
            discovery_fields=("class_code", "course_code", "semester_code"),
            system_managed_fields=("class_id", "course_id", "semester_id"),
        ),
        ImportContract(
            "academic_enrollment",
            "academic",
            "Danh sách đăng ký học phần",
            (
                STUDENT_CODE,
                CLASS_CODE,
                F("enrollment_date", ("Ngày đăng ký học phần", "Ngày đăng ký"), "date"),
                F(
                    "enrollment_status",
                    ("Trạng thái đăng ký học phần", "Trạng thái đăng ký"),
                    additional_aliases=("Trạng thái",),
                    values={
                        "registered": "Registered",
                        "withdrawn": "Withdrawn",
                        "completed": "Completed",
                        "đã đăng ký": "Registered",
                        "đã rút": "Withdrawn",
                        "đã hoàn thành": "Completed",
                    },
                ),
            ),
            CLASS_REGISTRATION_KEYS,
            ("enrollment",),
            ("student", "class", "semester"),
            required_on_create=("enrollment_date", "enrollment_status"),
            system_managed_fields=("enrollment_id", "student_id", "class_id", "created_at"),
            workbook_provides=ENROLLMENT_WORKBOOK_KEY,
        ),
        ImportContract(
            "academic_enrollment_grade",
            "academic",
            "Bảng điểm học phần",
            (
                STUDENT_CODE,
                CLASS_CODE,
                F("midterm_score", ("Điểm giữa kỳ",), "decimal", minimum=0, maximum=10),
                F("final_score", ("Điểm cuối kỳ",), "decimal", minimum=0, maximum=10),
                F("total_score", ("Điểm tổng kết", "Điểm hệ 10"), "decimal", minimum=0, maximum=10),
                F("grade_value", ("Điểm hệ 4",), "decimal", minimum=0, maximum=4),
                F(
                    "letter_grade",
                    ("Điểm chữ",),
                    values={
                        grade.lower(): grade
                        for grade in ("A", "B+", "B", "C+", "C", "D+", "D", "F")
                    },
                ),
                F(
                    "registration_date",
                    ("Ngày đăng ký học phần", "Ngày đăng ký"),
                    "date",
                    classification="derived",
                    derived_from="enrollment.enrollment_date",
                ),
            ),
            CLASS_REGISTRATION_KEYS,
            ("enrollment_grade",),
            ("student", "class", "enrollment"),
            system_managed_fields=("enrollment_grade_id", "enrollment_id"),
            workbook_requires=ENROLLMENT_WORKBOOK_KEY,
        ),
    )
}


# Explicit dictionaries, scoped by logical field; no fuzzy value matching.
VALUE_ALIASES = {
    "enrollment_status": {
        "pending": "PENDING",
        "confirmed": "CONFIRMED",
        "declined": "DECLINED",
        "withdrawn": "WITHDRAWN",
        "chờ xác nhận": "PENDING",
        "đã xác nhận": "CONFIRMED",
        "từ chối": "DECLINED",
        "đã rút": "WITHDRAWN",
    },
    "employee_status": {"active": "ACTIVE", "resigned": "RESIGNED", "retired": "RETIRED"},
    "assignment_status": {"active": "ACTIVE", "ended": "ENDED"},
    "admission_status": {
        "applied": "APPLIED",
        "accepted": "ACCEPTED",
        "rejected": "REJECTED",
        "waitlisted": "WAITLISTED",
    },
    "gender": {"male": "Male", "female": "Female", "nam": "Male", "nữ": "Female"},
    "academic_degree": {
        "b.sc.": "B.Sc.",
        "m.sc.": "M.Sc.",
        "ph.d.": "Ph.D.",
        "cử nhân": "B.Sc.",
        "thạc sĩ": "M.Sc.",
        "tiến sĩ": "Ph.D.",
    },
    "course_type": {
        "general": "General",
        "foundation": "Foundation",
        "major": "Major",
        "faculty": "Faculty",
        "elective": "Elective",
    },
    "qualification_type": {
        "degree": "Degree",
        "certificate": "Certificate",
        "bằng cấp": "Degree",
        "chứng chỉ": "Certificate",
    },
    "status": {"draft": "DRAFT", "active": "ACTIVE", "retired": "RETIRED"},
}


class ImportValidationError(ValueError):
    def __init__(self, issues: list[dict[str, Any]]) -> None:
        self.issues = issues
        super().__init__(issues[0]["code"] if issues else "IMPORT_INVALID")

    def report(self) -> dict[str, Any]:
        return {"code": str(self), **issue_report_details(self.issues)}


def issue_report_details(issues: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[tuple[str, str | None], int] = {}
    for item in issues:
        key = (item["code"], item.get("field"))
        counts[key] = counts.get(key, 0) + 1
    return {
        "issues": issues[:200],
        "issue_count": len(issues),
        "issue_groups": [
            {"code": code, "field": field, "count": counts[(code, field)]}
            for code, field in dict.fromkeys(
                (item["code"], item.get("field")) for item in issues[:200]
            )
        ],
    }


def issue(code: str, field: str | None = None, **location: Any) -> dict[str, Any]:
    return {"code": code, "field": field, **location}


def contract_for(options: ImportOptions, domain: str) -> ImportContract:
    contract = CONTRACTS.get(options.import_type)
    if contract is None or contract.domain != domain:
        raise ImportValidationError([issue("IMPORT_TYPE_OR_DOMAIN_INVALID")])
    if not contract.enabled:
        raise ImportValidationError([issue("IMPORT_BUSINESS_POLICY_REQUIRED")])
    if options.write_mode is not None and options.write_mode not in contract.allowed_write_modes:
        raise ImportValidationError([issue("IMPORT_WRITE_MODE_UNSUPPORTED")])
    errors = [
        issue("IMPORT_CONTEXT_INVALID", name)
        for name, value in options.context.items()
        if name not in CONTEXT_FIELDS.get(contract.name, ())
        or not value.strip()
        or len(value) > 128
        or "\x00" in value
    ]
    if errors:
        raise ImportValidationError(errors)
    return contract


def supported_contract_fingerprints(contract: ImportContract) -> set[str]:
    definition = contract.describe()
    result = {fingerprint(definition)}
    if legacy := LEGACY_CONTRACT_SHAPES.get(contract.name):
        legacy_def = {
            **definition,
            "fields": [dict(f) for f in definition["fields"]],
        }
        if "identity_fields" in legacy:
            legacy_def["identity_fields"] = legacy["identity_fields"]
        for field_def in legacy_def["fields"]:
            if field_def["name"] == "status":
                if "status_aliases" in legacy:
                    field_def["aliases"] = legacy["status_aliases"]
                if "status_values" in legacy:
                    field_def["accepted_values"] = legacy["status_values"]
        result.add(fingerprint(legacy_def))
    if contract.name == "admissions_registration":
        # Previously published v1 registration files predate the optional revision column.
        definition["fields"] = [f for f in definition["fields"] if f["name"] != "expected_revision"]
        result.add(fingerprint(definition))
    if contract.name == "academic_student":
        definition["fields"] = [f for f in definition["fields"] if f["name"] != "cohort_code"]
        definition["lookup_tables"] = ("program", "admission_year")
        result.add(fingerprint(definition))
    return result


def resolve_layout(
    contract: ImportContract, columns: list[str], options: ImportOptions
) -> dict[str, str]:
    mapping, errors = inspect_layout(contract, columns, options)
    if errors:
        raise ImportValidationError(errors)
    return mapping


def inspect_layout(
    contract: ImportContract, columns: list[str], options: ImportOptions
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    layout = resolve(contract, columns, options)
    return layout.mapping, layout.issues


def detect_contract(domain: str, columns: list[str]) -> ImportOptions | None:
    candidates = []
    names = {normalized_name(c) for c in columns}
    for c in CONTRACTS.values():
        if c.domain != domain or not c.enabled or c.name in EXPLICIT_IMPORTS:
            continue
        fields = {f.name: f for f in c.fields}
        if all(
            names & {normalized_name(v) for v in (n, *fields[n].aliases, *c.synonyms_for(n))}
            for n in c.anchors
        ):
            candidates.append(c)
    if len(candidates) > 1:
        raise ImportValidationError([issue("IMPORT_TYPE_AMBIGUOUS")])
    return ImportOptions(import_type=candidates[0].name) if candidates else None


def convert(value: Any, kind: str, fmt: str) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if kind == "string":
        # Excel numeric identifiers may already have lost zeros; never guess them back.
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("IMPORT_TEXT_REQUIRED")
        return unicodedata.normalize("NFC", value.strip())
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        variants = {"có": True, "không": False, "true": True, "false": False, "1": True, "0": False}
        return variants[str(value).strip().casefold()]
    if kind == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        result = datetime.strptime(str(value), fmt).date()
        if result.strftime(fmt) != value:
            raise ValueError("IMPORT_DATE_INVALID")
        return result
    number = Decimal(str(value))
    if isinstance(value, bool) or not number.is_finite():
        raise ValueError("IMPORT_NUMBER_INVALID")
    if kind == "integer":
        if number != number.to_integral_value():
            raise ValueError("IMPORT_INTEGER_REQUIRED")
        return int(number)
    return number


def value_key(value: str) -> str:
    """Fold Vietnamese accents and Unicode whitespace while preserving punctuation."""
    folded = unicodedata.normalize("NFKD", value).casefold().replace("đ", "d")
    return " ".join("".join(char for char in folded if not unicodedata.combining(char)).split())


def value_labels(field: ImportField, aliases: dict[str, str] | None = None) -> dict[str, str]:
    accepted = field.accepted_values
    if field.kind == "boolean":
        accepted = {"có": "true", "không": "false", "1": "true", "0": "false"}
    canonical = {value_key(value): value for value in accepted.values()}
    return {
        **{value_key(label): value for label, value in accepted.items()},
        **{value_key(label): value for label, value in (aliases or {}).items()},
        **canonical,
    }


def normalize_value(
    field: ImportField, raw: Any, fmt: str, labels: dict[str, str] | None = None
) -> Any:
    if field.kind == "boolean" and isinstance(raw, str) and raw.strip():
        raw = (labels if labels is not None else value_labels(field))[value_key(raw)]
    value = convert(raw, field.kind, fmt)
    if value is None or not field.accepted_values:
        return value
    return (labels if labels is not None else value_labels(field))[value_key(value)]


def normalize_row(
    contract: ImportContract,
    raw: dict[str, Any],
    mapping: dict[str, str],
    options: ImportOptions,
    locator: str,
    dictionaries: dict[str, dict[str, str]] | None = None,
    *,
    require_intake_fields: bool = False,
    check_display_bounds: bool = False,
    text_limits: dict[str, int] | None = None,
    supplemented: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result, errors = {}, []
    fixed_values = dict(contract.fixed_values)
    for field in contract.fields:
        column = mapping.get(field.name)
        context_value = options.context.get(field.name)
        fixed_value = fixed_values.get(field.name)
        if column is None and context_value is None:
            if fixed_value is not None:
                result[field.name] = fixed_value
                if supplemented is not None:
                    supplemented[field.name] = {"source": "import_contract", "value": fixed_value}
            continue
        try:
            labels = (dictionaries or {}).get(field.name)
            value = normalize_value(
                field, raw.get(column) if column is not None else None, options.date_format, labels
            )
            if (
                check_display_bounds
                and value is not None
                and (
                    (field.minimum is not None and value < field.minimum)
                    or (field.maximum is not None and value > field.maximum)
                )
            ):
                errors.append(
                    issue("IMPORT_VALUE_OUT_OF_RANGE", field.name, locator=locator, column=column)
                )
            if (
                text_limits
                and isinstance(value, str)
                and field.name in text_limits
                and len(value) > text_limits[field.name]
            ):
                errors.append(
                    issue("IMPORT_VALUE_OUT_OF_RANGE", field.name, locator=locator, column=column)
                )
            if context_value is not None:
                expected = normalize_value(field, context_value, options.date_format, labels)
                if value is not None and value != expected:
                    errors.append(
                        issue("IMPORT_CONTEXT_MISMATCH", field.name, locator=locator, column=column)
                    )
                if value is None and supplemented is not None:
                    supplemented[field.name] = {"source": "import_context", "value": expected}
                value = expected
            if fixed_value is not None and value != fixed_value:
                code = "IMPORT_VALUE_REQUIRED" if value is None else "IMPORT_FIXED_VALUE_CONFLICT"
                errors.append(issue(code, field.name, locator=locator, column=column))
            result[field.name] = value
        except (ValueError, KeyError, InvalidOperation, OverflowError):
            errors.append(issue("IMPORT_VALUE_INVALID", field.name, locator=locator, column=column))
    required = (*contract.anchors, *(contract.required_on_intake if require_intake_fields else ()))
    invalid = {item["field"] for item in errors}
    for name in required:
        if result.get(name) is None and name not in invalid:
            errors.append(
                issue("IMPORT_VALUE_REQUIRED", name, locator=locator, column=mapping.get(name))
            )
    if contract.validate_values:
        errors.extend(
            {**item, "locator": locator, "column": mapping.get(item["field"])}
            for item in contract.validate_values(result)
        )
    if errors:
        raise ImportValidationError(errors)
    return result
