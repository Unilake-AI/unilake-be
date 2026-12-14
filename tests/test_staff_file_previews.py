from __future__ import annotations

import json
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from minio.error import S3Error
from openpyxl import Workbook

from app.core.config import settings
from app.core.exceptions import AppException
from app.modules.staff.file_previews import (
    NormalizedPreviewQuery,
    SourcePreview,
    SourcePreviewQuery,
)
from app.repositories import staff_file_preview_repo as previews


def workbook():
    book = Workbook()
    first = book.active
    first.title = "Học phần"
    first.append(["Mã học phần", "Tên học phần", "Trạng thái", "Ghi chú"])
    first.append(["HP01", "Tiếng Việt", "Đang hoạt động", "nội dung ngoài hợp đồng"])
    first.append([None])
    first.append(["HP02", "Hệ cơ sở dữ liệu", "Không rõ"])
    reordered = book.create_sheet("Học phần 2")
    reordered.append(["Tên học phần", "Mã học phần", "Trạng thái"])
    reordered.append(["Tiếng Việt", "HP01", "Đang hoạt động"])
    book.create_sheet("Hướng dẫn").append(["nội dung không thuộc dữ liệu nhập"])
    file = BytesIO()
    book.save(file)
    return file.getvalue()


def job(data, **parser):
    return SimpleNamespace(
        ingestion_job_id=12,
        data_source_id=3,
        dataset_id=2,
        upload_input={
            "filename": "tệp.xlsx",
            "business_import": {"import_type": "academic_course"},
        },
        bronze_output={
            "version_id": "v1",
            "uri": f"s3://{settings.minio_bucket_bronze}/file",
            "sha256": sha256(data).hexdigest(),
            "size_bytes": len(data),
            "parser_options": parser,
        },
        status="SUCCESS",
    )


def test_workbook_preview_retains_sheet_order_headers_and_source_lines():
    data = workbook()
    upload = job(data, sheet_names=["Học phần", "Học phần 2"], instruction_sheets=["Hướng dẫn"])
    result = SourcePreview.model_validate(
        previews.source_payload(upload, "academic", SourcePreviewQuery(page=2, page_size=1), data)
    )
    assert [(sheet.name, sheet.kind) for sheet in result.sheets] == [
        ("Học phần", "DATA"),
        ("Học phần 2", "DATA"),
        ("Hướng dẫn", "INSTRUCTIONS"),
    ]
    assert result.rows[0].row_number == 4
    assert result.pagination.total_rows == 2
    other = previews.source_payload(
        upload, "academic", SourcePreviewQuery(sheet="Học phần 2", search="tiếng việt"), data
    )
    assert [col["name"] for col in other["columns"]] == [
        "Tên học phần",
        "Mã học phần",
        "Trạng thái",
    ]
    assert other["rows"][0]["values"] == ["Tiếng Việt", "HP01", "Đang hoạt động"]
    assert (
        previews.source_payload(upload, "academic", SourcePreviewQuery(search="nội dung"), data)[
            "rows"
        ]
        == []
    )
    skipped = previews.source_payload(
        upload, "academic", SourcePreviewQuery(sheet="Hướng dẫn"), data
    )
    assert skipped["rows"][0]["values"] == [None]
    with pytest.raises(AppException) as exc:
        previews.source_payload(upload, "academic", SourcePreviewQuery(sheet="Không có"), data)
    assert exc.value.status_code == 404


def test_one_sheet_and_private_source_columns():
    book = Workbook()
    book.active.title = "Nhân sự"
    book.active.append(["Mã nhân viên", "Họ và tên", "Email", "Ngày vào làm", "Là giảng viên"])
    book.active.append(["NV1", "Người dùng", "private@example.com", "01/01/2026", True])
    output = BytesIO()
    book.save(output)
    upload = job(output.getvalue(), sheet_name="Nhân sự")
    upload.upload_input["business_import"]["import_type"] = "hr_employee"
    result = previews.source_payload(upload, "hr", SourcePreviewQuery(), output.getvalue())
    assert len(result["sheets"]) == 1
    row = result["rows"][0]
    assert row["values"][:3] == ["NV1", None, None]
    assert {2, 3} <= set(row["redacted_columns"])


