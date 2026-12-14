"""Toàn luồng thật: file bị chặn vì có dòng lỗi, rồi kiểm tra bản sửa trước khi nhận.

Khi chính sách không cho xuất bản một phần (mặc định của luồng tự động), lần nạp đầu không
đưa dòng nào lên Silver; Silver chỉ ghép bản sửa vào snapshot đang dùng. Bản sửa chỉ gồm dòng
đã sửa sẽ làm mất dòng đúng của file gốc, nên bước nộp phải phát hiện và từ chối nó.

Chạy: AUTO_PIPELINE_LIVE_TEST=1 pytest tests/test_quarantine_resolution_live.py --no-cov
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text

from app.modules.pipeline.services.resolution_coverage import resolution_coverage
from app.modules.pipeline.services.source_cleaning import run_manual_cleaning
from tests.test_auto_pipeline_live import pytestmark as pytestmark
from tests.test_auto_pipeline_live import system as system

HEADER = "position_id,position_code,position_name,position_level\n"
GOOD = "101,NV,Chuyên viên,Staff\n102,TP,Trưởng phòng,Staff\n"
BAD = "103,,Thiếu mã chức vụ,Staff\n"
FIXED = "103,PP,Phó phòng,Staff\n"


def _source_profile(system, job_id: int) -> str:
    """Lưu cấu hình giữ mã nguồn từ chính file gốc, như quản trị xác nhận qua màn hình."""
    from app.modules.pipeline.routers.cleaning_setup import router as setup_router

    system["app"].include_router(setup_router)
    path = f"/pipeline/cleaning/ingestion-jobs/{job_id}/setup"
    analysis = asyncio.run(system["request"]("GET", path))
    assert analysis.status_code == 200, analysis.text
    body = analysis.json()
    proposal = next(item for item in body["entities"] if item["entity"] == "position")
    choices = {
        "analysis_fingerprint": body["analysis_fingerprint"],
        "entity": "position",
        "field_mapping": proposal["field_mapping"],
    }
    preview = asyncio.run(system["request"]("POST", f"{path}/preview", json=choices))
    assert preview.status_code == 200, preview.text
    confirm = asyncio.run(
        system["request"](
            "POST",
            f"{path}/confirm",
            json={"choices": choices, "confirmation_token": preview.json()["confirmation_token"]},
        )
    )
    assert confirm.status_code == 200, confirm.text
    saved = confirm.json()
    assert saved["definition"]["identity_mode"] == "source"
    system["extra_scopes"].append(saved["definition"]["scope"])
    return saved["profile_id"]


def _clean(system, job_id: int, profile_id: str) -> dict:
    return run_manual_cleaning(
        job_id,
        requested_by="live-admin",
        profile_id=profile_id,
        engine_override=system["engine"],
        allow_partial_publication=False,
    )


def _blocked_original(system) -> tuple[int, str]:
    """Nạp file có 1 dòng lỗi; chính sách không xuất bản một phần nên cả file bị chặn."""
    from app.modules.pipeline.routers.snapshots import publisher_for

    # Chỉ phòng ban sở hữu được nạp file mới; vẫn giữ DATA_ADMIN để mở màn hình cấu hình làm sạch.
    system["user"]["roles"] = ["DATA_ADMIN", "HR_STAFF"]
    original = system["upload"](HEADER + GOOD + BAD)
    system["ingestion"]()
    profile_id = _source_profile(system, original)
    blocked = _clean(system, original, profile_id)
    assert blocked["status"] != "PUBLISHED", blocked
    assert publisher_for(system["engine"], profile_id).read_active() == {}
    with system["engine"].connect() as connection:
        quarantined = connection.execute(
            text("SELECT count(*) FROM app.quarantine_record")
        ).scalar_one()
    assert quarantined == 1
    return original, profile_id


def test_fix_with_only_corrected_rows_is_reported_as_missing_good_rows(system):
    original, _ = _blocked_original(system)
    fix = system["upload"](HEADER + FIXED)
    system["ingestion"]()

    coverage = resolution_coverage(system["engine"], original_job_id=original, fix_job_id=fix)

    assert coverage.required
    assert coverage.mode == "key"
    assert coverage.missing == 2
    assert coverage.samples == ("101", "102")


def test_full_fix_passes_the_check_and_publishes_every_row(system):
    from app.modules.pipeline.routers.snapshots import publisher_for

    original, profile_id = _blocked_original(system)
    fix = system["upload"](HEADER + GOOD + FIXED)
    system["ingestion"]()

    coverage = resolution_coverage(system["engine"], original_job_id=original, fix_job_id=fix)
    assert coverage.required
    assert coverage.missing == 0

    published = _clean(system, fix, profile_id)
    assert published["status"] == "PUBLISHED", published
    active = publisher_for(system["engine"], profile_id).read_active()["position"]
    assert sorted(str(row["position_id"]) for row in active) == ["101", "102", "103"]
