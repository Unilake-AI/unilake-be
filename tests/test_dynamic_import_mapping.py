from __future__ import annotations

import json
import unicodedata
from datetime import date

import pytest
from openpyxl import Workbook
from sqlalchemy import insert, select, update

from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    CONTRACTS,
    ImportOptions,
    ImportValidationError,
    fingerprint,
    issue,
    normalize_value,
    value_labels,
)
from app.modules.ingestion.mapping_engine import layout_key, normalized_name, resolve
from app.modules.ingestion.readers.contract import ReadRequest
from app.modules.ingestion.readers.excel_reader import ExcelReader
from app.modules.ingestion.reference_lookup import reference_workflow_mismatch
from app.modules.ingestion.services.mapping_configuration import selected_configuration
from app.modules.ingestion.services.upload_layout import read_upload_layout
from app.modules.ingestion.services.uploads import parse_options
from app.repositories.business_import_repo import ImportBlockedError
from app.repositories.gold_business_sync_repo import MODELS, sync_records
from tests.test_business_imports import engine as engine
from tests.test_business_imports import masters, payload
from tests.test_staff_import_layout import client as client

WORKFLOWS = [
    ("hr_employee", ("Mã NV", "Là giảng viên"), ("NV001", True)),
    ("academic_class", ("Mã lớp", "Mã học phần", "Mã học kỳ"), ("LH001", "CS001", "HK01")),
    (
        "admissions_registration",
        ("Mã thí sinh", "Mã chương trình", "Năm tuyển sinh", "Mã phương thức"),
        ("TS001", "CNTT", "2026", "THPT"),
    ),
]


def test_course_header_alias_preserves_legacy_layout_and_checks_duplicates():
    contract = CONTRACTS["academic_course"]
    options = ImportOptions(import_type=contract.name).intake_defaults()
    headers = ["Mã học phần", "Mã HP", "Tên môn học", "Tín chỉ"]
    legacy = resolve(contract, headers, options, header_version=1)
    assert not legacy.issues
    assert legacy.mapping["course_code"] == "Mã học phần"
    assert legacy.bronze_only == ["Mã HP"]
    current = resolve(contract, headers, options)
    assert any(item["code"] == "IMPORT_MAPPING_AMBIGUOUS" for item in current.issues)
    assert resolve(contract, headers[1:], options).mapping["course_code"] == "Mã HP"


def test_abbreviations_and_sample_types_suggest_without_binding():
    contract = CONTRACTS["academic_program"]
    options = ImportOptions(import_type=contract.name).intake_defaults()
    columns = ["Mã CT", "Tên chương trình", "Mã ngành", "Trình độ"]
    text_codes = resolve(contract, columns, options, column_kinds={"Mã CT": "identifier"})
    numeric_codes = resolve(contract, columns, options, column_kinds={"Mã CT": "integer"})
    assert "program_code" not in text_codes.mapping
    assert text_codes.issues[0] == {"code": "IMPORT_COLUMN_REQUIRED", "field": "program_code"}
    assert text_codes.suggestions["Mã CT"][0]["field"] == "program_code"
    assert (
        text_codes.suggestions["Mã CT"][0]["score"] > numeric_codes.suggestions["Mã CT"][0]["score"]
    )


@pytest.mark.parametrize(
    ("selected", "columns", "expected"),
    [
        (
            "hr_position_catalog",
            ["Mã phân công", "Mã NV", "Mã phòng ban", "Mã chức vụ"],
            "hr_assignment",
        ),
        (
            "hr_qualification_catalog",
            ["Mã NV", "Tên bằng cấp"],
            "hr_qualification",
        ),
        (
            "academic_course",
            ["Mã lớp", "Mã học phần", "Mã học kỳ"],
            "academic_class",
        ),
        (
            "admissions_method_catalog",
            [
                "Mã thí sinh",
                "Mã chương trình",
                "Năm tuyển sinh",
                "Mã phương thức",
                "Phiên bản hiện tại",
                "Kết quả xét tuyển",
            ],
            "admissions_results",
        ),
    ],
)
def test_catalog_mapping_cannot_hide_another_workflows_reference(selected, columns, expected):
    contract = CONTRACTS[selected]
    options = ImportOptions(import_type=selected).intake_defaults()
    configuration = {"extensions": [normalized_name(column) for column in columns]}
    layout = resolve(contract, columns, options, configuration)
    mismatch = reference_workflow_mismatch(contract, columns, layout.mapping)
    assert mismatch is not None
    assert mismatch["suggested_workflow"] == expected
    assert mismatch["column"] in layout.extensions


