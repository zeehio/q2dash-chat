"""Workspace storage interfaces and adapters.

The production adapter stores dashboard metadata, ownership, working QMD and
chat history in two Unity Catalog tables, and immutable QMD versions in a
Unity Catalog volume. A memory/local adapter supports development and tests.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from .config import Config
from .identity import AuthError
from .models import ChatMessage, Dashboard, utc_now

_VERSION = re.compile(r"^[A-Za-z0-9._-]+$")
_SLUG_BAD = re.compile(r"[^a-z0-9]+")


class StoreError(RuntimeError):
    pass


class PermissionError_(StoreError):
    pass


def slugify(name: str) -> str:
    slug = _SLUG_BAD.sub("-", name.strip().lower()).strip("-")
    return slug or "dashboard"


def new_id() -> str:
    return uuid.uuid4().hex


def dashboards_ddl(config: Config) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {config.dashboards_full_table} (
  id STRING NOT NULL,
  name STRING NOT NULL,
  slug STRING NOT NULL,
  owner STRING NOT NULL,
  editors ARRAY<STRING> NOT NULL,
  volume_path STRING NOT NULL,
  current_version STRING,
  working_qmd STRING NOT NULL,
  pinned_tables ARRAY<STRING> NOT NULL,
  connect_content_guid STRING,
  connect_content_url STRING,
  publish_status STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
) USING DELTA"""


def chat_messages_ddl(config: Config) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {config.chat_full_table} (
  id STRING NOT NULL,
  dashboard_id STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  user STRING NOT NULL,
  role STRING NOT NULL,
  content STRING NOT NULL,
  tool_name STRING,
  tool_args STRING,
  tool_result STRING,
  request_id STRING
) USING DELTA"""


def render_setup_sql(
    catalog: str,
    schema: str,
    volume: str,
    dashboards_table: str = "dashboards",
    chat_messages_table: str = "chat_messages",
) -> str:
    """Render workspace DDL for the explicitly configured Unity Catalog names."""
    import re

    pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for label, value in [
        ("catalog", catalog), ("schema", schema), ("volume", volume),
        ("dashboards table", dashboards_table), ("chat messages table", chat_messages_table),
    ]:
        if not pattern.match(value):
            raise StoreError(f"{label} must be a valid SQL identifier, got {value!r}")
    return f"""-- q2dash-chat workspace setup
-- Catalog: {catalog}; Schema: {schema}; Volume: {volume}
CREATE SCHEMA IF NOT EXISTS `{catalog}`.`{schema}`;

CREATE VOLUME IF NOT EXISTS `{catalog}`.`{schema}`.`{volume}`;

