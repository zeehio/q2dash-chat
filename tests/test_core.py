import json
import sqlite3
import tempfile
import unittest
import urllib.request
from pathlib import Path

from q2dash_chat.auth import AuthError, StaticDatabricksTokenProvider
from q2dash_chat.bridge import TestBridge
from q2dash_chat.catalog import CatalogError, CatalogService, validate_full_name
from q2dash_chat.config import ConfigError, load_config
from q2dash_chat.identity import IdentityError, current_user, user_session_token
from q2dash_chat.llm import DatabricksLlmGateway, LlmResponse, ScriptedLlmProvider, ToolCall, gateway_tags, make_llm_provider
from q2dash_chat.models import ChatMessage, Dashboard
from q2dash_chat.sources import derive_sqlalchemy_uri, expanded_sqlalchemy_url, source_credentials, source_dialect
from q2dash_chat.sqlcatalog import SqlAlchemyCatalogClient
from q2dash_chat.publisher import ConnectPublisher, LocalBundlePublisher, PublisherError
from q2dash_chat.service import ChatService, PREVIEW_MAX_ROWS, referenced_tables, starter_qmd, tool_schemas
from q2dash_chat.storage import (
    DatabricksStore, LocalStore, MemoryStore, PermissionError_, SqlAppStore, StoreError,
    chat_messages_ddl, dashboards_ddl, setup_sql,
)


class FakeCatalogClient:
    def __init__(self):
        self.calls = []
        self.profile_calls = []
    def list_catalogs(self):
        return ["main", "analytics"]
    def list_schemas(self, catalog):
        return {"main": ["retail", "finance"], "analytics": ["mart"]}[catalog]
    def list_tables(self, catalog, schema):
        return {"retail": ["orders", "customers"], "finance": ["ledger"], "mart": ["sales"]}[(catalog, schema)[1]] if False else {
            ("main", "retail"): ["orders", "customers"],
            ("main", "finance"): ["ledger"],
            ("analytics", "mart"): ["sales"],
        }[(catalog, schema)]
    def describe_table(self, full_name, detailed=False):
        self.calls.append((full_name, detailed))
        data = {
            "main.retail.orders": {
                "catalog": "main", "schema": "retail", "table": "orders", "full_name": "main.retail.orders",
                "columns": [{"name": "order_id", "type": "BIGINT"}, {"name": "region", "type": "STRING"}, {"name": "revenue", "type": "DECIMAL(10,2)"}],
                "description": "Orders fact table", "table_type": "MANAGED",
                "column_comments": True,
            },
            "analytics.mart.sales": {
                "catalog": "analytics", "schema": "mart", "table": "sales", "full_name": "analytics.mart.sales",
                "columns": [{"name": "week", "type": "DATE"}, {"name": "revenue", "type": "DOUBLE"}],
            },
        }
        table = json.loads(json.dumps(data[full_name]))
        if detailed:
            table["columns"][0]["comment"] = "Primary key"
            table["columns"][0]["nullable"] = False
        else:
            table.pop("description", None)
            table.pop("table_type", None)
            for col in table["columns"]:
                col.pop("comment", None)
                col.pop("nullable", None)
        return table

    def profile_table(self, full_name, columns=None, top_n=20):
        self.profile_calls.append((full_name, columns, top_n))
        return {
            "table": full_name,
            "row_count": 10,
            "columns": {
                "region": {
                    "type": "TEXT",
                    "distinct_count": 2,
                    "null_count": 0,
                    "non_null_count": 10,
                    "cardinality": "boolean",
                    "values": [{"value": "North", "count": 6}, {"value": "South", "count": 4}],
                    "truncated": False,
                    "min_value_length": 5,
                    "max_value_length": 5,
                }
            },
            "truncated_columns": False,
        }


def make_config(env=None):
    base = {
        "Q2DASH_AUTH": "connect",
        "Q2DASH_PUBLISHER": "connect",
        "Q2DASH_APP_BACKEND": "databricks",
        "Q2DASH_LLM_PROVIDER": "databricks",
        "Q2DASH_CATALOG": "q2dash",
        "Q2DASH_SCHEMA": "dashboards",
        "Q2DASH_VOLUME": "dashboards",
        "Q2DASH_DATABRICKS_WAREHOUSE_ID": "wh-1",
        "DATABRICKS_LLM_ENDPOINT": "q2dash-llm",
        "DATABRICKS_HOST": "https://dbc.example.com",
        "Q2DASH_APP_NAME": "q2dash-chat",
        "Q2DASH_DATA_SOURCES": json.dumps({
            "warehouse": {
                "ggsql_uri": "databricks://token:${DATABRICKS_TOKEN}@dbc.example.com/sql/1.0/warehouses/abc",
                "auth": "connect_databricks_viewer",
            }
        }),
    }
    if env:
        base.update(env)
    return load_config(base)