def test_missing_enrollment_status_history_counts_all_rows_with_bounded_details():
    issues = [
        issue("IMPORT_VALUE_REQUIRED", "enrollment_status", locator=f"sheet:Đăng ký:row:{row}")
        for row in range(2, 302)
    ]
    report = ImportValidationError(issues).report()
    assert report["issue_count"] == 300
    assert len(report["issues"]) == 200
    assert report["issue_groups"] == [
        {"code": "IMPORT_VALUE_REQUIRED", "field": "enrollment_status", "count": 300}
    ]


@pytest.mark.parametrize(("workflow", "columns", "values"), WORKFLOWS)
def test_profile_scope_priority_extensions_and_missing_fields(workflow, columns, values):
    contract = CONTRACTS[workflow]
    options = ImportOptions(import_type=workflow)
    column = columns[0]
    target = contract.anchors[0]
    remaining = list(columns[1:])
    headings = ["Cột ngoài hệ thống", *remaining, "Ghi chú"]
    saved = {
        "revision": 2,
        "configuration": {
            "aliases": {
                normalized_name("Cột ngoài hệ thống"): (
                    contract.anchors[1] if len(contract.anchors) > 1 else contract.fields[1].name
                )
            },
            "extensions": [normalized_name("Ghi chú")],
            "profiles": {
                fingerprint(layout_key(headings)): {
                    "fields": {target: normalized_name("Cột ngoài hệ thống")},
                    "ignored": [],
                }
            },
        },
    }
    layout = resolve(contract, headings, options, selected_configuration(saved, headings))
    assert not layout.issues
    assert layout.mapping[target] == headings[0]
    assert layout.extensions == ["Ghi chú"]
    no_profile = resolve(contract, headings, options, selected_configuration(saved, [column]))
    assert any(issue["code"] == "IMPORT_COLUMN_REQUIRED" for issue in no_profile.issues)
    conflict = resolve(contract, [*columns, unicodedata.normalize("NFD", column)], options)
    assert any(issue["code"] == "IMPORT_MAPPING_AMBIGUOUS" for issue in conflict.issues)


@pytest.mark.parametrize(("workflow", "columns", "values"), WORKFLOWS)
def test_excel_layout_api_and_reader_merge_compatible_sheets(
    client, tmp_path, workflow, columns, values
):
    contract = CONTRACTS[workflow]
    options = ImportOptions(import_type=workflow)
    book = Workbook()
    sheet = book.active
    sheet.title = "Đợt 1"
    sheet.append(columns)
    sheet.append(values)
    second = book.create_sheet("Đợt 2")
    second.append([unicodedata.normalize("NFD", v.upper()) for v in reversed(columns)])
    second.append([None] * len(columns))
    second.append(list(reversed(values)))
    wrong_sheet = book.create_sheet("Khác nghiệp vụ")
    wrong_sheet.append(columns)
    wrong_sheet.append([1, *values[1:]])
    other_header = book.create_sheet("Khác cấu trúc")
    other_header.append(["Ghi chú"])
    other_header.append(["Dữ liệu"])
    path = tmp_path / "workbook.xlsx"
    book.save(path)
    book.close()

    response = client.post(
        "/ingestion/imports/file-layout",
        files={"file": (path.name, path.read_bytes())},
        data={"domain": contract.domain, "import_options": options.model_dump_json()},
    )
    assert response.status_code == 200, response.text
    assert response.json()["sheet_groups"] == [["Đợt 1", "Đợt 2"]]

    for selection, locators in [
        ({"sheet_name": "Đợt 1"}, ("sheet:Đợt 1:row:2",)),
        ({"sheet_names": ["Đợt 1", "Đợt 2"]}, ("sheet:Đợt 1:row:2", "sheet:Đợt 2:row:3")),
    ]:
        parser = parse_options(json.dumps(selection), "EXCEL")
        parsed = ExcelReader().read(ReadRequest("EXCEL", str(path), parser, path.name))
        assert parsed.source_table == path.name
        assert parsed.columns == list(columns)
        assert parsed.rows == [values] * len(locators)
        assert parsed.record_locators == locators

    for wrong in ("Khác nghiệp vụ", "Khác cấu trúc"):
        parser = parse_options(json.dumps({"sheet_names": ["Đợt 1", wrong]}), "EXCEL")
        with path.open("rb") as stream, pytest.raises(AppException) as exc:
            read_upload_layout(stream, "EXCEL", parser, contract=contract, import_options=options)
        assert exc.value.code == "IMPORT_SHEET_LAYOUT_MISMATCH"


