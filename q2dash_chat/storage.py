"""Workspace storage: SQL database + folder, Databricks UC + volume, and test helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine, delete, insert, select, update

from .config import Config
from .identity import AuthError
from .models import ChatMessage, Dashboard, DashboardAsset, utc_now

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


def _check_asset_path(relative_path: str) -> str:
    path = Path(relative_path)
    if path.is_absolute() or ".." in path.parts or not relative_path.startswith("assets/"):
        raise StoreError(f"invalid asset path {relative_path!r}")
    return relative_path


def dashboards_ddl(config: Config) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {config.dashboards_full_table} (
  id STRING NOT NULL,
  name STRING NOT NULL,
  slug STRING NOT NULL,
  owner STRING NOT NULL,
  editors ARRAY<STRING> NOT NULL,
  files_path STRING NOT NULL,
  current_version STRING,
  working_qmd STRING NOT NULL,
  pinned_tables ARRAY<STRING> NOT NULL,
  data_source STRING NOT NULL,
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


def dashboard_assets_ddl(config: Config) -> str:
    return f"""CREATE TABLE IF NOT EXISTS {config.assets_full_table} (
  id STRING NOT NULL,
  dashboard_id STRING NOT NULL,
  relative_path STRING NOT NULL,
  original_name STRING NOT NULL,
  content_type STRING NOT NULL,
  size_bytes BIGINT NOT NULL,
  sha256 STRING NOT NULL,
  created_by STRING NOT NULL,
  created_at TIMESTAMP NOT NULL
) USING DELTA"""


def render_setup_sql(
    catalog: str,
    schema: str,
    volume: str,
    dashboards_table: str = "dashboards",
    chat_messages_table: str = "chat_messages",
    dashboard_assets_table: str = "dashboard_assets",
) -> str:
    """Render Databricks workspace DDL for explicit Unity Catalog names."""
    pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for label, value in [
        ("catalog", catalog), ("schema", schema), ("volume", volume),
        ("dashboards table", dashboards_table),
        ("chat messages table", chat_messages_table),
        ("dashboard assets table", dashboard_assets_table),
    ]:
        if not pattern.match(value):
            raise StoreError(f"{label} must be a valid SQL identifier, got {value!r}")
    return f"""-- q2dash-chat Databricks workspace setup
-- Catalog: {catalog}; Schema: {schema}; Volume: {volume}
CREATE SCHEMA IF NOT EXISTS `{catalog}`.`{schema}`;

CREATE VOLUME IF NOT EXISTS `{catalog}`.`{schema}`.`{volume}`;

