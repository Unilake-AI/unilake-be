"""Lỗi xung đột theo dòng ở bước đồng bộ trở thành hồ sơ cách ly và yêu cầu sửa lỗi."""

from __future__ import annotations

from app.modules.pipeline.services import sync_conflict_quarantine as module

REPORT = {
    "code": "IMPORT_CONFLICTING_ROWS",
    "issues": [
        {
            "code": "IMPORT_CONFLICTING_ROWS",
            "field": "course_name",
            "column": "Tên học phần",
            "entity": "course",
            "locator": "sheet:Học phần:row:24",
            "previous_locators": ["sheet:Học phần:row:6"],
        },
        {
            "code": "IMPORT_CONFLICTING_ROWS",
            "field": "credit_hours",
            "column": "Số tín chỉ",
            "entity": "course",
            "locator": "sheet:Học phần:row:24",
            "previous_locators": ["sheet:Học phần:row:6"],
        },
        {"code": "IMPORT_ACTOR_FORBIDDEN", "locator": "sheet:Học phần:row:9"},
        {"code": "IMPORT_CONFLICTING_ROWS", "field": "status", "locator": "*"},
    ],
}

OUTPUT = {
    "uri": "s3://bronze/academic/job-108/f.xlsx",
    "version_id": "v1",
    "sha256": "a" * 64,
    "size_bytes": 10,
    "source_type": "EXCEL",
    "parser_options": {"sheet_name": "Học phần", "header_row": 1},
}
PROVENANCE = {
    "parser_fingerprint": "p",
    "columns_fingerprint": "c",
    "source_system_id": "6",
    "data_source_id": "7",
    "dataset_id": "16",
}


def test_conflicts_quarantine_both_rows_of_each_pair_and_ignore_other_codes() -> None:
    by_locator = module.row_conflicts(REPORT)

    assert set(by_locator) == {"sheet:Học phần:row:24", "sheet:Học phần:row:6"}
    later = by_locator["sheet:Học phần:row:24"]
    assert [item["field"] for item in later] == ["course_name", "credit_hours"]
    assert later[0]["related_locators"] == ["sheet:Học phần:row:6"]
    assert later[0]["stage"] == "BUSINESS_SYNC"
    assert later[0]["disposition"] == "QUARANTINED"
    assert by_locator["sheet:Học phần:row:6"][0]["related_locators"] == ["sheet:Học phần:row:24"]


def test_reports_without_row_level_conflicts_produce_nothing() -> None:
    assert module.row_conflicts(None) == {}
    assert module.row_conflicts({"code": "GOLD_SYNC_REFERENCE_MISSING"}) == {}


def test_record_position_follows_each_locator_scheme() -> None:
    assert module.record_position("sheet:Học phần:row:24") == 23
    assert module.record_position("record:7") == 7
    assert module.record_position("line:3") == 2
    assert module.record_position("unknown") == 1


def test_quarantine_source_needs_bronze_output_and_lineage_fingerprints() -> None:
    source = module.build_quarantine_source(OUTPUT, "EXCEL", "f.xlsx", PROVENANCE)

    assert source is not None
    assert source["file_name"] == "f.xlsx"
    assert source["parser_fingerprint"] == "p"
    assert source["parser_options"]["sheet_name"] == "Học phần"
    assert module.build_quarantine_source(OUTPUT, "EXCEL", "f.xlsx", {}) is None
    assert (
        module.build_quarantine_source({**OUTPUT, "sha256": None}, "EXCEL", "f", PROVENANCE) is None
    )


def test_lineage_provenance_reads_the_first_batch_with_evidence() -> None:
    manifest = {
        "entities": {"course": {"lineage": [{"provenance": None}, {"provenance": PROVENANCE}]}}
    }
    assert module.lineage_provenance(manifest) == PROVENANCE
    assert module.lineage_provenance({"entities": {}}) is None


def test_failures_never_break_the_blocked_sync(monkeypatch) -> None:
    class Savepoint:
        rolled_back = False

        def rollback(self) -> None:
            self.rolled_back = True

        def commit(self) -> None:  # pragma: no cover - không được gọi khi lỗi
            raise AssertionError

    savepoint = Savepoint()

    class Conn:
        def begin_nested(self) -> Savepoint:
            return savepoint

    def boom(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(module, "_quarantine", boom)
    result = module.quarantine_sync_conflicts(Conn(), {"gold_job_id": "g"}, REPORT, lambda: None)

    assert result == {"status": "FAILED", "reason": "SYNC_QUARANTINE_FAILED"}
    assert savepoint.rolled_back