@pytest.mark.parametrize(
    ("workflow", "table", "reference_column", "row"),
    [
        (
            "hr_assignment",
            "assignment",
            "position_id",
            {
                "assignment_code": "P01",
                "employee_code": "NV1",
                "department_code": "Đào tạo",
                "position_code": "Giảng viên",
                "start_date": "2026-01-01",
                "assignment_status": "ACTIVE",
            },
        ),
        (
            "academic_class",
            "class",
            "course_id",
            {
                "class_code": "L01",
                "course_code": "Lập trình",
                "semester_code": "HK01",
                "class_status": "Open",
            },
        ),
        (
            "admissions_registration",
            "admission",
            "program_id",
            {
                "applicant_code": "TS01",
                "full_name": "Thí sinh",
                "program_code": "Công nghệ thông tin",
                "year_label": "2026",
                "method_code": "Thi THPT",
                "admission_status": "APPLIED",
                "preference_rank": 1,
            },
        ),
    ],
)
def test_gold_resolves_names_to_ids_and_rejects_invalid_references(
    engine, workflow, table, reference_column, row
):
    with engine.begin() as connection:
        masters(connection)
        connection.execute(
            insert(MODELS["employee"]).values(
                employee_id=1, employee_code="NV1", full_name="Nhân viên", employee_status="ACTIVE"
            )
        )
        connection.execute(
            insert(MODELS["position"]).values(
                position_id=1, position_code="GV", position_name="Giảng viên"
            )
        )
        connection.execute(
            update(MODELS["course"])
            .where(MODELS["course"].c.course_id == 1)
            .values(course_name="Lập trình")
        )
        connection.execute(
            update(MODELS["program"])
            .where(MODELS["program"].c.program_id == 1)
            .values(program_name="Công nghệ thông tin")
        )
        connection.execute(update(MODELS["admission_method"]).values(method_name="Thi THPT"))
        connection.execute(
            insert(MODELS["semester"]).values(
                semester_id=1,
                semester_code="HK01",
                academic_year="2026",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 6, 1),
            )
        )
        field = reference_column.replace("_id", "_code")
        with pytest.raises(ImportBlockedError, match="IMPORT_REFERENCE_MISSING"):
            sync_records(
                connection, payload(workflow, [{**row, field: "Không tồn tại"}]), "invalid"
            )
        assert connection.execute(select(MODELS[table])).mappings().all() == []
        sync_records(connection, payload(workflow, [row]), "valid")
        assert connection.execute(select(MODELS[table].c[reference_column])).scalar_one() == 1


def test_type_similarity_never_assigns_an_unconfirmed_column():
    contract = CONTRACTS["academic_enrollment_grade"]
    columns = ["Mã SV", "Mã lớp", "Điểm tổng kêt"]
    # A misspelling with one missing letter remains a suggestion.
    columns[-1] = "Điểm tổg kết"
    options = ImportOptions(import_type=contract.name)
    layout = resolve(contract, columns, options, column_kinds={columns[-1]: "decimal"})
    assert "total_score" not in layout.mapping
    assert layout.suggestions[columns[-1]][0]["field"] == "total_score"


