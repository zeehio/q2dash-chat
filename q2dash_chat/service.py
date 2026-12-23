"""Dashboard workspace service, authoring tools and chat agent loop."""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .auth import DatabricksTokenProvider
from .bridge import Q2DashBridge
from .catalog import CatalogError, CatalogService
from .config import Config
from .identity import AuthError, current_user
from .llm import LlmProvider, LlmResponse, ToolCall
from .models import ChatMessage, Dashboard, utc_now
from .publisher import Publisher, PublisherError
from .storage import PermissionError_, StoreError, WorkspaceStore

TOOL_RESULT_LIMIT = 12000
TRACE_PREVIEW_LIMIT = 1500
PREVIEW_MAX_ROWS = 1000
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
        if "://" in line or re.match(r"\s*reader\s*:", line):
            continue
        for match in QUALIFIED_TABLE_RE.finditer(line):
            add(".".join(match.group(i).strip('`"') for i in (1, 2, 3)))
    return tables


def starter_qmd(title: str, source_uri: str) -> str:
    title_literal = json.dumps(title)
    reader_literal = json.dumps(source_uri)
    return f"""---
title: {title_literal}
sources:
  local: {{ reader: {reader_literal} }}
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


def tool_schemas() -> list[dict[str, Any]]:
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
    return [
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
        fn("q2dash_validate", "Validate the working dashboard against live data using the viewer's Databricks credentials."),
    ]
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
        databricks_token: str,
        catalog: CatalogService,
    ) -> None:
        self.service = service
        self.dashboard = dashboard
        self.user = user
        self.databricks_token = databricks_token
        self.catalog = catalog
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
            info = self.service.bridge.inspect(self.dashboard.working_qmd, self.service.work_base())
            return {"source": self.dashboard.working_qmd, "inspect": info}
        if name == "q2dash_apply_operation":
            operation = args.get("operation")
            if not isinstance(operation, dict):
                raise ValueError("operation must be an object")
            result = self.service.bridge.apply_operation(self.dashboard.working_qmd, self.service.work_base(), operation)
            if not result.get("ok"):
                raise RuntimeError(result.get("error", "operation failed"))
            self.dashboard.working_qmd = str(result["text"])
            info = self.service.bridge.inspect(self.dashboard.working_qmd, self.service.work_base())
            return {"ok": True, "inspect": info}
        if name == "q2dash_set_source":
            source = args.get("source")
            if not isinstance(source, str):
                raise ValueError("source must be a string")
            self.dashboard.working_qmd = source
            info = self.service.bridge.inspect(source, self.service.work_base())
            return {"ok": True, "inspect": info}
        if name == "q2dash_validate":
            credentials = {"DATABRICKS_TOKEN": self.databricks_token}
            result = self.service.bridge.validate_live(self.dashboard.working_qmd, self.service.work_base(), credentials)
            return result
        raise ValueError(f"unknown tool {name!r}")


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
        catalog_factory: Callable[[str], CatalogService],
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

    def work_base(self) -> str:
        return self.config.local_root or tempfile.gettempdir()

    def skill(self) -> str:
        if self._skill is None:
            self._skill = self.bridge.skill_text()
        return self._skill

    def ensure_ready(self) -> None:
        self.store.ensure_ready()

    def list_dashboards(self, user: str) -> list[Dashboard]:
        return self.store.list_dashboards(user)

    def create_dashboard(self, user: str, name: str) -> Dashboard:
        self.ensure_ready()
        qmd = starter_qmd(name, self.config.databricks_source_uri)
        dashboard = self.store.create_dashboard(user, name, qmd)
        info = self.bridge.inspect(qmd, self.work_base())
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
            requirements = "shiny\nq2dash\nposit-sdk\ndatabricks-sdk\nrsconnect-python\n"
            built = self.bridge.bundle_python(
                dashboard.working_qmd, self.work_base(), bundle_dir, None, requirements
            )
            if not built.get("ok"):
                raise PublisherError(built.get("error", "could not build Shiny bundle"))
            published = self.publisher.publish(dashboard, bundle_dir, headers=headers, session_token=session_token)
        try:
            return self.store.set_publish(dashboard_id, user, published.guid, published.url, "published")
        except Exception:
            raise

    def preview_document(
        self,
        dashboard: Dashboard,
        databricks_token: str,
        max_rows: int = PREVIEW_MAX_ROWS,
    ) -> dict[str, Any]:
        """Export a bounded self-contained interactive HTML preview.

        The preview embeds only tables referenced by the dashboard (pinned or
        fully qualified in SQL) and caps rows per table so a warehouse-backed
        dashboard can be explored interactively without shipping full tables
        to the browser. The published Shiny bundle still uses live credentials.
        """
        tables = referenced_tables(dashboard.working_qmd, dashboard.pinned_tables)
        if not tables and ("{{models." in dashboard.working_qmd or "models:" in dashboard.working_qmd):
            return {
                "ok": False,
                "error": "No referenced tables found for preview; ask the assistant to load the table context first.",
            }
        return self.bridge.export_html(
            dashboard.working_qmd,
            self.work_base(),
            {"DATABRICKS_TOKEN": databricks_token},
            tables=tables,
            max_rows=max_rows,
        )

    def _system_prompt(self, dashboard: Dashboard, catalog: CatalogService) -> str:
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
        return "\n\n".join(
            [
                "You are q2dash-chat, a Databricks dashboard authoring assistant for Posit Connect.",
                "Follow the q2dash authoring Skill below. Inspect metadata before writing SQL; use fully qualified catalog.schema.table names. Use q2dash_apply_operation for targeted edits or q2dash_set_source for a full rewrite, then call q2dash_validate. Save and Publish are explicit user actions in the UI; do not claim a dashboard is published unless the UI did it.",
                "## q2dash Skill\n" + self.skill(),
                "## Accessible catalogs and schemas (directory cache; use tools for tables)\n" + directory_text,
                "## Pinned tables (compact schema context)\n" + pinned,
                "## Current dashboard\n"
                + f"Name: {dashboard.name}\nOwner: {dashboard.owner}\nWorking source length: {len(dashboard.working_qmd)} characters. Call q2dash_get_dashboard to inspect the full source.",
            ]
        )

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
    ) -> TurnResult:
        text = text.strip()
        if not text:
            raise ValueError("message text is required")
        dashboard = self.store.get_dashboard(dashboard_id, user)
        if not dashboard.can_edit(user):
            raise PermissionError_("not allowed to edit dashboard")
        databricks_token = self.token_provider.token(headers, session_token)
        catalog = self.catalog_factory(databricks_token)
        request_id = request_id or uuid.uuid4().hex
        history = self.store.list_messages(dashboard_id, user, limit=self.config.history_limit)
        llm_messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_prompt(dashboard, catalog)}]
        for message in history:
            if message.role in ("user", "assistant") and message.content:
                llm_messages.append({"role": message.role, "content": message.content})
        llm_messages.append({"role": "user", "content": text})
        runtime = ToolRuntime(self, dashboard, user, databricks_token, catalog)
        schemas = tool_schemas()
        reply = ""
        for _ in range(max(1, self.config.max_tool_rounds)):
            response: LlmResponse = self.llm.complete(
                llm_messages,
                schemas,
                user=user,
                app_name=self.config.app_name,
                databricks_token=databricks_token,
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
            for call in calls:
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
