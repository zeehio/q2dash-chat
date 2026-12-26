"""Tests for checklist item 3: new components in chat & editor."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from q2dash_chat import suggestions as suggestions_mod
from q2dash_chat.app import create_app  # noqa: F401 - import smoke
from q2dash_chat.bridge import NativeQ2DashBridge
from q2dash_chat.config import load_config
from q2dash_chat.editor import EditorSession
from q2dash_chat.publisher import NoPublisher
from q2dash_chat.service import ChatService
from q2dash_chat.storage import SqlAppStore
from q2dash_chat.auth import StaticDatabricksTokenProvider
from q2dash_chat.llm import ScriptedLlmProvider


PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-image-bytes"


COMPONENTS_QMD = r'''---
title: "Components"
sources:
  local: { ggsql_uri: "sqlite://:memory:" }
dimensions:
  region: { from: "region" }
  channel: { from: "channel" }
  stage: { from: "stage" }
  group: { from: "group" }
params:
  region:
    type: select
    choices: [North, South]
    default: North
  groups:
    type: multi_select
    label: Groups
    choices: [A, B]
    default: []
selections:
  funnel_pick:
    from: funnel_1
    on: click
    dimensions: [stage]
    mode: toggle
    self: highlight
  pivot_pick:
    from: pivot_1
    on: click
    dimensions: [region, channel]
    mode: toggle
    self: highlight
  image_pick:
    from: image_1
    on: click
    dimensions: [group]
    mode: toggle
    self: highlight
models:
  sales:
    sql: "SELECT region, channel, group_name, revenue FROM sales"
  areas:
    sql: "SELECT x, y, w, h, group_name, label FROM area_source"
metrics:
  revenue: { model: sales, expr: "sum(revenue)", format: usd, label: Revenue }
---

::: {.tabs}
::: {.tab id="overview" title="Overview"}
::: {.gauge id="gauge_1" title="Revenue gauge" metric="revenue" min=0 max=100 col=1 row=1 w=3 h=4}
thresholds:
  - {to: 50, color: warning}
  - {to: 100, color: ok}
:::
::: {.funnel id="funnel_1" title="Sales funnel" selection_dimension="stage" col=4 row=1 w=4 h=4}
stages:
  - {metric: revenue, label: Revenue, value: rev}
:::
::: {.pivot id="pivot_1" title="Matrix" col=8 row=1 w=5 h=4}
model: sales
rows: [region]
columns: [channel]
values:
  - {column: revenue, agg: sum, label: Revenue, format: usd}
totals: both
:::
::: {.image id="image_1" src="assets/map.png" alt="Map" title="Map" col=1 row=5 w=4 h=3}
areas:
  - shape: rect
    x: 1
    y: 2
    w: 3
    h: 4
    label: Area
    selection: image_pick
    values: {group: A}
:::
::: {.button id="button_1" label="Reset" style="primary" col=5 row=5 w=2 h=1}
action: {type: set_param, name: region, value: North, mode: replace}
:::
:::
:::
'''


class FakeCatalog:
    def directory_summary(self):
        return [{"catalog": "main", "schemas": ["main"]}]

    def catalogs(self):
        return ["main"]

    def schemas(self, catalog):
        return ["main"] if catalog == "main" else []

    def tables(self, catalog, schema):
        return ["sales"] if catalog == "main" and schema == "main" else []

    def describe(self, full_name, detailed=False):
        return {"full_name": full_name, "columns": [{"name": "region", "type": "TEXT"}]}

    def profile_table(self, *args, **kwargs):
        return {}


class NewComponentEditorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="q2dash-new-comp-test-")
        self.config = load_config(
            {
                "Q2DASH_AUTH": "local",
                "Q2DASH_USER": "alice",
                "Q2DASH_PUBLISHER": "none",
                "Q2DASH_APP_BACKEND": "sql",
                "Q2DASH_LLM_PROVIDER": "openai_compatible",
                "Q2DASH_APP_DB_URL": f"sqlite:///{self.tmp}/app.sqlite",
                "Q2DASH_APP_FILES_DIR": f"{self.tmp}/files",
                "Q2DASH_EXPORT_DIR": f"{self.tmp}/exports",
                "Q2DASH_LLM_BASE_URL": "https://llm.example/v1",
                "Q2DASH_LLM_MODEL": "openai/test",
                "Q2DASH_LLM_API_KEY": "test-key",
                "Q2DASH_DATA_SOURCES": json.dumps(
                    {"local": {"ggsql_uri": "sqlite://:memory:", "auth": "env"}}
                ),
            }
        )
        self.store = SqlAppStore(
            self.config.app_db_url or "",
            self.config.app_files_dir or "",
            self.config.table_prefix,
        )
        self.store.ensure_ready()
        self.service = ChatService(
            self.config,
            self.store,
            NativeQ2DashBridge(),
            StaticDatabricksTokenProvider("token"),
            lambda source, token: FakeCatalog(),
            ScriptedLlmProvider(),
            NoPublisher(),
        )
        self.dash = self.service.create_dashboard("alice", "Components Test", "local")
        self.editor = EditorSession(self.service, "alice", persist_debounce=0)
        self.editor.open_dashboard(self.dash.id)

    def _load_components_qmd(self, qmd: str | None = None) -> None:
        seed, _created = self.service.save_uploaded_image(
            self.editor.dashboard,
            "alice",
            "map.png",
            PNG_BYTES,
            "image/png",
        )
        self.editor._assets_cache = None
        text = (qmd or COMPONENTS_QMD).replace("assets/map.png", seed.relative_path)
        ok = self.editor.commit_text(text, self.editor.revision, auto_suggest=False)
        self.assertTrue(ok)
        self.assertTrue(self.editor.inspect.get("valid"), self.editor.inspect.get("diagnostics"))

    def test_all_new_intents_are_accepted_and_have_specific_guidance(self):
        for kind, needle in [
            ("gauge", "thresholds"),
            ("funnel", "stages"),
            ("pivot", "totals"),
            ("image", "src"),
            ("button", "reset_selections"),
        ]:
            self.editor.start_intent(kind)
            prompt = self.editor.focus_prompt()
            self.assertIn(f"Add {kind}", prompt)
            self.assertIn(needle, prompt)
            self.assertEqual(self.editor.state()["selection"]["kind"], kind)
        with self.assertRaises(Exception):
            self.editor.start_intent("not-a-component")

    def test_component_focus_includes_related_definitions_for_new_components(self):
        self._load_components_qmd()
        expectations = {
            "gauge_1": ["gauge_metric", "revenue", "thresholds"],
            "funnel_1": ["funnel", "stages", "revenue"],
            "pivot_1": ["sales", "rows", "columns", "pivot"],
            "image_1": ["areas_model", "image_pick", "areas"],
            "button_1": ["set_param", "region", "button"],
        }
        for item_id, needles in expectations.items():
            self.editor.select_component(item_id=item_id)
            prompt = self.editor.focus_prompt()
            for needle in needles:
                self.assertIn(needle, prompt, f"{item_id}: missing {needle}")

    def test_clone_new_components_preserves_config_and_duplicates_selections(self):
        self._load_components_qmd()
        for item_id, copy_id in [
            ("gauge_1", "gauge_1-copy"),
            ("funnel_1", "funnel_1-copy"),
            ("pivot_1", "pivot_1-copy"),
            ("image_1", "image_1-copy"),
            ("button_1", "button_1-copy"),
        ]:
            self.editor.select_component(item_id=item_id)
            self.editor.clone_selection(self.editor.revision)
            self.assertEqual(self.editor.selection["id"], copy_id)
        items = {
            item["id"]: item
            for item in ((self.editor.inspect.get("dashboard") or {}).get("items") or [])
            if item.get("id")
        }
        self.assertEqual(len(items["gauge_1-copy"]["config"]["thresholds"]), 2)
        self.assertEqual(items["funnel_1-copy"]["config"]["stages"][0]["metric"], "revenue")
        self.assertEqual(items["pivot_1-copy"]["config"]["totals"], "both")
        self.assertEqual(items["image_1-copy"]["config"]["areas"][0]["selection"], "image_pick_copy")
        self.assertEqual(items["button_1-copy"]["label"], "Reset copy")
        self.assertEqual(items["button_1-copy"]["config"]["action"]["type"], "set_param")
        selections = (self.editor.inspect.get("dashboard") or {}).get("selections") or {}
        self.assertEqual(selections["funnel_pick_copy"]["from"], "funnel_1-copy")
        self.assertEqual(selections["pivot_pick_copy"]["from"], "pivot_1-copy")
        self.assertEqual(selections["image_pick_copy"]["from"], "image_1-copy")
        self.assertEqual(selections["image_pick"]["from"], "image_1")
        # Each clone was one undo step.
        for _ in range(5):
            self.editor.undo(self.editor.revision)
        self.assertNotIn("gauge_1-copy", self.editor.qmd)
        self.assertNotIn("image_pick_copy", self.editor.qmd)

    def test_image_upload_intent_picker_dedupe_cleanup_and_replace(self):
        png_path = Path(self.tmp) / "Upload Photo.PNG"
        png_path.write_bytes(PNG_BYTES)
        # Image creation intent: upload attaches path and stages the asset.
        self.editor.start_intent("image")
        result = self.editor.handle_image_upload(
            [{"name": "Upload Photo.PNG", "datapath": str(png_path), "type": "image/png"}]
        )
        self.assertTrue(result["ok"])
        asset_path = result["asset"]
        self.assertTrue(asset_path.startswith("assets/upload-photo-"))
        intent_sel = self.editor.state()["selection"]
        self.assertEqual(intent_sel["type"], "intent")
        self.assertEqual(intent_sel["kind"], "image")
        self.assertEqual(intent_sel["asset"], asset_path)
        assets = self.editor.state()["assets"]
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["original_name"], "Upload Photo.PNG")
        self.assertTrue((Path(self.service.work_base(self.editor.dashboard)) / asset_path).is_file())
        self.assertIn(asset_path, self.editor.focus_prompt())
        # Dedupe identical bytes per dashboard.
        same, created = self.service.save_uploaded_image(
            self.editor.dashboard, "alice", "another-name.png", PNG_BYTES, "image/png"
        )
        self.assertFalse(created)
        self.assertEqual(same.relative_path, asset_path)
        self.assertEqual(len(self.editor.state()["assets"]), 1)
        # Cancelling the intent deletes the newly uploaded unreferenced asset.
        self.editor.cancel_intent()
        self.assertEqual(self.editor.state()["assets"], [])
        self.assertFalse((Path(self.editor.dashboard.files_path) / asset_path).exists())
        # Invalid/oversized uploads are rejected server-side.
        with self.assertRaises(Exception):
            self.service.save_uploaded_image(self.editor.dashboard, "alice", "bad.txt", b"hello", "text/plain")
        with self.assertRaises(Exception):
            self.service.save_uploaded_image(self.editor.dashboard, "alice", "fake.png", b"not a png", "image/png")
        with self.assertRaises(Exception):
            self.service.save_uploaded_image(
                self.editor.dashboard, "alice", "big.png", b"\x89PNG\r\n\x1a\n" + b"x" * (10 * 1024 * 1024), "image/png"
            )
        # Replace image: commit update_item src as one undo step, keep old asset.
        self._load_components_qmd()
        self.editor.select_component(item_id="image_1")
        old_src = next(
            item["config"]["src"]
            for item in self.editor.state()["view"]["items"]
            if item.get("id") == "image_1"
        )
        replacement = b"\x89PNG\r\n\x1a\nreplacement-image"
        replacement_path = Path(self.tmp) / "replacement.png"
        replacement_path.write_bytes(replacement)
        before_assets = {a["relative_path"] for a in self.editor.state()["assets"]}
        replaced = self.editor.handle_image_upload(
            [{"name": "replacement.png", "datapath": str(replacement_path), "type": "image/png"}]
        )
        self.assertTrue(replaced["ok"])
        new_src = next(
            item["config"]["src"]
            for item in self.editor.state()["view"]["items"]
            if item.get("id") == "image_1"
        )
        self.assertNotEqual(old_src, new_src)
        self.assertIn(new_src, self.editor.qmd)
        self.assertIn(old_src, {a["relative_path"] for a in self.editor.state()["assets"]})
        self.assertEqual(len(self.editor.state()["assets"]), len(before_assets) + 1)
        # Picker action updates src without uploading another file.
        seed_asset = next(a for a in self.editor.state()["assets"] if a["relative_path"] == old_src)
        self.editor.choose_image_asset(seed_asset["relative_path"], self.editor.revision)
        self.assertIn(old_src, self.editor.qmd)

    def test_suggestions_cover_new_component_selections_and_buttons(self):
        self._load_components_qmd()
        suggestions = suggestions_mod.suggest_interactions(
            self.service.bridge,
            self.editor.qmd,
            self.service.work_base(self.editor.dashboard),
            self.editor.inspect,
            base_revision=self.editor.revision,
            max_suggestions=10,
        )
        titles = " | ".join(s["title"] for s in suggestions)
        self.assertIn("Filter sales from", titles)
        self.assertIn("button", titles.lower())
        button_actions = [
            op["action"]["type"]
            for s in suggestions
            for op in s["ops"]
            if isinstance(op, dict) and op.get("op") == "update_item" and isinstance(op.get("action"), dict)
        ]
        # Only genuinely new actions are proposed: no duplicate clear-selections,
        # tab-switch or multi-select toggle buttons.
        self.assertEqual(button_actions, ["reset_params"])
        self.assertNotIn("switch_tab", json.dumps(suggestions))
        self.assertNotIn("reset_selections", json.dumps(suggestions))
        ids = [s["id"] for s in suggestions]
        self.assertEqual(len(ids), len(set(ids)))
        # Each suggestion's ops apply cleanly through the bridge.
        for suggestion in suggestions:
            text = self.editor.qmd
            for op in suggestion["ops"]:
                result = self.service.bridge.apply_operation(
                    text, self.service.work_base(self.editor.dashboard), op
                )
                self.assertTrue(result.get("ok"), (suggestion["id"], op, result))
                text = result["text"]
            info = self.service.bridge.inspect(text, self.service.work_base(self.editor.dashboard))
            self.assertTrue(info.get("valid"), (suggestion["id"], info.get("diagnostics")))

    def test_interaction_suggestions_never_propose_redundant_tab_switch_button(self):
        qmd = """---