@pytest.mark.parametrize(("workflow", "columns", "values"), WORKFLOWS)
def test_workbook_merges_alias_and_standard_column_names(tmp_path, workflow, columns, values):
    contract = CONTRACTS[workflow]
    options = ImportOptions(import_type=workflow)
    canonical = list(resolve(contract, list(columns), options).mapping)
    book = Workbook()
    book.active.title = "Nguồn A"
    book.active.append(columns)
    book.active.append(values)
    second = book.create_sheet("Nguồn B")
    second.append(canonical)
    second.append(
        [
            values[columns.index(resolve(contract, list(columns), options).mapping[name])]
            for name in canonical
        ]
    )
    path = tmp_path / "aliases.xlsx"
    book.save(path)
    book.close()
    config = parse_options('{"sheet_names":["Nguồn A","Nguồn B"]}', "EXCEL")
    with path.open("rb") as stream:
        preview = read_upload_layout(
            stream, "EXCEL", config, contract=contract, import_options=options
        )
    assert preview.sheet_layouts["Nguồn B"] == canonical
    parsed = ExcelReader().read(
        ReadRequest(
            "EXCEL", str(path), {**config, "sheet_layouts": preview.sheet_layouts}, path.name
        )
    )
    assert parsed.rows == [values, values]


@pytest.mark.parametrize("contract", CONTRACTS.values(), ids=list(CONTRACTS))
def test_gold_contract_registry_routes_all_workflows_independently_of_source_sheet(contract):
    from app.repositories.business_import_repo import require_import_contract

    assert require_import_contract(contract.entity, contract.domain) == contract
    other_domain = "academic" if contract.domain != "academic" else "hr"
    with pytest.raises(ImportBlockedError, match="IMPORT_DOMAIN_MISMATCH"):
        require_import_contract(contract.entity, other_domain)


def test_unknown_gold_contract_has_its_own_error():
    from app.repositories.business_import_repo import require_import_contract

    with pytest.raises(ImportBlockedError, match="IMPORT_CONTRACT_NOT_REGISTERED"):
        require_import_contract("import_not_deployed_v1", "academic")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (
            {"options": {"import_type": "academic_major", "mapping_revision": 4}},
            "IMPORT_MAPPING_REVISION_MISMATCH",
        ),
        ({"dataset_id": 12}, "IMPORT_SOURCE_BINDING_MISMATCH"),
        ({"locator": "sheet:Không được chọn:row:2"}, "IMPORT_SHEET_BINDING_MISMATCH"),
    ],
)
def test_gold_rejects_cross_job_import_evidence(engine, change, code):
    from app.repositories.business_import_repo import plan_import_records

    kind = "academic_major"
    entity = CONTRACTS[kind].entity
    records = payload(kind, [{"major_code": "N01"}])[entity]
    envelope = json.loads(records[0]["_business_import_row"])
    locator = change.get("locator", "sheet:Tên tùy ý:row:2")
    evidence = envelope["contract"]
    options = change.get("options", {"import_type": kind, "mapping_revision": 3})
    evidence.update(
        options=options,
        mapping_revision=3,
        source_binding={
            "dataset_id": change.get("dataset_id", 11),
            "domain": "academic",
            "source_system_id": 17,
            "sheet_names": ["Tên tùy ý"],
        },
    )
    records[0]["_business_import_row"] = json.dumps({**envelope, "locator": locator})
    with engine.connect() as connection, pytest.raises(ImportBlockedError, match=code):
        plan_import_records(connection, entity, records, domain="academic", dataset_id=11)


def test_registered_workflow_without_gold_target_reports_configuration_error(engine, monkeypatch):
    from app.repositories.business_import_repo import plan_import_records

    monkeypatch.delitem(MODELS, "cohort_class")
    with (
        engine.connect() as connection,
        pytest.raises(ImportBlockedError, match="IMPORT_WORKFLOW_TARGET_UNAVAILABLE"),
    ):
        plan_import_records(connection, "import_academic_cohort_class_v1", [], domain="academic")


