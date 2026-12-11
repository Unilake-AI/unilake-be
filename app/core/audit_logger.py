"""Ghi nhật ký kiểm toán (Audit Log) cho toàn bộ API của hệ thống vào thư mục `audit/`.

- Mỗi request được ghi thành 1 dòng JSON (JSONL) trong `audit/api_audit_YYYY-MM-DD.jsonl`.
- Tuyệt đối không ghi mật khẩu, JWT token, Authorization header hay dữ liệu PII nhạy cảm.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

AUDIT_DIR = Path(os.getenv("API_AUDIT_DIR", "audit"))


def write_api_audit_entry(entry: dict[str, Any]) -> None:
    """Ghi 1 bản ghi audit dạng JSONL vào thư mục `audit/` (an toàn, không làm sập API nếu lỗi I/O)."""
    try:
        AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        date_str = datetime.now(UTC).strftime("%Y-%m-%d")
        log_file = AUDIT_DIR / f"api_audit_{date_str}.jsonl"
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            **entry,
        }
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        # Không để lỗi ghi file log làm gián đoạn phản hồi API cho người dùng
        pass
