"""Dashboard workspace service, authoring tools and chat agent loop."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .auth import DatabricksTokenProvider
from .bridge import Q2DashBridge
from .catalog import CatalogError, CatalogService
from .config import Config, ConfigError, DataSourceConfig
from .identity import AuthError, current_user
from .llm import LlmProvider, LlmResponse, ToolCall
from .models import ChatMessage, Dashboard, DashboardAsset, utc_now
from .publisher import Publisher, PublisherError
from .sources import source_credentials, source_dialect
from .storage import PermissionError_, StoreError, WorkspaceStore, new_id

TOOL_RESULT_LIMIT = 12000
TRACE_PREVIEW_LIMIT = 1500
PREVIEW_MAX_ROWS = 1000
ASSET_MAX_BYTES = 10 * 1024 * 1024
IMAGE_UPLOAD_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
IMAGE_UPLOAD_ACCEPT = ",".join(sorted(IMAGE_UPLOAD_TYPES))
JSON_TOOL_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
QUALIFIED_TABLE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_`])"
    r"(`[^`]+`|\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_]*)\s*\.\s*"
    r"(`[^`]+`|\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_]*)\s*\.\s*"
    r"(`[^`]+`|\"[^\"]+\"|[A-Za-z_][A-Za-z0-9_]*)"
    r"(?![A-Za-z0-9_`])"
)


def referenced_tables(source: str, pinned: list[str] | None = None) -> list[str]:
    """Tables to embed in a bounded interactive preview.

    Starts from the dashboard's pinned tables (full catalog.schema.table names
    loaded through the catalog tools) and adds fully qualified table names
    referenced in the QMD SQL. Unqualified names need to be pinned first.
    """
    seen: set[str] = set()
    tables: list[str] = []

    def add(name: str) -> None:
        cleaned = ".".join(part.strip().strip('`"') for part in name.strip().split("."))
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            tables.append(cleaned)

    for table in pinned or []:
        add(str(table))
    for line in (source or "").splitlines():
        # Connection URIs carry hosts like dbc.example.com; never treat those
        # (or other non-SQL metadata lines) as table references.
        if "://" in line or re.match(r"\s*ggsql_uri\s*:", line):
            continue
        for match in QUALIFIED_TABLE_RE.finditer(line):
            add(".".join(match.group(i).strip('`"') for i in (1, 2, 3)))
    return tables


def starter_qmd(title: str, source_uri: str) -> str:
    title_literal = json.dumps(title)
    uri_literal = json.dumps(source_uri)
    return f"""---
title: {title_literal}
sources:
  local: {{ ggsql_uri: {uri_literal} }}
---

::: {{.tabs}}
::: {{.tab id="overview" title="Overview"}}
::: {{.card title="Start building" col=1 row=1 w=6 h=2}}

Describe the dashboard you want in the chat. The assistant can inspect Databricks tables, edit this QMD draft, and validate it.

