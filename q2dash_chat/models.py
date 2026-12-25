"""Domain models for dashboards and chat messages."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Dashboard:
    id: str
    name: str
    slug: str
    owner: str
    editors: list[str] = field(default_factory=list)
    files_path: str = ""
    current_version: str | None = None
    working_qmd: str = ""
    pinned_tables: list[str] = field(default_factory=list)
    data_source: str = ""
    connect_content_guid: str | None = None
    connect_content_url: str | None = None
    publish_status: str = "draft"
    created_at: str = ""
    updated_at: str = ""

    def can_view(self, user: str) -> bool:
        return user == self.owner or user in self.editors

    def can_edit(self, user: str) -> bool:
        return self.can_view(user)

    def is_owner(self, user: str) -> bool:
        return user == self.owner


@dataclass
class ChatMessage:
    id: str
    dashboard_id: str
    created_at: str
    user: str
    role: str
    content: str = ""
    tool_name: str | None = None
    tool_args: str | None = None
    tool_result: str | None = None
    request_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "dashboard_id": self.dashboard_id,
            "created_at": self.created_at,
            "user": self.user,
            "role": self.role,
            "content": self.content,
            "tool_name": self.tool_name,
            "tool_args": self.tool_args,
            "tool_result": self.tool_result,
            "request_id": self.request_id,
        }


@dataclass
class DashboardAsset:
    id: str
    dashboard_id: str
    relative_path: str
    original_name: str
    content_type: str
    size_bytes: int
    sha256: str
    created_by: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "dashboard_id": self.dashboard_id,
            "relative_path": self.relative_path,
            "original_name": self.original_name,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "created_by": self.created_by,
            "created_at": self.created_at,
        }
