"""Shiny for Python entry point for the QMD-first q2dash-chat editor."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable

from shiny import App, reactive, ui

from .auth import AuthError, ConnectDatabricksTokenProvider, VisitorConnectClientProvider
from .bridge import NativeQ2DashBridge, Q2DashBridgeError
from .config import Config, ConfigError, load_config
from .databricks import SdkSqlClient, SdkVolumeClient
from .editor import EditorSession
from .identity import IdentityError, resolve_user
from .llm import make_llm_provider
from .publisher import ConnectPublisher, NoPublisher, PublisherError
from .service import ChatService
from .sources import make_catalog_service
from .storage import DatabricksStore, SqlAppStore, StoreError

_ASSETS = Path(__file__).parent / "assets"

EDITOR_HTML = r"""
<div id="q2-editor" class="q2-editor">
  <header class="q2-topbar">
    <button id="q2-mobile-rail" class="q2-btn q2-icon q2-mobile-only" type="button" title="Dashboards">☰</button>
    <div class="q2-brand">q2dash chat <small id="q2-subtitle"></small></div>
    <div class="q2-top-current">
      <strong id="q2-current-name">No dashboard selected</strong>
      <span id="q2-current-state" class="q2-pill" hidden></span>
      <span id="q2-dirty" class="q2-dirty" hidden>Unsaved local edits</span>
    </div>
    <div class="q2-top-actions">
      <button id="q2-save" class="q2-btn q2-btn-primary" type="button" title="Save an immutable version (Cmd/Ctrl+S)">Save</button>
      <button id="q2-publish" class="q2-btn" type="button" hidden>Publish</button>
      <button id="q2-export" class="q2-btn" type="button" hidden>Export bundle</button>
      <label>Preview data
        <select id="q2-preview-mode" aria-label="Preview data mode">
          <option value="live">Live (real data)</option>
          <option value="standalone">Sample (local)</option>
        </select>
      </label>
      <button id="q2-menu-toggle" class="q2-btn q2-icon" type="button" title="Dashboard menu">⋯</button>
      <button id="q2-mobile-chat" class="q2-btn q2-mobile-only" type="button">Chat</button>
      <div id="q2-menu" class="q2-menu" hidden>
        <div class="q2-menu-title">Editors</div>
        <div class="q2-menu-row">
          <input id="q2-editor-user" placeholder="Connect username" autocomplete="off">
          <button id="q2-add-editor" class="q2-btn" type="button">Add</button>
          <button id="q2-remove-editor" class="q2-btn" type="button">Remove</button>
        </div>
        <hr>
        <button id="q2-delete-dashboard" class="q2-btn q2-btn-wide q2-btn-danger" type="button">Delete dashboard</button>
        <div id="q2-menu-info" class="q2-menu-info"></div>
      </div>
    </div>
  </header>

  <div class="q2-body">
    <aside id="q2-rail" class="q2-rail" aria-label="Dashboards">
      <div class="q2-rail-head">Dashboards <span class="q2-muted" id="q2-rail-user"></span></div>
      <div id="q2-dash-list" class="q2-dash-list"></div>
      <div class="q2-new-dash">
        <input id="q2-new-name" placeholder="New dashboard name" autocomplete="off">
        <select id="q2-new-source" aria-label="Data source" hidden></select>
        <button id="q2-create" class="q2-btn q2-btn-primary" type="button">Create dashboard</button>
      </div>
    </aside>

    <main class="q2-workspace">
      <div class="q2-canvas-toolbar">
        <div class="q2-add-wrap">
          <button id="q2-add-toggle" class="q2-btn" type="button">+ Add</button>
          <div id="q2-add-menu" class="q2-menu q2-add-menu" hidden>
            <button type="button" class="q2-menu-item" data-add-kind="markdown">Markdown</button>
            <button type="button" class="q2-menu-item" data-add-kind="plot">Plot</button>
            <button type="button" class="q2-menu-item" data-add-kind="table">Table</button>
            <button type="button" class="q2-menu-item" data-add-kind="kpi">KPI</button>
            <button type="button" class="q2-menu-item" data-add-kind="gauge">Gauge</button>
            <button type="button" class="q2-menu-item" data-add-kind="funnel">Funnel</button>
            <button type="button" class="q2-menu-item" data-add-kind="pivot">Pivot</button>
            <button type="button" class="q2-menu-item" data-add-kind="image">Image</button>
            <button type="button" class="q2-menu-item" data-add-kind="button">Button</button>
            <button type="button" class="q2-menu-item" data-add-kind="input">Input</button>
          </div>
        </div>
        <div class="q2-mode-toggle" role="group" aria-label="Canvas mode">
          <button id="q2-mode-edit" class="q2-seg active" type="button">Edit</button>
          <button id="q2-mode-interact" class="q2-seg" type="button">Interact</button>
        </div>
        <div id="q2-tabbar" class="q2-tabbar"></div>
        <div class="q2-canvas-toolbar-spacer"></div>
        <button id="q2-undo" class="q2-btn q2-icon" type="button" title="Undo (Cmd/Ctrl+Z)" disabled>↶</button>
        <button id="q2-redo" class="q2-btn q2-icon" type="button" title="Redo (Shift+Cmd/Ctrl+Z)" disabled>↷</button>
        <button id="q2-toggle-qmd" class="q2-btn" type="button" title="Show or hide the QMD source panel">QMD</button>
      </div>

      <div class="q2-banners">
        <div id="q2-error" class="q2-banner q2-banner-error" hidden></div>
        <div id="q2-notice" class="q2-banner q2-banner-notice" hidden></div>
        <div id="q2-conflict" class="q2-banner q2-banner-warn" hidden>
          <span id="q2-conflict-text"></span>
          <button id="q2-conflict-reload" class="q2-btn" type="button">Reload draft</button>
          <button id="q2-conflict-copy" class="q2-btn" type="button">Copy my text</button>
          <button id="q2-conflict-close" class="q2-btn q2-icon" type="button" title="Reload the latest draft">×</button>
        </div>
      </div>

      <div class="q2-canvas-wrap">
        <div id="q2-canvas-stage" class="q2-canvas-stage">
          <iframe id="q2-canvas" class="q2-canvas" title="Dashboard Canvas" sandbox="allow-scripts"></iframe>
          <div id="q2-canvas-empty" class="q2-empty">Loading the editor…</div>
          <div id="q2-canvas-error" class="q2-empty q2-empty-error" hidden></div>
          <div id="q2-selection-bar" class="q2-selection-bar" hidden>
            <span id="q2-sel-label" class="q2-sel-label"></span>
            <button id="q2-go-code" class="q2-btn" type="button" title="Go to this block in the QMD panel">Go to code</button>
            <span class="q2-sel-move">
              <select id="q2-move-tab-select" aria-label="Move to tab"></select>
              <button id="q2-move-tab" class="q2-btn" type="button">Move to tab</button>
            </span>
            <button id="q2-replace-image" class="q2-btn" type="button" hidden>Replace image…</button>
            <button id="q2-clone" class="q2-btn" type="button">Clone</button>
            <button id="q2-delete" class="q2-btn q2-btn-danger" type="button">Delete</button>
          </div>
          <div id="q2-md-editor" class="q2-md-editor" hidden>
            <div class="q2-md-head"><strong>Edit markdown</strong><span id="q2-md-span" class="q2-muted"></span></div>
            <textarea id="q2-md-text" spellcheck="false" aria-label="Markdown source"></textarea>
            <div class="q2-md-actions">
              <span class="q2-muted">Cmd/Ctrl+Enter saves · Esc cancels · click outside does not close</span>
              <span class="q2-spacer"></span>
              <button id="q2-md-cancel" class="q2-btn" type="button">Cancel</button>
              <button id="q2-md-save" class="q2-btn q2-btn-primary" type="button">Save</button>
            </div>
          </div>
        </div>
        <section id="q2-qmd-panel" class="q2-qmd-panel" aria-label="QMD source panel">
          <div class="q2-qmd-head"><strong>QMD source</strong><span id="q2-qmd-meta" class="q2-muted">Full Working Draft · line numbers · debounced apply</span></div>
          <div id="q2-qmd-editor" class="q2-qmd-editor"></div>
          <div id="q2-diagnostics" class="q2-diagnostics" hidden></div>
        </section>
      </div>
    </main>

    <aside class="q2-chat-pane" aria-label="Chat">
      <div class="q2-chat-head">
        <strong>Chat</strong><span id="q2-chat-subtitle" class="q2-muted"></span>
        <span class="q2-spacer"></span>
        <button id="q2-new-chat" class="q2-btn q2-new-chat" type="button" title="Start a new conversation (keeps the dashboard draft)">New conversation</button>
      </div>
      <div id="q2-chat-messages" class="q2-chat-messages" aria-live="polite"></div>
      <div id="q2-suggestions" class="q2-suggestions"></div>
      <div class="q2-composer">
        <div id="q2-focus-chip" class="q2-focus-chip" hidden>
          <span id="q2-focus-chip-text"></span>
          <button id="q2-focus-clear" class="q2-chip-x" type="button" title="Clear focus">×</button>
        </div>
        <div id="q2-image-panel" class="q2-image-panel" hidden>
          <div class="q2-image-panel-head">
            <strong id="q2-image-panel-title">Image</strong>
            <span id="q2-image-panel-hint" class="q2-muted"></span>
          </div>
          <div class="q2-image-panel-actions">
            <button id="q2-image-upload" class="q2-btn" type="button">Upload image…</button>
            <span id="q2-image-asset-path" class="q2-muted"></span>
          </div>
          <div id="q2-image-assets" class="q2-image-assets"></div>
        </div>
        <textarea id="q2-chat-input" rows="3" placeholder="Ask q2dash to inspect tables or build/edit the dashboard…"></textarea>
        <div class="q2-composer-actions">
          <div class="q2-suggest-wrap">
            <button id="q2-suggest" class="q2-btn" type="button" aria-haspopup="true" title="Ask the assistant for suggestions">Make suggestions</button>
            <div id="q2-suggest-menu" class="q2-menu q2-suggest-menu" hidden>
              <button type="button" class="q2-menu-item" id="q2-suggest-ideas">
                <strong>Ideas for the dashboard</strong>
                <small>Ask the assistant for open suggestions in chat</small>
              </button>
              <button type="button" class="q2-menu-item" id="q2-suggest-interactions">
                <strong>Interactions and filters</strong>
                <small>Get validated cards you can apply</small>
              </button>
            </div>
          </div>
          <span class="q2-spacer"></span>
          <button id="q2-send" class="q2-btn q2-btn-primary" type="button">Send</button>
        </div>
      </div>
    </aside>
  </div>
  <div id="q2-overlay" class="q2-overlay" hidden></div>
  <div id="q2-busy" class="q2-busy" hidden>
    <div class="q2-busy-card" role="status" aria-live="polite">
      <div class="q2-busy-main">
        <div class="q2-busy-spinner" aria-hidden="true"><span></span><span></span><span></span></div>
        <div>
          <div id="q2-busy-title" class="q2-busy-title">Thinking…</div>
          <div id="q2-busy-sub" class="q2-busy-sub">Getting ready</div>
        </div>
      </div>
      <div class="q2-busy-bar" aria-hidden="true"></div>
    </div>
  </div>
