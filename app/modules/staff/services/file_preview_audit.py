"""Operational diagnostics for Staff preview failures."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, datetime
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from traceback import walk_tb
from typing import TYPE_CHECKING, TypeVar

from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.exceptions import AppException

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


T = TypeVar("T")
logger = logging.getLogger(__name__)
configuration_lock = Lock()


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        def opener(path, flags):
            return os.open(path, flags, mode=0o600)

        return open(self.baseFilename, self.mode, encoding=self.encoding, opener=opener)

    def handleError(self, record):  # noqa: N802
        # Default logging error output can include the record and a filesystem path.
        logger.warning("Không thể ghi nhật ký Staff Preview vào tệp.")


@lru_cache(maxsize=1)
def audit_destination(directory: str) -> logging.Logger:
    path = Path(directory)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Separate files keep rotation safe when multiple Uvicorn workers are running.
    name = f"staff-file-preview.{os.getpid()}"
    sink = logging.getLogger(f"{__name__}.file.{name}")
    sink.setLevel(logging.INFO)
    sink.propagate = False
    if not sink.handlers:
        sink.addHandler(
            PrivateRotatingFileHandler(
                path / f"{name}.jsonl", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        )
    return sink


def write_failure(operation, domain, job_id, actor_id, request_id, exc):
    frames = [
        {
            "module": frame.f_globals.get("__name__"),
            "function": frame.f_code.co_name,
            "line": line,
        }
        for frame, line in walk_tb(exc.__traceback__)
        if str(frame.f_globals.get("__name__", "")).startswith("app.")
    ][-8:]
    cause = exc.__cause__
    root_frames = (
        [
            {
                "module": frame.f_globals.get("__name__"),
                "function": frame.f_code.co_name,
                "line": line,
            }
            for frame, line in walk_tb(cause.__traceback__)
            if str(frame.f_globals.get("__name__", "")).startswith("app.")
        ][-5:]
        if cause is not None
        else []
    )
    event = {
        "timestamp": datetime.now(UTC).isoformat(),
        "operation": operation,
        "domain": domain,
        "job_id": job_id,
        "actor_id": int(actor_id)
        if str(actor_id).isascii() and str(actor_id).isdigit() and len(str(actor_id)) <= 19
        else None,
        "request_id": request_id
        if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", request_id)
        else None,
        "status": exc.status_code if isinstance(exc, AppException) else 500,
        "code": exc.code if isinstance(exc, AppException) else "INTERNAL_SERVER_ERROR",
        "exception": type(exc).__name__,
        "cause": type(cause).__name__ if cause is not None else None,
        "frames": frames,
        "cause_frames": root_frames,
    }
    data = json.dumps(event, ensure_ascii=False)
    # Preserve Docker's existing log collection and give local operators a bounded file.
    try:
        with configuration_lock:
            destination = audit_destination(settings.staff_preview_audit_dir)
        destination.info(data)
    except OSError:
        logger.warning("Không thể mở thư mục nhật ký Staff Preview.")
    logger.warning("%s", data)


async def audit_preview(
    operation: str,
    domain: str,
    job_id: int,
    actor_id: str,
    request_id: str | None,
    work: Callable[[], Awaitable[T]],
) -> T:
    try:
        return await work()
    except Exception as exc:
        await run_in_threadpool(write_failure, operation, domain, job_id, actor_id, request_id, exc)
        raise
