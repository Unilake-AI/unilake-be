from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook
from sqlalchemy import create_engine, event, select
from sqlalchemy.pool import StaticPool

from app.modules.ingestion.business_imports import (
    CONTRACTS,
    ImportOptions,
    fingerprint,
    normalize_row,
    packed,
    resolve_layout,
    supported_contract_fingerprints,
)
from app.modules.ingestion.services.academic_catalog import workbook_catalog
from app.modules.ingestion.services.academic_workbook import read_plan
from app.modules.ingestion.services.write_requirements import missing_create_values
from app.repositories.business_import_repo import (
    CHANGES,
    ImportBlockedError,
)
from app.repositories.gold_business_sync_repo import IDENTITIES, MODELS, sync_records


@pytest.fixture
def engine():
    db = create_engine(
        "sqlite://", poolclass=StaticPool, execution_options={"schema_translate_map": {"app": None}}
    )

    @event.listens_for(db, "connect")
    def connect(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    for table in MODELS.values():
        table.create(db)
    IDENTITIES.create(db)
    CHANGES.create(db)
    yield db
    db.dispose()


def _run_sync(engine, kind: str, rows: list[dict], *, write_mode: str | None = None, namespace="17"):
    contract = CONTRACTS[kind]
    options = ImportOptions(import_type=kind, write_mode=write_mode)
    columns = list({k for row in rows for k in row})
    mapping = resolve_layout(contract, columns, options)
    normalized_rows = [
        normalize_row(contract, row, mapping, options, f"sheet:Data:row:{idx + 2}")
        for idx, row in enumerate(rows)
    ]
    evidence = {
        "options": options.model_dump(mode="json"),
        "field_mapping": mapping,
        "contract_fingerprint": fingerprint(contract.describe()),
    }
    payload = {
        contract.entity: [
            {
                "_source_system_id": namespace,
                "_business_import_row": packed(
                    {
                        "contract": evidence,
                        "namespace": namespace,
                        "domain": contract.domain,
                        "locator": f"sheet:Data:row:{idx + 2}",
                        "values": norm,
                    }
                ),
            }
            for idx, norm in enumerate(normalized_rows)
        ]
    }
    with engine.begin() as conn:
        return sync_records(conn, payload, "job-test")


def test_01_import_faculty_only_code_and_name(engine):
    result = _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    assert result["faculty"] == 1
    with engine.connect() as conn:
        row = conn.execute(select(MODELS["faculty"])).mappings().one()
    assert row["faculty_code"] == "CNTT"
    assert row["faculty_name"] == "Khoa CNTT"
    assert row["faculty_type"] == "Faculty"
    assert row["status"] == "ACTIVE"


def test_02_import_major_code_name_faculty_code(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    result = _run_sync(
        engine,
        "academic_major",
        [{"Mã ngành": "7480201", "Tên ngành": "Công nghệ thông tin", "Mã khoa": "CNTT"}],
    )
    assert result["major"] == 1
    with engine.connect() as conn:
        major = conn.execute(select(MODELS["major"])).mappings().one()
    assert major["major_code"] == "7480201"
    assert major["major_name"] == "Công nghệ thông tin"
    assert major["faculty_id"] is not None


def test_03_import_major_with_vietnamese_active_status(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    _run_sync(
        engine,
        "academic_major",
        [
            {
                "Mã ngành": "7480201",
                "Tên ngành": "Công nghệ thông tin",
                "Mã khoa": "CNTT",
                "Trạng thái ngành": "Đang hoạt động",
            }
        ],
    )
    with engine.connect() as conn:
        major = conn.execute(select(MODELS["major"])).mappings().one()
    assert major["status"] == "ACTIVE"


def test_04_import_major_without_status(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    _run_sync(
        engine,
        "academic_major",
        [{"Mã ngành": "7480103", "Tên ngành": "Kỹ thuật phần mềm", "Mã khoa": "CNTT"}],
    )
    with engine.connect() as conn:
        major = conn.execute(select(MODELS["major"])).mappings().one()
    assert major["status"] == "ACTIVE"


def test_05_update_major_name_only_with_code_and_name(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    _run_sync(
        engine,
        "academic_major",
        [
            {
                "Mã ngành": "7480201",
                "Tên ngành": "CNTT cũ",
                "Mã khoa": "CNTT",
                "Trạng thái ngành": "Dự thảo",
            }
        ],
    )
    res = _run_sync(
        engine,
        "academic_major",
        [{"Mã ngành": "7480201", "Tên ngành": "Công nghệ thông tin mới"}],
        write_mode="UPDATE",
    )
    assert res["major"] == 1
    with engine.connect() as conn:
        major = conn.execute(select(MODELS["major"])).mappings().one()
    assert major["major_name"] == "Công nghệ thông tin mới"
    assert major["faculty_id"] == 1
    assert major["status"] == "DRAFT"


def test_06_update_class_only_with_class_code_and_room(engine):
    _run_sync(
        engine,
        "academic_course",
        [{"Mã học phần": "CS101", "Tên học phần": "Nhập môn", "Số tín chỉ": 3}],
    )
    _run_sync(
        engine,
        "academic_semester",
        [
            {
                "Mã học kỳ": "2026HK1",
                "Năm học": "2026-2027",
                "Ngày bắt đầu": "2026-09-01",
                "Ngày kết thúc": "2026-12-31",
            }
        ],
    )
    _run_sync(
        engine,
        "academic_class",
        [
            {
                "Mã lớp học phần": "CS101-01",
                "Mã học phần": "CS101",
                "Mã học kỳ": "2026HK1",
                "Sĩ số tối đa": 60,
                "Phòng học": "A101",
                "Trạng thái lớp": "Đang mở",
            }
        ],
    )
    res = _run_sync(
        engine,
        "academic_class",
        [{"Mã lớp học phần": "CS101-01", "Phòng học": "B202"}],
        write_mode="UPDATE",
    )
    assert res["class"] == 1
    with engine.connect() as conn:
        cls = conn.execute(select(MODELS["class"])).mappings().one()
    assert cls["room"] == "B202"
    assert cls["max_capacity"] == 60
    assert cls["class_status"] == "Open"


def test_07_update_does_not_overwrite_omitted_or_blank_fields(engine):
    _run_sync(
        engine,
        "academic_course",
        [{"Mã học phần": "CS101", "Tên học phần": "Lập trình C", "Số tín chỉ": 3}],
    )
    _run_sync(
        engine,
        "academic_course",
        [{"Mã học phần": "CS101", "Tên học phần": "Lập trình C nâng cao", "Số tín chỉ": ""}],
        write_mode="UPDATE",
    )
    with engine.connect() as conn:
        course = conn.execute(select(MODELS["course"])).mappings().one()
    assert course["course_name"] == "Lập trình C nâng cao"
    assert course["credit_hours"] == 3


def test_08_update_does_not_apply_create_defaults(engine):
    _run_sync(
        engine,
        "academic_faculty",
        [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT", "Trạng thái": "Ngừng hoạt động"}],
    )
    _run_sync(
        engine,
        "academic_faculty",
        [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT (Đổi tên)"}],
        write_mode="UPDATE",
    )
    with engine.connect() as conn:
        faculty = conn.execute(select(MODELS["faculty"])).mappings().one()
    assert faculty["faculty_name"] == "Khoa CNTT (Đổi tên)"
    assert faculty["status"] == "RETIRED"


def test_09_create_missing_required_business_field_detected(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    contract = CONTRACTS["academic_major"]
    options = ImportOptions(import_type="academic_major")
    mapping = {"major_code": "Mã ngành", "faculty_code": "Mã khoa"}
    with engine.connect() as conn:
        issues = missing_create_values(
            conn,
            contract,
            options,
            [("sheet:Nganh:row:2", {"major_code": "7480201", "faculty_code": "CNTT"})],
            mapping,
        )
    assert len(issues) == 1
    assert issues[0]["code"] == "IMPORT_VALUE_REQUIRED"
    assert issues[0]["field"] == "major_name"
    assert "suggestion" in issues[0]

    with pytest.raises(ImportBlockedError) as exc:
        _run_sync(engine, "academic_major", [{"Mã ngành": "7480201", "Mã khoa": "CNTT"}])
    assert exc.value.code == "IMPORT_REQUIRED_FIELD"


def test_10_workbook_uses_business_codes_without_internal_ids():
    book = Workbook()
    book.remove(book.active)
    sheets = {
        "Khoa": [["faculty_code", "faculty_name"], ["CNTT", "Khoa CNTT"]],
        "Nganh": [["major_code", "major_name", "faculty_code"], ["7480201", "CNTT", "CNTT"]],
        "CTDT": [
            ["program_code", "program_name", "degree_level", "major_code"],
            ["IT", "Công nghệ thông tin", "Bachelor", "7480201"],
        ],
        "SinhVien": [
            ["student_code", "program_code", "year_label", "full_name", "student_status"],
            ["SV01", "IT", "2026", "Nguyễn Văn A", "Active"],
        ],
    }
    for name, rows in sheets.items():
        ws = book.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = BytesIO()
    book.save(buf)

    steps, required_catalog, data = read_plan(buf)
    assert [s["import_type"] for s in steps] == ["academic_student"]
    assert required_catalog["program_code"] == {"IT": "Sheet SinhVien, dòng 2"}
    selected = workbook_catalog(data, {"program_code": {"IT": "Sheet SinhVien, dòng 2"}})
    assert selected["program"]["IT"].parent_code == "7480201"
    assert selected["major"]["7480201"].parent_code == "CNTT"
    assert "CNTT" in selected["faculty"]


def test_11_detects_nonexistent_reference_code(engine):
    with pytest.raises(ImportBlockedError) as exc:
        _run_sync(
            engine,
            "academic_major",
            [{"Mã ngành": "7480201", "Tên ngành": "CNTT", "Mã khoa": "KHONG_TON_TAI"}],
        )
    assert exc.value.code == "IMPORT_REFERENCE_MISSING"


def test_12_mixed_upsert_file_with_new_and_existing_records(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    _run_sync(
        engine,
        "academic_major",
        [{"Mã ngành": "7480201", "Tên ngành": "CNTT cũ", "Mã khoa": "CNTT"}],
    )
    # Mixed UPSERT: existing major only provides major_code + major_name; new major provides full fields
    res = _run_sync(
        engine,
        "academic_major",
        [
            {"Mã ngành": "7480201", "Tên ngành": "CNTT đã sửa"},
            {"Mã ngành": "7480103", "Tên ngành": "Kỹ thuật phần mềm", "Mã khoa": "CNTT"},
        ],
    )
    assert res["major"] == 2
    with engine.connect() as conn:
        majors = {
            r["major_code"]: r["major_name"]
            for r in conn.execute(select(MODELS["major"])).mappings()
        }
    assert majors == {"7480201": "CNTT đã sửa", "7480103": "Kỹ thuật phần mềm"}

    # In preview missing_create_values, existing row missing major_name is NOT flagged, new row IS flagged
    contract = CONTRACTS["academic_major"]
    options = ImportOptions(import_type="academic_major")
    with engine.connect() as conn:
        issues = missing_create_values(
            conn,
            contract,
            options,
            [
                ("sheet:Nganh:row:2", {"major_code": "7480201"}),
                ("sheet:Nganh:row:3", {"major_code": "7480104", "faculty_code": "CNTT"}),
            ],
            {"major_code": "Mã ngành", "major_name": "Tên ngành", "faculty_code": "Mã khoa"},
        )
    assert [(i["locator"], i["field"]) for i in issues] == [("sheet:Nganh:row:3", "major_name")]


def test_13_historical_data_not_falsely_defaulted_to_active_statuses(engine):
    _run_sync(engine, "academic_faculty", [{"Mã khoa": "CNTT", "Tên khoa": "Khoa CNTT"}])
    _run_sync(
        engine,
        "academic_major",
        [{"Mã ngành": "7480201", "Tên ngành": "CNTT", "Mã khoa": "CNTT"}],
    )
    _run_sync(
        engine,
        "academic_program",
        [
            {
                "Mã chương trình": "IT",
                "Tên chương trình": "CNTT",
                "Mã ngành": "7480201",
                "Trình độ": "Đại học",
            }
        ],
    )
    _run_sync(
        engine,
        "admissions_year_catalog",
        [
            {
                "Năm tuyển sinh": "2026",
                "Ngày bắt đầu": "2026-01-01",
                "Ngày kết thúc": "2026-08-31",
                "Trạng thái": "OPEN",
            }
        ],
    )
    with pytest.raises(ImportBlockedError) as exc:
        _run_sync(
            engine,
            "academic_student",
            [
                {
                    "Mã sinh viên": "SV001",
                    "Họ tên": "Nguyễn Văn A",
                    "Mã chương trình": "IT",
                    "Năm tuyển sinh": "2026",
                }
            ],
        )
    assert exc.value.code == "IMPORT_REQUIRED_FIELD"
    assert exc.value.field == "student_status"


def test_14_preview_and_publication_consistency(engine):
    _run_sync(
        engine,
        "academic_course",
        [{"Mã học phần": "CS101", "Tên học phần": "Nhập môn", "Số tín chỉ": 3}],
    )
    contract = CONTRACTS["academic_course"]
    options = ImportOptions(import_type="academic_course")
    rows = [
        ("sheet:HP:row:2", {"course_code": "CS101"}),
        ("sheet:HP:row:3", {"course_code": "CS102", "course_name": "Cấu trúc dữ liệu"}),
    ]
    with engine.connect() as conn:
        preview_issues = missing_create_values(
            conn,
            contract,
            options,
            rows,
            {"course_code": "Mã học phần", "course_name": "Tên học phần", "credit_hours": "Số tín chỉ"},
        )
    assert [(i["locator"], i["field"]) for i in preview_issues] == [
        ("sheet:HP:row:3", "credit_hours")
    ]
    with pytest.raises(ImportBlockedError) as exc:
        _run_sync(
            engine,
            "academic_course",
            [
                {"Mã học phần": "CS101"},
                {"Mã học phần": "CS102", "Tên học phần": "Cấu trúc dữ liệu"},
            ],
        )
    assert exc.value.code == "IMPORT_REQUIRED_FIELD"
    assert exc.value.field == "credit_hours"


def test_15_compatibility_with_existing_mapping_profiles_and_metadata_api():
    major_contract = CONTRACTS["academic_major"]
    fingerprints = supported_contract_fingerprints(major_contract)
    assert len(fingerprints) >= 2
    assert fingerprint(major_contract.describe()) in fingerprints

    program_contract = CONTRACTS["academic_program"]
    program_fps = supported_contract_fingerprints(program_contract)
    assert len(program_fps) >= 2

    meta = major_contract.describe(include_validation=True)
    assert meta["identity_fields"] == ("major_code",)
    assert set(meta["required_on_create"]) == {"major_name", "faculty_code"}
    assert "status" in meta["optional_fields"]
    assert meta["approved_defaults"] == {"status": "ACTIVE"}
    assert meta["update_policy"]["blank_update"] == "preserve"
    assert meta["update_policy"]["apply_create_defaults_on_update"] is False
    assert "đang hoạt động" in meta["supported_value_aliases"]["status"]
    assert "error_guidance" in meta