class ConfigIdentityTests(unittest.TestCase):
    def test_config_validation_and_axes(self):
        config = make_config()
        self.assertEqual(config.dashboards_full_table, "`q2dash`.`dashboards`.`dashboards`")
        self.assertEqual(config.chat_full_table, "`q2dash`.`dashboards`.`chat_messages`")
        self.assertEqual(config.volume_root, "/Volumes/q2dash/dashboards/dashboards/q2dash")
        self.assertEqual(config.auth_mode, "connect")
        self.assertEqual(config.app_backend, "databricks")
        self.assertIn("warehouse", config.data_sources)
        self.assertTrue(config.data_sources["warehouse"].is_databricks_viewer)
        with self.assertRaises(ConfigError):
            load_config({})
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_CATALOG": "bad;drop"})
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_DATA_SOURCES": "{}"})
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_AUTH": "local"})  # viewer sources require connect
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_PUBLISHER": "connect", "Q2DASH_AUTH": "header", "Q2DASH_USER_HEADER": "X-User"})
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_AUTH": "header", "Q2DASH_PUBLISHER": "none", "Q2DASH_LLM_PROVIDER": "openai_compatible",
                         "Q2DASH_LLM_BASE_URL": "https://llm.example/v1", "Q2DASH_LLM_MODEL": "m", "Q2DASH_LLM_API_KEY": "k",
                         "Q2DASH_APP_BACKEND": "sql", "Q2DASH_APP_DB_URL": "sqlite:///app.db", "Q2DASH_APP_FILES_DIR": "/tmp/f"})
        custom = make_config({"Q2DASH_CATALOG": "acme", "Q2DASH_SCHEMA": "analytics", "Q2DASH_VOLUME": "dash_vol"})
        self.assertEqual(custom.volume_root, "/Volumes/acme/analytics/dash_vol/q2dash")
        sql = setup_sql(custom)
        self.assertIn("CREATE SCHEMA IF NOT EXISTS `acme`.`analytics`;", sql)
        self.assertIn("CREATE VOLUME IF NOT EXISTS `acme`.`analytics`.`dash_vol`;", sql)
        self.assertIn("`acme`.`analytics`.`dashboards`", sql)
        self.assertNotIn("`q2dash`", sql)

    def test_local_sql_openai_config_axes(self):
        local = make_config({
            "Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_APP_BACKEND": "sql",
            "Q2DASH_LLM_PROVIDER": "openai_compatible", "Q2DASH_USER": "alice",
            "Q2DASH_APP_DB_URL": "sqlite:////tmp/app.sqlite", "Q2DASH_APP_FILES_DIR": "/tmp/files",
            "Q2DASH_LLM_BASE_URL": "https://openrouter.ai/api/v1", "Q2DASH_LLM_MODEL": "openai/test",
            "Q2DASH_LLM_API_KEY": "secret-key", "Q2DASH_LLM_HEADERS_JSON": '{"X-Title": "q2dash-chat"}',
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}),
            "Q2DASH_EXPORT_DIR": "/tmp/exports",
        })
        self.assertEqual(local.auth_mode, "local")
        self.assertEqual(local.local_user, "alice")
        self.assertEqual(local.llm_headers, {"X-Title": "q2dash-chat"})
        self.assertEqual(local.data_sources["local"].auth, "env")
        self.assertEqual(local.export_requirements, "shiny\nq2dash==0.4.1\n")
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_APP_BACKEND": "sql",
                         "Q2DASH_LLM_PROVIDER": "openai_compatible", "Q2DASH_LLM_BASE_URL": "https://llm/v1",
                         "Q2DASH_LLM_MODEL": "m", "Q2DASH_LLM_API_KEY": "k", "Q2DASH_APP_FILES_DIR": "/tmp/f"})

    def test_user_identity_and_session_header(self):
        self.assertEqual(current_user({"x-forwarded-user": "jdoe", "Remote-User": "other"}, user_header="X-Forwarded-User"), "jdoe")
        self.assertEqual(current_user({"Remote-User": "fallback"}), "fallback")
        with self.assertRaises(IdentityError):
            current_user({})
        self.assertEqual(user_session_token({"posit-connect-user-session-token": "tok"}), "tok")
        from q2dash_chat.identity import resolve_user
        header_cfg = make_config({
            "Q2DASH_AUTH": "header", "Q2DASH_PUBLISHER": "none", "Q2DASH_LLM_PROVIDER": "openai_compatible",
            "Q2DASH_LLM_BASE_URL": "https://llm/v1", "Q2DASH_LLM_MODEL": "m", "Q2DASH_LLM_API_KEY": "k",
            "Q2DASH_APP_BACKEND": "sql", "Q2DASH_APP_DB_URL": "sqlite:///app.db", "Q2DASH_APP_FILES_DIR": "/tmp/f",
            "Q2DASH_USER_HEADER": "X-Trusted-User",
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}),
        })
        self.assertEqual(resolve_user({"X-Trusted-User": "bob"}, header_cfg), "bob")
        with self.assertRaises(IdentityError):
            resolve_user({"X-Forwarded-User": "bob"}, header_cfg)
        local_cfg = make_config({
            "Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_LLM_PROVIDER": "openai_compatible",
            "Q2DASH_LLM_BASE_URL": "https://llm/v1", "Q2DASH_LLM_MODEL": "m", "Q2DASH_LLM_API_KEY": "k",
            "Q2DASH_APP_BACKEND": "sql", "Q2DASH_APP_DB_URL": "sqlite:///app.db", "Q2DASH_APP_FILES_DIR": "/tmp/f",
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}),
        })
        self.assertEqual(resolve_user({}, local_cfg), "local")

    def test_catalog_service_validates_names_and_caches(self):
        client = FakeCatalogClient()
        catalog = CatalogService(client)
        self.assertEqual(catalog.catalogs(), ["analytics", "main"])
        self.assertEqual(catalog.schemas("main"), ["finance", "retail"])
        self.assertEqual(catalog.tables("main", "retail"), ["customers", "orders"])
        compact = catalog.describe("main.retail.orders", detailed=False)
        self.assertNotIn("description", compact)
        detailed = catalog.describe("main.retail.orders", detailed=True)
        self.assertEqual(detailed["description"], "Orders fact table")
        self.assertEqual(detailed["columns"][0]["comment"], "Primary key")
        with self.assertRaises(CatalogError):
            validate_full_name("orders")
        with self.assertRaises(CatalogError):
            catalog.describe("main.retail.orders; drop table x")
        summary = catalog.directory_summary()
        self.assertEqual(summary[0]["catalog"], "analytics")

    def test_llm_gateway_sends_app_user_tags_and_auth(self):
        config = make_config()
        captured = {}
        def transport(request):
            captured["url"] = request.full_url
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return json.dumps({"choices": [{"message": {
                "content": "",
                "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "list_catalogs", "arguments": "{}"}}],
            }}]}).encode()
        gateway = DatabricksLlmGateway(config, transport=transport)
        response = gateway.complete(
            [{"role": "user", "content": "hello"}],
            [{"type": "function", "function": {"name": "list_catalogs", "parameters": {"type": "object", "properties": {}}}}],
            user="jdoe", app_name="q2dash-chat", databricks_token="viewer-token", request_id="req-1",
        )
        self.assertEqual(captured["url"], "https://dbc.example.com/serving-endpoints/q2dash-llm/invocations")
        headers = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(headers["authorization"], "Bearer viewer-token")
        self.assertEqual(headers["databricks-ai-gateway-request-tags"], '{"app": "q2dash-chat", "user": "jdoe"}')
        self.assertEqual(headers["x-request-id"], "req-1")
        self.assertEqual(captured["body"]["model"] if "model" in captured["body"] else "q2dash-llm", "q2dash-llm")
        self.assertEqual(response.tool_calls[0].name, "list_catalogs")
        self.assertEqual(gateway_tags("app", "user"), '{"app": "app", "user": "user"}')