CREATE TABLE IF NOT EXISTS `{catalog}`.`{schema}`.`{dashboards_table}` (
  id STRING NOT NULL,
  name STRING NOT NULL,
  slug STRING NOT NULL,
  owner STRING NOT NULL,
  editors ARRAY<STRING> NOT NULL,
  volume_path STRING NOT NULL,
  current_version STRING,
  working_qmd STRING NOT NULL,
  pinned_tables ARRAY<STRING> NOT NULL,
  connect_content_guid STRING,
  connect_content_url STRING,
  publish_status STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS `{catalog}`.`{schema}`.`{chat_messages_table}` (
  id STRING NOT NULL,
  dashboard_id STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  user STRING NOT NULL,
  role STRING NOT NULL,
  content STRING NOT NULL,
  tool_name STRING,
  tool_args STRING,
  tool_result STRING,
  request_id STRING
) USING DELTA;
"""


def setup_sql(config: Config) -> str:
    return render_setup_sql(
        config.catalog,
        config.schema,
        config.volume,
        config.dashboards_table,
        config.chat_messages_table,
    )


class WorkspaceStore(Protocol):
    def ensure_ready(self) -> None: ...
    def list_dashboards(self, user: str) -> list[Dashboard]: ...
    def create_dashboard(self, owner: str, name: str, working_qmd: str) -> Dashboard: ...
    def get_dashboard(self, dashboard_id: str, user: str | None = None) -> Dashboard: ...
    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard: ...
    def delete_dashboard(self, dashboard_id: str, user: str) -> None: ...
    def append_messages(self, messages: list[ChatMessage]) -> None: ...
    def list_messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]: ...
    def clear_messages(self, dashboard_id: str, user: str) -> None: ...
    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str: ...
    def get_version(self, dashboard_id: str, version: str, user: str) -> str: ...
    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard: ...


class MemoryStore:
    """In-memory store used by tests and local sessions."""

    def __init__(self) -> None:
        self.dashboards: dict[str, Dashboard] = {}
        self.messages: dict[str, list[ChatMessage]] = {}
        self.versions: dict[tuple[str, str], str] = {}

    def ensure_ready(self) -> None:
        return None

    def list_dashboards(self, user: str) -> list[Dashboard]:
        owned = [d for d in self.dashboards.values() if d.can_view(user)]
        return sorted(owned, key=lambda d: d.updated_at, reverse=True)

    def create_dashboard(self, owner: str, name: str, working_qmd: str) -> Dashboard:
        name = name.strip()
        if not name:
            raise StoreError("dashboard name is required")
        base = slugify(name)
        existing = {d.slug for d in self.dashboards.values() if d.owner == owner}
        slug = base
        index = 2
        while slug in existing:
            slug = f"{base}-{index}"
            index += 1
        now = utc_now()
        dashboard = Dashboard(
            id=new_id(), name=name, slug=slug, owner=owner, editors=[],
            volume_path=f"/Volumes/local/q2dash/dashboards/{slug}",
            current_version=None, working_qmd=working_qmd, pinned_tables=[],
            created_at=now, updated_at=now,
        )
        self.dashboards[dashboard.id] = dashboard
        self.messages[dashboard.id] = []
        return dashboard

    def get_dashboard(self, dashboard_id: str, user: str | None = None) -> Dashboard:
        dashboard = self.dashboards.get(dashboard_id)
        if not dashboard:
            raise StoreError(f"unknown dashboard {dashboard_id!r}")
        if user is not None and not dashboard.can_view(user):
            raise PermissionError_(f"user {user!r} cannot access dashboard {dashboard_id!r}")
        return dashboard

    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard:
        stored = self.get_dashboard(dashboard.id, user)
        if not stored.can_edit(user):
            raise PermissionError_("not allowed to edit dashboard")
        dashboard.updated_at = utc_now()
        self.dashboards[dashboard.id] = dashboard
        return dashboard

    def delete_dashboard(self, dashboard_id: str, user: str) -> None:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can delete a dashboard")
        del self.dashboards[dashboard_id]
        self.messages.pop(dashboard_id, None)
        for key in [k for k in self.versions if k[0] == dashboard_id]:
            del self.versions[key]

    def update_editors(self, dashboard_id: str, user: str, editors: list[str]) -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can change editors")
        clean = sorted({e.strip() for e in editors if e and e.strip() and e.strip() != dashboard.owner})
        dashboard.editors = clean
        dashboard.updated_at = utc_now()
        self.dashboards[dashboard_id] = dashboard
        return dashboard

    def append_messages(self, messages: list[ChatMessage]) -> None:
        if not messages:
            return
        dashboard_id = messages[0].dashboard_id
        self.get_dashboard(dashboard_id)
        self.messages.setdefault(dashboard_id, []).extend(messages)

    def list_messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]:
        self.get_dashboard(dashboard_id, user)
        rows = list(self.messages.get(dashboard_id, []))
        rows.sort(key=lambda m: (m.created_at, m.id))
        if limit is not None and limit >= 0:
            rows = rows[-limit:]
        return rows

    def clear_messages(self, dashboard_id: str, user: str) -> None:
        self.get_dashboard(dashboard_id, user)
        self.messages[dashboard_id] = []

    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to save")
        version = f"{utc_now().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:6]}"
        self.versions[(dashboard_id, version)] = qmd
        dashboard.current_version = version
        dashboard.working_qmd = qmd
        dashboard.updated_at = utc_now()
        return version

    def get_version(self, dashboard_id: str, version: str, user: str) -> str:
        self.get_dashboard(dashboard_id, user)
        try:
            return self.versions[(dashboard_id, version)]
        except KeyError as exc:
            raise StoreError(f"unknown version {version!r}") from exc

    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to publish")
        dashboard.connect_content_guid = guid
        dashboard.connect_content_url = url
        dashboard.publish_status = status
        dashboard.updated_at = utc_now()
        return dashboard


class LocalStore(MemoryStore):
    """A small file-backed store for local development.

    State is saved as JSON under the configured root; version QMD files live
    under `versions/<dashboard-id>/<version>.qmd`.
    """

    def __init__(self, root: str | Path) -> None:
        super().__init__()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._state_file = self.root / "state.json"
        self._load()

    def _load(self) -> None:
        if not self._state_file.is_file():
            return
        raw = json.loads(self._state_file.read_text(encoding="utf-8"))
        self.dashboards = {key: Dashboard(**value) for key, value in raw.get("dashboards", {}).items()}
        self.messages = {
            key: [ChatMessage(**m) for m in values]
            for key, values in raw.get("messages", {}).items()
        }
        for key, messages in self.messages.items():
            for index, message in enumerate(messages):
                if message.id:
                    continue
                message.id = f"{key}-{index}"
        self.versions = {}
        for path in (self.root / "versions").glob("*/*.qmd"):
            self.versions[(path.parent.name, path.stem)] = path.read_text(encoding="utf-8")

    def _persist(self) -> None:
        state = {
            "dashboards": {key: asdict(value) for key, value in self.dashboards.items()},
            "messages": {
                key: [asdict(message) for message in values]
                for key, values in self.messages.items()
            },
        }
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self._state_file)

    def create_dashboard(self, owner: str, name: str, working_qmd: str) -> Dashboard:
        dashboard = super().create_dashboard(owner, name, working_qmd)
        self._persist()
        return dashboard

    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard:
        result = super().update_dashboard(dashboard, user)
        self._persist()
        return result

    def delete_dashboard(self, dashboard_id: str, user: str) -> None:
        super().delete_dashboard(dashboard_id, user)
        self._persist()

    def update_editors(self, dashboard_id: str, user: str, editors: list[str]) -> Dashboard:
        result = super().update_editors(dashboard_id, user, editors)
        self._persist()
        return result

    def append_messages(self, messages: list[ChatMessage]) -> None:
        super().append_messages(messages)
        self._persist()

    def clear_messages(self, dashboard_id: str, user: str) -> None:
        super().clear_messages(dashboard_id, user)
        self._persist()

    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str:
        version = super().save_version(dashboard_id, user, qmd)
        directory = self.root / "versions" / dashboard_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{version}.qmd").write_text(qmd, encoding="utf-8")
        self._persist()
        return version

    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard:
        result = super().set_publish(dashboard_id, user, guid, url, status)
        self._persist()
        return result


# ---------------------------------------------------------------------------
# Databricks adapter
# ---------------------------------------------------------------------------

class SqlClient(Protocol):
    def query(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...
    def execute(self, sql: str, params: dict[str, Any] | None = None) -> None: ...


class VolumeClient(Protocol):
    def write_text(self, path: str, text: str, overwrite: bool = True) -> None: ...
    def read_text(self, path: str) -> str: ...
    def exists(self, path: str) -> bool: ...
    def make_directory(self, path: str) -> None: ...
    def delete(self, path: str) -> None: ...


class DatabricksStore:
    """Unity Catalog tables + volume storage using viewer-scoped credentials."""

    DASHBOARD_COLUMNS = (
        "id, name, slug, owner, editors, volume_path, current_version, working_qmd, "
        "pinned_tables, connect_content_guid, connect_content_url, publish_status, created_at, updated_at"
    )
    MESSAGE_COLUMNS = "id, dashboard_id, created_at, user, role, content, tool_name, tool_args, tool_result, request_id"

    def __init__(self, config: Config, sql: SqlClient, volumes: VolumeClient) -> None:
        self.config = config
        self.sql = sql
        self.volumes = volumes

    def ensure_ready(self) -> None:
        if not self.volumes.exists(self.config.volume_root):
            raise AuthError(
                f"Unity Catalog volume path {self.config.volume_root!r} is not accessible; "
                "check Q2DASH_CATALOG / Q2DASH_SCHEMA / Q2DASH_VOLUME and the viewer's Databricks permissions"
            )
        self.sql.execute(dashboards_ddl(self.config))
        self.sql.execute(chat_messages_ddl(self.config))

    def _row_to_dashboard(self, row: dict[str, Any]) -> Dashboard:
        def value(name: str, default: Any = None) -> Any:
            val = row.get(name, default)
            if hasattr(val, "asDict"):
                return val.asDict()
            return val
        def text(name: str, default: str = "") -> str:
            value_ = value(name, default)
            return default if value_ is None else str(value_)
        def array(name: str) -> list[str]:
            value_ = value(name, [])
            if value_ is None:
                return []
            return [str(item) for item in value_]
        def nullable(name: str) -> str | None:
            value_ = value(name)
            return None if value_ is None or str(value_) == "" else str(value_)
        return Dashboard(
            id=text("id"), name=text("name"), slug=text("slug"), owner=text("owner"),
            editors=array("editors"), volume_path=text("volume_path"),
            current_version=nullable("current_version"), working_qmd=text("working_qmd"),
            pinned_tables=array("pinned_tables"), connect_content_guid=nullable("connect_content_guid"),
            connect_content_url=nullable("connect_content_url"), publish_status=text("publish_status", "draft"),
            created_at=text("created_at"), updated_at=text("updated_at"),
        )

    def _row_to_message(self, row: dict[str, Any]) -> ChatMessage:
        def text(name: str, default: str | None = "") -> str | None:
            value_ = row.get(name, default)
            if value_ is None:
                return None
            return str(value_)
        return ChatMessage(
            id=text("id") or new_id(), dashboard_id=text("dashboard_id") or "", created_at=text("created_at") or utc_now(),
            user=text("user") or "", role=text("role") or "user", content=text("content") or "",
            tool_name=text("tool_name", None), tool_args=text("tool_args", None),
            tool_result=text("tool_result", None), request_id=text("request_id", None),
        )

    def list_dashboards(self, user: str) -> list[Dashboard]:
        rows = self.sql.query(
            f"SELECT {self.DASHBOARD_COLUMNS} FROM {self.config.dashboards_full_table} "
            "WHERE owner = :user OR array_contains(editors, :user) ORDER BY updated_at DESC",
            {"user": user},
        )
        return [self._row_to_dashboard(row) for row in rows]

    def create_dashboard(self, owner: str, name: str, working_qmd: str) -> Dashboard:
        name = name.strip()
        if not name:
            raise StoreError("dashboard name is required")
        base = slugify(name)
        existing = {
            d.slug for d in self.list_dashboards(owner) if d.owner == owner
        }
        slug = base
        index = 2
        while slug in existing:
            slug = f"{base}-{index}"
            index += 1
        dashboard_id = new_id()
        now = utc_now()
        safe_owner = re.sub(r"[^A-Za-z0-9._-]", "_", owner)
        volume_path = f"{self.config.volume_root}/dashboards/{safe_owner}/{slug}"
        self.volumes.make_directory(volume_path)
        dashboard = Dashboard(
            id=dashboard_id, name=name, slug=slug, owner=owner, editors=[], volume_path=volume_path,
            current_version=None, working_qmd=working_qmd, pinned_tables=[], created_at=now, updated_at=now,
        )
        self.sql.execute(
            f"INSERT INTO {self.config.dashboards_full_table} ({self.DASHBOARD_COLUMNS}) VALUES ("
            ":id, :name, :slug, :owner, :editors, :volume_path, :current_version, :working_qmd, "
            ":pinned_tables, :connect_content_guid, :connect_content_url, :publish_status, :created_at, :updated_at)",
            {
                "id": dashboard.id, "name": dashboard.name, "slug": dashboard.slug, "owner": owner,
                "editors": [], "volume_path": volume_path, "current_version": None, "working_qmd": working_qmd,
                "pinned_tables": [], "connect_content_guid": None, "connect_content_url": None,
                "publish_status": "draft", "created_at": now, "updated_at": now,
            },
        )
        return dashboard

    def get_dashboard(self, dashboard_id: str, user: str | None = None) -> Dashboard:
        rows = self.sql.query(
            f"SELECT {self.DASHBOARD_COLUMNS} FROM {self.config.dashboards_full_table} WHERE id = :id",
            {"id": dashboard_id},
        )
        if not rows:
            raise StoreError(f"unknown dashboard {dashboard_id!r}")
        dashboard = self._row_to_dashboard(rows[0])
        if user is not None and not dashboard.can_view(user):
            raise PermissionError_(f"user {user!r} cannot access dashboard {dashboard_id!r}")
        return dashboard

    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard:
        stored = self.get_dashboard(dashboard.id, user)
        if not stored.can_edit(user):
            raise PermissionError_("not allowed to edit dashboard")
        now = utc_now()
        self.sql.execute(
            f"UPDATE {self.config.dashboards_full_table} SET name = :name, working_qmd = :working_qmd, "
            "pinned_tables = :pinned_tables, updated_at = :updated_at WHERE id = :id",
            {"id": dashboard.id, "name": dashboard.name, "working_qmd": dashboard.working_qmd,
             "pinned_tables": dashboard.pinned_tables, "updated_at": now},
        )
        dashboard.updated_at = now
        return dashboard

    def delete_dashboard(self, dashboard_id: str, user: str) -> None:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can delete a dashboard")
        self.sql.execute(f"DELETE FROM {self.config.chat_full_table} WHERE dashboard_id = :id", {"id": dashboard_id})
        self.sql.execute(f"DELETE FROM {self.config.dashboards_full_table} WHERE id = :id", {"id": dashboard_id})
        self.volumes.delete(dashboard.volume_path)

    def update_editors(self, dashboard_id: str, user: str, editors: list[str]) -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can change editors")
        clean = sorted({e.strip() for e in editors if e and e.strip() and e.strip() != dashboard.owner})
        now = utc_now()
        self.sql.execute(
            f"UPDATE {self.config.dashboards_full_table} SET editors = :editors, updated_at = :updated_at WHERE id = :id",
            {"id": dashboard_id, "editors": clean, "updated_at": now},
        )
        dashboard.editors = clean
        dashboard.updated_at = now
        return dashboard

    def append_messages(self, messages: list[ChatMessage]) -> None:
        if not messages:
            return
        params: dict[str, Any] = {}
        values = []
        for index, message in enumerate(messages):
            names = []
            for column, value in message.to_dict().items():
                name = f"p{index}_{column}"
                params[name] = value
                names.append(f":{name}")
            values.append("(" + ", ".join(names) + ")")
        self.sql.execute(
            f"INSERT INTO {self.config.chat_full_table} ({self.MESSAGE_COLUMNS}) VALUES " + ", ".join(values),
            params,
        )

    def list_messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]:
        self.get_dashboard(dashboard_id, user)
        base = f"SELECT {self.MESSAGE_COLUMNS} FROM {self.config.chat_full_table} WHERE dashboard_id = :id"
        if limit is not None and limit >= 0:
            rows = self.sql.query(
                f"SELECT * FROM ({base} ORDER BY created_at DESC, id DESC LIMIT :limit) ORDER BY created_at ASC, id ASC",
                {"id": dashboard_id, "limit": limit},
            )
        else:
            rows = self.sql.query(base + " ORDER BY created_at ASC, id ASC", {"id": dashboard_id})
        return [self._row_to_message(row) for row in rows]

    def clear_messages(self, dashboard_id: str, user: str) -> None:
        self.get_dashboard(dashboard_id, user)
        self.sql.execute(f"DELETE FROM {self.config.chat_full_table} WHERE dashboard_id = :id", {"id": dashboard_id})

    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to save")
        version = f"{utc_now().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:6]}"
        directory = f"{dashboard.volume_path}/versions/{version}"
        self.volumes.make_directory(directory)
        self.volumes.write_text(f"{directory}/dashboard.qmd", qmd, overwrite=True)
        now = utc_now()
        self.sql.execute(
            f"UPDATE {self.config.dashboards_full_table} SET current_version = :version, working_qmd = :qmd, "
            "updated_at = :updated_at WHERE id = :id",
            {"id": dashboard_id, "version": version, "qmd": qmd, "updated_at": now},
        )
        return version

    def get_version(self, dashboard_id: str, version: str, user: str) -> str:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not _VERSION.match(version):
            raise StoreError(f"invalid version {version!r}")
        return self.volumes.read_text(f"{dashboard.volume_path}/versions/{version}/dashboard.qmd")

    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to publish")
        now = utc_now()
        self.sql.execute(
            f"UPDATE {self.config.dashboards_full_table} SET connect_content_guid = :guid, "
            "connect_content_url = :url, publish_status = :status, updated_at = :updated_at WHERE id = :id",
            {"id": dashboard_id, "guid": guid, "url": url, "status": status, "updated_at": now},
        )
        dashboard.connect_content_guid = guid
        dashboard.connect_content_url = url
        dashboard.publish_status = status
        dashboard.updated_at = now
        return dashboard