def test_catalog_lecturer_lookup_requires_a_lecturer_and_writes_foreign_keys(engine):
    with engine.begin() as connection:
        masters(connection)
        connection.execute(
            insert(MODELS["employee"]).values(
                employee_id=5,
                employee_code="GV01",
                full_name="Giảng viên thử",
                employee_status="ACTIVE",
            )
        )
        connection.execute(
            insert(MODELS["semester"]).values(
                semester_id=1,
                semester_code="HK01",
                academic_year="2026",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 6, 1),
            )
        )
        sync_records(
            connection,
            payload(
                "academic_class",
                [
                    {
                        "class_code": "L01",
                        "course_code": "CS001",
                        "semester_code": "HK01",
                        "class_status": "Open",
                    }
                ],
            ),
            "class",
        )
        rows = payload("academic_class_lecturer", [{"class_code": "L01", "employee_code": "GV01"}])
        with pytest.raises(ImportBlockedError, match="IMPORT_REFERENCE_MISSING"):
            sync_records(connection, rows, "missing_lecturer")
        connection.execute(insert(MODELS["lecturer"]).values(employee_id=5))
        sync_records(connection, rows, "first")
        sync_records(connection, rows, "second")
        assert connection.execute(select(MODELS["class_lecturer"].c.lecturer_id)).scalar_one() == 5


def test_optional_unmapped_columns_are_preserved_and_similarity_stays_suggestion():
    contract = CONTRACTS["hr_employee"]
    options = ImportOptions(import_type=contract.name, unmapped_policy="bronze")
    layout = resolve(
        contract,
        ["Mã NV", "Là giảng viên", "Họ tê", "Nguồn phụ"],
        options,
        {"extensions": [normalized_name("Nguồn phụ")]},
    )
    assert not layout.issues
    assert layout.bronze_only == ["Họ tê"]
    assert layout.extensions == ["Nguồn phụ"]
    assert "full_name" not in layout.mapping
    assert layout.suggestions["Họ tê"][0]["field"] == "full_name"


def test_canonical_and_alias_for_same_target_require_review():
    contract = CONTRACTS["hr_employee"]
    columns = ["employee_code", "Mã NV", "Là giảng viên"]
    options = ImportOptions(import_type=contract.name, unmapped_policy="bronze")
    layout = resolve(contract, columns, options)
    assert any(
        item["code"] == "IMPORT_MAPPING_AMBIGUOUS" and item["field"] == "employee_code"
        for item in layout.issues
    )
    confirmed = options.model_copy(update={"field_mapping": {"employee_code": "employee_code"}})
    assert not resolve(contract, columns, confirmed).issues


@pytest.mark.parametrize(
    ("workflow", "column", "field", "bad", "good"),
    [
        ("hr_assignment", "Mã chức vụ", "position_code", "Nhóm ngành", "GV"),
        ("academic_major", "Nhóm ngành", "faculty_code", "Kỹ thuật", "Đào tạo"),
        ("admissions_registration", "Mã chương trình", "program_code", "Nhóm 1", "CNTT"),
    ],
)
def test_profile_reference_is_checked_on_each_file(engine, workflow, column, field, bad, good):
    from app.modules.ingestion.schemas import UploadFileLayout
    from app.modules.ingestion.services.reference_preview import (
        evaluate_reference_sample,
    )

    contract = CONTRACTS[workflow]
    revision = {
        "revision": 1,
        "configuration": {
            "profiles": {fingerprint(layout_key([column])): {"fields": {field: column}}}
        },
    }
    options = ImportOptions(import_type=workflow)
    with engine.begin() as conn:
        masters(conn)
        conn.execute(
            insert(MODELS["position"]).values(
                position_id=1, position_code="GV", position_name="Giảng viên"
            )
        )
        conn.execute(
            insert(MODELS["faculty"]).values(
                faculty_id=1, faculty_code="DT", faculty_name="Đào tạo"
            )
        )
        invalid = UploadFileLayout(columns=[column], sample=[(bad,)])
        issues = evaluate_reference_sample(conn, contract, options, invalid, revision)
        assert issues == [
            {
                "code": "IMPORT_REFERENCE_SAMPLE_MISSING",
                "field": field,
                "column": column,
                "catalog": {
                    "hr_assignment": "position",
                    "academic_major": "faculty",
                    "admissions_registration": "program",
                }[workflow],
                "sheet": None,
                "row_number": 2,
                "locator": "line:2",
                "value": bad,
            }
        ]
        assert "sample" not in invalid.model_dump()
        valid = UploadFileLayout(columns=[column], sample=[(good,)])
        assert evaluate_reference_sample(conn, contract, options, valid, revision) == []
        acknowledged = options.model_copy(update={"reference_confirmations": {field: column}})
        assert evaluate_reference_sample(conn, contract, acknowledged, invalid, revision) == issues


