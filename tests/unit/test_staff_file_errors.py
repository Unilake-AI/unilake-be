"""Lỗi chi tiết của một lần nạp: giải thích bằng lời thường và đề xuất cách sửa."""

from __future__ import annotations

from app.modules.staff import file_errors


def test_row_issue_uses_source_column_name_and_suggests_fix() -> None:
    problem = file_errors.explain_row_issue(
        {"code": "REQUIRED_VALUE_MISSING", "field": "position_code"},
        {"position_code": "Mã chức vụ"},
    )

    assert problem["column"] == "Mã chức vụ"
    assert problem["label"] == "Thiếu giá trị bắt buộc"
    assert "“Mã chức vụ”" in problem["reason"]
    assert "Điền giá trị cho cột “Mã chức vụ”" in problem["suggestion"]


def test_type_errors_fall_back_by_prefix_and_unknown_codes_stay_readable() -> None:
    date = file_errors.explain_row_issue({"code": "DATE_PARSE_ERROR", "field": "dob"}, {})
    unknown = file_errors.explain_row_issue({"code": "SOMETHING_NEW", "field": "x"}, {})
    duplicate = file_errors.explain_row_issue(
        {"code": "DUPLICATE_PRIMARY_KEY_CONFLICT", "key_fields": ["a", "b"]}, {"a": "Mã"}
    )

    assert date["label"] == "Ngày không hợp lệ"
    assert "SOMETHING_NEW" in unknown["reason"]
    assert duplicate["column"] == "Mã, b"


def test_groups_count_rows_per_error_and_column() -> None:
    records = [
        {
            "record_position": 3,
            "locator": "row:3",
            "issues": [{"code": "REQUIRED_VALUE_MISSING", "field": "code"}],
        },
        {
            "record_position": 5,
            "locator": "sheet:SV:row:5",
            "issues": [
                {"code": "REQUIRED_VALUE_MISSING", "field": "code"},
                {"code": "DECIMAL_VALUE_INVALID", "field": "score"},
            ],
        },
    ]

    result = file_errors.build_file_errors(
        records, total_rows=2, columns={"code": "Mã"}, failure=None
    )

    assert [(g["code"], g["column"], g["count"]) for g in result["groups"]] == [
        ("REQUIRED_VALUE_MISSING", "Mã", 2),
        ("DECIMAL_VALUE_INVALID", "score", 1),
    ]
    assert result["groups"][0]["sample_rows"] == [3, 5]
    assert [(row["row"], row["sheet"]) for row in result["rows"]] == [(3, None), (5, "SV")]
    assert result["rows_truncated"] is False


def test_job_errors_explain_pipeline_and_import_codes() -> None:
    transient = file_errors.explain_job_error("AUTO_PIPELINE_INFRASTRUCTURE_TRANSIENT", "cleaning")
    structure = file_errors.explain_job_error("INGESTION_VALIDATING_FAILED")

    assert transient["system_fault"] is True
    assert transient["stage_label"] == "làm sạch và kiểm tra từng dòng"
    assert "tệp mẫu" in structure["suggestion"]
    assert file_errors.explain_job_error(None) is None


def test_row_number_falls_back_to_position_plus_header() -> None:
    assert file_errors.source_place("line:7", 6) == (7, None)
    assert file_errors.source_place("opaque", 4) == (5, None)