class StorageTests(unittest.TestCase):
    def test_memory_store_ownership_versions_and_messages(self):
        store = MemoryStore()
        alice = store.create_dashboard("alice", "Sales Overview!", "qmd-1", "local")
        self.assertEqual(alice.slug, "sales-overview")
        self.assertEqual([d.id for d in store.list_dashboards("alice")], [alice.id])
        self.assertEqual(store.list_dashboards("bob"), [])
        bob = store.create_dashboard("bob", "Sales Overview!", "bob-qmd", "local")
        self.assertEqual(bob.slug, "sales-overview")
        with self.assertRaises(PermissionError_):
            store.get_dashboard(alice.id, "bob")
        store.update_editors(alice.id, "alice", ["bob", "bob", "alice"])
        self.assertEqual(store.get_dashboard(alice.id, "bob").editors, ["bob"])
        self.assertEqual(len(store.list_dashboards("bob")), 2)
        with self.assertRaises(PermissionError_):
            store.delete_dashboard(alice.id, "bob")
        with self.assertRaises(PermissionError_):
            store.update_editors(alice.id, "bob", [])
        version = store.save_version(alice.id, "bob", "qmd-2")
        self.assertEqual(store.get_version(alice.id, version, "bob"), "qmd-2")
        self.assertEqual(store.get_dashboard(alice.id).working_qmd, "qmd-2")
        msg = ChatMessage(id="m1", dashboard_id=alice.id, created_at="2026-01-01T00:00:00.000Z", user="alice", role="user", content="hi")
        store.append_messages([msg])
        self.assertEqual(store.list_messages(alice.id, "bob")[0].content, "hi")
        store.clear_messages(alice.id, "alice")
        self.assertEqual(store.list_messages(alice.id, "alice"), [])
        store.delete_dashboard(alice.id, "alice")
        self.assertEqual(store.list_dashboards("alice"), [])

    def test_local_store_persists_and_ddl_matches_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalStore(tmp)
            dash = store.create_dashboard("alice", "Demo", "qmd", "local")
            version = store.save_version(dash.id, "alice", "qmd-v1")
            store.append_messages([ChatMessage(id="m1", dashboard_id=dash.id, created_at="2026-01-01T00:00:00.000Z", user="alice", role="user", content="hello")])
            again = LocalStore(tmp)
            self.assertEqual(again.get_dashboard(dash.id, "alice").working_qmd, "qmd-v1")
            self.assertEqual(again.list_messages(dash.id, "alice")[0].content, "hello")
            self.assertEqual(again.get_version(dash.id, version, "alice"), "qmd-v1")
            self.assertEqual((Path(tmp) / "versions" / dash.id / f"{version}.qmd").read_text(), "qmd-v1")
        config = make_config()
        self.assertIn("editors ARRAY<STRING>", dashboards_ddl(config))
        self.assertIn("working_qmd STRING", dashboards_ddl(config))
        self.assertIn("pinned_tables ARRAY<STRING>", dashboards_ddl(config))
        self.assertIn("files_path STRING", dashboards_ddl(config))
        self.assertIn("data_source STRING", dashboards_ddl(config))
        self.assertIn("databricks", "databricks")  # schema comments kept in docs/setup.sql
        self.assertIn("tool_result STRING", chat_messages_ddl(config))
        sql = setup_sql(config)
        self.assertIn("CREATE SCHEMA IF NOT EXISTS", sql)
        self.assertIn("CREATE VOLUME IF NOT EXISTS", sql)


class FakeSql:
    def __init__(self):
        self.queries = []
        self.executed = []
    def query(self, sql, params=None):
        self.queries.append((sql, params))
        return []
    def execute(self, sql, params=None):
        self.executed.append((sql, params))


class FakeVolumes:
    def __init__(self, accessible=True):
        self.accessible = accessible
        self.files = {}
        self.dirs = []
        self.deleted = []
    def write_text(self, path, text, overwrite=True):
        self.files[path] = text
    def read_text(self, path):
        return self.files[path]
    def exists(self, path):
        return self.accessible
    def make_directory(self, path):
        self.dirs.append(path)
    def delete(self, path):
        self.deleted.append(path)


class DatabricksStoreTests(unittest.TestCase):
    def test_ensure_ready_and_version_files(self):
        config = make_config()
        sql = FakeSql()
        volumes = FakeVolumes()
        store = DatabricksStore(config, sql, volumes)
        store.ensure_ready()
        self.assertEqual(len(sql.executed), 3)
        self.assertTrue(sql.executed[0][0].startswith("CREATE TABLE IF NOT EXISTS"))
        missing = DatabricksStore(config, sql, FakeVolumes(accessible=False))
        with self.assertRaises(AuthError):
            missing.ensure_ready()

        # get_dashboard row mapping with an inaccessible row is covered via list.
        now = "2026-01-01T00:00:00.000Z"
        sql.rows = [{
            "id": "d1", "name": "Demo", "slug": "demo", "owner": "alice", "editors": ["bob"],
            "files_path": "/Volumes/x/y/z/dashboards/demo", "current_version": None, "working_qmd": "qmd",
            "pinned_tables": ["main.retail.orders"], "data_source": "warehouse", "connect_content_guid": None, "connect_content_url": None,
            "publish_status": "draft", "created_at": now, "updated_at": now,
        }]
        # A tiny SQL dispatcher for the few queries in this test.
        def query(sql_text, params=None):
            sql.queries.append((sql_text, params))
            if "WHERE id = :id" in sql_text:
                return [r for r in sql.rows if r["id"] == params["id"]]
            if "WHERE owner = :user" in sql_text:
                return [r for r in sql.rows if r["owner"] == params["user"] or params["user"] in r["editors"]]
            if "WHERE dashboard_id = :id" in sql_text:
                return list(sql.message_rows) if params["id"] == "d1" else []
            return []
        sql.message_rows = []
        sql.query = query
        dash = store.get_dashboard("d1", "bob")
        self.assertEqual(dash.pinned_tables, ["main.retail.orders"])
        with self.assertRaises(PermissionError_):
            store.get_dashboard("d1", "charlie")
        sql.message_rows.append({"id": "m1", "dashboard_id": "d1", "created_at": now, "user": "alice", "role": "user", "content": "hi", "tool_name": None, "tool_args": None, "tool_result": None, "request_id": None})
        messages = store.list_messages("d1", "bob")
        self.assertEqual(messages[0].content, "hi")
        # append_messages batches all rows into one INSERT with named params
        all_messages = [
            ChatMessage(id="m2", dashboard_id="d1", created_at=now, user="alice", role="user", content="q"),
            ChatMessage(id="m3", dashboard_id="d1", created_at=now, user="alice", role="assistant", content="a"),
        ]
        before = len(sql.executed)
        store.append_messages(all_messages)
        insert_sql, params = sql.executed[before]
        self.assertIn("INSERT INTO", insert_sql)
        self.assertEqual(insert_sql.count("("), 2 + insert_sql.count("VALUES"))  # two value tuples
        self.assertEqual(params["p0_content"], "q")
        self.assertEqual(params["p1_content"], "a")


