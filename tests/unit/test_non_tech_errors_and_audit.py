"""Unit tests for global non-tech error messages and `audit/` API logging."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core import audit_logger
from app.core.exceptions import to_non_tech_message


def test_to_non_tech_message_masks_technical_details() -> None:
    tech_msg = "sqlalchemy.exc.OperationalError: asyncpg postgresql://u:p@host/db"
    result = to_non_tech_message(tech_msg, 503)
    assert "sqlalchemy" not in result.lower()
    assert "postgresql://" not in result.lower()
    assert "Dịch vụ tạm thời chưa sẵn sàng" in result

    friendly = "Bạn không có quyền xem dữ liệu phòng Đào tạo."
    assert to_non_tech_message(friendly, 403) == friendly


def test_write_api_audit_entry_writes_jsonl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit_logger, "AUDIT_DIR", tmp_path)
    audit_logger.write_api_audit_entry(
        {
            "request_id": "req-audit-1",
            "method": "GET",
            "path": "/api/v1/ai/context",
            "query_keys": [],
            "status_code": 200,
            "latency_ms": 12.5,
            "client_ip": "127.0.0.1",
            "error_code": None,
        }
    )
    files = list(tmp_path.glob("api_audit_*.jsonl"))
    assert len(files) == 1
    record = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert record["request_id"] == "req-audit-1"
    assert record["path"] == "/api/v1/ai/context"
    assert record["status_code"] == 200
    assert "timestamp" in record