def test_source_version_checksum_and_missing_object(monkeypatch):
    data = workbook()
    upload = job(data, sheet_name="Học phần")
    response = Mock()
    response.read.return_value = b"wrong"
    monkeypatch.setattr(previews, "open_bronze", Mock(return_value=response))
    with pytest.raises(AppException) as exc:
        previews.bronze_bytes(upload)
    assert exc.value.status_code == 409
    response.close.assert_called_once()
    response.release_conn.assert_called_once()
    storage_error = S3Error(Mock(), "NoSuchVersion", "not found", None, None, None)
    monkeypatch.setattr(previews, "open_bronze", Mock(side_effect=storage_error))
    with pytest.raises(AppException) as exc:
        previews.read_preview(previews.source_preview, upload, "academic", SourcePreviewQuery())
    assert exc.value.status_code == 404


def receipt(**changes):
    return {
        "run_id": None,
        "cleaning_status": None,
        "publication_status": None,
        "automatic_status": None,
        "report_ref": None,
        "snapshot_id": None,
        "silver_manifest_ref": None,
        "scope": None,
        "records_passed": None,
        "records_quarantined": None,
        "records_collapsed": None,
        **changes,
    }


@pytest.mark.parametrize(
    ("status", "expected"),
    [("RUNNING", "PROCESSING"), ("SUCCESS", "NOT_PROCESSED"), ("FAILED", "FAILED")],
)
def test_normalized_state_without_artifact(status, expected):
    upload = job(b"", sheet_name="Học phần")
    upload.status = status
    result = previews.normalized_preview(upload, "academic", receipt(), NormalizedPreviewQuery())
    assert result["state"] == expected
    assert result["rows"] == []
    assert not result["records_available"]