</div>
"""


def _headers(session: Any) -> dict[str, str]:
    try:
        conn = session.http_conn
        headers = getattr(conn, "headers", None) or {}
        return {str(k): str(v) for k, v in dict(headers).items()}
    except Exception:
        return {}


def default_service_factory(config: Config, headers: dict[str, str]) -> ChatService:
    """Build services for the configured axes; raises AuthError/ConfigError early."""
    token_provider = ConnectDatabricksTokenProvider(config)
    if config.app_backend == "sql":
        store = SqlAppStore(
            config.app_db_url or "",
            config.app_files_dir or "",
            config.table_prefix,
        )
    else:
        token = token_provider.token(headers)
        store = DatabricksStore(config, SdkSqlClient(config, token), SdkVolumeClient(config, token))
    store.ensure_ready()
    publisher = (
        ConnectPublisher(config, VisitorConnectClientProvider(config))
        if config.publisher_mode == "connect"
        else NoPublisher()
    )
    return ChatService(
        config,
        store,
        NativeQ2DashBridge(),
        token_provider,
        lambda source, token: make_catalog_service(config, source, token or None),
        make_llm_provider(config),
        publisher,
    )


def _assets_page() -> tuple[Any, ...]:
    head = ui.tags.head(ui.include_css(_ASSETS / "editor.css", method="inline"))
    scripts = tuple(
        ui.include_js(_ASSETS / name, method="inline")
        for name in ("codemirror_bundle.js", "markdown.js", "editor.js")
    )
    uploader = ui.div(
        ui.input_file(
            "q2_image_upload",
            None,
            multiple=False,
            accept=[".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"],
        ),
        id="q2-image-upload-host",
        style="display:none",
        **{"aria-hidden": "true"},
    )
    return (head, ui.HTML(EDITOR_HTML), uploader, *scripts)


def create_app(
    config: Config | None = None,
    service_factory: Callable[[Config, dict[str, str]], ChatService] | None = None,
) -> App:
    try:
        cfg = config or load_config()
    except ConfigError as exc:
        cfg = None
        config_error = str(exc)
    else:
        config_error = ""
    factory = service_factory or default_service_factory

    if cfg is None:
        page = ui.page_fluid(
            ui.tags.head(ui.include_css(_ASSETS / "editor.css", method="inline")),
            ui.div("q2dash-chat configuration error\n\n" + config_error, class_="q2-config-error"),
            title="q2dash chat",
        )

        def broken_server(input: Any, output: Any, session: Any) -> None:
            return None

        return App(page, broken_server)

    backend_label = "Databricks UC" if cfg.app_backend == "databricks" else "SQL + files"
    llm_label = "Databricks LLM" if cfg.llm_provider == "databricks" else "OpenAI-compatible LLM"
    publish_label = "Connect publish" if cfg.publisher_mode == "connect" else "local export"
    subtitle = f"{backend_label} · {llm_label} · {publish_label}"
    page = ui.page_fluid(
        *_assets_page(),
        ui.tags.script(ui.HTML("document.getElementById('q2-subtitle').textContent = " + json.dumps(subtitle) + ";")),
        title="q2dash chat",
    )

    def server(input: Any, output: Any, session: Any) -> None:
        service_cache: dict[str, Any] = {}
        holder: dict[str, Any] = {"editor": None, "last_preview_id": None}

        def get_service() -> ChatService:
            headers = _headers(session)
            key = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token") or "__local__"
            if key not in service_cache:
                service_cache[key] = factory(cfg, headers)
            return service_cache[key]

        def current_token(headers: dict[str, str]) -> str | None:
            return headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token")

        def ensure_editor() -> EditorSession:
            if holder["editor"] is None:
                headers = _headers(session)
                user = resolve_user(headers, cfg)
                editor = EditorSession(get_service(), user, headers, current_token(headers))
                editor.initial_open()
                holder["editor"] = editor
            return holder["editor"]

        async def push(result: dict[str, Any] | None = None) -> None:
            editor = holder["editor"]
            if editor is None:
                return
            try:
                state = editor.state()
                preview = editor.preview_payload()
            except Exception as exc:  # keep the UI informed even if state building fails
                state = {
                    "dashboards": [], "current": None, "qmd": "", "revision": "", "view": {"tabs": [], "items": []},
                    "spans": {}, "diagnostics": [], "selection": None, "active_tab": "main", "mode": "edit",
                    "preview_mode": "standalone", "suggestions": [], "messages": [], "can_undo": False, "can_redo": False,
                    "error": str(exc), "status": "", "data_sources": [], "publisher_mode": "none",
                    "export_dir_configured": False, "preview": None,
                }
                preview = None
            if preview is not None:
                state["preview"] = {
                    "id": preview["id"],
                    "error": preview["error"],
                    "mode": preview["mode"],
                }
            else:
                state["preview"] = None
            try:
                await session.send_custom_message("q2dash-editor-state", {"state": state, "result": result})
                if preview is not None and preview["id"] != holder["last_preview_id"]:
                    await session.send_custom_message(
                        "q2dash-editor-preview",
                        {
                            "id": preview["id"],
                            "html": preview.get("html"),
                            "error": preview.get("error"),
                            "mode": preview.get("mode"),
                            "sandbox": preview.get("sandbox"),
                            "title": preview.get("title"),
                        },
                    )
                    holder["last_preview_id"] = preview["id"]
            except Exception:
                return

        @reactive.effect
        @reactive.event(input.editor_ready)
        async def _ready() -> None:
            try:
                ensure_editor()
                await push()
            except (AuthError, IdentityError, ConfigError, StoreError, Q2DashBridgeError, Exception) as exc:
                holder["editor"] = None
                try:
                    await session.send_custom_message(
                        "q2dash-editor-state",
                        {
                            "state": {
                                "dashboards": [], "current": None, "qmd": "", "revision": "",
                                "view": {"tabs": [], "items": []}, "spans": {}, "diagnostics": [], "selection": None,
                                "active_tab": "main", "mode": "edit", "preview_mode": "standalone", "suggestions": [],
                                "messages": [], "can_undo": False, "can_redo": False, "error": f"Error: {exc}",
                                "status": "", "data_sources": list(cfg.data_sources), "publisher_mode": cfg.publisher_mode,
                                "export_dir_configured": bool(cfg.export_dir), "preview": None,
                            },
                            "result": None,
                        },
                    )
                except Exception:
                    pass

        @reactive.effect
        @reactive.event(input.editor_action)
        async def _action() -> None:
            payload = input.editor_action()
            if not isinstance(payload, dict):
                return
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()

            def on_progress(info: Any) -> None:
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, info)
                except Exception:
                    pass

            async def pump_progress() -> None:
                while True:
                    item = await queue.get()
                    if item is None:
                        return
                    try:
                        await session.send_custom_message("q2dash-editor-progress", item)
                    except Exception:
                        pass

            pump_task = asyncio.create_task(pump_progress())
            try:
                editor = ensure_editor()
                result = await asyncio.to_thread(editor.handle, payload, on_progress)
                await push(result)
            except (AuthError, IdentityError, ConfigError, StoreError, Q2DashBridgeError, Exception) as exc:
                if holder["editor"] is not None:
                    editor = holder["editor"]
                    editor.error = str(exc)
                    await push({"ok": False, "action": payload.get("action"), "error": str(exc)})
                else:
                    try:
                        await session.send_custom_message(
                            "q2dash-editor-state",
                            {"state": {"dashboards": [], "current": None, "qmd": "", "revision": "", "view": {"tabs": [], "items": []}, "spans": {}, "diagnostics": [], "selection": None, "active_tab": "main", "mode": "edit", "preview_mode": "standalone", "suggestions": [], "messages": [], "can_undo": False, "can_redo": False, "error": f"Error: {exc}", "status": "", "data_sources": list(cfg.data_sources), "publisher_mode": cfg.publisher_mode, "export_dir_configured": bool(cfg.export_dir), "preview": None}, "result": {"ok": False, "action": payload.get("action"), "error": str(exc)}},
                        )
                    except Exception:
                        pass
            finally:
                try:
                    queue.put_nowait(None)
                except Exception:
                    pass
                try:
                    await pump_task
                except Exception:
                    pass

        @reactive.effect
        @reactive.event(input.q2_image_upload)
        async def _image_upload() -> None:
            upload = input.q2_image_upload()
            if isinstance(upload, dict):
                upload = [upload]
            if not isinstance(upload, list) or not upload:
                return
            editor = holder["editor"]
            if editor is None:
                return
            try:
                editor.error = ""
                result = await asyncio.to_thread(editor.handle_image_upload, upload)
                await push(result)
            except Exception as exc:
                editor.error = str(exc)
                await push({"ok": False, "action": "image_upload", "error": str(exc)})

        @reactive.effect
        @reactive.event(input.live_preview_event)
        async def _live_preview_event() -> None:
            payload = input.live_preview_event()
            if not isinstance(payload, dict):
                return
            event = payload.get("event")
            if not isinstance(event, dict):
                return
            editor = holder["editor"]
            if editor is None or editor.dashboard is None:
                return
            if event.get("type") == "export":
                try:
                    export_result = await asyncio.to_thread(editor.live_export, event)
                except Exception as exc:
                    export_result = {
                        "ok": False,
                        "error": str(exc),
                        "request_id": event.get("request_id"),
                    }
                try:
                    await session.send_custom_message("q2dash-editor-export", export_result)
                except Exception:
                    pass
                return
            try:
                result = editor.live_event(event)
                if not result.get("ok"):
                    editor.error = str(result.get("error") or "live preview event failed")
                    editor.preview_version += 1
                await push()
            except Exception as exc:
                editor.error = str(exc)
                editor.preview_version += 1
                await push()

    return App(page, server)