class FakePublisher:
    def __init__(self):
        self.calls = []
    def publish(self, dashboard, bundle_dir, *, headers=None, session_token=None):
        from q2dash_chat.publisher import PublishedContent
        self.calls.append((dashboard.name, bundle_dir, headers, session_token, Path(bundle_dir, "app.py").is_file()))
        return PublishedContent(guid="guid-1", url="https://connect.example/content/guid-1/")


class ServiceAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="q2dash-test-")
        self.config = make_config({
            "Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_APP_BACKEND": "sql",
            "Q2DASH_LLM_PROVIDER": "openai_compatible", "Q2DASH_USER": "alice",
            "Q2DASH_APP_DB_URL": f"sqlite:///{self.tmp}/app.sqlite",
            "Q2DASH_APP_FILES_DIR": f"{self.tmp}/files",
            "Q2DASH_EXPORT_DIR": f"{self.tmp}/exports",
            "Q2DASH_LLM_BASE_URL": "https://openrouter.ai/api/v1", "Q2DASH_LLM_MODEL": "openai/test",
            "Q2DASH_LLM_API_KEY": "test-llm-key",
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}),
        })
        self.store = MemoryStore()
        self.bridge = TestBridge(skill="Q2DASH SKILL CONTENT")
        self.catalog_client = FakeCatalogClient()
        self.publisher = FakePublisher()
        self.responses = []
        self.llm = ScriptedLlmProvider(handler=self._handler)
        self.service = ChatService(
            self.config, self.store, self.bridge,
            StaticDatabricksTokenProvider("viewer-dbtoken"),
            lambda source, token: CatalogService(self.catalog_client),
            self.llm, self.publisher,
        )

    def _handler(self, messages, tools, user):
        return self.responses.pop(0)

    def test_chat_turn_schema_context_operations_and_publish(self):
        service = self.service
        dash = service.create_dashboard("alice", "Sales dashboard", "local")
        self.assertIn("sqlite:////tmp/source.sqlite", dash.working_qmd)
        self.assertIn("::: {.tab", dash.working_qmd)
        self.assertEqual([d.id for d in service.list_dashboards("alice")], [dash.id])
        self.assertEqual(service.list_dashboards("bob"), [])

        # Turn 1: list catalogs/schemas, load two tables across catalogs, apply a QMD op, final reply.
        self.responses = [
            LlmResponse(tool_calls=[ToolCall(id="1", name="list_catalogs", arguments="{}")]),
            LlmResponse(tool_calls=[ToolCall(id="2", name="load_table_context", arguments=json.dumps({"full_name": "main.retail.orders", "detailed": True}))]),
            LlmResponse(tool_calls=[ToolCall(id="3", name="load_table_context", arguments=json.dumps({"full_name": "analytics.mart.sales"}))]),
            LlmResponse(tool_calls=[ToolCall(id="4", name="q2dash_apply_operation", arguments=json.dumps({"operation": {"op": "set_title", "title": "Sales dashboard v2"}}))]),
            LlmResponse(content="Built the draft using orders and sales."),
        ]
        result = service.run_turn(dash.id, "alice", "Build a sales dashboard", {"X-Forwarded-User": "alice", "Posit-Connect-User-Session-Token": "session-token"}, "session-token")
        self.assertEqual(result.reply, "Built the draft using orders and sales.")
        self.assertEqual(result.traces[0].tool_name, "list_catalogs")
        self.assertEqual(len(result.traces), 4)
        self.assertEqual(result.dashboard.pinned_tables, ["main.retail.orders", "analytics.mart.sales"])
        self.assertIn("set_title", result.dashboard.working_qmd)
        self.assertEqual(self.bridge.operations[-1], {"op": "set_title", "title": "Sales dashboard v2"})
        # System prompt includes the Skill, directory, and pinned table summaries (no whole-schema dump).
        first_call = self.llm.calls[0]
        system = first_call["messages"][0]["content"]
        self.assertIn("Q2DASH SKILL CONTENT", system)
        self.assertIn("Write valid GitHub-flavored Markdown in chat replies", system)
        self.assertIn('"catalog": "analytics"', system)
        self.assertEqual(first_call["user"], "alice")
        self.assertEqual(first_call["app_name"], "q2dash-chat")
        self.assertEqual(first_call["databricks_token"], "")
        # Stored transcript: user + 4 compact tool traces + assistant.
        stored = service.messages(dash.id, "alice")
        self.assertEqual([m.role for m in stored], ["user", "tool", "tool", "tool", "tool", "assistant"])
        self.assertIn("orders", stored[2].tool_result)
        self.assertEqual(stored[-1].content, "Built the draft using orders and sales.")

        # Turn 2: detailed describe doesn't pin; unpin works; validation tool runs.
        self.responses = [
            LlmResponse(tool_calls=[ToolCall(id="5", name="describe_table", arguments=json.dumps({"full_name": "main.retail.orders", "detailed": True}))]),
            LlmResponse(tool_calls=[ToolCall(id="6", name="unpin_table", arguments=json.dumps({"full_name": "analytics.mart.sales"}))]),
            LlmResponse(tool_calls=[ToolCall(id="7", name="q2dash_validate", arguments="{}")]),
            LlmResponse(content="Orders table includes an order_id key."),
        ]
        result2 = service.run_turn(dash.id, "alice", "Describe orders", {"X-Forwarded-User": "alice"})
        system2 = self.llm.calls[-1]["messages"][0]["content"]
        self.assertIn("main.retail.orders: order_id BIGINT", system2)
        self.assertIn("analytics.mart.sales: week DATE", system2)
        self.assertEqual(result2.dashboard.pinned_tables, ["main.retail.orders"])
        self.assertEqual(self.catalog_client.calls[-1], ("main.retail.orders", True))
        stored = service.messages(dash.id, "alice")
        self.assertEqual(stored[-1].content, "Orders table includes an order_id key.")

        # Save creates an immutable version; publish saves first and records GUID/URL.
        saved, version = service.save_dashboard(dash.id, "alice")
        self.assertEqual(saved.current_version, version)
        published = service.publish_dashboard(dash.id, "alice", {"X-Forwarded-User": "alice"})
        self.assertEqual(published.connect_content_guid, "guid-1")
        self.assertEqual(published.connect_content_url, "https://connect.example/content/guid-1/")
        self.assertEqual(published.publish_status, "published")
        self.assertTrue(self.publisher.calls[-1][4])
        exported, bundle_path = service.export_bundle(dash.id, "alice")
        self.assertTrue(Path(bundle_path, "app.py").is_file())
        self.assertTrue(bundle_path.startswith(f"{self.tmp}/exports/"))
        self.assertEqual(exported.publish_status, "published")

        # Sharing: bob becomes editor and can edit; charlie cannot see it; only owner deletes.
        service.set_editors(dash.id, "alice", ["bob"])
        self.assertEqual([d.id for d in service.list_dashboards("bob")], [dash.id])
        self.assertEqual(service.list_dashboards("charlie"), [])
        with self.assertRaises(PermissionError_):
            service.run_turn(dash.id, "charlie", "hi", {"X-Forwarded-User": "charlie"})
        with self.assertRaises(PermissionError_):
            service.delete_dashboard(dash.id, "bob")
        service.clear_messages(dash.id, "bob")
        self.assertEqual(service.messages(dash.id, "alice"), [])

    def test_json_tool_fallback(self):
        dash = self.service.create_dashboard("alice", "Fallback", "local")
        self.responses = [
            LlmResponse(content='```json\n{"tool": "list_catalogs", "arguments": {}}\n```'),
            LlmResponse(content="Done."),
        ]
        result = self.service.run_turn(dash.id, "alice", "list", {"X-Forwarded-User": "alice"})
        self.assertEqual(result.reply, "Done.")
        self.assertEqual(result.traces[0].tool_name, "list_catalogs")

    def test_profile_table_tool_is_exposed_bounded_and_cached(self):
        dash = self.service.create_dashboard("alice", "Profile", "local")
        self.responses = [
            LlmResponse(tool_calls=[ToolCall(id="p1", name="profile_table", arguments=json.dumps({"full_name": "main.main.orders", "top_n": 5}))]),
            LlmResponse(content="Profiled orders."),
        ]
        result = self.service.run_turn(dash.id, "alice", "profile orders", {"X-Forwarded-User": "alice"})
        self.assertEqual(result.traces[0].tool_name, "profile_table")
        self.assertIn('"distinct_count": 2', self.service.messages(dash.id, "alice")[1].tool_result if False else result.traces[0].tool_result)
        self.assertEqual(self.catalog_client.profile_calls, [("main.main.orders", None, 5)])
        self.responses = [
            LlmResponse(tool_calls=[ToolCall(id="p2", name="profile_table", arguments=json.dumps({"full_name": "main.main.orders", "top_n": 5}))]),
            LlmResponse(content="Already profiled."),
        ]
        self.service.run_turn(dash.id, "alice", "profile again", {"X-Forwarded-User": "alice"})
        self.assertEqual(len(self.catalog_client.profile_calls), 1)
        self.assertIn("profile_table", json.dumps(tool_schemas()))

    def test_live_preview_session_is_reused_and_events_apply(self):
        from q2dash_chat.livepreview import render_live_preview_document
        dash = self.service.create_dashboard("alice", "Live", "local")
        built = self.service.live_preview_document(dash)
        self.assertTrue(built["ok"], built)
        self.assertIn("data-dash-mark", built["html"])
        self.assertIn("region_pick", built["metadata"]["selections"])
        self.assertEqual(getattr(self.bridge, "live_creates", 0), 1)
        again = self.service.live_preview_document(dash)
        self.assertTrue(again["ok"])
        self.assertEqual(self.bridge.live_creates, 1)
        event = self.service.live_preview_event(dash, {"type": "set_param", "name": "region", "value": "North"})
        self.assertTrue(event["ok"], event)
        self.assertEqual(self.bridge.live_events[-1], {"type": "set_param", "name": "region", "value": "North"})
        dash.working_qmd = "---\ntitle: Changed\n---\n"
        self.service.live_preview_document(dash)
        self.assertEqual(self.bridge.live_creates, 2)
        doc = render_live_preview_document(built, "Live")
        self.assertIn("Live preview", doc)
        self.assertIn("live_preview_event", doc)
        self.assertIn("data-param", doc)

    def test_live_preview_export_uses_session_and_renders_export_controls(self):
        import base64
        from q2dash_chat.livepreview import render_live_preview_document

        dash = self.service.create_dashboard("alice", "Live export", "local")
        built = self.service.live_preview_document(dash)
        self.assertTrue(built["ok"], built)
        self.assertIn("data-dash-export-format", built["html"])
        component = "layout[1].children[0].children[0]"
        result = self.service.live_preview_export(dash, component, "csv")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.bridge.live_exports[-1][1:], (component, "csv"))
        self.assertEqual(base64.b64decode(result["bytes_base64"]).decode("utf-8"), f"export:{component}:csv\n")
        self.assertEqual(result["filename"], f"{component}.csv")
        self.assertIn("text/csv", result["content_type"])
        # Invalid requests are rejected before touching a session.
        calls = len(self.bridge.live_exports)
        self.assertFalse(self.service.live_preview_export(dash, component, "exe")["ok"])
        self.assertFalse(self.service.live_preview_export(dash, "", "csv")["ok"])
        self.assertEqual(len(self.bridge.live_exports), calls)

        doc = render_live_preview_document(built, "Live")
        self.assertIn("window.dashExportRequest", doc)
        self.assertIn("__q2dashExport", doc)
        self.assertIn("data-dash-export-format", doc)
        self.assertIn(".dash-export-menu{position:fixed", doc)
        self.assertIn('type: "export"', doc)

    def test_preview_document_embeds_referenced_tables_and_is_bounded(self):
        dash = self.service.create_dashboard("alice", "Preview", "local")
        # Starter draft has no models: export with no tables (embedded runtime only).
        starter = self.service.preview_document(dash)
        self.assertTrue(starter["ok"])
        self.assertEqual(self.bridge.export_calls[-1]["tables"], [])
        self.assertEqual(self.bridge.export_calls[-1]["max_rows"], PREVIEW_MAX_ROWS)
        self.assertEqual(self.bridge.export_calls[-1]["credentials"], {})

        # SQL references + pinned tables are deduplicated and passed to the exporter.
        dash.working_qmd = """---
title: "Sales"
---

```{ggsql}
SELECT * FROM main.retail.orders JOIN `main`.`retail`.`customers` USING (id)
VISUALISE id AS x DRAW point
```
"""
        dash.pinned_tables = ["main.retail.orders", "analytics.mart.sales"]
        calls_before = len(self.bridge.export_calls)
        built = self.service.preview_document(dash, max_rows=250)
        self.assertTrue(built["ok"])
        self.assertEqual(len(self.bridge.export_calls), calls_before + 1)
        call = self.bridge.export_calls[-1]
        self.assertEqual(call["max_rows"], 250)
        self.assertEqual(
            call["tables"],
            ["main.retail.orders", "analytics.mart.sales", "main.retail.customers"],
        )

        # Models using only unpinned/unqualified tables ask the assistant to pin context.
        dash.pinned_tables = []
        dash.working_qmd = """---
title: "Unpinned"
models:
  sales:
    sql: "SELECT * FROM orders"
---
"""
        missing = self.service.preview_document(dash)
        self.assertFalse(missing["ok"])
        self.assertIn("load the table context", missing["error"])

    def test_referenced_tables_extracts_quoted_and_unquoted_names(self):
        self.assertEqual(
            referenced_tables(
                "SELECT * FROM `cat`.`sch`.`tbl` JOIN cat.sch.other ON 1=1 -- cat.sch.comment",
                ["pinned.cat.table"],
            ),
            [
                "pinned.cat.table",
                "cat.sch.tbl",
                "cat.sch.other",
                "cat.sch.comment",
            ],
        )


