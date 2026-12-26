import json
import tempfile
import unittest
from pathlib import Path

from q2dash_chat.auth import StaticDatabricksTokenProvider
from q2dash_chat.bridge import NativeQ2DashBridge
from q2dash_chat.config import load_config
from q2dash_chat.editor import EditorSession, qmd_revision
from q2dash_chat.llm import LlmResponse, ScriptedLlmProvider, ToolCall
from q2dash_chat.publisher import NoPublisher
from q2dash_chat.service import ChatService
from q2dash_chat.storage import SqlAppStore

ROOT = Path(__file__).resolve().parents[1]
RICH_QMD = (ROOT / "examples" / "local-sqlite-openrouter" / "dashboard.qmd").read_text(encoding="utf-8")


class FakeCatalog:
    def directory_summary(self):
        return [{"catalog": "main", "schemas": ["main"]}]

    def catalogs(self):
        return ["main"]

    def schemas(self, catalog):
        return ["main"] if catalog == "main" else []

    def tables(self, catalog, schema):
        if catalog == "main" and schema == "main":
            return ["sales", "customers"]
        return []

    def describe(self, full_name, detailed=False):
        table = str(full_name).split(".")[-1]
        columns = {
            "sales": [
                {"name": "region", "type": "TEXT"},
                {"name": "category", "type": "TEXT"},
                {"name": "revenue", "type": "REAL"},
                {"name": "sale_date", "type": "DATE"},
            ],
            "customers": [
                {"name": "customer_id", "type": "INTEGER"},
                {"name": "name", "type": "TEXT"},
                {"name": "region", "type": "TEXT"},
            ],
        }.get(table, [])
        return {"full_name": full_name, "table": table, "columns": columns}

    def compact(self, full_name):
        return {"full_name": full_name, "columns": []}


class ScriptedHandler:
    def __init__(self):
        self.responses = []

    def __call__(self, messages, tools, user):
        if not self.responses:
            return LlmResponse(content="ok")
        return self.responses.pop(0)


class EditorTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="q2dash-editor-test-")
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
                    {"local": {"ggsql_uri": "sqlite:////tmp/source.sqlite", "auth": "env"}}
                ),
            }
        )
        self.store = SqlAppStore(
            self.config.app_db_url or "",
            self.config.app_files_dir or "",
            self.config.table_prefix,
        )
        self.store.ensure_ready()
        self.handler = ScriptedHandler()
        self.llm = ScriptedLlmProvider(handler=self.handler)
        self.service = ChatService(
            self.config,
            self.store,
            NativeQ2DashBridge(),
            StaticDatabricksTokenProvider("token"),
            lambda source, token: FakeCatalog(),
            self.llm,
            NoPublisher(),
        )
        self.dash = self.service.create_dashboard("alice", "Editor Test", "local")
        self.editor = EditorSession(self.service, "alice", persist_debounce=0)
        self.editor.open_dashboard(self.dash.id)

    def set_qmd(self, qmd: str) -> None:
        dash = self.store.get_dashboard(self.dash.id, "alice")
        dash.working_qmd = qmd
        self.store.update_dashboard(dash, "alice")
        self.editor.open_dashboard(self.dash.id)

    def item(self, **filters):
        for item in self.editor.state()["view"].get("items") or []:
            if all(item.get(key) == value for key, value in filters.items()):
                return item
        raise AssertionError(f"item not found: {filters}")

    def tab(self, **filters):
        for tab in self.editor.state()["view"].get("tabs") or []:
            if all(tab.get(key) == value for key, value in filters.items()):
                return tab
        raise AssertionError(f"tab not found: {filters}")


