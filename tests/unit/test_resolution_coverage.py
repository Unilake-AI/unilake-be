"""Bản sửa phải giữ lại dòng đúng của file gốc khi file gốc bị chặn hoàn toàn."""

from __future__ import annotations

import pytest

from app.modules.ingestion.contracts.readers import ReadResult
from app.modules.pipeline.services.resolution_coverage import compare_rows

COLUMNS = ["position_id", "position_code", "position_name"]


def result(*rows: tuple[str, ...], columns: list[str] = COLUMNS) -> ReadResult:
    return ReadResult(
        columns=columns,
        rows=list(rows),
        source_table="positions.csv",
        record_locators=tuple(f"row:{n}" for n in range(2, len(rows) + 2)),
    )


ORIGINAL = result(("101", "NV", "Chuyên viên"), ("102", "TP", "Trưởng phòng"), ("103", "", "Lỗi"))
QUARANTINED = {"row:4"}


def test_keyed_fix_with_only_corrected_row_reports_good_keys_missing() -> None:
    fix = result(("103", "PP", "Phó phòng"))
    coverage = compare_rows(
        ORIGINAL, fix, quarantined=QUARANTINED, key=["position_id"], mapped=COLUMNS
    )
    assert coverage.mode == "key"
    assert coverage.missing == 2
    assert coverage.samples == ("101", "102")


def test_keyed_full_fix_passes_even_if_good_rows_were_edited_or_reordered() -> None:
    fix = result(("103", "PP", "Phó phòng"), ("102", "TP", "Trưởng phòng mới"), ("101", "NV", "x"))
    coverage = compare_rows(
        ORIGINAL, fix, quarantined=QUARANTINED, key=["position_id"], mapped=COLUMNS
    )
    assert coverage.missing == 0


def test_keyless_fix_must_keep_each_good_row_and_ignores_whitespace_and_column_order() -> None:
    reordered = ["position_name", "position_id", "position_code"]
    full = result(
        ("Chuyên viên ", "101", "NV"),
        ("Trưởng phòng", "102", "TP"),
        ("Phó phòng", "103", "PP"),
        columns=reordered,
    )
    partial = result(("Phó phòng", "103", "PP"), ("Chuyên viên", "101", "NV"), columns=reordered)

    ok = compare_rows(ORIGINAL, full, quarantined=QUARANTINED, key=[], mapped=COLUMNS)
    short = compare_rows(ORIGINAL, partial, quarantined=QUARANTINED, key=[], mapped=COLUMNS)

    assert ok.mode == "row"
    assert ok.missing == 0
    assert short.missing == 1
    assert short.samples == ("102 | TP | Trưởng phòng",)


def test_keyless_duplicates_must_all_be_kept() -> None:
    original = result(("1", "A", "x"), ("1", "A", "x"))
    fix = result(("1", "A", "x"))
    coverage = compare_rows(original, fix, quarantined=set(), key=[], mapped=COLUMNS)
    assert coverage.missing == 1


def test_fix_that_drops_a_mapped_column_is_rejected() -> None:
    fix = result(("101", "NV"), columns=["position_id", "position_code"])
    with pytest.raises(ValueError, match="RESOLUTION_LAYOUT_MISMATCH"):
        compare_rows(ORIGINAL, fix, quarantined=QUARANTINED, key=[], mapped=COLUMNS)


class _Session:
    def get_bind(self):
        from sqlalchemy import make_url

        engine = type("Engine", (), {"url": make_url("postgresql+asyncpg://u:p@localhost/db")})()
        return type("Bind", (), {"engine": engine})()


def _submit_check(monkeypatch, outcome):
    import asyncio

    from app.modules.staff.services import quality_issues

    async def records(_db, _issue_id):
        return [{"ingestion_job_id": 7}, {"ingestion_job_id": 7}]

    def coverage(url, *, original_job_ids, fix_job_id):
        assert url.drivername == "postgresql+asyncpg"
        assert original_job_ids == [7]
        assert fix_job_id == 9
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(quality_issues.quality_issue_repo, "issue_records", records)
    monkeypatch.setattr(quality_issues, "resolution_coverage_for", coverage)
    return asyncio.run(quality_issues._require_complete_resolution(_Session(), "issue", 9))


def test_submit_rejects_incomplete_fix_with_missing_rows(monkeypatch) -> None:
    from app.core.exceptions import AppException
    from app.modules.pipeline.services.resolution_coverage import ResolutionCoverage

    missing = ResolutionCoverage(required=True, mode="key", missing=2, samples=("101", "102"))
    with pytest.raises(AppException) as raised:
        _submit_check(monkeypatch, [missing])
    assert raised.value.code == "RESOLUTION_ROWS_MISSING"
    assert raised.value.status_code == 422
    assert "thiếu 2 dòng" in raised.value.message
    assert raised.value.details == {
        "missing_rows": 2,
        "compared_by": "key",
        "samples": ["101", "102"],
    }


def test_submit_accepts_complete_or_not_required_fix(monkeypatch) -> None:
    from app.modules.pipeline.services.resolution_coverage import ResolutionCoverage

    assert _submit_check(monkeypatch, [ResolutionCoverage(required=False)]) is None
    assert _submit_check(monkeypatch, [ResolutionCoverage(required=True, mode="row")]) is None


@pytest.mark.parametrize(
    ("failure", "code", "status"),
    [
        (ValueError("RESOLUTION_LAYOUT_MISMATCH"), "RESOLUTION_LAYOUT_MISMATCH", 422),
        (ValueError("BRONZE_JOB_EVIDENCE_REQUIRED"), "RESOLUTION_COVERAGE_UNAVAILABLE", 503),
        (OSError("storage"), "RESOLUTION_COVERAGE_UNAVAILABLE", 503),
    ],
)
def test_submit_maps_check_failures(monkeypatch, failure, code, status) -> None:
    from app.core.exceptions import AppException

    with pytest.raises(AppException) as raised:
        _submit_check(monkeypatch, failure)
    assert raised.value.code == code
    assert raised.value.status_code == status