def test_duplicate_catalog_names_require_confirmation_but_an_exact_code_does_not(engine):
    from app.modules.ingestion.schemas import UploadFileLayout
    from app.modules.ingestion.services.reference_preview import evaluate_reference_sample

    contract = CONTRACTS["hr_assignment"]
    options = ImportOptions(import_type=contract.name)
    with engine.begin() as conn:
        conn.execute(
            insert(MODELS["position"]),
            [
                {"position_id": 1, "position_code": "CV1", "position_name": "Chuyên viên"},
                {"position_id": 2, "position_code": "CV2", "position_name": "Chuyên viên"},
            ],
        )
        layout = UploadFileLayout(columns=["Tên chức vụ"], sample=[("Chuyên viên",)])
        issues = evaluate_reference_sample(conn, contract, options, layout, None)
        assert issues[0]["code"] == "IMPORT_REFERENCE_SAMPLE_AMBIGUOUS"
        layout.sample = [("CV1",)]
        assert evaluate_reference_sample(conn, contract, options, layout, None) == []


def test_admin_can_replace_or_disable_profile_without_mutating_the_previous_revision():
    from app.modules.ingestion.services.mapping_configuration import (
        MappingSettings,
        validate_settings,
    )

    columns = ["Mã ngành", "Nhóm ngành", "Đơn vị quản lý"]
    key = fingerprint(layout_key(columns))
    previous = {
        "profiles": {
            key: {
                "columns": columns,
                "fields": {"major_code": "Mã ngành", "faculty_code": "Nhóm ngành"},
                "ignored": ["Đơn vị quản lý"],
            }
        }
    }
    contract = CONTRACTS["academic_major"]
    edited = validate_settings(
        contract,
        MappingSettings(
            revision=1,
            reason="Sửa tham chiếu",
            edit_profile={
                "key": key,
                "fields": {
                    "major_code": "Mã ngành",
                    "faculty_code": "Đơn vị quản lý",
                },
                "ignored": ["Nhóm ngành"],
            },
        ),
        previous,
    )
    assert edited["profiles"][key]["fields"]["faculty_code"] == "Đơn vị quản lý"
    assert previous["profiles"][key]["fields"]["faculty_code"] == "Nhóm ngành"
    retired = validate_settings(
        contract,
        MappingSettings(
            revision=2,
            reason="Ngừng dùng",
            remove_profile=key,
        ),
        edited,
    )
    assert retired["profiles"] == {}
    assert key in edited["profiles"]


@pytest.mark.parametrize(
    ("workflow", "field", "target"),
    [
        ("hr_position_catalog", "position_level", "Staff"),
        ("academic_course", "status", "ACTIVE"),
        ("admissions_year_catalog", "status", "OPEN"),
    ],
)
def test_value_issue_groups_use_contract_choices_and_normalize_labels(workflow, field, target):
    from app.modules.ingestion.services.value_issue_groups import ValueIssueGroups

    groups = ValueIssueGroups(CONTRACTS[workflow])
    for row, value in enumerate(("Chưa rõ", "chua   ro"), 2):
        assert groups.add(
            {
                "code": "IMPORT_VALUE_INVALID",
                "field": field,
                "value": value,
                "locator": f"line:{row}",
                "row_number": row,
            }
        )
    (group,) = groups.summaries()
    assert group["affected_rows"] == 2
    assert {choice["value"] for choice in group["choices"]} >= {target}
    assert group["can_propose"]