class EditorCommitTests(EditorTestBase):
    def test_qmd_commit_validation_and_revert_to_last_valid(self):
        original = self.editor.qmd
        original_rev = self.editor.revision
        # Invalid QMD is rejected and does not commit.
        bad = self.editor.handle({"action": "commit_qmd", "text": "not: [valid qmd", "base_revision": original_rev, "coalesce": False})
        self.assertFalse(bad["ok"])
        self.assertTrue(bad.get("invalid_qmd"))
        self.assertTrue(bad.get("diagnostics"))
        self.assertEqual(self.editor.qmd, original)
        self.assertEqual(self.editor.revision, original_rev)
        self.assertEqual(self.store.get_dashboard(self.dash.id, "alice").working_qmd, original)
        # Valid QMD commits, persists immediately (debounce=0) and changes revision.
        good = original.replace("Editor Test", "Editor Test v2", 1)
        ok = self.editor.handle({"action": "commit_qmd", "text": good, "base_revision": original_rev, "coalesce": False})
        self.assertTrue(ok["ok"])
        self.assertEqual(self.editor.qmd, good)
        self.assertEqual(self.editor.revision, qmd_revision(good))
        self.assertEqual(self.store.get_dashboard(self.dash.id, "alice").working_qmd, good)
        # A stale base revision is a conflict and is not applied.
        stale = self.editor.handle({"action": "commit_qmd", "text": original, "base_revision": original_rev, "coalesce": False})
        self.assertFalse(stale["ok"])
        self.assertTrue(stale.get("conflict"))
        self.assertEqual(self.editor.qmd, good)

    def test_undo_bursts_coalescing_and_redo(self):
        now = [100.0]
        editor = EditorSession(self.service, "alice", persist_debounce=0, clock=lambda: now[0])
        editor.open_dashboard(self.dash.id)
        base = editor.qmd
        rev = editor.revision
        steps = ["Editor Test a", "Editor Test ab", "Editor Test abc"]
        for index, title in enumerate(steps):
            text = base.replace('title: "Editor Test"', f'title: "{title}"', 1)
            self.assertTrue(editor.commit_text(text, rev, source="qmd_text", coalesce=True, auto_suggest=False))
            rev = editor.revision
            now[0] += 0.4
        # Three typing commits within 1.5 s gaps form one undo step.
        self.assertEqual(len(editor.undo_stack), 1)
        now[0] += 2.0
        fourth = base.replace('title: "Editor Test"', 'title: "Editor Test abcd"', 1)
        self.assertTrue(editor.commit_text(fourth, rev, source="qmd_text", coalesce=True, auto_suggest=False))
        rev = editor.revision
        self.assertEqual(len(editor.undo_stack), 2)
        # An explicit non-coalesced commit starts a new step.
        fifth = fourth.replace("Editor Test abcd", "Editor Test abcde", 1)
        self.assertTrue(editor.commit_text(fifth, rev, source="qmd_text", coalesce=False, auto_suggest=False))
        rev = editor.revision
        self.assertEqual(len(editor.undo_stack), 3)
        # Save does not clear undo.
        saved = editor.handle({"action": "save", "base_revision": rev})
        self.assertTrue(saved["ok"])
        self.assertEqual(len(editor.undo_stack), 3)
        # Undo restores the previous burst state, not an intermediate keystroke.
        undone = editor.handle({"action": "undo", "base_revision": editor.revision})
        self.assertTrue(undone["ok"])
        self.assertIn('title: "Editor Test abcd"', editor.qmd)
        undone2 = editor.handle({"action": "undo", "base_revision": editor.revision})
        self.assertTrue(undone2["ok"])
        self.assertIn('title: "Editor Test abc"', editor.qmd)
        # Redo re-applies and is cleared by a new edit.
        redone = editor.handle({"action": "redo", "base_revision": editor.revision})
        self.assertTrue(redone["ok"])
        self.assertIn('title: "Editor Test abcd"', editor.qmd)
        editor.commit_text(editor.qmd + "\n", editor.revision, source="qmd_text", coalesce=False, auto_suggest=False)
        self.assertEqual(len(editor.redo_stack), 0)

    def test_undo_limit(self):
        now = [0.0]
        editor = EditorSession(self.service, "alice", persist_debounce=0, clock=lambda: now[0])
        editor.open_dashboard(self.dash.id)
        for index in range(55):
            now[0] += 5.0
            editor.commit_operation({"op": "set_title", "title": f"Title {index}"}, editor.revision, auto_suggest=False)
        self.assertEqual(len(editor.undo_stack), 50)

    def test_external_conflict_refreshes_session_without_overwrite(self):
        other = EditorSession(self.service, "alice", persist_debounce=0)
        other.open_dashboard(self.dash.id)
        editor = self.editor
        old_rev = editor.revision
        title_a = editor.qmd.replace("Editor Test", "Changed by A", 1)
        self.assertTrue(other.commit_text(title_a, other.revision, source="qmd_text", coalesce=False, auto_suggest=False))
        result = editor.handle({"action": "commit_qmd", "text": editor.qmd.replace("Editor Test", "Changed by B", 1), "base_revision": old_rev, "coalesce": False})
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("conflict"))
        self.assertTrue(result.get("external"))
        self.assertEqual(editor.qmd, title_a)
        self.assertEqual(editor.state()["qmd"], title_a)
        self.assertEqual(self.store.get_dashboard(self.dash.id, "alice").working_qmd, title_a)

    def test_pending_qmd_flush_and_inline_guard_on_save(self):
        original = self.editor.qmd
        title_new = original.replace("Editor Test", "Pending title", 1)
        # Dirty inline markdown blocks save.
        blocked = self.editor.handle({"action": "save", "base_revision": self.editor.revision, "inline_dirty": True})
        self.assertFalse(blocked["ok"])
        self.assertIsNone(self.store.get_dashboard(self.dash.id, "alice").current_version)
        # Invalid pending QMD blocks save and does not create a version.
        bad = self.editor.handle({"action": "save", "base_revision": self.editor.revision, "pending_qmd": "not: [valid"})
        self.assertFalse(bad["ok"])
        self.assertIsNone(self.store.get_dashboard(self.dash.id, "alice").current_version)
        # Valid pending QMD is flushed before saving.
        ok = self.editor.handle({"action": "save", "base_revision": self.editor.revision, "pending_qmd": title_new})
        self.assertTrue(ok["ok"])
        saved = self.store.get_dashboard(self.dash.id, "alice")
        self.assertIsNotNone(saved.current_version)
        self.assertEqual(self.store.get_version(self.dash.id, saved.current_version, "alice"), title_new)
        self.assertEqual(self.editor.qmd, title_new)

    def test_invalid_pending_switch_needs_discard_then_switches(self):
        second = self.service.create_dashboard("alice", "Second Dashboard", "local")
        result = self.editor.handle(
            {
                "action": "select_dashboard",
                "dashboard_id": second.id,
                "base_revision": self.editor.revision,
                "pending_qmd": "not: [valid",
                "discard_local": False,
            }
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needs_discard"))
        self.assertEqual(self.editor.dashboard.id, self.dash.id)
        result2 = self.editor.handle(
            {
                "action": "select_dashboard",
                "dashboard_id": second.id,
                "base_revision": self.editor.revision,
                "pending_qmd": "not: [valid",
                "discard_local": True,
            }
        )
        self.assertTrue(result2["ok"])
        self.assertEqual(self.editor.dashboard.id, second.id)


class EditorCanvasTests(EditorTestBase):
    def test_markdown_add_edit_clone_and_delete(self):
        added = self.editor.handle({"action": "add_markdown", "base_revision": self.editor.revision})
        self.assertTrue(added["ok"])
        self.assertEqual(self.editor.selection["type"], "component")
        self.assertEqual(self.editor.selection["kind"], "markdown")
        path = self.editor.selection["path"]
        self.assertIn("New text.", self.editor.qmd)
        updated = self.editor.handle(
            {"action": "update_markdown", "path": path, "markdown": "Edited **markdown** text.", "base_revision": self.editor.revision}
        )
        self.assertTrue(updated["ok"])
        self.assertIn("Edited **markdown** text.", self.editor.qmd)
        self.assertEqual(self.editor.state()["selection"]["markdown"], "Edited **markdown** text.")
        cloned = self.editor.handle({"action": "clone_selection", "base_revision": self.editor.revision})
        self.assertTrue(cloned["ok"])
        self.assertIn("Edited **markdown** text.", self.editor.qmd)
        sel_state = self.editor.state()["selection"]
        self.assertIn("copy", (sel_state.get("title") or sel_state.get("label") or "").lower())
        self.assertEqual(len([i for i in self.editor.state()["view"]["items"] if i["kind"] == "markdown"]), 3)
        deleted = self.editor.handle({"action": "delete_selection", "base_revision": self.editor.revision})
        self.assertTrue(deleted["ok"])
        self.assertIsNone(self.editor.selection)
        self.assertEqual(len([i for i in self.editor.state()["view"]["items"] if i["kind"] == "markdown"]), 2)

    def test_tabs_add_rename_reorder_move_and_delete(self):
        before = [t["id"] for t in self.editor.state()["view"]["tabs"]]
        self.assertEqual(before, ["overview"])
        self.assertTrue(self.editor.handle({"action": "tab_add", "base_revision": self.editor.revision})["ok"])
        tabs = [t["id"] for t in self.editor.state()["view"]["tabs"]]
        self.assertEqual(len(tabs), 2)
        new_tab = tabs[1]
        self.assertEqual(self.editor.active_tab, new_tab)
        self.assertTrue(self.editor.handle({"action": "tab_rename", "tab_id": "overview", "title": "Main", "base_revision": self.editor.revision})["ok"])
        self.assertEqual(self.tab(id="overview")["title"], "Main")
        self.assertTrue(self.editor.handle({"action": "tab_reorder", "tab_id": new_tab, "to_index": 0, "base_revision": self.editor.revision})["ok"])
        self.assertEqual([t["id"] for t in self.editor.state()["view"]["tabs"]][0], new_tab)
        # Move a component from overview to the other tab.
        item = self.item(kind="markdown")
        self.editor.select_component(path=item["path"])
        self.assertTrue(self.editor.handle({"action": "move_to_tab", "tab_id": new_tab, "base_revision": self.editor.revision})["ok"])
        target_tab = self.tab(id=new_tab)
        overview_tab = self.tab(id="overview")
        self.assertTrue(target_tab["items"])
        self.assertNotIn(item["title"], [i["title"] for i in overview_tab["items"]])
        self.assertIn(item["title"], [i["title"] for i in target_tab["items"]])
        # Delete a tab that has an item.
        self.assertTrue(self.editor.handle({"action": "tab_delete", "tab_id": new_tab, "base_revision": self.editor.revision})["ok"])
        self.assertEqual([t["id"] for t in self.editor.state()["view"]["tabs"]], ["overview"])
        # Last tab cannot be deleted.
        last = self.editor.handle({"action": "tab_delete", "tab_id": "overview", "base_revision": self.editor.revision})
        self.assertFalse(last["ok"])

    def test_clone_input_creates_new_param_and_placeholder(self):
        self.set_qmd(RICH_QMD)
        self.editor.select_input("region")
        cloned = self.editor.handle({"action": "clone_selection", "base_revision": self.editor.revision})
        self.assertTrue(cloned["ok"], cloned)
        params = self.editor.state()["view"]["params"]
        self.assertIn("region_copy", params)
        self.assertEqual(params["region_copy"]["type"], "select")
        self.assertIn('param="region_copy"', self.editor.qmd)
        self.assertEqual(self.editor.selection, {"type": "input", "name": "region_copy"})
        deleted = self.editor.handle({"action": "delete_selection", "base_revision": self.editor.revision})
        self.assertTrue(deleted["ok"], deleted)
        self.assertNotIn("region_copy", self.editor.state()["view"]["params"])
        self.assertNotIn('param="region_copy"', self.editor.qmd)

    def test_canvas_move_updates_placement(self):
        item = self.item(kind="markdown")
        result = self.editor.handle(
            {"action": "canvas_move", "path": item["path"], "col": 3, "row": 1, "w": 4, "h": 2, "base_revision": self.editor.revision}
        )
        self.assertTrue(result["ok"])
        moved = self.item(path=item["path"])
        self.assertEqual(moved["placement"], {"col": 3, "row": 1, "w": 4, "h": 2})
        self.assertEqual(self.editor.selection.get("path"), item["path"])


class EditorFocusAndChatTests(EditorTestBase):
    def test_focus_prompts_for_plot_kpi_input_and_intents(self):
        self.set_qmd(RICH_QMD)
        plot = self.item(kind="plot", id="region_bars")
        self.editor.select_component(path=plot["path"])
        prompt = self.editor.focus_prompt()
        self.assertIn("region_bars", prompt)
        self.assertIn(plot["path"], prompt)
        self.assertIn("VISUALISE region AS x", prompt)
        self.assertIn('"sales"', prompt)
        self.assertIn("Related definitions", prompt)
        kpi = self.item(kind="kpi", metric="total_revenue")
        self.editor.select_component(path=kpi["path"])
        kprompt = self.editor.focus_prompt()
        self.assertIn("total_revenue", kprompt)
        self.assertIn("metrics", kprompt)
        self.assertIn("round(sum(revenue), 0)", kprompt)
        self.editor.select_input("region")
        iprompt = self.editor.focus_prompt()
        self.assertIn("input parameter", iprompt)
        self.assertIn("params.region", iprompt)
        self.assertIn('"type": "select"', iprompt)
        for kind in ("plot", "table", "kpi", "input"):
            self.editor.start_intent(kind)
            self.assertIn(f"Add {kind}", self.editor.focus_prompt())
        self.editor.clear_selection()
        self.assertEqual(self.editor.focus_prompt(), "")

    def test_selection_span_jumps_match_qmd(self):
        self.set_qmd(RICH_QMD)
        self.editor.select_input("region")
        state = self.editor.state()
        self.assertIsNotNone(state["selection"]["span"])
        self.assertEqual(state["selection"]["name"], "region")
        self.assertGreater(state["selection"]["span"]["start_line"], 0)
        plot = self.item(kind="plot", id="region_bars")
        self.editor.select_component(path=plot["path"])
        span = self.editor.state()["selection"]["span"]
        self.assertIsInstance(span, dict)
        self.assertLess(span["start_offset"], span["end_offset"])
        self.assertIn("region_bars", self.editor.qmd.encode("utf-8")[span["start_offset"]:span["end_offset"]].decode("utf-8"))

    def test_chat_creation_intent_creates_component_selects_it_and_undoes_as_one_step(self):
        self.handler.responses = [
            LlmResponse(
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        name="q2dash_apply_operation",
                        arguments=json.dumps(
                            {
                                "operation": {
                                    "op": "add_item",
                                    "kind": "plot",
                                    "id": "new_chart",
                                    "title": "New chart",
                                    "tab_id": "overview",
                                    "query": "SELECT 1 AS x, 1 AS y\nVISUALISE x AS x, y AS y DRAW bar",
                                }
                            }
                        ),
                    )
                ]
            ),
            LlmResponse(content="Added the chart using model sales."),
        ]
        before = self.editor.qmd
        self.editor.start_intent("plot")
        result = self.editor.handle({"action": "chat", "text": "Add a simple chart"})
        self.assertTrue(result["ok"], result)
        system = self.llm.calls[0]["messages"][0]["content"]
        self.assertIn("Add plot", system)
        self.assertIn("Focused editing context", system)
        self.assertIn("new_chart", self.editor.qmd)
        self.assertEqual(self.editor.selection["kind"], "plot")
        self.assertEqual(self.editor.selection["id"], "new_chart")
        self.assertIn("Added the chart", self.editor.messages[-1].content)
        # The whole chat turn is one undo step and keeps the transcript.
        undo = self.editor.handle({"action": "undo", "base_revision": self.editor.revision})
        self.assertTrue(undo["ok"])
        self.assertEqual(self.editor.qmd, before)
        self.assertTrue(any("Added the chart" in m.content for m in self.editor.messages))

    def test_chat_creation_intent_for_kpi_and_input_selects_new_target(self):
        self.set_qmd(RICH_QMD)
        self.handler.responses = [
            LlmResponse(
                tool_calls=[
                    ToolCall(
                        id="k1",
                        name="q2dash_apply_operation",
                        arguments=json.dumps(
                            {
                                "operation": {
                                    "op": "add_item",
                                    "kind": "kpi",
                                    "id": "kpi_new",
                                    "title": "New total",
                                    "metric": "total_revenue",
                                    "tab_id": "overview",
                                }
                            }
                        ),
                    )
                ]
            ),
            LlmResponse(content="Added the KPI using metric total_revenue."),
        ]
        self.editor.start_intent("kpi")
        result = self.editor.handle({"action": "chat", "text": "Add a total revenue KPI"})
        self.assertTrue(result["ok"], result)
        self.assertIn("Add kpi", self.llm.calls[0]["messages"][0]["content"])
        self.assertEqual(self.editor.selection["kind"], "kpi")
        self.assertEqual(self.editor.selection["id"], "kpi_new")
        self.assertEqual(self.editor.state()["selection"]["metric"], "total_revenue")

        self.handler.responses = [
            LlmResponse(
                tool_calls=[
                    ToolCall(
                        id="i1",
                        name="q2dash_apply_operation",
                        arguments=json.dumps(
                            {
                                "operation": {
                                    "op": "upsert_param",
                                    "name": "segment",
                                    "param": {"type": "select", "label": "Segment", "choices": ["A", "B"], "default": "A"},
                                }
                            }
                        ),
                    )
                ]
            ),
            LlmResponse(content="Added the Segment input."),
        ]
        self.editor.start_intent("input")
        result = self.editor.handle({"action": "chat", "text": "Add a segment filter"})
        self.assertTrue(result["ok"], result)
        self.assertIn("Add input", self.llm.calls[-2]["messages"][0]["content"])
        self.assertEqual(self.editor.selection["type"], "input")
        self.assertEqual(self.editor.selection["name"], "segment")
        state = self.editor.state()
        self.assertEqual(state["selection"]["label"], "Segment")
        self.assertIsNotNone(state["selection"]["span"])


    def test_suggest_ideas_is_read_only_chat_suggestions(self):
        self.set_qmd(RICH_QMD)
        before = self.editor.qmd
        self.handler.responses = [LlmResponse(content="1. Add a KPI for total revenue.\n2. Add a category filter.")]
        result = self.editor.handle({"action": "suggest_ideas"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.editor.qmd, before)
        self.assertEqual(len(self.editor.undo_stack), 0)
        self.assertEqual(self.editor.messages[-2].role, "user")
        self.assertEqual(self.editor.messages[-2].content, "Suggest ideas to improve this dashboard.")
        self.assertEqual(self.editor.messages[-1].role, "assistant")
        self.assertIn("Add a KPI", self.editor.messages[-1].content)
        call = self.llm.calls[-1]
        system = call["messages"][0]["content"]
        self.assertIn("Editor request context", system)
        self.assertIn("Do not modify the dashboard", system)
        self.assertIn("Do not suggest anything the dashboard already lets the viewer do directly", system)
        self.assertIn("never suggest adding a button that switches tabs (switch_tab)", system)
        self.assertIn("Clear selections control", system)
        self.assertNotIn("Focused editing context", system)
        tool_names = {schema["function"]["name"] for schema in call["tools"]}
        self.assertIn("q2dash_get_dashboard", tool_names)
        self.assertIn("profile_table", tool_names)
        for blocked in ("q2dash_apply_operation", "q2dash_set_source", "load_table_context", "unpin_table"):
            self.assertNotIn(blocked, tool_names)

    def test_suggest_ideas_blocks_mutating_tools_even_if_model_calls_them(self):
        self.set_qmd(RICH_QMD)
        before = self.editor.qmd
        self.handler.responses = [
            LlmResponse(
                tool_calls=[
                    ToolCall(
                        id="bad1",
                        name="q2dash_apply_operation",
                        arguments=json.dumps({"operation": {"op": "set_title", "title": "Hacked"}}),
                    )
                ]
            ),
            LlmResponse(content="I only have suggestions; I did not change the dashboard."),
        ]
        result = self.editor.handle({"action": "suggest_ideas"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.editor.qmd, before)
        self.assertIn('title: "Local Sales Explorer"', self.editor.qmd)
        trace = next(m for m in self.editor.messages if m.role == "tool")
        self.assertIn("not available", trace.tool_result or "")
        self.assertEqual(self.editor.messages[-1].role, "assistant")

    def test_new_conversation_clears_chat_focus_and_suggestions_but_keeps_draft(self):
        self.set_qmd(RICH_QMD)
        plot = self.item(kind="plot", id="region_bars")
        self.editor.select_component(path=plot["path"])
        self.editor.handle({"action": "suggest", "base_revision": self.editor.revision})
        self.assertTrue(self.editor.state()["suggestions"])
        self.handler.responses = [LlmResponse(content="Hello.")]
        self.assertTrue(self.editor.handle({"action": "chat", "text": "hi"})["ok"])
        before_qmd = self.editor.qmd
        result = self.editor.handle({"action": "clear_chat"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "New conversation started")
        state = self.editor.state()
        self.assertEqual(state["messages"], [])
        self.assertIsNone(state["selection"])
        self.assertIsNone(self.editor.selection)
        self.assertEqual(state["suggestions"], [])
        self.assertEqual(state["qmd"], before_qmd)
        self.assertIsNotNone(state["welcome"])
        self.assertTrue(state["welcome"]["tables"])


    def test_chat_progress_reports_tool_name_and_thinking_phases(self):
        self.set_qmd(RICH_QMD)
        self.handler.responses = [
            LlmResponse(
                tool_calls=[
                    ToolCall(
                        id="t1",
                        name="list_tables",
                        arguments=json.dumps({"catalog": "main", "schema": "main"}),
                    )
                ]
            ),
            LlmResponse(content="There are two tables."),
        ]
        events = []
        result = self.editor.handle({"action": "chat", "text": "which tables exist?"}, progress=events.append)
        self.assertTrue(result["ok"], result)
        self.assertEqual([event["phase"] for event in events], ["thinking", "tool", "thinking"])
        self.assertIsNone(events[0]["after_tool"])
        self.assertEqual(events[1]["tool"], "list_tables")
        self.assertEqual(events[1]["index"], 1)
        self.assertEqual(events[1]["total"], 1)
        self.assertEqual(events[2]["after_tool"], "list_tables")
        self.assertEqual(self.editor.messages[-1].content, "There are two tables.")

    def test_suggest_ideas_progress_is_reported(self):
        self.handler.responses = [LlmResponse(content="Try a KPI.")]
        events = []
        result = self.editor.handle({"action": "suggest_ideas"}, progress=events.append)
        self.assertTrue(result["ok"], result)
        self.assertEqual([event["phase"] for event in events], ["thinking"])

    def test_focused_chat_passes_component_context(self):
        self.set_qmd(RICH_QMD)
        plot = self.item(kind="plot", id="region_bars")
        self.editor.select_component(path=plot["path"])
        self.handler.responses = [LlmResponse(content="Focused reply.")]
        ok = self.editor.handle({"action": "chat", "text": "change its title"})
        self.assertTrue(ok["ok"])
        system = self.llm.calls[-1]["messages"][0]["content"]
        self.assertIn("Focused editing context", system)
        self.assertIn("region_bars", system)
        self.assertIn("sales", system)
        self.assertIn("region_pick", system)


class EditorPreviewTests(unittest.TestCase):
    def test_sample_preview_cache_key_includes_pinned_tables(self):
        from types import SimpleNamespace
        from q2dash_chat.models import Dashboard

        class FakeService:
            config = SimpleNamespace(preview_mode="standalone", data_sources={})

            def preview_document(self, dash, headers=None, session_token=None):
                if not dash.pinned_tables:
                    return {"ok": False, "error": "No referenced tables found for preview; ask the assistant to load the table context first."}
                return {"ok": True, "html": "<html><body>pinned " + ",".join(dash.pinned_tables) + "</body></html>"}

        service = FakeService()
        editor = EditorSession(service, "alice", persist_debounce=0)
        editor.dashboard = Dashboard(
            id="d1", name="Demo", slug="demo", owner="alice", working_qmd="qmd",
            pinned_tables=[], data_source="local",
        )
        editor.qmd = "qmd"
        first = editor.preview_payload()
        self.assertIsNotNone(first)
        self.assertIn("No referenced tables", first["error"] or "")
        editor.dashboard.pinned_tables = ["main.sales"]
        second = editor.preview_payload()
        self.assertIsNotNone(second)
        self.assertIsNone(second["error"])
        self.assertIn("main.sales", second["html"] or "")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["id"], editor.preview_payload()["id"])
        self.assertIn("allow-downloads", second["sandbox"])

    def test_live_preview_sandbox_and_export_roundtrip(self):
        from types import SimpleNamespace
        from q2dash_chat.models import Dashboard

        class FakeService:
            config = SimpleNamespace(preview_mode="live", data_sources={})

            def live_preview_document(self, dash, headers=None, session_token=None):
                return {
                    "ok": True,
                    "html": "<div class='dash-export' data-dash-export-component='plot_1'></div>",
                    "metadata": {"params": {}, "selections": {}},
                    "state": {"params": {}, "selections": {}},
                }

            def live_preview_export(self, dash, component_id, format, headers=None, session_token=None):
                return {
                    "ok": True,
                    "bytes_base64": "Y3N2",
                    "content_type": "text/csv; charset=utf-8",
                    "filename": f"{component_id}.{format}",
                }

        editor = EditorSession(FakeService(), "alice", persist_debounce=0)
        editor.dashboard = Dashboard(
            id="d1", name="Demo", slug="demo", owner="alice", working_qmd="qmd",
            data_source="local",
        )
        editor.qmd = "qmd"
        preview = editor.preview_payload()
        self.assertIsNotNone(preview)
        self.assertEqual(preview["mode"], "live")
        self.assertIn("allow-scripts", preview["sandbox"])
        self.assertIn("allow-same-origin", preview["sandbox"])
        self.assertIn("allow-downloads", preview["sandbox"])
        exported = editor.live_export({"type": "export", "component": "plot_1", "format": "csv", "request_id": "r1"})
        self.assertTrue(exported["ok"])
        self.assertEqual(exported["request_id"], "r1")
        self.assertEqual(exported["filename"], "plot_1.csv")
        # Exporting does not invalidate the preview or bump its version.
        self.assertEqual(editor.preview_version, 0)
        self.assertEqual(editor.preview_payload()["id"], preview["id"])

    def test_default_tool_round_limit_is_increased(self):
        self.assertEqual(load_config({
            "Q2DASH_AUTH": "local", "Q2DASH_PUBLISHER": "none", "Q2DASH_APP_BACKEND": "sql",
            "Q2DASH_APP_DB_URL": "sqlite:////tmp/app.sqlite", "Q2DASH_APP_FILES_DIR": "/tmp/files",
            "Q2DASH_LLM_PROVIDER": "openai_compatible", "Q2DASH_LLM_BASE_URL": "https://llm/v1",
            "Q2DASH_LLM_MODEL": "m", "Q2DASH_LLM_API_KEY": "k",
            "Q2DASH_DATA_SOURCES": json.dumps({"local": {"ggsql_uri": "sqlite:////tmp/s.sqlite", "auth": "env"}}),
        }).max_tool_rounds, 24)


class EditorWelcomeTests(EditorTestBase):
    def test_welcome_lists_tables_related_tables_and_suggestions(self):
        self.set_qmd(RICH_QMD.replace('title: "Local Sales Explorer"', 'title: "Revenue overview"'))
        welcome = self.editor.state()["welcome"]
        self.assertIsNotNone(welcome)
        self.assertIn("main.sales", welcome["tables"])
        self.assertIn("main.customers", welcome["tables"])
        self.assertIn("main.sales", welcome["related"])
        self.assertNotIn("main.customers", welcome["related"])
        self.assertTrue(welcome["suggestions"])
        self.assertTrue(any("sales" in item.lower() for item in welcome["suggestions"]))
        self.assertIn("Revenue overview", welcome["greeting"])

    def test_welcome_without_title_suggests_topics(self):
        qmd = "\n".join(
            line for line in RICH_QMD.splitlines()
            if not line.startswith("title:") and not line.startswith("subtitle:")
        )
        self.set_qmd(qmd)
        welcome = self.editor.state()["welcome"]
        self.assertIsNotNone(welcome)
        self.assertIsNone(welcome["title"])
        self.assertEqual(welcome["related"], [])
        self.assertIn("main.sales", welcome["tables"])
        self.assertTrue(welcome["suggestions"])
        self.assertIn("no title or theme", welcome["greeting"])

    def test_generic_title_counts_as_no_theme(self):
        self.set_qmd(RICH_QMD.replace('title: "Local Sales Explorer"', 'title: "Dashboard"'))
        welcome = self.editor.state()["welcome"]
        self.assertIsNone(welcome["title"])
        self.assertIn("no title or theme", welcome["greeting"])
        self.assertTrue(welcome["suggestions"])

    def test_welcome_disappears_once_conversation_starts(self):
        self.assertIsNotNone(self.editor.state()["welcome"])
        self.handler.responses = [LlmResponse(content="Hello.")]
        result = self.editor.handle({"action": "chat", "text": "hi"})
        self.assertTrue(result["ok"], result)
        self.assertIsNone(self.editor.state()["welcome"])

    def test_welcome_falls_back_when_catalog_is_unavailable(self):
        from q2dash_chat.welcome import build_welcome

        class BrokenCatalog:
            def catalogs(self):
                raise RuntimeError("source unavailable")

        welcome = build_welcome(BrokenCatalog(), title="Sales", dialect="sqlite")
        self.assertIn("couldn't list", welcome["greeting"])
        self.assertEqual(welcome["tables"], [])
        self.assertTrue(welcome["suggestions"])


class EditorSuggestionTests(EditorTestBase):
    def test_suggestions_are_bounded_valid_applied_atomically_and_staleness_is_checked(self):
        self.set_qmd(RICH_QMD)
        result = self.editor.handle({"action": "suggest", "base_revision": self.editor.revision})
        self.assertTrue(result["ok"])
        suggestions = self.editor.state()["suggestions"]
        self.assertGreaterEqual(len(suggestions), 1)
        self.assertLessEqual(len(suggestions), 3)
        for suggestion in suggestions:
            self.assertTrue(suggestion["ops"])
            self.assertFalse(suggestion["stale"])
            self.assertEqual(suggestion["base_revision"], self.editor.revision)
        first = suggestions[0]
        before = self.editor.qmd
        applied = self.editor.handle({"action": "apply_suggestion", "id": first["id"], "base_revision": self.editor.revision})
        self.assertTrue(applied["ok"], applied)
        self.assertNotEqual(self.editor.qmd, before)
        self.assertEqual(len(self.editor.undo_stack), 1)
        # Remaining cards from the batch are rebuilt against the new revision and
        # stay applicable; applying another one keeps the first change intact.
        remaining = self.editor.state()["suggestions"]
        self.assertGreaterEqual(len(remaining), 1)
        self.assertEqual(len(remaining), len(suggestions) - 1)
        self.assertTrue(all(not s["stale"] for s in remaining))
        self.assertTrue(all(s["base_revision"] == self.editor.revision for s in remaining))
        second = remaining[0]
        applied2 = self.editor.handle({"action": "apply_suggestion", "id": second["id"], "base_revision": self.editor.revision})
        self.assertTrue(applied2["ok"], applied2)
        self.assertEqual(len(self.editor.undo_stack), 2)
        selection_names = [
            next(op["name"] for op in s["ops"] if op.get("op") == "upsert_selection")
            for s in (first, second)
        ]
        for name in selection_names:
            self.assertIn(name, self.editor.qmd)
        sales_model = self.editor.state()["view"]["models"]["sales"]
        for name in selection_names:
            self.assertIn(name, sales_model.get("filter_by") or [])
        # Two undo steps revert both applied suggestions in reverse order.
        self.assertTrue(self.editor.handle({"action": "undo", "base_revision": self.editor.revision})["ok"])
        self.assertEqual(len(self.editor.undo_stack), 1)
        self.assertTrue(self.editor.handle({"action": "undo", "base_revision": self.editor.revision})["ok"])
        self.assertEqual(self.editor.qmd, before)
        # A subsequent edit makes existing cards stale; re-applying is rejected.
        result = self.editor.handle({"action": "suggest", "base_revision": self.editor.revision})
        self.assertTrue(result["ok"])
        suggestions = self.editor.state()["suggestions"]
        self.assertGreaterEqual(len(suggestions), 1)
        stale_id = suggestions[0]["id"]
        self.editor.commit_operation({"op": "set_title", "title": "Changed title"}, self.editor.revision)
        state_suggestions = self.editor.state()["suggestions"]
        self.assertTrue(all(s["stale"] for s in state_suggestions if s["id"] == stale_id))
        stale = self.editor.handle({"action": "apply_suggestion", "id": stale_id, "base_revision": self.editor.revision})
        self.assertFalse(stale["ok"])
        self.assertIn("stale", stale["error"].lower())

    def test_dismiss_suggestion_does_not_change_qmd(self):
        self.set_qmd(RICH_QMD)
        self.editor.handle({"action": "suggest", "base_revision": self.editor.revision})
        suggestions = self.editor.state()["suggestions"]
        self.assertTrue(suggestions)
        before = self.editor.qmd
        result = self.editor.handle({"action": "dismiss_suggestion", "id": suggestions[0]["id"]})
        self.assertTrue(result["ok"])
        self.assertEqual(self.editor.qmd, before)
        self.assertEqual(len(self.editor.state()["suggestions"]), len(suggestions) - 1)

    def test_input_suggestion_wires_unused_param_to_model(self):
        qmd = RICH_QMD.replace("WHERE ({{params.region}} = 'all' OR region = {{params.region}})", "WHERE 1 = 1")
        self.set_qmd(qmd)
        self.editor.handle({"action": "suggest", "base_revision": self.editor.revision})
        suggestions = self.editor.state()["suggestions"]
        self.assertTrue(suggestions)
        titles = " ".join(s["title"] for s in suggestions).lower()
        self.assertIn("filter sales with input region", titles)
        selected = next(s for s in suggestions if "input region" in s["title"].lower())
        applied = self.editor.handle({"action": "apply_suggestion", "id": selected["id"], "base_revision": self.editor.revision})
        self.assertTrue(applied["ok"], applied)
        self.assertIn("{{params.region}}", self.editor.qmd)


if __name__ == "__main__":
    unittest.main()
