"""Thông báo lấy từ lịch sử yêu cầu xử lý lỗi, không chứa dữ liệu gốc."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class NotificationRead(BaseModel):
    event_id: int
    issue_id: UUID | None
    value_mapping_request_id: int | None = None
    href: str | None = None
    title: str
    domain: str
    department_name: str
    event_type: str
    to_status: str
    actor_id: int
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationRead]
    total: int
    unread_count: int
    limit: int
    offset: int


class MarkNotificationsRead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[int] = Field(default_factory=list, max_length=100)
    value_mapping_request_ids: list[int] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def require_ids(self) -> MarkNotificationsRead:
        if not 1 <= len(self.event_ids) + len(self.value_mapping_request_ids) <= 100:
            raise ValueError("Cần từ 1 đến 100 mã thông báo")
        return self
