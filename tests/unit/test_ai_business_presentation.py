"""Unit & acceptance tests for Business Terminology Registry, Response Translator & Adaptive Presentation Policy."""

from __future__ import annotations

import pytest

from app.core.roles import RoleCode
from app.modules.ai.orchestration.business_translator import (
    build_presentation_policy,
    format_date_vi,
    format_number_vi,
    get_dataset_display_name,
    get_entity_display_name,
    get_metric_display_name,
    translate_descriptive_count_answer,
)
from app.modules.ai.orchestration.intent_classifier import ChatIntent


def test_business_terminology_registry_mappings() -> None:
    assert get_entity_display_name("faculty") == "Khoa"
    assert get_entity_display_name("import_academic_faculty_v2") == "Danh mục khoa"
    assert get_entity_display_name("program") == "Ngành đào tạo"
    assert get_entity_display_name("student") == "Sinh viên"
    assert get_entity_display_name("course") == "Học phần"
    assert get_entity_display_name("enrollment") == "Đăng ký học phần"

    assert get_dataset_display_name("gold.academic_summary") == "Dữ liệu tổng hợp đào tạo"
    assert get_dataset_display_name("gold.hr_summary") == "Dữ liệu tổng hợp nhân sự"
    assert get_dataset_display_name("gold.admissions_summary") == "Dữ liệu tổng hợp tuyển sinh"

    assert get_metric_display_name("record_count") == "Số lượng bản ghi"
    assert get_metric_display_name("pass_rate") == "Tỷ lệ đạt"
    assert get_metric_display_name("failure_rate") == "Tỷ lệ không đạt"

    assert format_date_vi("2026-12-08T08:31:42.360498Z") == "08/12/2026"
    assert format_number_vi(1250) == "1.250"


def test_descriptive_count_answer_is_non_tech_and_no_dedup_summing() -> None:
    rows = [
        {
            "dataset_id": 10,
            "scope": "production:auto-0057d7623e9a76845c04f0fa1f47",
            "entity": "import_academic_faculty_v2",
            "record_count": 4,
            "gold_snapshot_id": "17c405f1-60d7-4d34-8cc3-02bcfa6af3dc",
            "published_at": "2026-12-04T07:01:08.821414Z",
        },
        {
            "dataset_id": 10,
            "scope": "production:auto-51daf42cf0d2ae341c6a8cdbe51d",
            "entity": "import_academic_faculty_v2",
            "record_count": 4,
            "gold_snapshot_id": "84de6857-d4c9-4b60-b90c-f33442e579a2",
            "published_at": "2026-12-05T04:43:09.843998Z",
        },
        {
            "dataset_id": 10,
            "scope": "production:auto-62bf7dff0907fc7cd0f2e3254f3b",
            "entity": "import_academic_faculty_v2",
            "record_count": 2,
            "gold_snapshot_id": "a8fb77b6-cb26-4efa-922b-3ae54d1b0253",
            "published_at": "2026-12-08T08:31:42.360498Z",
        },
    ]

    answer = translate_descriptive_count_answer(entity_label="khoa", rows=rows)

    # Human-readable Vietnamese dates & counts
    assert "08/12/2026" in answer
    assert "05/12/2026" in answer
    assert "04/12/2026" in answer
    assert "2 bản ghi" in answer
    assert "4 bản ghi" in answer

    # Must NOT expose raw technical identifiers
    assert "production:auto-" not in answer
    assert "import_academic_faculty_v2" not in answer
    assert "17c405f1" not in answer
    assert "#10" not in answer

    # Must NOT sum 4 + 4 + 2 = 10
    assert "10 khoa" not in answer
    assert "10 bản ghi" not in answer
    assert "không cộng dồn" in answer


@pytest.mark.parametrize(
    ("role", "expected_tech"),
    [
        (RoleCode.ACADEMIC_STAFF, False),
        (RoleCode.ACADEMIC_MANAGER, False),
        (RoleCode.ADMISSIONS_STAFF, False),
        (RoleCode.ADMISSIONS_MANAGER, False),
        (RoleCode.HR_STAFF, False),
        (RoleCode.HR_MANAGER, False),
        (RoleCode.VIEWER, False),
        (RoleCode.DATA_ADMIN, True),
        (RoleCode.ADMIN, True),
    ],
)
def test_role_aware_technical_metadata_policy_all_9_roles(
    role: RoleCode,
    expected_tech: bool,
) -> None:
    policy = build_presentation_policy(
        intent=ChatIntent.DESCRIPTIVE_ANALYTICS,
        roles={role},
        data_row_count=3,
    )
    assert policy.show_technical_metadata is expected_tech
    assert policy.show_chart is True
    assert policy.show_table is False
    assert policy.show_evidence_cards is True
    assert policy.collapse_sources is True


def test_adaptive_presentation_policy_by_intent() -> None:
    comp = build_presentation_policy(
        intent=ChatIntent.COMPARATIVE_ANALYTICS,
        roles={RoleCode.ACADEMIC_MANAGER},
        data_row_count=5,
    )
    assert comp.show_chart is True
    assert comp.show_table is True
    assert comp.show_evidence_cards is True
    assert comp.show_technical_metadata is False

    conv = build_presentation_policy(
        intent=ChatIntent.GENERAL_CONVERSATION,
        roles={RoleCode.VIEWER},
        data_row_count=0,
    )
    assert conv.show_chart is False
    assert conv.show_table is False
    assert conv.show_evidence_cards is False
