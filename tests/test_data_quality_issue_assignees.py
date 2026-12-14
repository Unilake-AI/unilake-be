from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import AppException, app_exception_handler
from app.dependencies import get_db
from app.modules.pipeline.routers.data_quality_issues import _actor, router
from app.modules.staff.services import quality_issues as api


@pytest.mark.parametrize(
    ("assignee_id", "actor"),
    [
        (None, api.IssueActor(42, False, frozenset({7}), frozenset({"hr"}))),
        (41, api.IssueActor(42, False, frozenset({7}), frozenset({"hr"}))),
        (41, api.IssueActor(42, True, frozenset({7}), frozenset({"hr"}))),
        (42, api.IssueActor(42, False, frozenset({8}), frozenset({"hr"}))),
    ],
)
def test_resolution_requires_current_assignee_with_active_department_scope(
    monkeypatch, assignee_id, actor
):
    load = AsyncMock(
        return_value={
            "assignee_user_id": assignee_id,
            "department_id": 7,
            "domain": "hr",
            "status": "ASSIGNED",
        }
    )
    execute = AsyncMock()
    monkeypatch.setattr(api, "_issue", load)
    monkeypatch.setattr(api.quality_issue_repo, "update_issue", execute)
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router)
    app.dependency_overrides[_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: None

    with TestClient(app) as client:
        response = client.post(
            f"/data-quality-issues/{uuid4()}/resolution",
            json={"ingestion_job_id": 1, "note": "Đã sửa"},
        )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert load.call_args.kwargs["lock"] is True
    execute.assert_not_called()


def test_verification_rejects_remaining_errors_after_partial_publication(monkeypatch):
    record_id = uuid4()
    monkeypatch.setattr(
        api,
        "_issue",
        AsyncMock(
            return_value={
                "status": "PENDING_VERIFICATION",
                "dataset_id": 12,
                "resolution_job_id": 9,
            }
        ),
    )
    monkeypatch.setattr(
        api.quality_issue_repo,
        "verification_run",
        AsyncMock(
            return_value={
                "cleaning_status": "COMPLETED",
                "publication_status": "PUBLISHED_WITH_QUARANTINE",
                "entity": "course",
                "finished_at": datetime.now(UTC),
            }
        ),
    )
    monkeypatch.setattr(api, "_resolution_target", AsyncMock(return_value={"entity": "course"}))
    monkeypatch.setattr(api, "_linked_ids", AsyncMock(return_value=[record_id]))
    monkeypatch.setattr(
        api,
        "compare_issue",
        AsyncMock(return_value=SimpleNamespace(summary=SimpleNamespace(total=1, resolved=0))),
    )
    transition = AsyncMock()
    monkeypatch.setattr(api, "_transition", transition)
    app = FastAPI()
    app.add_exception_handler(AppException, app_exception_handler)
    app.include_router(router)
    app.dependency_overrides[_actor] = lambda: api.IssueActor(1, True, frozenset(), frozenset())
    app.dependency_overrides[get_db] = lambda: None
    with TestClient(app) as client:
        response = client.post(
            f"/data-quality-issues/{uuid4()}/verification",
            json={
                "cleaning_run_id": str(uuid4()),
                "verified": True,
                "note": "Kiểm tra QA",
                "confirmed_record_ids": [str(record_id)],
            },
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERIFICATION_RECORDS_UNRESOLVED"
    transition.assert_not_called()