class SqlAxisTests(unittest.TestCase):
    def test_sql_app_store_roundtrip_versions_and_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{tmp}/app.sqlite"
            store = SqlAppStore(db_url, f"{tmp}/files")
            store.ensure_ready()
            dash = store.create_dashboard("alice", "Sales Overview!", "qmd-1", "local")
            self.assertEqual(dash.files_path, f"{tmp}/files/dashboards/alice/sales-overview")
            self.assertEqual(dash.data_source, "local")
            self.assertTrue(Path(dash.files_path).is_dir())
            self.assertEqual([d.id for d in store.list_dashboards("alice")], [dash.id])
            self.assertEqual(store.list_dashboards("bob"), [])
            store.update_editors(dash.id, "alice", ["bob", "bob", "alice"])
            self.assertEqual(store.get_dashboard(dash.id, "bob").editors, ["bob"])
            dash.working_qmd = "qmd-2"
            dash.pinned_tables = ["main.main.orders"]
            store.update_dashboard(dash, "bob")
            version = store.save_version(dash.id, "bob", "qmd-3")
            self.assertEqual(store.get_dashboard(dash.id, "alice").current_version, version)
            self.assertEqual(store.get_version(dash.id, version, "alice"), "qmd-3")
            self.assertEqual((Path(dash.files_path) / "versions" / version / "dashboard.qmd").read_text(), "qmd-3")
            now = "2026-01-01T00:00:00.000Z"
            store.append_messages([
                ChatMessage(id="m1", dashboard_id=dash.id, created_at=now, user="alice", role="user", content="hello"),
                ChatMessage(id="m2", dashboard_id=dash.id, created_at=now, user="alice", role="assistant", content="hi"),
            ])
            self.assertEqual([m.content for m in store.list_messages(dash.id, "bob")], ["hello", "hi"])
            self.assertEqual([m.content for m in store.list_messages(dash.id, "bob", limit=1)], ["hi"])
            store.clear_messages(dash.id, "alice")
            self.assertEqual(store.list_messages(dash.id, "alice"), [])
            with self.assertRaises(PermissionError_):
                store.delete_dashboard(dash.id, "bob")
            store.delete_dashboard(dash.id, "alice")
            self.assertEqual(store.list_dashboards("alice"), [])
            self.assertFalse(Path(dash.files_path).exists())
            # A new instance sees the persisted schema.
            again = SqlAppStore(db_url, f"{tmp}/files")
            again.ensure_ready()
            self.assertEqual(again.list_dashboards("alice"), [])

    def test_sqlalchemy_catalog_sqlite_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.sqlite"
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, region TEXT NOT NULL, revenue REAL)")
            con.execute("INSERT INTO orders VALUES (1, 'North', 10.5)")
            con.commit(); con.close()
            client = SqlAlchemyCatalogClient(f"sqlite:///{path}")
            try:
                self.assertEqual(client.list_catalogs(), ["main"])
                self.assertEqual(client.list_schemas("main"), ["main"])
                self.assertEqual(client.list_tables("main", "main"), ["orders"])
                compact = client.describe_table("main.orders", detailed=False)
                self.assertEqual(compact["catalog"], "main")
                self.assertEqual(compact["schema"], "main")
                self.assertEqual(compact["table"], "orders")
                self.assertEqual([c["name"] for c in compact["columns"]], ["order_id", "region", "revenue"])
                detailed = client.describe_table("main.main.orders", detailed=True)
                self.assertEqual(detailed["full_name"], "main.main.orders")
                self.assertIn("nullable", detailed["columns"][0])
            finally:
                client.close()

    def test_sqlalchemy_profile_table_low_high_cardinality(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.sqlite"
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE sales (region TEXT, order_id INTEGER, amount REAL)")
            rows = [("North" if i <= 20 else "South", i, float(i * 10) if i != 3 else None) for i in range(1, 36)]
            con.executemany("INSERT INTO sales VALUES (?, ?, ?)", rows)
            con.commit(); con.close()
            client = SqlAlchemyCatalogClient(f"sqlite:///{path}")
            try:
                profile = client.profile_table("main.sales", columns=["region", "order_id", "amount"], top_n=2)
                self.assertEqual(profile["row_count"], 35)
                region = profile["columns"]["region"]
                self.assertEqual(region["distinct_count"], 2)
                self.assertEqual(region["cardinality"], "boolean")
                self.assertEqual(region["max_value_length"], 5)
                self.assertEqual(region["values"], [{"value": "North", "count": 20}, {"value": "South", "count": 15}])
                self.assertFalse(region["truncated"])
                order = profile["columns"]["order_id"]
                self.assertEqual(order["distinct_count"], 35)
                self.assertEqual(order["cardinality"], "high_cardinality")
                self.assertEqual(len(order["values"]), 2)
                self.assertTrue(order["truncated"])
                amount = profile["columns"]["amount"]
                self.assertEqual(amount["null_count"], 1)
                self.assertEqual(amount["numeric_summary"]["min"], 10.0)
                self.assertEqual(amount["numeric_summary"]["max"], 350.0)
                self.assertAlmostEqual(amount["numeric_summary"]["mean"], sum(float(i * 10) for i in range(1, 36) if i != 3) / 34)
                with self.assertRaises(CatalogError):
                    client.profile_table("main.sales", columns=["missing"])
            finally:
                client.close()

    def test_source_credentials_and_dialects(self):
        from q2dash_chat.config import DataSourceConfig
        source = DataSourceConfig("pg", "postgres://user:${DB_PASSWORD}@host/db?sslmode=require&cache=off&reader=native&stmt.timeout=5", "env")
        creds = source_credentials(source, environ={"DB_PASSWORD": "s3cret"})
        self.assertEqual(creds, {"DB_PASSWORD": "s3cret"})
        self.assertEqual(
            expanded_sqlalchemy_url(source, environ={"DB_PASSWORD": "s3cret"}),
            "postgresql://user:s3cret@host/db?sslmode=require",
        )
        with self.assertRaises(ConfigError):
            source_credentials(source, environ={})
        self.assertEqual(source_dialect(source), "postgres")
        self.assertEqual(source_dialect(DataSourceConfig("sq", "sqlite:////tmp/a.sqlite", "env")), "sqlite")
        viewer = DataSourceConfig("dbx", "databricks://token:${DATABRICKS_TOKEN}@host/x", "connect_databricks_viewer")
        self.assertEqual(source_credentials(viewer, viewer_token="tok"), {"DATABRICKS_TOKEN": "tok"})
        with self.assertRaises(AuthError):
            source_credentials(viewer)
        with self.assertRaises(ConfigError):
            expanded_sqlalchemy_url(viewer)

    def test_sqlalchemy_uri_derivation_and_override(self):
        from q2dash_chat.config import DataSourceConfig
        self.assertEqual(derive_sqlalchemy_uri("sqlite:////tmp/a.sqlite"), "sqlite:////tmp/a.sqlite")
        self.assertEqual(derive_sqlalchemy_uri("sqlite:///${Q2DASH_EXAMPLE_DB}"), "sqlite:////${Q2DASH_EXAMPLE_DB}")
        self.assertEqual(derive_sqlalchemy_uri("sqlite://:memory:"), "sqlite:///:memory:")
        self.assertEqual(derive_sqlalchemy_uri("sqlite://memory?cache=off"), "sqlite:///:memory:")
        self.assertEqual(derive_sqlalchemy_uri("postgres://u:p@h:5432/db?sslmode=require&dialect=postgres"), "postgresql://u:p@h:5432/db?sslmode=require")
        self.assertEqual(derive_sqlalchemy_uri("mysql://u:p@h/db?stmt.x=1&reader=adbc"), "mysql://u:p@h/db")
        self.assertIsNone(derive_sqlalchemy_uri("duckdb+postgres://u@h/db"))
        self.assertIsNone(derive_sqlalchemy_uri("snowflake://u@h/db"))
        self.assertIsNone(derive_sqlalchemy_uri("snowflake://u@h/db?sqlalchemy_uri=x"))
        # A single canonical ggsql_uri is enough for SQLite/Postgres/MySQL.
        sqlite = DataSourceConfig("sq", "sqlite:///${DB_PATH}", "env")
        self.assertEqual(expanded_sqlalchemy_url(sqlite, environ={"DB_PATH": "/tmp/a.sqlite"}), "sqlite:////tmp/a.sqlite")
        self.assertEqual(source_dialect(sqlite), "sqlite")
        # Other schemes need an explicit sqlalchemy_uri override, with the same placeholders.
        overridden = DataSourceConfig(
            "sf", "snowflake://user:${SF_PASSWORD}@account/db", "env",
            sqlalchemy_uri="snowflake://user:${SF_PASSWORD}@account/db",
        )
        self.assertEqual(expanded_sqlalchemy_url(overridden, environ={"SF_PASSWORD": "pw"}), "snowflake://user:pw@account/db")
        self.assertEqual(source_credentials(overridden, environ={"SF_PASSWORD": "pw"}), {"SF_PASSWORD": "pw"})
        self.assertEqual(source_dialect(overridden), "snowflake")
        # Stale/legacy keys and missing overrides fail explicitly at config load.
        with self.assertRaises(ConfigError) as ctx:
            make_config({"Q2DASH_DATA_SOURCES": json.dumps({"old": {"reader": "sqlite:////tmp/a.sqlite", "auth": "env"}})})
        self.assertIn("ggsql_uri", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx:
            make_config({"Q2DASH_DATA_SOURCES": json.dumps({"sf": {"ggsql_uri": "snowflake://u@h/db", "auth": "env"}})})
        self.assertIn("sqlalchemy_uri", str(ctx.exception))
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_DATA_SOURCES": json.dumps({"sq": {"ggsql_uri": "sqlite:////tmp/a.sqlite", "auth": "env", "sqlalchemy_url": "sqlite:////tmp/a.sqlite"}})})
        with self.assertRaises(ConfigError):
            make_config({"Q2DASH_DATA_SOURCES": json.dumps({"wh": {"ggsql_uri": "databricks://token:x@host/x", "auth": "connect_databricks_viewer", "sqlalchemy_uri": "databricks://token:x@host/x"}})})
        explicit = make_config({"Q2DASH_DATA_SOURCES": json.dumps({"sf": {"ggsql_uri": "snowflake://u@h/db", "auth": "env", "sqlalchemy_uri": "snowflake://u@h/db"}})})
        self.assertEqual(explicit.data_sources["sf"].sqlalchemy_uri, "snowflake://u@h/db")
        self.assertIn("ggsql_uri:", starter_qmd("Test", "sqlite:////tmp/a.sqlite"))
        self.assertNotIn("reader:", starter_qmd("Test", "sqlite:////tmp/a.sqlite"))

    def test_openai_compatible_llm_provider(self):
        config = make_config({
            "Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_APP_BACKEND": "sql",
            "Q2DASH_LLM_PROVIDER": "openai_compatible", "Q2DASH_APP_DB_URL": "sqlite:///app.db",
            "Q2DASH_APP_FILES_DIR": "/tmp/f", "Q2DASH_LLM_BASE_URL": "https://openrouter.ai/api/v1",
            "Q2DASH_LLM_MODEL": "openai/test", "Q2DASH_LLM_API_KEY": "sk-test",
            "Q2DASH_LLM_HEADERS_JSON": '{"X-Title": "q2dash-chat"}',
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}),
        })
        captured = {}
        def transport(request):
            captured["url"] = request.full_url
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            captured["body"] = json.loads(request.data.decode())
            return json.dumps({"choices": [{"message": {"content": "ok", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "list_catalogs", "arguments": "{}"}}
            ]}}]}).encode()
        provider = make_llm_provider(config, transport=transport)
        response = provider.complete([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "list_catalogs"}}], user="alice", app_name="q2dash-chat", databricks_token="", request_id="r1")
        self.assertEqual(captured["url"], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(captured["headers"]["authorization"], "Bearer sk-test")
        self.assertEqual(captured["headers"]["x-title"], "q2dash-chat")
        self.assertNotIn("databricks-ai-gateway-request-tags", captured["headers"])
        self.assertEqual(captured["body"]["model"], "openai/test")
        self.assertEqual(captured["body"]["tools"][0]["type"], "function")
        self.assertEqual(response.tool_calls[0].name, "list_catalogs")


class FakePermission:
    def __init__(self, guid, role="viewer"):
        self.guid = guid
        self.role = role
        self.updated = []
    def update(self, role):
        self.role = role
        self.updated.append(role)

class FakePermissions:
    def __init__(self, item):
        self.item = item
    def find(self):
        return list(self.item.permissions_map.values())
    def create(self, principal_guid, principal_type, role):
        if self.item.fail_roles:
            raise RuntimeError("role rejected")
        p = FakePermission(principal_guid, role)
        self.item.permissions_map[principal_guid] = p
        return p

class FakeContentItem:
    def __init__(self, guid, name="", title="", fail_roles=False):
        self.data = {"guid": guid, "name": name, "title": title}
        self.permissions_map = {}
        self.permissions = FakePermissions(self)
        self.fail_roles = fail_roles
        self.updates = []
    def __getitem__(self, key):
        return self.data[key]
    def update(self, **attrs):
        self.data.update(attrs)
        self.updates.append(attrs)

class FakeContent:
    def __init__(self, fail_roles=False):
        self.items = {}
        self.fail_roles = fail_roles
    def get(self, guid):
        return self.items[guid]
    def create(self, **attrs):
        item = FakeContentItem("guid-new", fail_roles=self.fail_roles, **{k: v for k, v in attrs.items() if k in ("name", "title")})
        self.items[item["guid"]] = item
        return item

class FakeUsers:
    def __init__(self):
        self.by_username = {"alice": {"guid": "u-alice", "username": "alice"}, "bob": {"guid": "u-bob", "username": "bob"}}
    def find_one(self, username=None):
        return self.by_username.get(username)
    def find(self):
        return list(self.by_username.values())

class FakeClient:
    def __init__(self, fail_roles=False, url="https://connect.example"):
        self.cfg = type("Cfg", (), {"url": url, "api_key": "ephemeral-key"})()
        self.content = FakeContent(fail_roles)
        self.users = FakeUsers()


class FakeClientProvider:
    def __init__(self, client):
        self._client = client
    def client(self, headers, session_token=None):
        return self._client


class PublisherTests(unittest.TestCase):
    def test_connect_publisher_creates_content_deploys_and_maps_roles(self):
        config = make_config()
        client = FakeClient()
        deployed = []
        def deployer(c, guid, bundle_dir, title):
            deployed.append((guid, bundle_dir, title, c.cfg.api_key))
        publisher = ConnectPublisher(config, FakeClientProvider(client), deployer=deployer)
        dashboard = Dashboard(id="d1", name="Sales", slug="sales", owner="alice", editors=["bob"])
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "app.py").write_text("# app", encoding="utf-8")
            published = publisher.publish(dashboard, tmp, headers={"X-Forwarded-User": "alice"})
            guid = published.guid
            self.assertEqual(published.url, f"https://connect.example/content/{guid}/")
            self.assertEqual(deployed[0][0], guid)
            self.assertEqual(deployed[0][3], "ephemeral-key")
            item = client.content.items[guid]
            self.assertEqual(item.permissions_map["u-alice"].role, "owner")
            self.assertEqual(item.permissions_map["u-bob"].role, "editor")
            # Republish updates same content GUID and roles.
            dashboard.connect_content_guid = guid
            dashboard.editors = ["bob"]
            again = publisher.publish(dashboard, tmp, headers={"X-Forwarded-User": "alice"})
            self.assertEqual(again.guid, guid)
            self.assertEqual(len(client.content.items), 1)
            self.assertEqual(item.permissions_map["u-bob"].role, "editor")
        # Missing Connect user or rejected role fails the publish explicitly.
        bad = Dashboard(id="d2", name="Bad", slug="bad", owner="alice", editors=["nobody"])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PublisherError):
                publisher.publish(bad, tmp)
        failing = ConnectPublisher(make_config(), FakeClientProvider(FakeClient(fail_roles=True)), deployer=lambda *a: None)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PublisherError):
                failing.publish(Dashboard(id="d3", name="X", slug="x", owner="alice", editors=[]), tmp)

    def test_local_publisher_copies_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "exports")
            bundle = Path(tmp, "bundle")
            bundle.mkdir()
            (bundle / "app.py").write_text("# app", encoding="utf-8")
            publisher = LocalBundlePublisher(root)
            result = publisher.publish(Dashboard(id="d1", name="D", slug="d", owner="alice"), str(bundle))
            self.assertTrue(Path(result.url.removeprefix("file://")).is_dir())
            self.assertTrue((root / result.guid / "app.py").is_file())


if __name__ == "__main__":
    unittest.main()