def test_normalized_exact_artifact_and_evidence(monkeypatch):
    data = workbook()
    upload = job(data, sheet_names=["Học phần", "Học phần 2"])
    objects = {}

    def put(key, value):
        objects[key] = value if isinstance(value, bytes) else json.dumps(value).encode()
        return {"key": key, "sha256": sha256(objects[key]).hexdigest(), "size": len(objects[key])}

    raw = BytesIO()
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "_source_record_id": "matching",
                    "course_code": "HP01",
                    "status": "ACTIVE",
                    "email": "private",
                },
                {
                    "_source_record_id": "old",
                    "course_code": "OLD",
                    "status": "ACTIVE",
                    "email": "private",
                },
            ]
        ),
        raw,
    )
    lineage = {
        "provenance": {
            "ingestion_job_id": 12,
            "data_source_id": "3",
            "dataset_id": "2",
            "object_version_id": "v1",
            "content_sha256": upload.bronze_output["sha256"],
            "source_ref": upload.bronze_output["uri"],
        },
        "key": {"domain_id": "academic"},
        "record_locators": [{"source_record_id": "matching", "locator": "sheet:Học phần:row:2"}],
    }
    manifest = put(
        "manifest",
        {
            "format": "unilake-silver-v1",
            "mode": "production",
            "scope": "scope",
            "snapshot_id": "snapshot",
            "entities": {
                "import_academic_course_v1": {
                    "rows": 2,
                    "object": put("table", raw.getvalue()),
                    "lineage": [lineage, {"provenance": {"ingestion_job_id": 11}}],
                },
            },
        },
    )
    report = put(
        "report",
        {
            "run_id": "run",
            "ingestion_job_id": 12,
            "domain": "academic",
            "issues": [
                {
                    "code": "IMPORT_VALUE_NORMALIZED",
                    "field": "status",
                    "column": "Trạng thái",
                    "disposition": "NORMALIZED",
                    "severity": "INFO",
                    "locator": "sheet:Học phần:row:2",
                },
                {
                    "code": "EXACT_DUPLICATE_COLLAPSED",
                    "disposition": "COLLAPSED",
                    "locator": "sheet:Học phần 2:row:2",
                    "related_locator": "sheet:Học phần:row:2",
                },
                {
                    "code": "IMPORT_VALUE_INVALID",
                    "field": "status",
                    "disposition": "QUARANTINED",
                    "locator": "sheet:Học phần:row:4",
                },
            ],
        },
    )
    monkeypatch.setattr(previews, "silver_writer_client", Mock())
    monkeypatch.setattr(
        previews,
        "MinioSilverStore",
        Mock(return_value=SimpleNamespace(get=lambda ref, *, bounded: objects[ref.key])),
    )
    monkeypatch.setattr(previews, "bronze_bytes", lambda _: data)
    evidence = receipt(
        run_id="run",
        snapshot_id="snapshot",
        scope="scope",
        silver_manifest_ref=manifest,
        report_ref=report,
        records_passed=1,
        records_collapsed=1,
        records_quarantined=1,
    )
    result = previews.normalized_preview(upload, "academic", evidence, NormalizedPreviewQuery())
    assert {row["status"] for row in result["rows"]} == {"NORMALIZED", "MERGED", "NEEDS_CORRECTION"}
    accepted = next(row for row in result["rows"] if row["status"] == "NORMALIZED")
    assert accepted["values"] == {"course_code": "HP01", "status": "ACTIVE"}
    assert accepted["issues"][0]["before"] == "Đang hoạt động"
    assert accepted["issues"][0]["after"] == "ACTIVE"
    filtered = previews.normalized_preview(
        upload, "academic", evidence, NormalizedPreviewQuery(status="MERGED")
    )
    assert filtered["pagination"]["total_rows"] == 1
    assert filtered["rows"][0]["issues"][0]["related_source"] == {
        "sheet": "Học phần",
        "row_number": 2,
    }
    upload.bronze_output["version_id"] = "other"
    with pytest.raises(AppException) as exc:
        previews.normalized_preview(upload, "academic", evidence, NormalizedPreviewQuery())
    assert exc.value.status_code == 409


def test_csv_preserves_multiline_source_line_numbers():
    data = (
        "Mã học phần;Tên học phần;Trạng thái\n"
        'HP01;"Học phần\n hai dòng";ACTIVE\n'
        "HP02;Môn khác;DRAFT\n"
    ).encode()
    upload = job(data, encoding="utf-8", delimiter=";", has_header=True)
    upload.upload_input["filename"] = "tệp.csv"
    result = previews.source_payload(upload, "academic", SourcePreviewQuery(), data)
    assert [row["row_number"] for row in result["rows"]] == [2, 4]
    assert result["rows"][0]["values"][1] == "Học phần\n hai dòng"


async def test_preview_error_audit_does_not_log_source_content(monkeypatch, tmp_path):
    import json
    import stat

    from app.modules.staff.services.file_preview_audit import audit_preview

    monkeypatch.setattr(settings, "staff_preview_audit_dir", str(tmp_path / "audit" / "log"))

    async def work():
        try:
            raise ValueError("secret-token workbook-name row content")
        except ValueError as exc:
            raise AppException(
                "Lỗi nội bộ", code="STAFF_PREVIEW_UNAVAILABLE", status_code=503
            ) from exc

    with pytest.raises(AppException) as exc:
        await audit_preview("source_preview", "academic", 42, "7", "qa-audit-1", work)
    assert exc.value.status_code == 503
    path = next((tmp_path / "audit" / "log").glob("staff-file-preview.*.jsonl"))
    text = path.read_text()
    event = json.loads(text)
    assert event["request_id"] == "qa-audit-1"
    assert event["job_id"] == 42
    assert event["actor_id"] == 7
    assert event["code"] == "STAFF_PREVIEW_UNAVAILABLE"
    assert event["cause"] == "ValueError"
    assert "secret-token" not in text
    assert "workbook-name" not in text
    assert "row content" not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