:::
:::
:::
"""


@dataclass
class TurnResult:
    reply: str
    dashboard: Dashboard
    traces: list[ChatMessage] = field(default_factory=list)


def tool_schemas(read_only: bool = False) -> list[dict[str, Any]]:
    def fn(name: str, description: str, properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties or {},
                    "required": required or [],
                },
            },
        }
    schemas = [
        fn("list_catalogs", "List Unity Catalog catalogs accessible to the viewer."),
        fn("list_schemas", "List schemas in a catalog.", {"catalog": {"type": "string"}}, ["catalog"]),
        fn("list_tables", "List tables in a catalog and schema.", {"catalog": {"type": "string"}, "schema": {"type": "string"}}, ["catalog", "schema"]),
        fn("load_table_context", "Fetch and pin a compact schema (columns/types) for a fully qualified catalog.schema.table so it becomes part of the dashboard context. Use detailed=true to also return table/column descriptions.", {
            "full_name": {"type": "string", "description": "catalog.schema.table"},
            "detailed": {"type": "boolean"},
        }, ["full_name"]),
        fn("describe_table", "Fetch metadata for a fully qualified table without pinning it. detailed=true includes table/column descriptions, nullability and table type.", {
            "full_name": {"type": "string", "description": "catalog.schema.table"},
            "detailed": {"type": "boolean"},
        }, ["full_name"]),
        fn("unpin_table", "Remove a table from the dashboard's pinned schema context.", {"full_name": {"type": "string"}}, ["full_name"]),
        fn("q2dash_get_dashboard", "Get the current working QMD source and its parsed dashboard view/diagnostics."),
        fn("q2dash_apply_operation", "Apply one q2dash studio QMD operation (e.g. add_item, update_item, upsert_model, upsert_metric, upsert_selection, upsert_param, add_tab, rename_tab, set_title) to the working draft.", {
            "operation": {"type": "object", "description": "Studio operation object with an `op` field."},
        }, ["operation"]),
        fn("q2dash_set_source", "Replace the whole working QMD source. Prefer targeted q2dash_apply_operation edits when possible.", {"source": {"type": "string"}}, ["source"]),
        fn("profile_table", "Profile columns of a dashboard table with read-only aggregate queries: distinct/null counts, cardinality class, distinct/top values with frequencies, label lengths and numeric min/max/mean. Use before choosing plot types, category ordering or label rotation. No raw SQL; bounded and cached.", {
            "full_name": {"type": "string", "description": "catalog.schema.table (SQLite accepts main.table or main.main.table)"},
            "columns": {"type": "array", "items": {"type": "string"}, "description": "Optional column names; defaults to the first 20 columns"},
            "top_n": {"type": "integer", "minimum": 1, "maximum": 50, "description": "Number of values to return for high-cardinality columns (default 20)"},
        }, ["full_name"]),
        fn("q2dash_validate", "Validate the working dashboard against live data using the dashboard source credentials."),
    ]
    if read_only:
        excluded = {"load_table_context", "unpin_table", "q2dash_apply_operation", "q2dash_set_source"}
        schemas = [schema for schema in schemas if schema["function"]["name"] not in excluded]
    return schemas
    # end


def _fmt_schema(table: dict[str, Any], detailed: bool) -> str:
    lines = [f"{table.get('full_name') or table.get('table')}: " + ", ".join(
        f"{col.get('name')} {col.get('type')}" for col in table.get("columns", [])
    )]
    if detailed:
        if table.get("description"):
            lines.append(f"  description: {table['description']}")
        comments = [
            f"{col.get('name')}: {col.get('comment')}"
            for col in table.get("columns", [])
            if col.get("comment")
        ]
        if comments:
            lines.append("  column descriptions: " + "; ".join(comments))
    return "\n".join(lines)


class ToolRuntime:
    def __init__(
        self,
        service: "ChatService",
        dashboard: Dashboard,
        user: str,
        source: DataSourceConfig,
        credentials: dict[str, str],
        catalog: CatalogService,
        read_only: bool = False,
    ) -> None:
        self.service = service
        self.dashboard = dashboard
        self.user = user
        self.source = source
        self.credentials = credentials
        self.catalog = catalog
        self.read_only = read_only
        self.traces: list[dict[str, Any]] = []

    def execute(self, call: ToolCall) -> dict[str, Any]:
        try:
            arguments = json.loads(call.arguments) if call.arguments.strip() else {}
            if not isinstance(arguments, dict):
                raise ValueError("tool arguments must be a JSON object")
            result = self._dispatch(call.name, arguments)
            ok = True
        except Exception as exc:
            result = {"error": str(exc)}
            ok = False
        self.traces.append(
            {
                "tool_name": call.name,
                "tool_args": call.arguments,
                "tool_result": (json.dumps(result, default=str)),
            }
        )
        return result

    def _dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.read_only and name in {"load_table_context", "unpin_table", "q2dash_apply_operation", "q2dash_set_source"}:
            raise ValueError(f"tool {name!r} is not available while asking for read-only suggestions")
        if name == "list_catalogs":
            return {"catalogs": self.catalog.catalogs()}
        if name == "list_schemas":
            return {"catalog": args.get("catalog"), "schemas": self.catalog.schemas(str(args["catalog"]))}
        if name == "list_tables":
            return {"tables": self.catalog.tables(str(args["catalog"]), str(args["schema"]))}
        if name == "describe_table":
            detailed = bool(args.get("detailed", False))
            table = self.catalog.describe(str(args["full_name"]), detailed=detailed)
            return {"table": table, "summary": _fmt_schema(table, detailed)}
        if name == "load_table_context":
            detailed = bool(args.get("detailed", False))
            full_name = str(args["full_name"])
            table = self.catalog.describe(full_name, detailed=detailed)
            canonical = str(table.get("full_name") or full_name)
            if canonical not in self.dashboard.pinned_tables:
                self.dashboard.pinned_tables.append(canonical)
            return {"table": table, "pinned_tables": list(self.dashboard.pinned_tables), "summary": _fmt_schema(table, detailed)}
        if name == "unpin_table":
            full_name = str(args["full_name"])
            self.dashboard.pinned_tables = [t for t in self.dashboard.pinned_tables if t != full_name]
            return {"pinned_tables": list(self.dashboard.pinned_tables)}
        if name == "q2dash_get_dashboard":
            info = self.service.bridge.inspect(self.dashboard.working_qmd, self.service.work_base(self.dashboard))
            return {"source": self.dashboard.working_qmd, "inspect": info}
        if name == "q2dash_apply_operation":
            operation = args.get("operation")
            if not isinstance(operation, dict):
                raise ValueError("operation must be an object")
            result = self.service.bridge.apply_operation(self.dashboard.working_qmd, self.service.work_base(self.dashboard), operation)
            if not result.get("ok"):
                raise RuntimeError(result.get("error", "operation failed"))
            self.dashboard.working_qmd = str(result["text"])
            info = self.service.bridge.inspect(self.dashboard.working_qmd, self.service.work_base(self.dashboard))
            return {"ok": True, "inspect": info}
        if name == "q2dash_set_source":
            source = args.get("source")
            if not isinstance(source, str):
                raise ValueError("source must be a string")
            self.dashboard.working_qmd = source
            info = self.service.bridge.inspect(source, self.service.work_base(self.dashboard))
            return {"ok": True, "inspect": info}
        if name == "profile_table":
            full_name = str(args["full_name"])
            columns = args.get("columns")
            if columns is not None and (
                not isinstance(columns, list) or not all(isinstance(c, str) and c.strip() for c in columns)
            ):
                raise ValueError("columns must be a list of column names")
            top_n = args.get("top_n", 20)
            if isinstance(top_n, bool) or not isinstance(top_n, int) or not (1 <= top_n <= 50):
                raise ValueError("top_n must be an integer between 1 and 50")
            key = (
                self.dashboard.id,
                self.source.name,
                full_name.lower(),
                tuple(c.lower() for c in columns) if columns is not None else None,
                top_n,
            )
            cache = self.service._profile_cache
            if key not in cache:
                cache[key] = self.catalog.profile_table(full_name, columns=columns, top_n=top_n)
            return cache[key]
        if name == "q2dash_validate":
            return self.service.bridge.validate_live(
                self.dashboard.working_qmd, self.service.work_base(self.dashboard), dict(self.credentials)
            )
        raise ValueError(f"unknown tool {name!r}")


def _image_bytes_match(extension: str, data: bytes) -> bool:
    if extension == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if extension in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if extension == ".gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if extension == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if extension == ".svg":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return False
        lowered = text.lower()
        return "<svg" in lowered and "</svg>" in lowered
    return False


def _stamp(index: int) -> str:
    base = datetime.now(timezone.utc) + timedelta(microseconds=index)
    return base.isoformat(timespec="microseconds").replace("+00:00", "Z")


class ChatService:
    def __init__(
        self,
        config: Config,
        store: WorkspaceStore,
        bridge: Q2DashBridge,
        token_provider: DatabricksTokenProvider,
        catalog_factory: Callable[[DataSourceConfig, str], CatalogService],
        llm: LlmProvider,
        publisher: Publisher,
    ) -> None:
        self.config = config
        self.store = store
        self.bridge = bridge
        self.token_provider = token_provider
        self.catalog_factory = catalog_factory
        self.llm = llm
        self.publisher = publisher
        self._skill: str | None = None
        self._profile_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self._live_preview: dict[str, Any] = {"key": None, "handle": None}

    def work_base(self, dashboard: Dashboard | None = None) -> str:
        """Local working directory for q2dash validation/preview/bundle calls.

        Uploaded assets live in the dashboard store (volume-backed); this
        directory is a per-dashboard local mirror containing `assets/...` so
        q2dash can resolve local image `src` paths relative to `base_dir`.
        """
        if dashboard is None:
            return tempfile.gettempdir()
        base = Path(tempfile.gettempdir()) / "q2dash-chat-work" / dashboard.id
        base.mkdir(parents=True, exist_ok=True)
        assets = {asset.relative_path: asset for asset in self.store.list_assets(dashboard.id)}
        for relative_path, asset in assets.items():
            target = base / relative_path
            if target.is_file() and target.stat().st_size == asset.size_bytes:
                continue
            data = self.store.read_asset_file(dashboard, relative_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        assets_dir = base / "assets"
        if assets_dir.is_dir():
            for path in assets_dir.rglob("*"):
                if path.is_file():
                    relative = path.relative_to(base).as_posix()
                    if relative not in assets:
                        path.unlink()
        return str(base)

    def list_assets(self, dashboard_id: str, user: str) -> list[DashboardAsset]:
        return self.store.list_assets(dashboard_id, user)

    def save_uploaded_image(
        self,
        dashboard: Dashboard,
        user: str,
        filename: str,
        data: bytes,
        content_type: str | None = None,
    ) -> tuple[DashboardAsset, bool]:
        """Validate and store an uploaded image, deduplicating by sha256.

        Returns `(asset, created)` where `created` is False when an existing
        asset with identical bytes was reused.
        """
        original_name = Path(str(filename or "").replace("\\", "/")).name.strip()
        if not original_name:
            original_name = "image.png"
        extension = Path(original_name).suffix.lower()
        if extension not in IMAGE_UPLOAD_TYPES:
            raise ValueError(
                "unsupported image type; upload png, jpg/jpeg, gif, webp or svg"
            )
        if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
            raise ValueError("image file is empty")
        if len(data) > ASSET_MAX_BYTES:
            raise ValueError("image is larger than the 10 MB upload limit")
        raw = bytes(data)
        declared_type = str(content_type or "").strip().lower()
        if declared_type and declared_type != "application/octet-stream" and not declared_type.startswith("image/"):
            raise ValueError("uploaded file is not an image")
        if not _image_bytes_match(extension, raw):
            raise ValueError(f"file contents do not match {extension} image format")
        digest = hashlib.sha256(raw).hexdigest()
        existing = self.store.find_asset_by_hash(dashboard.id, digest)
        if existing is not None:
            return existing, False
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(original_name).stem).strip(".-_").lower() or "image"
        stem = stem[:60].rstrip(".-_") or "image"
        used_paths = {asset.relative_path for asset in self.store.list_assets(dashboard.id)}
        relative_path = f"assets/{stem}-{digest[:8]}{extension}"
        suffix = 2
        while relative_path in used_paths:
            relative_path = f"assets/{stem}-{digest[:8]}-{suffix}{extension}"
            suffix += 1
        asset = DashboardAsset(
            id=new_id(),
            dashboard_id=dashboard.id,
            relative_path=relative_path,
            original_name=original_name,
            content_type=IMAGE_UPLOAD_TYPES[extension],
            size_bytes=len(raw),
            sha256=digest,
            created_by=user,
            created_at=utc_now(),
        )
        self.store.write_asset_file(dashboard, relative_path, raw)
        try:
            self.store.add_asset(asset)
        except Exception:
            self.store.delete_asset_file(dashboard, relative_path)
            raise
        return asset, True

    def delete_uploaded_asset(self, dashboard: Dashboard, asset: DashboardAsset) -> None:
        try:
            self.store.delete_asset_file(dashboard, asset.relative_path)
        finally:
            self.store.delete_asset(dashboard.id, asset.id)
        work_assets = Path(self.work_base(dashboard)) / asset.relative_path
        try:
            work_assets.unlink()
        except FileNotFoundError:
            pass

    def skill(self) -> str:
        if self._skill is None:
            self._skill = self.bridge.skill_text()
        return self._skill

    def ensure_ready(self) -> None:
        self.store.ensure_ready()

    def list_dashboards(self, user: str) -> list[Dashboard]:
        return self.store.list_dashboards(user)

    def _source_for(self, dashboard: Dashboard) -> DataSourceConfig:
        try:
            return self.config.source(dashboard.data_source)
        except ConfigError as exc:
            raise ConfigError(f"dashboard {dashboard.name!r}: {exc}") from exc

    def _needs_viewer_token(self, source: DataSourceConfig) -> bool:
        return source.is_databricks_viewer or self.config.llm_provider == "databricks"

    def _viewer_token(self, source: DataSourceConfig, headers: dict[str, str] | None, session_token: str | None) -> str | None:
        if not self._needs_viewer_token(source):
            return None
        return self.token_provider.token(headers, session_token)

    def create_dashboard(self, user: str, name: str, data_source: str) -> Dashboard:
        self.ensure_ready()
        source = self.config.source(data_source)
        qmd = starter_qmd(name, source.ggsql_uri)
        dashboard = self.store.create_dashboard(user, name, qmd, data_source)
        info = self.bridge.inspect(qmd, self.work_base(dashboard))
        if info.get("parse_ok"):
            dashboard.working_qmd = qmd
        return self.store.update_dashboard(dashboard, user)

    def get_dashboard(self, dashboard_id: str, user: str) -> Dashboard:
        return self.store.get_dashboard(dashboard_id, user)

    def rename_dashboard(self, dashboard_id: str, user: str, name: str) -> Dashboard:
        dashboard = self.store.get_dashboard(dashboard_id, user)
        dashboard.name = name.strip()
        return self.store.update_dashboard(dashboard, user)

    def delete_dashboard(self, dashboard_id: str, user: str) -> None:
        self.store.delete_dashboard(dashboard_id, user)

    def set_editors(self, dashboard_id: str, user: str, editors: list[str]) -> Dashboard:
        return self.store.update_editors(dashboard_id, user, editors)  # type: ignore[attr-defined]

    def messages(self, dashboard_id: str, user: str, limit: int | None = None) -> list[ChatMessage]:
        return self.store.list_messages(dashboard_id, user, limit=limit)

    def clear_messages(self, dashboard_id: str, user: str) -> None:
        self.store.clear_messages(dashboard_id, user)

    def save_dashboard(self, dashboard_id: str, user: str) -> tuple[Dashboard, str]:
        version = self.store.save_version(dashboard_id, user, self.store.get_dashboard(dashboard_id, user).working_qmd)
        return self.store.get_dashboard(dashboard_id, user), version

    def publish_dashboard(
        self,
        dashboard_id: str,
        user: str,
        headers: dict[str, str] | None,
        session_token: str | None = None,
    ) -> Dashboard:
        dashboard, _version = self.save_dashboard(dashboard_id, user)
        with tempfile.TemporaryDirectory(prefix="q2dash-bundle-") as bundle_dir:
            built = self.bridge.bundle_python(
                dashboard.working_qmd, self.work_base(dashboard), bundle_dir, None, self.config.export_requirements
            )
            if not built.get("ok"):
                raise PublisherError(built.get("error", "could not build Shiny bundle"))
            published = self.publisher.publish(dashboard, bundle_dir, headers=headers, session_token=session_token)
        return self.store.set_publish(dashboard_id, user, published.guid, published.url, "published")

    def export_bundle(self, dashboard_id: str, user: str) -> tuple[Dashboard, str]:
        """Save and write a Shiny bundle to Q2DASH_EXPORT_DIR without publishing."""
        if not self.config.export_dir:
            raise PublisherError("Q2DASH_EXPORT_DIR is not configured; set it to enable bundle export")
        dashboard, version = self.save_dashboard(dashboard_id, user)
        root = Path(self.config.export_dir)
        root.mkdir(parents=True, exist_ok=True)
        target = root / f"{dashboard.slug}-{version}"
        built = self.bridge.bundle_python(
            dashboard.working_qmd, self.work_base(dashboard), str(target), None, self.config.export_requirements
        )
        if not built.get("ok"):
            raise PublisherError(built.get("error", "could not build Shiny bundle"))
        return dashboard, str(target)

    def preview_document(
        self,
        dashboard: Dashboard,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
        max_rows: int = PREVIEW_MAX_ROWS,
    ) -> dict[str, Any]:
        """Export a bounded self-contained interactive HTML preview.

        The preview embeds only tables referenced by the dashboard (pinned or
        fully qualified in SQL) and caps rows per table so a warehouse-backed
        dashboard can be explored interactively without shipping full tables
        to the browser. The exported Shiny bundle still uses live credentials.
        """
        source = self._source_for(dashboard)
        viewer_token = self._viewer_token(source, headers, session_token)
        credentials = source_credentials(source, viewer_token)
        tables = referenced_tables(dashboard.working_qmd, dashboard.pinned_tables)
        if source_dialect(source) == "sqlite":
            normalized = []
            for table in tables:
                parts = table.split(".")
                if len(parts) == 3 and parts[0].lower() == "main" and parts[1].lower() == "main":
                    table = f"main.{parts[2]}"
                normalized.append(table)
            tables = normalized
        if not tables and ("{{models." in dashboard.working_qmd or "models:" in dashboard.working_qmd):
            return {
                "ok": False,
                "error": "No referenced tables found for preview; ask the assistant to load the table context first.",
            }
        return self.bridge.export_html(
            dashboard.working_qmd,
            self.work_base(dashboard),
            credentials,
            tables=tables,
            max_rows=max_rows,
        )

    def _live_session(
        self,
        dashboard: Dashboard,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
    ) -> tuple[int | None, str | None]:
        source = self._source_for(dashboard)
        viewer_token = self._viewer_token(source, headers, session_token)
        credentials = source_credentials(source, viewer_token)
        key = (
            dashboard.id,
            hashlib.sha256(dashboard.working_qmd.encode("utf-8")).hexdigest(),
            source.name,
            hashlib.sha256((viewer_token or "").encode("utf-8")).hexdigest()[:16],
        )
        handle = self._live_preview.get("handle")
        if self._live_preview.get("key") == key and handle is not None:
            return handle, None
        if handle is not None:
            self.bridge.live_destroy(handle)
        self._live_preview = {"key": None, "handle": None}
        created = self.bridge.live_create(dashboard.working_qmd, self.work_base(dashboard), credentials)
        if not created.get("ok"):
            return None, str(created.get("error") or "could not create live preview session")
        new_handle = created.get("handle")
        if new_handle is None:
            return None, "q2dash did not return a live preview session handle"
        self._live_preview = {"key": key, "handle": new_handle}
        return int(new_handle), None

    def live_preview_document(
        self,
        dashboard: Dashboard,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        handle, error = self._live_session(dashboard, headers, session_token)
        if error or handle is None:
            return {"ok": False, "error": error or "live preview unavailable"}
        metadata = self.bridge.live_metadata(handle)
        if not metadata.get("ok"):
            return {"ok": False, "error": str(metadata.get("error") or "live preview metadata failed")}
        rendered = self.bridge.live_render(handle)
        if not rendered.get("ok"):
            return {"ok": False, "error": str(rendered.get("error") or "live preview render failed")}
        state = self.bridge.live_state(handle)
        if not state.get("ok"):
            return {"ok": False, "error": str(state.get("error") or "live preview state failed")}
        return {
            "ok": True,
            "html": str(rendered.get("html") or ""),
            "metadata": metadata,
            "state": state,
        }

    def live_preview_event(
        self,
        dashboard: Dashboard,
        event: dict[str, Any],
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        handle, error = self._live_session(dashboard, headers, session_token)
        if error or handle is None:
            return {"ok": False, "error": error or "live preview unavailable"}
        return self.bridge.live_event(handle, event)

    def live_preview_export(
        self,
        dashboard: Dashboard,
        component_id: str,
        format: str,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
    ) -> dict[str, Any]:
        """Export one component from the live preview session in its current state.

        The export is generated by q2dash's native export core (q2dash 0.4.1+)
        with the same session, credentials and row-level security as the rendered
        component. PNG is rasterised in the browser from the clean SVG instead.
        """
        component_id = str(component_id or "").strip()
        fmt = str(format or "").strip().lower()
        if not component_id:
            return {"ok": False, "error": "component id is required"}
        if fmt not in ("svg", "pdf", "png", "csv", "xlsx"):
            return {"ok": False, "error": f"unsupported export format {fmt!r}"}
        handle, error = self._live_session(dashboard, headers, session_token)
        if error or handle is None:
            return {"ok": False, "error": error or "live preview unavailable"}
        return self.bridge.live_export(handle, component_id, fmt)

    def _system_prompt(
        self,
        dashboard: Dashboard,
        catalog: CatalogService,
        source: DataSourceConfig,
        focus_prompt: str = "",
        instruction_prompt: str = "",
    ) -> str:
        directory: list[dict[str, Any]] = []
        try:
            directory = catalog.directory_summary()
        except Exception as exc:
            directory = [{"error": str(exc)}]
        pinned_lines = []
        for full_name in dashboard.pinned_tables:
            try:
                pinned_lines.append(_fmt_schema(catalog.compact(full_name), False))
            except Exception as exc:
                pinned_lines.append(f"{full_name}: metadata unavailable ({exc})")
        pinned = "\n".join(pinned_lines) if pinned_lines else "(none yet)"
        directory_text = json.dumps(directory, ensure_ascii=False)
        parts = [
            "You are q2dash-chat, a dashboard authoring assistant.",
            "Write valid GitHub-flavored Markdown in chat replies: short paragraphs, headings and bullet lists where helpful, bold for key names, inline code for identifiers/fields, fenced code blocks with a language tag for SQL/YAML/code, and Markdown tables for comparisons. Do not wrap the entire reply in a code fence. Keep tool arguments (QMD source, YAML, JSON) raw and unfenced.",
            f"Dashboard data source: {source.name} (SQL dialect: {source_dialect(source)}). Inspect metadata before writing SQL. For SQLite, metadata tools use catalog/schema `main` (and describe_table accepts main.main.table or main.table), but SQL should reference tables as bare names or main.table (not main.main.table). For catalog databases use catalog.schema.table.",
            "Follow the q2dash authoring Skill below. Use q2dash_apply_operation for targeted edits or q2dash_set_source for a full rewrite, then call q2dash_validate. Before choosing a plot type, axis ordering or label rotation, call profile_table to inspect distinct counts, top/low-cardinality values, nulls and max label lengths. Save and Publish/Export are explicit user actions in the UI; do not claim a dashboard is published unless the UI did it.",
            "## q2dash Skill\n" + self.skill(),
            "## Accessible catalogs and schemas (directory cache; use tools for tables)\n" + directory_text,
            "## Pinned tables (compact schema context)\n" + pinned,
            "## Current dashboard\n"
            + f"Name: {dashboard.name}\nOwner: {dashboard.owner}\nWorking source length: {len(dashboard.working_qmd)} characters. Call q2dash_get_dashboard to inspect the full source.",
        ]
        if focus_prompt:
            parts.append("## Focused editing context\n" + focus_prompt)
        if instruction_prompt:
            parts.append("## Editor request context\n" + instruction_prompt)
        return "\n\n".join(parts)

    @staticmethod
    def _json_tool_call(content: str) -> ToolCall | None:
        if not content:
            return None
        candidate = content.strip()
        match = JSON_TOOL_RE.search(candidate)
        if match:
            candidate = match.group(1)
        if not candidate.startswith("{"):
            return None
        try:
            data = json.loads(candidate)
        except Exception:
            return None
        name = data.get("tool") or data.get("name")
        args = data.get("arguments", data.get("args", {}))
        if not isinstance(name, str) or not isinstance(args, (dict, str)):
            return None
        return ToolCall(id=f"json_{uuid.uuid4().hex[:8]}", name=name, arguments=args if isinstance(args, str) else json.dumps(args))

    def run_turn(
        self,
        dashboard_id: str,
        user: str,
        text: str,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
        request_id: str | None = None,
        focus_prompt: str | None = None,
        instruction_prompt: str | None = None,
        read_only: bool = False,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> TurnResult:
        text = text.strip()
        if not text:
            raise ValueError("message text is required")
        dashboard = self.store.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to edit dashboard")
        source = self._source_for(dashboard)
        databricks_token = self._viewer_token(source, headers, session_token)
        credentials = source_credentials(source, databricks_token)
        catalog = self.catalog_factory(source, databricks_token or "")
        request_id = request_id or uuid.uuid4().hex
        history = self.store.list_messages(dashboard_id, user, limit=self.config.history_limit)
        llm_messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": self._system_prompt(
                    dashboard, catalog, source, focus_prompt or "", instruction_prompt or ""
                ),
            }
        ]
        for message in history:
            if message.role in ("user", "assistant") and message.content:
                llm_messages.append({"role": message.role, "content": message.content})
        llm_messages.append({"role": "user", "content": text})
        runtime = ToolRuntime(self, dashboard, user, source, credentials, catalog, read_only=read_only)
        schemas = tool_schemas(read_only=read_only)
        reply = ""
        last_tool: str | None = None

        def notify(event: dict[str, Any]) -> None:
            if progress is None:
                return
            try:
                progress(event)
            except Exception:
                pass

        for round_index in range(max(1, self.config.max_tool_rounds)):
            notify({"phase": "thinking", "after_tool": last_tool, "round": round_index + 1})
            response: LlmResponse = self.llm.complete(
                llm_messages,
                schemas,
                user=user,
                app_name=self.config.app_name,
                databricks_token=databricks_token or "",
                request_id=request_id,
            )
            calls = list(response.tool_calls)
            if not calls and response.content:
                fallback = self._json_tool_call(response.content)
                if fallback is not None:
                    calls = [fallback]
                    response = LlmResponse(content="", tool_calls=calls, raw=response.raw)
            if not calls:
                reply = response.content or ""
                break
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": response.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in calls
                    ],
                }
            )
            for call_index, call in enumerate(calls, start=1):
                last_tool = call.name
                notify(
                    {
                        "phase": "tool",
                        "tool": call.name,
                        "index": call_index,
                        "total": len(calls),
                        "round": round_index + 1,
                    }
                )
                result = runtime.execute(call)
                encoded = json.dumps(result, default=str)
                if len(encoded) > TOOL_RESULT_LIMIT:
                    encoded = encoded[:TOOL_RESULT_LIMIT] + "…[truncated]"
                llm_messages.append({"role": "tool", "tool_call_id": call.id, "content": encoded})
        else:
            reply = "I reached the tool-call limit before finishing. Please ask me to continue."
        # Persist the dashboard working draft and pinned tables.
        updated = self.store.update_dashboard(dashboard, user)
        index = 0
        rows: list[ChatMessage] = [
            ChatMessage(id=uuid.uuid4().hex, dashboard_id=dashboard_id, created_at=_stamp(index), user=user, role="user", content=text, request_id=request_id)
        ]
        index += 1
        traces: list[ChatMessage] = []
        for trace in runtime.traces:
            preview = trace["tool_result"]
            if len(preview) > TRACE_PREVIEW_LIMIT:
                preview = preview[:TRACE_PREVIEW_LIMIT] + "…[truncated]"
            row = ChatMessage(
                id=uuid.uuid4().hex, dashboard_id=dashboard_id, created_at=_stamp(index),
                user=user, role="tool", content="", tool_name=trace["tool_name"],
                tool_args=trace["tool_args"], tool_result=preview, request_id=request_id,
            )
            traces.append(row)
            rows.append(row)
            index += 1
        rows.append(
            ChatMessage(
                id=uuid.uuid4().hex, dashboard_id=dashboard_id, created_at=_stamp(index),
                user=user, role="assistant", content=reply, request_id=request_id,
            )
        )
        self.store.append_messages(rows)
        return TurnResult(reply=reply, dashboard=updated, traces=traces)