CREATE TABLE IF NOT EXISTS `{catalog}`.`{schema}`.`{dashboards_table}` (
  id STRING NOT NULL,
  name STRING NOT NULL,
  slug STRING NOT NULL,
  owner STRING NOT NULL,
  editors ARRAY<STRING> NOT NULL,
  files_path STRING NOT NULL,
  current_version STRING,
  working_qmd STRING NOT NULL,
  pinned_tables ARRAY<STRING> NOT NULL,
  data_source STRING NOT NULL,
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

CREATE TABLE IF NOT EXISTS `{catalog}`.`{schema}`.`{dashboard_assets_table}` (
  id STRING NOT NULL,
  dashboard_id STRING NOT NULL,
  relative_path STRING NOT NULL,
  original_name STRING NOT NULL,
  content_type STRING NOT NULL,
  size_bytes BIGINT NOT NULL,
  sha256 STRING NOT NULL,
  created_by STRING NOT NULL,
  created_at TIMESTAMP NOT NULL
) USING DELTA;
"""


def setup_sql(config: Config) -> str:
    return render_setup_sql(
        config.catalog or "", config.schema or "", config.volume or "",
        config.dashboards_table, config.chat_messages_table,
        config.dashboard_assets_table,
    )


class WorkspaceStore(Protocol):
    def ensure_ready(self) -> None: ...
    def list_dashboards(self, user: str) -> list[Dashboard]: ...
    def create_dashboard(self, owner: str, name: str, working_qmd: str, data_source: str) -> Dashboard: ...
    def get_dashboard(self, dashboard_id: str, user: str | None = None) -> Dashboard: ...
    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard: ...
    def delete_dashboard(self, dashboard_id: str, user: str) -> None: ...
    def append_messages(self, messages: list[ChatMessage]) -> None: ...
    def list_messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]: ...
    def clear_messages(self, dashboard_id: str, user: str) -> None: ...
    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str: ...
    def get_version(self, dashboard_id: str, version: str, user: str) -> str: ...
    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard: ...
    def list_assets(self, dashboard_id: str, user: str | None = None) -> list[DashboardAsset]: ...
    def add_asset(self, asset: DashboardAsset) -> DashboardAsset: ...
    def find_asset_by_hash(self, dashboard_id: str, sha256: str) -> DashboardAsset | None: ...
    def delete_asset(self, dashboard_id: str, asset_id: str) -> None: ...
    def write_asset_file(self, dashboard: Dashboard, relative_path: str, data: bytes) -> None: ...
    def read_asset_file(self, dashboard: Dashboard, relative_path: str) -> bytes: ...
    def delete_asset_file(self, dashboard: Dashboard, relative_path: str) -> None: ...


class MemoryStore:
    """In-memory store used by tests (and as base for LocalStore)."""

    def __init__(self) -> None:
        self.dashboards: dict[str, Dashboard] = {}
        self.messages: dict[str, list[ChatMessage]] = {}
        self.versions: dict[tuple[str, str], str] = {}
        self.assets: dict[str, list[DashboardAsset]] = {}
        self.asset_files: dict[tuple[str, str], bytes] = {}

    def ensure_ready(self) -> None:
        return None

    def list_dashboards(self, user: str) -> list[Dashboard]:
        owned = [d for d in self.dashboards.values() if d.can_view(user)]
        return sorted(owned, key=lambda d: d.updated_at, reverse=True)

    def create_dashboard(self, owner: str, name: str, working_qmd: str, data_source: str) -> Dashboard:
        name = name.strip()
        if not name:
            raise StoreError("dashboard name is required")
        if not data_source:
            raise StoreError("data_source is required")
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
            files_path=f"/Volumes/local/q2dash/dashboards/{slug}",
            current_version=None, working_qmd=working_qmd, pinned_tables=[],
            data_source=data_source, created_at=now, updated_at=now,
        )
        self.dashboards[dashboard.id] = dashboard
        self.messages[dashboard.id] = []
        self.assets[dashboard.id] = []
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
        self.assets.pop(dashboard_id, None)
        for key in [k for k in self.versions if k[0] == dashboard_id]:
            del self.versions[key]
        for key in [k for k in self.asset_files if k[0] == dashboard_id]:
            del self.asset_files[key]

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
        if not _VERSION.match(version):
            raise StoreError(f"invalid version {version!r}")
        try:
            return self.versions[(dashboard_id, version)]
        except KeyError as exc:
            raise StoreError(f"unknown version {version!r}") from exc

    def list_assets(self, dashboard_id: str, user: str | None = None) -> list[DashboardAsset]:
        self.get_dashboard(dashboard_id, user)
        return sorted(self.assets.get(dashboard_id, []), key=lambda asset: (asset.created_at, asset.id))

    def add_asset(self, asset: DashboardAsset) -> DashboardAsset:
        self.assets.setdefault(asset.dashboard_id, []).append(asset)
        return asset

    def find_asset_by_hash(self, dashboard_id: str, sha256: str) -> DashboardAsset | None:
        for asset in self.assets.get(dashboard_id, []):
            if asset.sha256 == sha256:
                return asset
        return None

    def delete_asset(self, dashboard_id: str, asset_id: str) -> None:
        self.assets[dashboard_id] = [
            asset for asset in self.assets.get(dashboard_id, []) if asset.id != asset_id
        ]

    def write_asset_file(self, dashboard: Dashboard, relative_path: str, data: bytes) -> None:
        _check_asset_path(relative_path)
        self.asset_files[(dashboard.id, relative_path)] = bytes(data)

    def read_asset_file(self, dashboard: Dashboard, relative_path: str) -> bytes:
        _check_asset_path(relative_path)
        return self.asset_files[(dashboard.id, relative_path)]

    def delete_asset_file(self, dashboard: Dashboard, relative_path: str) -> None:
        _check_asset_path(relative_path)
        self.asset_files.pop((dashboard.id, relative_path), None)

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
    """File-backed JSON store kept as a test/development helper only."""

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
                if not message.id:
                    message.id = f"{key}-{index}"
        self.versions = {}
        for path in (self.root / "versions").glob("*/*.qmd"):
            self.versions[(path.parent.name, path.stem)] = path.read_text(encoding="utf-8")
        self.assets = {
            key: [DashboardAsset(**asset) for asset in values]
            for key, values in raw.get("assets", {}).items()
        }

    def _persist(self) -> None:
        state = {
            "dashboards": {key: asdict(value) for key, value in self.dashboards.items()},
            "messages": {
                key: [asdict(message) for message in values]
                for key, values in self.messages.items()
            },
            "assets": {
                key: [asdict(asset) for asset in values]
                for key, values in self.assets.items()
            },
        }
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self._state_file)

    def create_dashboard(self, owner: str, name: str, working_qmd: str, data_source: str) -> Dashboard:
        dashboard = super().create_dashboard(owner, name, working_qmd, data_source)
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

    def add_asset(self, asset: DashboardAsset) -> DashboardAsset:
        result = super().add_asset(asset)
        self._persist()
        return result

    def _asset_file_path(self, dashboard_id: str, relative_path: str) -> Path:
        _check_asset_path(relative_path)
        return self.root / "asset-files" / dashboard_id / relative_path

    def write_asset_file(self, dashboard: Dashboard, relative_path: str, data: bytes) -> None:
        path = self._asset_file_path(dashboard.id, relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read_asset_file(self, dashboard: Dashboard, relative_path: str) -> bytes:
        return self._asset_file_path(dashboard.id, relative_path).read_bytes()

    def delete_asset_file(self, dashboard: Dashboard, relative_path: str) -> None:
        try:
            self._asset_file_path(dashboard.id, relative_path).unlink()
        except FileNotFoundError:
            pass

    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard:
        result = super().set_publish(dashboard_id, user, guid, url, status)
        self._persist()
        return result


class DatabricksStore:
    """Unity Catalog tables + volume storage using viewer-scoped credentials."""

    DASHBOARD_COLUMNS = (
        "id, name, slug, owner, editors, files_path, current_version, working_qmd, "
        "pinned_tables, data_source, connect_content_guid, connect_content_url, publish_status, created_at, updated_at"
    )
    MESSAGE_COLUMNS = "id, dashboard_id, created_at, user, role, content, tool_name, tool_args, tool_result, request_id"
    ASSET_COLUMNS = "id, dashboard_id, relative_path, original_name, content_type, size_bytes, sha256, created_by, created_at"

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
        self.sql.execute(dashboard_assets_ddl(self.config))

    def _row_to_dashboard(self, row: dict[str, Any]) -> Dashboard:
        def value(name: str, default: Any = None) -> Any:
            val = row.get(name, default)
            return val.asDict() if hasattr(val, "asDict") else val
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
            editors=array("editors"), files_path=text("files_path"),
            current_version=nullable("current_version"), working_qmd=text("working_qmd"),
            pinned_tables=array("pinned_tables"), data_source=text("data_source"),
            connect_content_guid=nullable("connect_content_guid"),
            connect_content_url=nullable("connect_content_url"), publish_status=text("publish_status", "draft"),
            created_at=text("created_at"), updated_at=text("updated_at"),
        )

    def _row_to_message(self, row: dict[str, Any]) -> ChatMessage:
        def text(name: str, default: str | None = "") -> str | None:
            value_ = row.get(name, default)
            return None if value_ is None else str(value_)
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

    def create_dashboard(self, owner: str, name: str, working_qmd: str, data_source: str) -> Dashboard:
        name = name.strip()
        if not name:
            raise StoreError("dashboard name is required")
        if not data_source:
            raise StoreError("data_source is required")
        base = slugify(name)
        existing = {d.slug for d in self.list_dashboards(owner) if d.owner == owner}
        slug = base
        index = 2
        while slug in existing:
            slug = f"{base}-{index}"
            index += 1
        dashboard_id = new_id()
        now = utc_now()
        safe_owner = re.sub(r"[^A-Za-z0-9._-]", "_", owner)
        files_path = f"{self.config.volume_root}/dashboards/{safe_owner}/{slug}"
        self.volumes.make_directory(files_path)
        dashboard = Dashboard(
            id=dashboard_id, name=name, slug=slug, owner=owner, editors=[], files_path=files_path,
            current_version=None, working_qmd=working_qmd, pinned_tables=[], data_source=data_source,
            created_at=now, updated_at=now,
        )
        self.sql.execute(
            f"INSERT INTO {self.config.dashboards_full_table} ({self.DASHBOARD_COLUMNS}) VALUES ("
            ":id, :name, :slug, :owner, :editors, :files_path, :current_version, :working_qmd, "
            ":pinned_tables, :data_source, :connect_content_guid, :connect_content_url, :publish_status, :created_at, :updated_at)",
            {
                "id": dashboard.id, "name": dashboard.name, "slug": dashboard.slug, "owner": owner,
                "editors": [], "files_path": files_path, "current_version": None, "working_qmd": working_qmd,
                "pinned_tables": [], "data_source": data_source, "connect_content_guid": None,
                "connect_content_url": None, "publish_status": "draft", "created_at": now, "updated_at": now,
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
        self.sql.execute(f"DELETE FROM {self.config.assets_full_table} WHERE dashboard_id = :id", {"id": dashboard_id})
        self.sql.execute(f"DELETE FROM {self.config.dashboards_full_table} WHERE id = :id", {"id": dashboard_id})
        self.volumes.delete(dashboard.files_path)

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
        directory = f"{dashboard.files_path}/versions/{version}"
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
        return self.volumes.read_text(f"{dashboard.files_path}/versions/{version}/dashboard.qmd")

    @staticmethod
    def _row_to_asset(row: dict[str, Any]) -> DashboardAsset:
        def text(name: str, default: str = "") -> str:
            value = row.get(name, default)
            if hasattr(value, "asDict"):
                value = value.asDict()
            return default if value is None else str(value)
        def integer(name: str) -> int:
            value = row.get(name, 0)
            return int(value) if value is not None else 0
        return DashboardAsset(
            id=text("id"),
            dashboard_id=text("dashboard_id"),
            relative_path=text("relative_path"),
            original_name=text("original_name"),
            content_type=text("content_type"),
            size_bytes=integer("size_bytes"),
            sha256=text("sha256"),
            created_by=text("created_by"),
            created_at=text("created_at"),
        )

    def list_assets(self, dashboard_id: str, user: str | None = None) -> list[DashboardAsset]:
        self.get_dashboard(dashboard_id, user)
        rows = self.sql.query(
            f"SELECT {self.ASSET_COLUMNS} FROM {self.config.assets_full_table} "
            "WHERE dashboard_id = :id ORDER BY created_at ASC, id ASC",
            {"id": dashboard_id},
        )
        return [self._row_to_asset(row) for row in rows]

    def add_asset(self, asset: DashboardAsset) -> DashboardAsset:
        self.get_dashboard(asset.dashboard_id)
        self.sql.execute(
            f"INSERT INTO {self.config.assets_full_table} ({self.ASSET_COLUMNS}) VALUES ("
            ":id, :dashboard_id, :relative_path, :original_name, :content_type, "
            ":size_bytes, :sha256, :created_by, :created_at)",
            {
                "id": asset.id,
                "dashboard_id": asset.dashboard_id,
                "relative_path": asset.relative_path,
                "original_name": asset.original_name,
                "content_type": asset.content_type,
                "size_bytes": asset.size_bytes,
                "sha256": asset.sha256,
                "created_by": asset.created_by,
                "created_at": asset.created_at,
            },
        )
        return asset

    def find_asset_by_hash(self, dashboard_id: str, sha256: str) -> DashboardAsset | None:
        rows = self.sql.query(
            f"SELECT {self.ASSET_COLUMNS} FROM {self.config.assets_full_table} "
            "WHERE dashboard_id = :dashboard AND sha256 = :sha256 LIMIT 1",
            {"dashboard": dashboard_id, "sha256": sha256},
        )
        return self._row_to_asset(rows[0]) if rows else None

    def delete_asset(self, dashboard_id: str, asset_id: str) -> None:
        self.sql.execute(
            f"DELETE FROM {self.config.assets_full_table} WHERE dashboard_id = :dashboard AND id = :id",
            {"dashboard": dashboard_id, "id": asset_id},
        )

    def write_asset_file(self, dashboard: Dashboard, relative_path: str, data: bytes) -> None:
        _check_asset_path(relative_path)
        parent = f"{dashboard.files_path}/assets"
        self.volumes.make_directory(parent)
        self.volumes.write_bytes(f"{dashboard.files_path}/{relative_path}", data, overwrite=True)

    def read_asset_file(self, dashboard: Dashboard, relative_path: str) -> bytes:
        _check_asset_path(relative_path)
        return self.volumes.read_bytes(f"{dashboard.files_path}/{relative_path}")

    def delete_asset_file(self, dashboard: Dashboard, relative_path: str) -> None:
        _check_asset_path(relative_path)
        self.volumes.delete(f"{dashboard.files_path}/{relative_path}")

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


class SqlClient(Protocol):
    def query(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]: ...
    def execute(self, sql: str, params: dict[str, Any] | None = None) -> None: ...


class VolumeClient(Protocol):
    def write_text(self, path: str, text: str, overwrite: bool = True) -> None: ...
    def read_text(self, path: str) -> str: ...
    def write_bytes(self, path: str, data: bytes, overwrite: bool = True) -> None: ...
    def read_bytes(self, path: str) -> bytes: ...
    def exists(self, path: str) -> bool: ...
    def make_directory(self, path: str) -> None: ...
    def delete(self, path: str) -> None: ...


class SqlAppStore:
    """SQLAlchemy app database + local folder for non-Databricks deployments."""

    def __init__(self, db_url: str, files_dir: str | Path, table_prefix: str = "") -> None:
        self.db_url = db_url
        self.files_dir = Path(files_dir)
        dashboards_table = f"{table_prefix}dashboards"
        chat_messages_table = f"{table_prefix}chat_messages"
        dashboard_assets_table = f"{table_prefix}dashboard_assets"
        connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
        self.engine = create_engine(db_url, future=True, connect_args=connect_args)
        self.metadata = MetaData()
        self.dashboards = Table(
            dashboards_table, self.metadata,
            Column("id", String(64), primary_key=True),
            Column("name", String(255), nullable=False),
            Column("slug", String(255), nullable=False),
            Column("owner", String(255), nullable=False),
            Column("editors", Text, nullable=False),
            Column("files_path", Text, nullable=False),
            Column("current_version", String(255), nullable=True),
            Column("working_qmd", Text, nullable=False),
            Column("pinned_tables", Text, nullable=False),
            Column("data_source", String(255), nullable=False),
            Column("connect_content_guid", String(255), nullable=True),
            Column("connect_content_url", Text, nullable=True),
            Column("publish_status", String(64), nullable=False),
            Column("created_at", String(64), nullable=False),
            Column("updated_at", String(64), nullable=False),
        )
        self.messages = Table(
            chat_messages_table, self.metadata,
            Column("id", String(64), primary_key=True),
            Column("dashboard_id", String(64), nullable=False),
            Column("created_at", String(64), nullable=False),
            Column("user", String(255), nullable=False),
            Column("role", String(32), nullable=False),
            Column("content", Text, nullable=False),
            Column("tool_name", String(255), nullable=True),
            Column("tool_args", Text, nullable=True),
            Column("tool_result", Text, nullable=True),
            Column("request_id", String(255), nullable=True),
        )
        self.assets = Table(
            dashboard_assets_table, self.metadata,
            Column("id", String(64), primary_key=True),
            Column("dashboard_id", String(64), nullable=False),
            Column("relative_path", Text, nullable=False),
            Column("original_name", Text, nullable=False),
            Column("content_type", String(128), nullable=False),
            Column("size_bytes", Integer, nullable=False),
            Column("sha256", String(64), nullable=False),
            Column("created_by", String(255), nullable=False),
            Column("created_at", String(64), nullable=False),
        )

    def ensure_ready(self) -> None:
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.metadata.create_all(self.engine)

    @staticmethod
    def _json_list(text: Any) -> list[str]:
        if not text:
            return []
        try:
            value = json.loads(text) if isinstance(text, str) else text
            return [str(item) for item in value] if isinstance(value, list) else []
        except Exception:
            return []

    def _row_to_dashboard(self, row: Any) -> Dashboard:
        data = dict(row._mapping)
        return Dashboard(
            id=str(data["id"]), name=str(data["name"]), slug=str(data["slug"]), owner=str(data["owner"]),
            editors=self._json_list(data.get("editors")), files_path=str(data.get("files_path") or ""),
            current_version=data.get("current_version"), working_qmd=str(data.get("working_qmd") or ""),
            pinned_tables=self._json_list(data.get("pinned_tables")), data_source=str(data.get("data_source") or ""),
            connect_content_guid=data.get("connect_content_guid"),
            connect_content_url=data.get("connect_content_url"),
            publish_status=str(data.get("publish_status") or "draft"),
            created_at=str(data.get("created_at") or ""), updated_at=str(data.get("updated_at") or ""),
        )

    def _row_to_message(self, row: Any) -> ChatMessage:
        data = dict(row._mapping)
        return ChatMessage(
            id=str(data["id"]), dashboard_id=str(data["dashboard_id"]), created_at=str(data["created_at"]),
            user=str(data["user"]), role=str(data["role"]), content=str(data.get("content") or ""),
            tool_name=data.get("tool_name"), tool_args=data.get("tool_args"),
            tool_result=data.get("tool_result"), request_id=data.get("request_id"),
        )

    def list_dashboards(self, user: str) -> list[Dashboard]:
        with self.engine.connect() as conn:
            rows = [self._row_to_dashboard(r) for r in conn.execute(select(self.dashboards)).all()]
        visible = [d for d in rows if d.can_view(user)]
        return sorted(visible, key=lambda d: d.updated_at, reverse=True)

    def create_dashboard(self, owner: str, name: str, working_qmd: str, data_source: str) -> Dashboard:
        name = name.strip()
        if not name:
            raise StoreError("dashboard name is required")
        if not data_source:
            raise StoreError("data_source is required")
        base = slugify(name)
        existing = {d.slug for d in self.list_dashboards(owner) if d.owner == owner}
        slug, index = base, 2
        while slug in existing:
            slug = f"{base}-{index}"
            index += 1
        dashboard_id, now = new_id(), utc_now()
        safe_owner = re.sub(r"[^A-Za-z0-9._-]", "_", owner)
        files_path = self.files_dir / "dashboards" / safe_owner / slug
        files_path.mkdir(parents=True, exist_ok=True)
        dashboard = Dashboard(
            id=dashboard_id, name=name, slug=slug, owner=owner, editors=[], files_path=str(files_path),
            current_version=None, working_qmd=working_qmd, pinned_tables=[], data_source=data_source,
            created_at=now, updated_at=now,
        )
        with self.engine.begin() as conn:
            conn.execute(insert(self.dashboards).values(
                id=dashboard.id, name=dashboard.name, slug=dashboard.slug, owner=owner, editors="[]",
                files_path=str(files_path), current_version=None, working_qmd=working_qmd, pinned_tables="[]",
                data_source=data_source, connect_content_guid=None, connect_content_url=None,
                publish_status="draft", created_at=now, updated_at=now,
            ))
        return dashboard

    def get_dashboard(self, dashboard_id: str, user: str | None = None) -> Dashboard:
        with self.engine.connect() as conn:
            row = conn.execute(select(self.dashboards).where(self.dashboards.c.id == dashboard_id)).first()
        if row is None:
            raise StoreError(f"unknown dashboard {dashboard_id!r}")
        dashboard = self._row_to_dashboard(row)
        if user is not None and not dashboard.can_view(user):
            raise PermissionError_(f"user {user!r} cannot access dashboard {dashboard_id!r}")
        return dashboard

    def update_dashboard(self, dashboard: Dashboard, user: str) -> Dashboard:
        stored = self.get_dashboard(dashboard.id, user)
        if not stored.can_edit(user):
            raise PermissionError_("not allowed to edit dashboard")
        now = utc_now()
        with self.engine.begin() as conn:
            conn.execute(update(self.dashboards).where(self.dashboards.c.id == dashboard.id).values(
                name=dashboard.name, working_qmd=dashboard.working_qmd,
                pinned_tables=json.dumps(list(dashboard.pinned_tables)), updated_at=now,
            ))
        dashboard.updated_at = now
        return dashboard

    def delete_dashboard(self, dashboard_id: str, user: str) -> None:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can delete a dashboard")
        with self.engine.begin() as conn:
            conn.execute(delete(self.messages).where(self.messages.c.dashboard_id == dashboard_id))
            conn.execute(delete(self.assets).where(self.assets.c.dashboard_id == dashboard_id))
            conn.execute(delete(self.dashboards).where(self.dashboards.c.id == dashboard_id))
        shutil.rmtree(dashboard.files_path, ignore_errors=True)

    def update_editors(self, dashboard_id: str, user: str, editors: list[str]) -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.is_owner(user):
            raise PermissionError_("only the owner can change editors")
        clean = sorted({e.strip() for e in editors if e and e.strip() and e.strip() != dashboard.owner})
        now = utc_now()
        with self.engine.begin() as conn:
            conn.execute(update(self.dashboards).where(self.dashboards.c.id == dashboard_id).values(
                editors=json.dumps(clean), updated_at=now,
            ))
        dashboard.editors, dashboard.updated_at = clean, now
        return dashboard

    def append_messages(self, messages: list[ChatMessage]) -> None:
        if not messages:
            return
        self.get_dashboard(messages[0].dashboard_id)
        with self.engine.begin() as conn:
            conn.execute(insert(self.messages), [m.to_dict() for m in messages])

    def list_messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]:
        self.get_dashboard(dashboard_id, user)
        with self.engine.connect() as conn:
            rows = conn.execute(select(self.messages).where(self.messages.c.dashboard_id == dashboard_id)).all()
        messages = sorted((self._row_to_message(r) for r in rows), key=lambda m: (m.created_at, m.id))
        if limit is not None and limit >= 0:
            messages = messages[-limit:]
        return messages

    def clear_messages(self, dashboard_id: str, user: str) -> None:
        self.get_dashboard(dashboard_id, user)
        with self.engine.begin() as conn:
            conn.execute(delete(self.messages).where(self.messages.c.dashboard_id == dashboard_id))

    def save_version(self, dashboard_id: str, user: str, qmd: str) -> str:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to save")
        version = f"{utc_now().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:6]}"
        directory = Path(dashboard.files_path) / "versions" / version
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "dashboard.qmd").write_text(qmd, encoding="utf-8")
        now = utc_now()
        with self.engine.begin() as conn:
            conn.execute(update(self.dashboards).where(self.dashboards.c.id == dashboard_id).values(
                current_version=version, working_qmd=qmd, updated_at=now,
            ))
        dashboard.current_version, dashboard.working_qmd, dashboard.updated_at = version, qmd, now
        return version

    def get_version(self, dashboard_id: str, version: str, user: str) -> str:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not _VERSION.match(version):
            raise StoreError(f"invalid version {version!r}")
        path = Path(dashboard.files_path) / "versions" / version / "dashboard.qmd"
        if not path.is_file():
            raise StoreError(f"unknown version {version!r}")
        return path.read_text(encoding="utf-8")

    @staticmethod
    def _row_to_asset(row: Any) -> DashboardAsset:
        data = dict(row._mapping)
        return DashboardAsset(
            id=str(data["id"]),
            dashboard_id=str(data["dashboard_id"]),
            relative_path=str(data["relative_path"]),
            original_name=str(data["original_name"]),
            content_type=str(data["content_type"]),
            size_bytes=int(data["size_bytes"]),
            sha256=str(data["sha256"]),
            created_by=str(data["created_by"]),
            created_at=str(data["created_at"]),
        )

    def list_assets(self, dashboard_id: str, user: str | None = None) -> list[DashboardAsset]:
        self.get_dashboard(dashboard_id, user)
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(self.assets).where(self.assets.c.dashboard_id == dashboard_id)
            ).all()
        return sorted((self._row_to_asset(r) for r in rows), key=lambda a: (a.created_at, a.id))

    def add_asset(self, asset: DashboardAsset) -> DashboardAsset:
        self.get_dashboard(asset.dashboard_id)
        with self.engine.begin() as conn:
            conn.execute(insert(self.assets).values(**asset.to_dict()))
        return asset

    def find_asset_by_hash(self, dashboard_id: str, sha256: str) -> DashboardAsset | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                select(self.assets).where(
                    self.assets.c.dashboard_id == dashboard_id,
                    self.assets.c.sha256 == sha256,
                )
            ).first()
        return self._row_to_asset(row) if row is not None else None

    def delete_asset(self, dashboard_id: str, asset_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                delete(self.assets).where(
                    self.assets.c.dashboard_id == dashboard_id,
                    self.assets.c.id == asset_id,
                )
            )

    def _asset_file_path(self, dashboard: Dashboard, relative_path: str) -> Path:
        _check_asset_path(relative_path)
        return Path(dashboard.files_path) / relative_path

    def write_asset_file(self, dashboard: Dashboard, relative_path: str, data: bytes) -> None:
        path = self._asset_file_path(dashboard, relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read_asset_file(self, dashboard: Dashboard, relative_path: str) -> bytes:
        return self._asset_file_path(dashboard, relative_path).read_bytes()

    def delete_asset_file(self, dashboard: Dashboard, relative_path: str) -> None:
        try:
            self._asset_file_path(dashboard, relative_path).unlink()
        except FileNotFoundError:
            pass

    def set_publish(self, dashboard_id: str, user: str, guid: str, url: str, status: str = "published") -> Dashboard:
        dashboard = self.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to publish")
        now = utc_now()
        with self.engine.begin() as conn:
            conn.execute(update(self.dashboards).where(self.dashboards.c.id == dashboard_id).values(
                connect_content_guid=guid, connect_content_url=url, publish_status=status, updated_at=now,
            ))
        dashboard.connect_content_guid, dashboard.connect_content_url = guid, url
        dashboard.publish_status, dashboard.updated_at = status, now
        return dashboard
