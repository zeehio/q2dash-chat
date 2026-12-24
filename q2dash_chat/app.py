"""Shiny for Python chat interface for q2dash-chat."""
from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Any, Callable

from shiny import App, reactive, render, ui

from .auth import AuthError, ConnectDatabricksTokenProvider, VisitorConnectClientProvider
from .bridge import NativeQ2DashBridge, Q2DashBridgeError
from .config import Config, ConfigError, load_config
from .databricks import SdkSqlClient, SdkVolumeClient
from .identity import IdentityError, resolve_user
from .livepreview import render_live_preview_document
from .llm import make_llm_provider
from .publisher import ConnectPublisher, NoPublisher, PublisherError
from .service import ChatService
from .sources import make_catalog_service
from .storage import DatabricksStore, SqlAppStore, StoreError

APP_CSS = """
body{font-family:system-ui,-apple-system,sans-serif;background:#f3f6f9;color:#17212b;margin:0}
.q2dash-top{background:#0f2740;color:#eef6fc;padding:12px 18px;font-weight:700;font-size:18px;margin:-15px -15px 15px}
.q2dash-top small{font-weight:400;color:#9ec2dd;margin-left:8px}
.q2dash-chat{max-height:46vh;overflow:auto;background:#fff;border:1px solid #dbe2ea;border-radius:10px;padding:12px;margin-bottom:10px}
.msg{padding:8px 11px;border-radius:9px;margin:6px 0;white-space:pre-wrap;line-height:1.45}
.msg.user{background:#e6f2fa;margin-left:14%}.msg.assistant{background:#f4f6f8;margin-right:8%}
.msg.tool{font:12px ui-monospace,monospace;color:#5c6b7a;border-left:3px solid #b9d3e6;padding:4px 8px}
.q2dash-error{background:#fef3f2;border:1px solid #f1c2bd;color:#7a1d14;padding:9px 11px;border-radius:8px;margin:8px 0;white-space:pre-wrap}
.q2dash-preview{width:100%;height:52vh;border:1px solid #dbe2ea;border-radius:10px;background:#fff}
.sidebar{font-size:13px}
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
            config.dashboards_table,
            config.chat_messages_table,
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


def _chat_html(messages: list[Any]) -> str:
    if not messages:
        return '<div class="msg assistant">Start by describing the dashboard you want, or ask me to inspect a table.</div>'
    parts = []
    for message in messages:
        if message.role == "tool":
            text = f"{message.tool_name or 'tool'}: {message.tool_result or ''}"
            parts.append(f'<div class="msg tool">{html.escape(text)}</div>')
        else:
            role = "user" if message.role == "user" else "assistant"
            who = message.user if role == "user" else "assistant"
            parts.append(f'<div class="msg {role}"><strong>{html.escape(who)}:</strong> {html.escape(message.content)}</div>')
    return "".join(parts)


def create_app(
    config: Config | None = None,
    service_factory: Callable[[Config, dict[str, str]], ChatService] | None = None,
) -> App:
    try:
        cfg = config or load_config()
    except ConfigError as exc:
        # Let the app start and explain configuration issues in the UI.
        cfg = None
        config_error = str(exc)
    else:
        config_error = ""
    factory = service_factory or default_service_factory

    def sidebar():
        controls = [ui.input_select("dashboard", "Dashboard", choices={})]
        if cfg is not None and len(cfg.data_sources) > 1:
            controls.append(ui.input_select("data_source", "Data source", choices=list(cfg.data_sources)))
        controls.append(ui.input_text("new_name", None, placeholder="New dashboard name"))
        action_buttons = [
            ui.input_action_button("create", "Create", class_="btn-primary"),
            ui.input_action_button("save", "Save"),
        ]
        export_note = None
        if cfg is not None:
            if cfg.publisher_mode == "connect":
                action_buttons.append(ui.input_action_button("publish", "Publish"))
            else:
                action_buttons.append(
                    ui.input_action_button("export_bundle", "Export bundle", disabled=not bool(cfg.export_dir))
                )
                if not cfg.export_dir:
                    export_note = ui.tags.small(
                        "Set Q2DASH_EXPORT_DIR to enable bundle export.", style="color:#5c6b7a;display:block;margin-bottom:6px"
                    )
        controls.append(ui.tags.div(*action_buttons, style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px"))
        if export_note is not None:
            controls.append(export_note)
        if cfg is not None:
            if cfg.preview_mode == "live":
                initial_preview = "live"
            elif cfg.preview_mode == "standalone":
                initial_preview = "standalone"
            else:
                initial_preview = "live" if any(s.is_databricks_viewer for s in cfg.data_sources.values()) else "standalone"
            controls.append(
                ui.input_radio_buttons(
                    "preview_mode",
                    "Preview data",
                    choices={"live": "Live (real data)", "standalone": "Sample (local)"},
                    selected=initial_preview,
                    inline=True,
                )
            )
        controls.extend([
            ui.hr(),
            ui.input_text("editor", None, placeholder="Username to add/remove"),
            ui.layout_columns(
                ui.input_action_button("add_editor", "Add editor"),
                ui.input_action_button("remove_editor", "Remove editor"),
                col_widths=[6, 6],
            ),
            ui.input_action_button("clear_chat", "Clear conversation"),
            ui.input_action_button("delete_dashboard", "Delete dashboard", class_="btn-danger"),
            ui.output_ui("dashboard_info"),
            ui.output_ui("status"),
        ])
        return ui.sidebar(*controls, width=320)

    if cfg is None:
        top_subtitle = "configuration needed"
    else:
        backend_label = "Databricks UC" if cfg.app_backend == "databricks" else "SQL + files"
        llm_label = "Databricks LLM" if cfg.llm_provider == "databricks" else "OpenAI-compatible LLM"
        publish_label = "Connect publish" if cfg.publisher_mode == "connect" else "local export"
        top_subtitle = f"{backend_label} · {llm_label} · {publish_label}"

    ui_page = ui.page_sidebar(
        sidebar(),
        ui.tags.head(ui.tags.style(APP_CSS)),
        ui.div("q2dash chat", ui.tags.small(top_subtitle), class_="q2dash-top"),
        ui.output_ui("error_banner"),
        ui.div(id="chat-box", class_="q2dash-chat", **{"aria-live": "polite"}),
        ui.output_ui("chat"),
        ui.input_text_area("message", None, placeholder="Ask q2dash to inspect tables or build/edit the dashboard…", rows=3, width="100%"),
        ui.input_action_button("send", "Send", class_="btn-primary"),
        ui.tags.hr(),
        ui.h5("Preview"),
        ui.output_ui("preview"),
    )

    def server(input, output, session):
        state = reactive.value({"dashboards": [], "current": None, "messages": [], "error": config_error, "status": ""})
        service_cache: dict[str, Any] = {}
        preview_cache: dict[str, Any] = {"key": None, "html": None, "error": None}
        preview_version = reactive.value(0)

        def get_service() -> ChatService:
            if cfg is None:
                raise ConfigError(config_error or "configuration is missing")
            headers = _headers(session)
            key = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token") or "__local__"
            if key not in service_cache:
                service_cache[key] = factory(cfg, headers)
            return service_cache[key]

        def current_user_name() -> str:
            if cfg is None:
                raise ConfigError(config_error or "configuration is missing")
            return resolve_user(_headers(session), cfg)

        def fail(exc: Exception):
            kind = "Permission" if "permission" in str(exc).lower() or "cannot access" in str(exc).lower() else "Error"
            state.set({**state.get(), "error": f"{kind}: {exc}"})

        def refresh_dashboards(select_id: str | None = None):
            try:
                service = get_service()
                user = current_user_name()
                dashboards = service.list_dashboards(user)
                options = {d.id: d.name for d in dashboards}
                ui.update_select("dashboard", choices=options, selected=select_id or (dashboards[0].id if dashboards else None))
                selected = select_id or (dashboards[0].id if dashboards else None)
                messages = service.messages(selected, user) if selected else []
                current = service.get_dashboard(selected, user) if selected else None
                state.set({**state.get(), "dashboards": dashboards, "current": current, "messages": messages, "error": "", "status": ""})
            except (AuthError, IdentityError, ConfigError, StoreError, Q2DashBridgeError, Exception) as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.create)
        def _create():
            try:
                service = get_service()
                user = current_user_name()
                name = (input.new_name() or "").strip()
                if not name:
                    raise ValueError("enter a dashboard name first")
                source_name = input.data_source() if len(cfg.data_sources) > 1 else next(iter(cfg.data_sources))
                dash = service.create_dashboard(user, name, source_name)
                state.set({**state.get(), "current": dash, "messages": [], "error": "", "status": f"Created {name}"})
                refresh_dashboards(dash.id)
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.dashboard)
        def _selected():
            try:
                service = get_service()
                user = current_user_name()
                dash_id = input.dashboard()
                if not dash_id:
                    return
                current = service.get_dashboard(dash_id, user)
                state.set({**state.get(), "current": current, "messages": service.messages(dash_id, user), "error": "", "status": ""})
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.send)
        def _send():
            text = (input.message() or "").strip()
            if not text:
                return
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    raise ValueError("create or select a dashboard first")
                headers = _headers(session)
                token = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token")
                result = service.run_turn(dash.id, user, text, headers, token)
                state.set({**state.get(), "current": result.dashboard, "messages": service.messages(dash.id, user), "error": "", "status": "Draft updated"})
                ui.update_text_area("message", value="")
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.save)
        def _save():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    raise ValueError("no dashboard selected")
                saved, version = service.save_dashboard(dash.id, user)
                state.set({**state.get(), "current": saved, "error": "", "status": f"Saved version {version}"})
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.publish)
        def _publish():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    raise ValueError("no dashboard selected")
                headers = _headers(session)
                token = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token")
                published = service.publish_dashboard(dash.id, user, headers, token)
                state.set({**state.get(), "current": published, "error": "", "status": f"Published: {published.connect_content_url}"})
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.export_bundle)
        def _export_bundle():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    raise ValueError("no dashboard selected")
                exported, path = service.export_bundle(dash.id, user)
                state.set({**state.get(), "current": exported, "error": "", "status": f"Exported bundle: {path}"})
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.live_preview_event)
        def _live_preview_event():
            payload = input.live_preview_event()
            if not isinstance(payload, dict):
                return
            event = payload.get("event")
            if not isinstance(event, dict):
                return
            dash = state.get()["current"]
            if dash is None:
                return
            try:
                service = get_service()
                headers = _headers(session)
                session_token = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token")
                result = service.live_preview_event(dash, event, headers, session_token)
                if not result.get("ok"):
                    fail(RuntimeError(result.get("error") or "live preview event failed"))
                preview_version.set(preview_version.get() + 1)
            except Exception as exc:
                fail(exc)
                preview_version.set(preview_version.get() + 1)

        @reactive.effect
        @reactive.event(input.add_editor, input.remove_editor)
        def _editors():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    raise ValueError("no dashboard selected")
                editor = (input.editor() or "").strip()
                if not editor:
                    raise ValueError("enter a Connect username")
                editors = list(dash.editors)
                if input.add_editor():
                    if editor not in editors:
                        editors.append(editor)
                else:
                    editors = [e for e in editors if e != editor]
                updated = service.set_editors(dash.id, user, editors)
                state.set({**state.get(), "current": updated, "error": "", "status": f"Editors: {', '.join(updated.editors) or 'none'}"})
                refresh_dashboards(dash.id)
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.clear_chat)
        def _clear_chat():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    return
                service.clear_messages(dash.id, user)
                state.set({**state.get(), "messages": [], "error": "", "status": "Conversation cleared"})
            except Exception as exc:
                fail(exc)

        @reactive.effect
        @reactive.event(input.delete_dashboard)
        def _delete():
            try:
                service = get_service()
                user = current_user_name()
                dash = state.get()["current"]
                if dash is None:
                    return
                service.delete_dashboard(dash.id, user)
                state.set({**state.get(), "current": None, "messages": [], "error": "", "status": "Dashboard deleted"})
                refresh_dashboards()
            except Exception as exc:
                fail(exc)

        # Initial load once per session.
        try:
            refresh_dashboards()
        except Exception:
            pass

        @output
        @render.ui
        def error_banner():
            error = state.get()["error"]
            if not error:
                return None
            return ui.div(error, class_="q2dash-error")

        @output
        @render.ui
        def status():
            status = state.get()["status"]
            return ui.p(status) if status else None

        @output
        @render.ui
        def dashboard_info():
            dash = state.get()["current"]
            if dash is None:
                return ui.p("No dashboard selected.", style="color:#5c6b7a")
            editors = ", ".join(dash.editors) or "none"
            return ui.div(
                ui.tags.strong(dash.name),
                ui.tags.br(),
                ui.tags.small(f"Source: {dash.data_source} · Owner: {dash.owner} · Editors: {editors} · Version: {dash.current_version or 'unsaved'}"),
                ui.tags.br(),
                ui.tags.small(dash.publish_status if dash.publish_status else "draft"),
            )

        @output
        @render.ui
        def chat():
            # Render raw HTML via ui.HTML to preserve chat bubbles and traces.
            return ui.HTML(_chat_html(state.get()["messages"]))

        @output
        @render.ui
        def preview():
            dash = state.get()["current"]
            if dash is None:
                return ui.p("No dashboard to preview.", style="color:#5c6b7a")
            try:
                service = get_service()
                headers = _headers(session)
                session_token = headers.get("Posit-Connect-User-Session-Token") or headers.get("posit-connect-user-session-token")
                mode = "standalone"
                if cfg is not None:
                    mode = input.preview_mode() or "standalone"
                key = (
                    dash.id,
                    hashlib.sha256(dash.working_qmd.encode("utf-8")).hexdigest(),
                    hashlib.sha256((session_token or "").encode("utf-8")).hexdigest()[:16],
                    mode,
                    preview_version.get() if mode == "live" else 0,
                )
                if preview_cache["key"] != key:
                    if mode == "live":
                        built = service.live_preview_document(dash, headers, session_token)
                        if not built.get("ok"):
                            msg = built.get("error") or "live preview unavailable"
                            preview_cache.update(key=key, html=None, error=str(msg)[:2000])
                        else:
                            document = render_live_preview_document(built, dash.name)
                            preview_cache.update(key=key, html=document, error=None)
                    else:
                        built = service.preview_document(dash, headers, session_token)
                        if not built.get("ok"):
                            msg = built.get("error") or built.get("text") or "preview unavailable"
                            preview_cache.update(key=key, html=None, error=str(msg)[:2000])
                        else:
                            preview_cache.update(key=key, html=str(built.get("html", "")), error=None)
                if preview_cache["error"]:
                    hint = (
                        " Live preview failed; switch Preview data to Sample (local) to use the offline preview."
                        if mode == "live"
                        else ""
                    )
                    return ui.div(ui.tags.small(preview_cache["error"] + hint), class_="q2dash-error")
                document = preview_cache["html"] or ""
                sandbox = "allow-scripts allow-same-origin" if mode == "live" else "allow-scripts"
                title = "Live dashboard preview" if mode == "live" else "Interactive dashboard preview"
                return ui.HTML(
                    f'<iframe class="q2dash-preview" title="{title}" '
                    f'sandbox="{sandbox}" srcdoc="{html.escape(document, quote=True)}"></iframe>'
                )
            except Exception as exc:
                return ui.div(ui.tags.small(str(exc)), class_="q2dash-error")

    return App(ui_page, server)