def test_import_types_exposes_backed_academic_workflows(client):
    response = client.get("/ingestion/import-types")
    assert response.status_code == 200
    entries = {item["import_type"]: item for item in response.json()}
    assert entries["academic_curriculum_catalog"]["enabled"] is True
    assert entries["academic_cohort_class"]["enabled"] is True
    assert entries["academic_program"]["enabled"] is True
    assert entries["academic_major"]["enabled"] is True


def test_reference_scan_preserves_physical_lines_and_reads_past_sample(tmp_path):
    from app.modules.ingestion.services.reference_scan import scan_reference_rows

    contract = CONTRACTS["academic_major"]
    options = ImportOptions(import_type=contract.name)
    workbook = Workbook()
    workbook.active.title = "Đợt 1"
    workbook.active.append(["Tiêu đề"])
    workbook.active.append(["Mã ngành", "Tên khoa"])
    for index in range(1, 22):
        workbook.active.append([f"N{index}", "PDT"])
    workbook.active.append([None, None])
    workbook.active.append(["MISSING", "Khoa chưa có"])
    path = tmp_path / "reference.xlsx"
    workbook.save(path)
    workbook.close()
    parser = parse_options('{"header_row":2,"sheet_name":"Đợt 1"}', "EXCEL")
    with path.open("rb") as stream:
        layout = read_upload_layout(
            stream, "EXCEL", parser, contract=contract, import_options=options
        )
        assert len(layout.sample) == 20
        batches = list(scan_reference_rows(stream, "EXCEL", parser, layout, {"Tên khoa"}))
    assert batches[-1].sample[-1] == (None, "Khoa chưa có")
    assert batches[-1].sample_locations[-1] == ("Đợt 1", 25)


def test_value_dictionary_folds_vietnamese_without_discarding_punctuation():
    status = next(f for f in CONTRACTS["academic_course"].fields if f.name == "status")
    labels = value_labels(status, {"Đang hoạt động": "ACTIVE"})
    raw = unicodedata.normalize("NFD", "  ĐANG\u00a0 HOẠT   ĐỘNG  ")
    assert normalize_value(status, raw, "%Y-%m-%d", labels) == "ACTIVE"
    with pytest.raises(KeyError):
        normalize_value(status, "Đang-hoạt động", "%Y-%m-%d", labels)

    flag = next(f for f in CONTRACTS["hr_employee"].fields if f.kind == "boolean")
    boolean_labels = value_labels(flag, {"Đã xác nhận": "true"})
    assert normalize_value(flag, "DA XAC NHAN", "%Y-%m-%d", boolean_labels) is True
    assert normalize_value(flag, "KHÔNG", "%Y-%m-%d", boolean_labels) is False


