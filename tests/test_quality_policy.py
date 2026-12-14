from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.modules.ingestion.business_imports import CONTRACTS, ImportOptions, fingerprint
from app.modules.pipeline.services.business_import_profile import assess_operational_fields
from app.modules.pipeline.services.publication_safety import check_publication_keys
from app.shared.quality_policy import build_quality_evidence


def test_quality_evidence_counts_source_rows_once_and_preserves_severity():
    locator = "sheet:Dữ liệu:row:9"
    items = [
        {"code": "IMPORT_MAPPING_AMBIGUOUS", "field": "code"},
        {"code": "IMPORT_VALUE_INVALID", "field": "credits", "locator": locator, "value": "??"},
        {"code": "IMPORT_VALUE_INVALID", "field": "private", "locator": locator, "value": "masked"},
        {"code": "CUSTOM_WARNING", "severity": "warning", "locator": locator},
        {"code": "NORMALIZATION", "disposition": "NORMALIZED", "locator": "line:3"},
    ]
    report = build_quality_evidence(items, stage="TEST", visible_fields=frozenset({"credits"}))

    assert report["counts"]["quarantined_rows"] == 1
    assert report["counts"]["blocked_rows"] == 0
    assert report["counts"]["blocking_groups"] == 1
    assert report["counts"]["normalized_rows"] == 1
    assert report["counts"]["affected_rows"] == 2
    assert report["severity"] == {"CRITICAL": 1, "ERROR": 2, "WARNING": 1, "INFO": 1}
    assert report["groups"][1]["locations"] == [
        {"locator": locator, "sheet": "Dữ liệu", "row_number": 9, "value": "??"}
    ]
    assert "value" not in report["groups"][2]["locations"][0]
    with pytest.raises(ValueError, match="QUALITY_POLICY_VERSION_UNSUPPORTED"):
        build_quality_evidence(items, stage="TEST", version="unregistered")


def course_assessment(rows, write_mode="UPSERT", existing=(), dependents=()):
    contract = CONTRACTS["academic_course"]
    mapping = {name: name for name in ("course_code", "course_name", "credit_hours", "status")}
    profile = SimpleNamespace(
        domain="academic",
        entity=contract.entity,
        source_system_id=1,
        business_import={
            "options": ImportOptions(
                import_type=contract.name,
                processing_mode="quality_review",
                write_mode=write_mode,
            ).metadata(),
            "field_mapping": mapping,
            "contract_fingerprint": fingerprint(contract.describe()),
        },
    )
    batch = SimpleNamespace(
        records=rows,
        record_locators=[f"line:{index}" for index in range(2, len(rows) + 2)],
    )
    connection = MagicMock()
    connection.execute.side_effect = [[(key,) for key in group] for group in (existing, dependents)]
    assessment = assess_operational_fields(
        profile,
        batch,
        connection=connection,
        isolate_rows=True,
    )
    return assessment, check_publication_keys(connection, profile, batch, assessment)


def row(code, hours=3, status="ACTIVE"):
    return {"course_code": code, "course_name": code, "credit_hours": hours, "status": status}


def test_course_isolation_blocks_a_key_shared_by_valid_and_quarantined_rows():
    result, blockers = course_assessment([row("COURSE"), row("COURSE", "broken")])
    assert set(result.quarantined) == {"line:3"}
    assert {item["code"] for item in blockers} == {"QUALITY_COURSE_KEY_COLLISION"}
    assert {item["locator"] for item in blockers} == {"line:2", "line:3"}


def test_course_isolation_blocks_conflicting_valid_rows():
    _, blockers = course_assessment([row("COURSE"), row("COURSE", 4)])
    assert {item["code"] for item in blockers} == {"QUALITY_COURSE_KEY_COLLISION"}


def test_course_isolation_blocks_retirement_with_dependents():
    _, blockers = course_assessment(
        [row("COURSE", status="RETIRED")],
        existing=["COURSE"],
        dependents=["COURSE"],
    )
    assert [item["code"] for item in blockers] == ["QUALITY_COURSE_DEPENDENTS"]


@pytest.mark.parametrize(("mode", "existing"), [("INSERT", ["COURSE"]), ("UPDATE", [])])
def test_business_write_modes_are_checked_before_publication(mode, existing):
    _, blockers = course_assessment([row("COURSE")], write_mode=mode, existing=existing)
    assert [item["code"] for item in blockers] == ["QUALITY_WRITE_MODE_CONFLICT"]


def test_course_quarantine_keeps_invalid_values_out_of_business_export():
    result, blockers = course_assessment([row("COURSE"), row("OTHER", "broken")])
    assert not blockers
    assert set(result.quarantined) == {"line:3"}
    assert set(result.fields["import_academic_course_v1"]) == {"line:2"}


def test_historical_report_does_not_reclassify_its_pinned_evidence(monkeypatch):
    from app.modules.pipeline.services.cleaning_report import final_cleaning_report
    from app.shared import quality_policy

    items = [{"code": "IMPORT_VALUE_INVALID", "field": "credit_hours", "locator": "line:4"}]
    stored = {
        "issues": items,
        "quality_evidence": build_quality_evidence(items, stage="IMPORT_CONTRACT"),
    }

    def changed_policy(*_args):
        raise AssertionError("Historical evidence must not be recomputed")

    monkeypatch.setattr(quality_policy, "rule_v1", changed_policy)
    result = final_cleaning_report(
        stored,
        {"cleaning_status": "COMPLETED", "publication_status": "SKIPPED"},
    )
    assert result["quality_evidence"]["version"] == "quality-v1"
    assert result["quality_evidence"]["groups"] == stored["quality_evidence"]["groups"]
    assert result["quality_evidence"]["counts"]["quarantined_rows"] == 1