title: "Tabs"
sources:
  local: { ggsql_uri: "sqlite://:memory:" }
models:
  sales:
    sql: "SELECT region, revenue FROM sales"
---

::: {.tabs}
::: {.tab id="one" title="One"}
```{ggsql}
#| id: p1
#| col: 1
#| row: 1
#| w: 6
#| h: 4
SELECT region, revenue FROM {{models.sales}} VISUALISE region AS x, revenue AS y DRAW bar
```
:::
::: {.tab id="two" title="Two"}
```{ggsql}
#| id: p2
#| col: 1
#| row: 1
#| w: 6
#| h: 4
SELECT region, revenue FROM {{models.sales}} VISUALISE region AS x, revenue AS y DRAW bar
```
:::
:::
"""
        info = self.service.bridge.inspect(qmd, self.service.work_base(self.editor.dashboard))
        self.assertTrue(info.get("parse_ok"), info)
        suggestions = suggestions_mod.suggest_interactions(
            self.service.bridge,
            qmd,
            self.service.work_base(self.editor.dashboard),
            info,
            max_suggestions=10,
        )
        self.assertNotIn("switch_tab", json.dumps(suggestions))
        self.assertFalse(any("switch tabs" in str(s.get("title") or "").lower() for s in suggestions))

    def test_qmd_codemirror_has_reproducible_schema_yaml_source(self):
        assets = Path(__file__).resolve().parents[1] / "q2dash_chat" / "assets"
        bundle = (assets / "codemirror_bundle.js").read_text(encoding="utf-8")
        for token in ["cm-q2yaml-key", "cm-q2yaml-enum", "cm-q2yaml-string"]:
            self.assertIn(token, bundle)
        source = assets / "codemirror_src"
        self.assertTrue((source / "entry.js").is_file())
        self.assertTrue((source / "package.json").is_file())
        self.assertTrue((source / "package-lock.json").is_file())
        self.assertIn("COMPONENT_YAML_KEYS", (source / "entry.js").read_text(encoding="utf-8"))


class MarkdownRenderingTests(unittest.TestCase):
    def test_chat_assistant_markdown_renderer_is_wired(self):
        assets = Path(__file__).resolve().parents[1] / "q2dash_chat" / "assets"
        renderer = (assets / "markdown.js").read_text(encoding="utf-8")
        editor = (assets / "editor.js").read_text(encoding="utf-8")
        app_source = (Path(__file__).resolve().parents[1] / "q2dash_chat" / "app.py").read_text(encoding="utf-8")
        self.assertIn("Q2DashMarkdown", renderer)
        self.assertIn('"markdown.js", "editor.js"', app_source)
        self.assertIn("window.Q2DashMarkdown.render", editor)
        self.assertIn('role === "assistant" ? " markdown" : ""', editor)
        css = (assets / "editor.css").read_text(encoding="utf-8")
        self.assertIn(".msg.assistant.markdown{white-space:normal;}", css)


class TablePrefixTests(unittest.TestCase):
    def test_table_prefix_replaces_per_table_env_vars(self):
        cfg = load_config(
            {
                "Q2DASH_AUTH": "local",
                "Q2DASH_PUBLISHER": "none",
                "Q2DASH_APP_BACKEND": "sql",
                "Q2DASH_LLM_PROVIDER": "openai_compatible",
                "Q2DASH_APP_DB_URL": "sqlite:////tmp/app.sqlite",
                "Q2DASH_APP_FILES_DIR": "/tmp/files",
                "Q2DASH_LLM_BASE_URL": "https://llm/v1",
                "Q2DASH_LLM_MODEL": "m",
                "Q2DASH_LLM_API_KEY": "k",
                "Q2DASH_DATA_SOURCES": json.dumps(
                    {"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}
                ),
                "Q2DASH_TABLE_PREFIX": "q2dash_",
                "Q2DASH_DASHBOARDS_TABLE": "ignored_dashboards",
                "Q2DASH_CHAT_TABLE": "ignored_chat",
            }
        )
        self.assertEqual(cfg.table_prefix, "q2dash_")
        self.assertEqual(cfg.dashboards_table, "q2dash_dashboards")
        self.assertEqual(cfg.chat_messages_table, "q2dash_chat_messages")
        self.assertEqual(cfg.dashboard_assets_table, "q2dash_dashboard_assets")
        from q2dash_chat.storage import setup_sql
        sql = setup_sql(
            load_config(
                {
                    "Q2DASH_AUTH": "connect",
                    "Q2DASH_PUBLISHER": "none",
                    "Q2DASH_APP_BACKEND": "databricks",
                    "Q2DASH_LLM_PROVIDER": "openai_compatible",
                    "Q2DASH_CATALOG": "cat",
                    "Q2DASH_SCHEMA": "sch",
                    "Q2DASH_VOLUME": "vol",
                    "Q2DASH_DATABRICKS_WAREHOUSE_ID": "wh",
                    "DATABRICKS_HOST": "https://dbc.example.com",
                    "Q2DASH_LLM_BASE_URL": "https://llm/v1",
                    "Q2DASH_LLM_MODEL": "m",
                    "Q2DASH_LLM_API_KEY": "k",
                    "Q2DASH_DATA_SOURCES": json.dumps(
                        {"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}
                    ),
                    "Q2DASH_TABLE_PREFIX": "q2dash_",
                }
            )
        )
        for table in ("q2dash_dashboards", "q2dash_chat_messages", "q2dash_dashboard_assets"):
            self.assertIn(f"`cat`.`sch`.`{table}`", sql)
        # App HTML exposes the new palette entries and image panel.
        from q2dash_chat.app import EDITOR_HTML
        for kind in ("gauge", "funnel", "pivot", "image", "button"):
            self.assertIn(f'data-add-kind="{kind}"', EDITOR_HTML)
        self.assertIn('id="q2-image-panel"', EDITOR_HTML)
        self.assertIn('id="q2-image-upload"', EDITOR_HTML)
        from q2dash_chat.livepreview import _JS as LIVE_JS
        from q2dash_chat.livepreview import _CSS as LIVE_CSS
        self.assertIn("[data-selection][data-values]", LIVE_JS)
        self.assertIn("[data-action]", LIVE_JS)
        self.assertIn("dispatchAction", LIVE_JS)
        self.assertIn(".button-card{padding:4px;overflow:hidden}", LIVE_CSS)
        self.assertIn(".dash-button{", LIVE_CSS)
        self.assertIn(".dash-export{position:absolute", LIVE_CSS)
        self.assertIn(".dash-export-menu{position:fixed", LIVE_CSS)
        self.assertIn("window.dashExportRequest", LIVE_JS)
        self.assertIn("__q2dashExport", LIVE_JS)
        self.assertIn('type: "export"', LIVE_JS)
        from q2dash_chat.editor import _load_asset
        bridge_js = _load_asset("canvas_bridge.js")
        self.assertIn(".dash-grid > .grid-item > .button-card{padding:4px;overflow:hidden;}", bridge_js)
        self.assertIn(".dash-button{display:inline-flex;", bridge_js)
        self.assertIn("target.closest(\".dash-export\")", bridge_js)
        self.assertIn(".dash-grid > .grid-item{position:relative;}", bridge_js)
        editor_js = _load_asset("editor.js")
        self.assertIn('addCustomMessageHandler("q2dash-editor-export"', editor_js)
        self.assertIn("__q2dashExport", editor_js)
        self.assertIn("function shinyIsConnected()", editor_js)
        self.assertIn("busyWatchdog", editor_js)
        self.assertIn('"shiny:disconnected"', editor_js)
        self.assertIn('"Not connected to the server. Reload the page and try again."', editor_js)

    def test_sql_store_uses_prefixed_tables_and_assets(self):
        from sqlalchemy import inspect as sa_inspect, select
        from q2dash_chat.models import DashboardAsset, utc_now
        tmp = tempfile.mkdtemp(prefix="q2dash-prefix-test-")
        store = SqlAppStore(f"sqlite:///{tmp}/app.db", f"{tmp}/files", "q2dash_")
        store.ensure_ready()
        names = set(sa_inspect(store.engine).get_table_names())
        self.assertTrue({"q2dash_dashboards", "q2dash_chat_messages", "q2dash_dashboard_assets"} <= names)
        dash = store.create_dashboard("alice", "Demo", "qmd", "local")
        asset = DashboardAsset(
            id="asset-1", dashboard_id=dash.id, relative_path="assets/a.png",
            original_name="A.png", content_type="image/png", size_bytes=3,
            sha256="abc", created_by="alice", created_at=utc_now(),
        )
        store.write_asset_file(dash, asset.relative_path, b"abc")
        store.add_asset(asset)
        self.assertEqual(store.read_asset_file(dash, asset.relative_path), b"abc")
        self.assertEqual(store.find_asset_by_hash(dash.id, "abc").id, "asset-1")
        self.assertEqual([a.id for a in store.list_assets(dash.id, "alice")], ["asset-1"])
        store.delete_dashboard(dash.id, "alice")
        with store.engine.connect() as conn:
            self.assertEqual(conn.execute(select(store.assets)).all(), [])


if __name__ == "__main__":
    unittest.main()


class NativeExportCapabilityTests(unittest.TestCase):
    """q2dash 0.4.1 component exports flow through live preview and bundles."""

    def test_live_preview_and_bundle_expose_component_exports(self):
        import base64
        import os

        root = Path(__file__).resolve().parents[1]
        tmp = tempfile.mkdtemp(prefix="q2dash-export-test-")
        cfg = load_config(
            {
                "Q2DASH_AUTH": "local",
                "Q2DASH_USER": "alice",
                "Q2DASH_PUBLISHER": "none",
                "Q2DASH_APP_BACKEND": "sql",
                "Q2DASH_LLM_PROVIDER": "openai_compatible",
                "Q2DASH_APP_DB_URL": f"sqlite:///{tmp}/app.sqlite",
                "Q2DASH_APP_FILES_DIR": f"{tmp}/files",
                "Q2DASH_LLM_BASE_URL": "https://llm.example/v1",
                "Q2DASH_LLM_MODEL": "openai/test",
                "Q2DASH_LLM_API_KEY": "test-key",
                "Q2DASH_DATA_SOURCES": json.dumps(
                    {"local": {"ggsql_uri": "sqlite:///${Q2DASH_EXAMPLE_DB}", "auth": "env"}}
                ),
            }
        )
        store = SqlAppStore(cfg.app_db_url or "", cfg.app_files_dir or "", cfg.table_prefix)
        store.ensure_ready()
        service = ChatService(
            cfg,
            store,
            NativeQ2DashBridge(),
            StaticDatabricksTokenProvider("token"),
            lambda source, token: None,
            ScriptedLlmProvider(handler=lambda messages, tools, user: None),
            NoPublisher(),
        )
        dash = service.create_dashboard("alice", "Local Sales Explorer", "local")
        qmd = (root / "examples" / "local-sqlite-openrouter" / "dashboard.qmd").read_text(encoding="utf-8")
        dash.working_qmd = qmd
        old_env = os.environ.get("Q2DASH_EXAMPLE_DB")
        os.environ["Q2DASH_EXAMPLE_DB"] = str(root / "examples" / "local-sqlite-openrouter" / "source.sqlite")
        try:
            # Live preview: export buttons are rendered and native export returns filtered data.
            built = service.live_preview_document(dash)
            self.assertTrue(built.get("ok"), built)
            self.assertIn("data-dash-export-format=\"svg\"", built["html"])
            self.assertIn("data-dash-export-format=\"pdf\"", built["html"])
            self.assertIn("data-dash-export-format=\"xlsx\"", built["html"])
            exported = service.live_preview_export(dash, "region_bars", "csv", {})
            self.assertTrue(exported.get("ok"), exported)
            csv_text = base64.b64decode(exported["bytes_base64"]).decode("utf-8")
            self.assertEqual(csv_text, "region,revenue\nNorth,550.0\n")
            self.assertEqual(exported["filename"], "local-sales-explorer-region-bars.csv")
            metric_export = service.live_preview_export(dash, "layout[1].children[0].children[0]", "csv", {})
            self.assertTrue(metric_export.get("ok"), metric_export)
            self.assertIn("metric,value", base64.b64decode(metric_export["bytes_base64"]).decode("utf-8"))

            # Sample preview (offline HTML) ships q2dash's offline export controls/runtime.
            dash.pinned_tables = ["sales"]
            sample = service.preview_document(dash)
            self.assertTrue(sample.get("ok"), sample)
            self.assertIn("data-dash-export-format", sample["html"])
            self.assertIn("dash-export-toggle", sample["html"])
        finally:
            if old_env is None:
                os.environ.pop("Q2DASH_EXAMPLE_DB", None)
            else:
                os.environ["Q2DASH_EXAMPLE_DB"] = old_env

        # Exported Shiny bundle wires native export downloads.
        requirements = cfg.export_requirements
        self.assertIn("q2dash==0.4.1", requirements)
        bundle_dir = f"{tmp}/bundle"
        built_bundle = NativeQ2DashBridge().bundle_python(qmd, service.work_base(dash), bundle_dir, None, requirements)
        self.assertTrue(built_bundle.get("ok"), built_bundle)
        app_source = Path(bundle_dir, "app.py").read_text(encoding="utf-8")
        self.assertIn("native.dash_export", app_source)
        self.assertIn("render.download_button", app_source)
        self.assertIn("dash-export.js", app_source)
        self.assertIn("data-dash-export-format", Path(bundle_dir, "www", "dash-export.js").read_text(encoding="utf-8"))
        self.assertIn("q2dash==0.4.1", Path(bundle_dir, "requirements.txt").read_text(encoding="utf-8"))