def test_workbook_with_unknown_enum_can_be_selected_as_group(client, tmp_path):
    workbook = Workbook()
    first = workbook.active
    assert first is not None
    first.title = "Đợt 1"
    second = workbook.create_sheet("Đợt 2")
    for sheet, status in ((first, "ACTIVE"), (second, "Chưa cấu hình")):
        sheet.append(("Mã khoa", "Tên khoa", "Loại đơn vị", "Trạng thái"))
        sheet.append(("CNTT", "Khoa Công nghệ thông tin", "Khoa", status))
    path = tmp_path / "faculty.xlsx"
    workbook.save(path)
    workbook.close()
    response = client.post(
        "/ingestion/imports/file-layout",
        files={"file": (path.name, path.read_bytes())},
        data={
            "domain": "academic",
            "import_options": ImportOptions(import_type="academic_faculty").model_dump_json(),
            "parser_options": json.dumps({"sheet_names": ["Đợt 1", "Đợt 2"]}),
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sheet_groups"] == [["Đợt 1", "Đợt 2"]]
    assert len(result["value_issues"]) == 1
    assert result["value_issues"][0]["locator"] == "sheet:Đợt 2:row:2"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mã khoa,Tên khoa\nCNTT,Khoa CNTT\n", []),
        (
            "Mã khoa,Tên khoa,Loại đơn vị\nCNTT,Khoa CNTT,\n",
            [("IMPORT_VALUE_REQUIRED", "Loại đơn vị", 2)],
        ),
        (
            "Mã khoa,Tên khoa,Loại đơn vị\nCNTT,Khoa CNTT,Không rõ\n",
            [("IMPORT_VALUE_INVALID", "Loại đơn vị", 2)],
        ),
        (
            "Mã khoa,Tên khoa,Loại đơn vị\nPDT,Phòng Đào tạo,Khoa\n",
            [("IMPORT_FACULTY_SYSTEM_CODE", "Mã khoa", 2)],
        ),
        (
            "Mã khoa,Tên khoa,Loại đơn vị\nCNTT,Khoa CNTT,   PHÒNG \n",
            [("IMPORT_FIXED_VALUE_CONFLICT", "Loại đơn vị", 2)],
        ),
        ("Mã khoa,Tên khoa,Loại đơn vị\nCNTT,Khoa CNTT, KHOA \n", []),
    ],
)
def test_faculty_type_preflight(client, text, expected):
    response = client.post(
        "/ingestion/imports/file-layout",
        files={"file": ("faculty.csv", text.encode())},
        data={
            "domain": "academic",
            "import_options": ImportOptions(import_type="academic_faculty").model_dump_json(),
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["reference_issues"] == []
    assert [
        (item["code"], item["field_label"], item["row_number"]) for item in result["value_issues"]
    ] == expected


@pytest.mark.parametrize(
    ("workflow", "headers", "row", "missing"),
    [
        ("hr_employee", "Mã NV,Là giảng viên", "NV001,", "is_lecturer"),
        ("academic_course", "Mã học phần,Tên học phần", ",Lập trình", "course_code"),
        ("admissions_method_catalog", "Mã phương thức,Tên phương thức", ",Học bạ", "method_code"),
    ],
)
def test_preflight_checks_blank_required_cells(client, workflow, headers, row, missing):
    response = client.post(
        "/ingestion/imports/file-layout",
        files={"file": ("required.csv", f"{headers}\n{row}\n".encode())},
        data={
            "domain": CONTRACTS[workflow].domain,
            "import_options": ImportOptions(import_type=workflow).model_dump_json(),
        },
    )
    assert response.status_code == 200, response.text
    assert [(item["code"], item["field"]) for item in response.json()["value_issues"]] == [
        ("IMPORT_VALUE_REQUIRED", missing)
    ]


def test_silver_envelope_records_only_values_supplied_by_import_context():
    from types import SimpleNamespace

    from app.modules.pipeline.services.business_import_profile import operational_fields

    contract = CONTRACTS["academic_curriculum"]
    options = ImportOptions(
        import_type=contract.name,
        context={"program_code": "CNTT", "version": "2026"},
    )
    raw = {"Chương trình": "CNTT", "Học phần": "HP1"}
    profile = SimpleNamespace(
        domain=contract.domain,
        entity=contract.entity,
        source_system_id=1,
        business_import={
            "options": options.metadata(),
            "contract_fingerprint": fingerprint(contract.describe()),
            "field_mapping": {"program_code": "Chương trình", "course_code": "Học phần"},
        },
    )
    rows = operational_fields(profile, SimpleNamespace(record_locators=["line:2"], records=[raw]))
    evidence = json.loads(rows[contract.entity]["line:2"]["_business_import_row"])
    assert evidence["supplemented_values"] == {
        "version": {"source": "import_context", "value": "2026"}
    }
    assert raw == {"Chương trình": "CNTT", "Học phần": "HP1"}


@pytest.mark.parametrize("entity", ["import_academic_faculty_v1", "import_academic_major_v1"])
def test_legacy_faculty_import_requires_reimport_instead_of_writing_rbac(entity):
    from app.repositories.business_import_repo import require_import_contract

    with pytest.raises(ImportBlockedError) as exc:
        require_import_contract(entity, "academic", prepare=True)
    assert str(exc.value) == "IMPORT_FACULTY_REIMPORT_REQUIRED"
