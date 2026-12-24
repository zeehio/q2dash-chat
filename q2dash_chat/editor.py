"""QMD-first editor session: state, commit pipeline, focus, undo and suggestions."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from . import suggestions as suggestions_mod
from .livepreview import render_live_preview_document
from .models import Dashboard
from .service import ChatService
from .sources import source_dialect
from .welcome import build_welcome

UNDO_LIMIT = 50
UNDO_BURST_SECONDS = 1.5
DEFAULT_PERSIST_DEBOUNCE = 1.0
FOCUS_FRAGMENT_LIMIT = 4000
FOCUS_DEFINITIONS_LIMIT = 6000
_MODEL_REF = re.compile(r"\{\{\s*models\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_PARAM_REF = re.compile(r"\{\{\s*params\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
SUGGEST_IDEAS_TEXT = "Suggest ideas to improve this dashboard."
SUGGEST_IDEAS_INSTRUCTION = (
    "The user clicked Make suggestions -> Ideas for the dashboard. Do not modify the dashboard, its source "
    "or its pinned tables; use only read-only tools. Review the current dashboard with q2dash_get_dashboard, "
    "inspect catalog tables/columns and profile data as needed, then reply in chat with 3 to 5 concrete, "
    "prioritized suggestions to improve it. Cover the most relevant gaps across data/models/metrics/KPIs, "
    "chart choices, layout and text, interactions/filters, and validation. Refer to real component, title "
    "and table names you see, and present the result clearly as suggestions, not as changes."
)


class EditorError(RuntimeError):
    """User-visible editor error."""


class StaleRevision(EditorError):
    """A commit or action was based on an outdated Draft Revision."""

    def __init__(self, message: str, *, external: bool = False) -> None:
        super().__init__(message)
        self.external = external


class InvalidQMD(EditorError):
    """Proposed QMD text does not parse."""

    def __init__(self, message: str, diagnostics: list[Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics or []


class NeedsDiscard(EditorError):
    """Switching away would discard invalid local QMD text."""

    needs_discard = True


def qmd_revision(qmd: str) -> str:
    return hashlib.sha256(qmd.encode("utf-8")).hexdigest()[:24]


def _load_asset(name: str) -> str:
    path = Path(__file__).parent / "assets" / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _tab_ids(inspect: Mapping[str, Any]) -> list[str]:
    view = inspect.get("dashboard") or {}
    tabs = view.get("tabs") or []
    return [str(tab.get("id")) for tab in tabs if isinstance(tab, dict) and tab.get("id") is not None]


def _items(inspect: Mapping[str, Any]) -> list[dict[str, Any]]:
    view = inspect.get("dashboard") or {}
    return [item for item in (view.get("items") or []) if isinstance(item, dict)]


def _spans(inspect: Mapping[str, Any]) -> dict[str, Any]:
    raw = inspect.get("raw_dashboard") or {}
    spans = raw.get("source_spans")
    return spans if isinstance(spans, dict) else {}


def _param_names(inspect: Mapping[str, Any]) -> list[str]:
    view = inspect.get("dashboard") or {}
    return list((view.get("params") or {}).keys())


def _tab_of_item(inspect: Mapping[str, Any], path: str) -> str | None:
    view = inspect.get("dashboard") or {}
    for tab in view.get("tabs") or []:
        for item in tab.get("items") or []:
            if item.get("path") == path:
                return str(tab.get("id"))
    return None


def _item_label(item: Mapping[str, Any]) -> str:
    return str(item.get("title") or item.get("id") or item.get("path") or "component")


def _kind_label(kind: str) -> str:
    return {
        "plot": "plot",
        "table": "table",
        "kpi": "KPI",
        "markdown": "markdown card",
        "input": "input",
    }.get(kind, kind)


def _structural_fingerprint(inspect: Mapping[str, Any]) -> str:
    view = inspect.get("dashboard") or {}
    tabs = []
    for tab in view.get("tabs") or []:
        tabs.append(
            {
                "id": tab.get("id"),
                "items": [
                    {
                        "path": item.get("path"),
                        "kind": item.get("kind"),
                        "id": item.get("id"),
                        "query": item.get("query"),
                        "metric": item.get("metric"),
                        "placement": item.get("placement"),
                    }
                    for item in (tab.get("items") or [])
                ],
            }
        )
    payload = {
        "tabs": tabs,
        "params": sorted((view.get("params") or {}).keys()),
        "models": sorted((view.get("models") or {}).keys()),
        "metrics": sorted((view.get("metrics") or {}).keys()),
        "selections": sorted((view.get("selections") or {}).keys()),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def _span_text(qmd: str, span: Mapping[str, Any] | None) -> str:
    if not isinstance(span, dict):
        return ""
    data = qmd.encode("utf-8")
    start = span.get("start_offset")
    end = span.get("end_offset")
    if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
        return ""
    return data[start:min(end, len(data))].decode("utf-8", errors="replace")


def _markdown_source(qmd: str, span: Mapping[str, Any] | None) -> str:
    """Extract the raw markdown body of a `.card` block from its QMD span."""
    raw = _span_text(qmd, span)
    if not raw.strip():
        return ""
    lines = raw.splitlines()
    if lines and lines[0].lstrip().startswith(":::"):
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[-1].strip() == ":::":
        lines.pop()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def inject_canvas_bridge(html_text: str) -> str:
    bridge = _load_asset("canvas_bridge.js")
    if not bridge:
        return html_text
    tag = "<script>\n" + bridge + "\n</script>\n"
    lowered = html_text.lower()
    idx = lowered.rfind("</body>")
    if idx >= 0:
        return html_text[:idx] + tag + html_text[idx:]
    return html_text + tag


def _initial_preview_mode(config: Any) -> str:
    configured = str(getattr(config, "preview_mode", "auto") or "auto").lower()
    if configured in ("live", "standalone"):
        return configured
    sources = getattr(config, "data_sources", {}) or {}
    return "live" if any(getattr(src, "is_databricks_viewer", False) for src in sources.values()) else "standalone"


class EditorSession:
    """Server-side state for one open dashboard, backed by ChatService."""

    def __init__(
        self,
        service: ChatService,
        user: str,
        headers: dict[str, str] | None = None,
        session_token: str | None = None,
        *,
        persist_debounce: float = DEFAULT_PERSIST_DEBOUNCE,
        clock: Callable[[], float] = time.monotonic,
        suggestion_generator: Callable[..., list[dict[str, Any]]] = suggestions_mod.suggest_interactions,
    ) -> None:
        self.service = service
        self.user = user
        self.headers = dict(headers or {})
        self.session_token = session_token
        self.persist_debounce = max(0.0, float(persist_debounce))
        self.clock = clock
        self.suggestion_generator = suggestion_generator
        self.preview_mode = _initial_preview_mode(service.config)
        self.mode = "edit"
        self.preview_version = 0
        self.error = ""
        self.status = ""

        self.dashboards: list[Dashboard] = []
        self.dashboard: Dashboard | None = None
        self.messages: list[Any] = []
        self.qmd = ""
        self.revision = ""
        self._store_revision = ""
        self.inspect: dict[str, Any] = {"ok": False, "parse_ok": False, "dashboard": {"tabs": [], "items": []}, "raw_dashboard": {}, "diagnostics": []}
        self.last_valid_inspect = self.inspect
        self.active_tab = "main"
        self.selection: dict[str, Any] | None = None
        self.suggestions: list[dict[str, Any]] = []
        self.last_suggest_fp = ""

        self.undo_stack: list[dict[str, Any]] = []
        self.redo_stack: list[dict[str, Any]] = []

        self._lock = threading.RLock()
        self._persist_timer: threading.Timer | None = None
        self.preview_cache: dict[str, Any] = {"key": None, "html": None, "error": None, "id": None}
        self.last_created_selection: dict[str, Any] | None = None
        self.welcome_cache: dict[str, Any] | None = None
        self.welcome_key: tuple[Any, ...] | None = None

    # ------------------------------------------------------------------
    # Dashboard loading / syncing
    # ------------------------------------------------------------------
    def list_dashboards(self) -> list[Dashboard]:
        self.dashboards = list(self.service.list_dashboards(self.user))
        return self.dashboards

    def initial_open(self) -> None:
        dashboards = self.list_dashboards()
        if dashboards and self.dashboard is None:
            self.open_dashboard(dashboards[0].id)

    def open_dashboard(self, dashboard_id: str | None) -> None:
        self._cancel_persist()
        if not dashboard_id:
            self.dashboard = None
            self.qmd = ""
            self.revision = ""
            self._store_revision = ""
            self.inspect = {"ok": False, "parse_ok": False, "dashboard": {"tabs": [], "items": []}, "raw_dashboard": {}, "diagnostics": []}
            self.last_valid_inspect = self.inspect
            self.messages = []
            self.selection = None
            self.suggestions = []
            self.undo_stack = []
            self.redo_stack = []
            self.active_tab = "main"
            self.last_suggest_fp = ""
            self.welcome_cache = None
            self.welcome_key = None
            return
        dashboard = self.service.get_dashboard(dashboard_id, self.user)
        self.dashboard = dashboard
        self.qmd = dashboard.working_qmd
        self.revision = qmd_revision(self.qmd)
        self._store_revision = self.revision
        self.inspect = self._inspect(self.qmd)
        if self.inspect.get("parse_ok"):
            self.last_valid_inspect = self.inspect
        self.messages = list(self.service.messages(dashboard.id, self.user))
        self.selection = None
        self.suggestions = []
        self.undo_stack = []
        self.redo_stack = []
        tabs = _tab_ids(self.inspect)
        self.active_tab = tabs[0] if tabs else "main"
        self.last_suggest_fp = _structural_fingerprint(self.inspect)
        self.error = ""
        self.preview_cache = {"key": None, "html": None, "error": None, "id": None}
        self.last_created_selection = None
        self.welcome_cache = None
        self.welcome_key = None
        self.list_dashboards()

    def _sync_from_store(self) -> None:
        """Reload the current dashboard after an external commit."""
        if self.dashboard is None:
            return
        self._cancel_persist()
        dashboard = self.service.get_dashboard(self.dashboard.id, self.user)
        self.dashboard = dashboard
        self.qmd = dashboard.working_qmd
        self.revision = qmd_revision(self.qmd)
        self._store_revision = self.revision
        self.inspect = self._inspect(self.qmd)
        if self.inspect.get("parse_ok"):
            self.last_valid_inspect = self.inspect
        self.messages = list(self.service.messages(dashboard.id, self.user))
        self._revalidate_selection()
        self._validate_active_tab()
        self.last_suggest_fp = _structural_fingerprint(self.inspect)

    def _inspect(self, qmd: str) -> dict[str, Any]:
        try:
            info = self.service.bridge.inspect(qmd, self.service.work_base())
        except Exception as exc:
            return {"ok": False, "parse_ok": False, "parse_error": str(exc), "dashboard": {"tabs": [], "items": []}, "raw_dashboard": {}, "diagnostics": []}
        if not isinstance(info, dict):
            return {"ok": False, "parse_ok": False, "parse_error": "inspect failed", "dashboard": {"tabs": [], "items": []}, "raw_dashboard": {}, "diagnostics": []}
        info.setdefault("dashboard", {"tabs": [], "items": []})
        info.setdefault("raw_dashboard", {})
        info.setdefault("diagnostics", [])
        return info

    # ------------------------------------------------------------------
    # Persistence debounce
    # ------------------------------------------------------------------
    def _cancel_persist(self) -> None:
        with self._lock:
            if self._persist_timer is not None:
                self._persist_timer.cancel()
                self._persist_timer = None

    def _schedule_persist(self) -> None:
        if self.dashboard is None:
            return
        if self.persist_debounce <= 0:
            self.flush_persist()
            return
        with self._lock:
            if self._persist_timer is not None:
                self._persist_timer.cancel()
            snapshot = copy.deepcopy(self.dashboard)
            qmd = self.qmd
            expected = self.revision
            timer = threading.Timer(self.persist_debounce, self._persist_timer_fire, args=(snapshot, qmd, expected))
            timer.daemon = True
            self._persist_timer = timer
            timer.start()

    def _persist_timer_fire(self, snapshot: Dashboard, qmd: str, expected: str) -> None:
        with self._lock:
            if self.dashboard is None or self.dashboard.id != snapshot.id or self.revision != expected:
                return
            try:
                stored = self.service.store.get_dashboard(snapshot.id, self.user)
                if qmd_revision(stored.working_qmd) != self._store_revision:
                    return
                snapshot.working_qmd = qmd
                snapshot.pinned_tables = list(self.dashboard.pinned_tables)
                self.service.store.update_dashboard(snapshot, self.user)
                self._store_revision = expected
                self.dashboard.updated_at = snapshot.updated_at
            except Exception:
                return

    def flush_persist(self, *, allow_external: bool = False) -> None:
        with self._lock:
            if self.dashboard is None:
                return
            if self._persist_timer is not None:
                self._persist_timer.cancel()
                self._persist_timer = None
            if self.revision == self._store_revision:
                return
            stored = self.service.store.get_dashboard(self.dashboard.id, self.user)
            stored_rev = qmd_revision(stored.working_qmd)
            if stored_rev != self._store_revision and not allow_external:
                raise StaleRevision("The draft changed elsewhere. Reload before continuing.", external=True)
            self.dashboard.working_qmd = self.qmd
            updated = self.service.store.update_dashboard(self.dashboard, self.user)
            self.dashboard = updated
            self._store_revision = self.revision

    # ------------------------------------------------------------------
    # Revision checks and commits
    # ------------------------------------------------------------------
    def _check_base(self, base_revision: str | None) -> None:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        if base_revision is not None and str(base_revision) != self.revision:
            raise StaleRevision("The draft changed. Reload and try again.")
        stored = self.service.store.get_dashboard(self.dashboard.id, self.user)
        stored_rev = qmd_revision(stored.working_qmd)
        if stored_rev != self._store_revision:
            raise StaleRevision("The draft changed elsewhere. Reload and try again.", external=True)

    def _record_undo(self, before: str, after: str, *, source: str, coalesce: bool) -> None:
        now = self.clock()
        if (
            coalesce
            and source == "qmd_text"
            and self.undo_stack
            and self.undo_stack[-1].get("source") == "qmd_text"
            and self.undo_stack[-1].get("open_burst")
            and now - float(self.undo_stack[-1].get("last_time", 0.0)) <= UNDO_BURST_SECONDS
        ):
            self.undo_stack[-1]["after"] = after
            self.undo_stack[-1]["last_time"] = now
        else:
            self.undo_stack.append(
                {
                    "before": before,
                    "after": after,
                    "source": source,
                    "last_time": now,
                    "open_burst": bool(coalesce and source == "qmd_text"),
                }
            )
            if len(self.undo_stack) > UNDO_LIMIT:
                del self.undo_stack[: len(self.undo_stack) - UNDO_LIMIT]

    def _accept_text(
        self,
        text: str,
        inspect: Mapping[str, Any],
        *,
        source: str,
        coalesce: bool = False,
        auto_suggest: bool = True,
    ) -> bool:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        if not inspect.get("parse_ok"):
            diagnostics = inspect.get("diagnostics") or []
            message = str(inspect.get("parse_error") or "The QMD could not be parsed.")
            raise InvalidQMD(message, diagnostics if isinstance(diagnostics, list) else [])
        if text == self.qmd:
            return False
        before = self.qmd
        old_fp = _structural_fingerprint(self.inspect)
        self.qmd = text
        self.revision = qmd_revision(text)
        self.inspect = dict(inspect)
        self.last_valid_inspect = self.inspect
        self.dashboard.working_qmd = text
        self._record_undo(before, text, source=source, coalesce=coalesce)
        self.redo_stack.clear()
        self._validate_active_tab()
        self._revalidate_selection()
        self._schedule_persist()
        new_fp = _structural_fingerprint(self.inspect)
        if auto_suggest and source != "qmd_text" and new_fp != old_fp and new_fp != self.last_suggest_fp:
            self._generate_suggestions()
        return True

    def commit_text(
        self,
        text: str,
        base_revision: str | None,
        *,
        source: str = "qmd_text",
        coalesce: bool = False,
        auto_suggest: bool = True,
    ) -> bool:
        self._check_base(base_revision)
        info = self._inspect(text)
        return self._accept_text(text, info, source=source, coalesce=coalesce, auto_suggest=auto_suggest)

    def commit_operation(
        self,
        op: Mapping[str, Any],
        base_revision: str | None,
        *,
        source: str = "operation",
        auto_suggest: bool = True,
    ) -> bool:
        self._check_base(base_revision)
        result = self.service.bridge.apply_operation(self.qmd, self.service.work_base(), dict(op))
        if not isinstance(result, dict) or not result.get("ok"):
            raise EditorError(str((result or {}).get("error") or "operation failed"))
        text = str(result.get("text") or "")
        info = self._inspect(text)
        if not info.get("parse_ok"):
            raise InvalidQMD(str(info.get("parse_error") or "operation produced invalid QMD"), info.get("diagnostics") or [])
        return self._accept_text(text, info, source=source, coalesce=False, auto_suggest=auto_suggest)

    # ------------------------------------------------------------------
    # Selection / focus
    # ------------------------------------------------------------------
    def _find_item(self, *, path: str | None = None, item_id: str | None = None) -> dict[str, Any] | None:
        for item in _items(self.inspect):
            if path is not None and item.get("path") == path:
                return item
            if item_id is not None and item.get("id") == item_id:
                return item
        return None

    def _selection_span(self, selection: dict[str, Any]) -> dict[str, Any] | None:
        spans = _spans(self.inspect)
        if selection.get("type") == "component":
            path = selection.get("path")
            span = spans.get(path)
            if isinstance(span, dict):
                return span
            query_span = spans.get(f"{path}.query")
            return query_span if isinstance(query_span, dict) else None
        if selection.get("type") == "input":
            name = selection.get("name")
            span = spans.get(f"params.{name}") or spans.get("params")
            return span if isinstance(span, dict) else None
        return None

    def _enrich_selection(self) -> dict[str, Any] | None:
        if not self.selection:
            return None
        sel = dict(self.selection)
        sel["span"] = self._selection_span(sel)
        if sel.get("type") == "component":
            item = self._find_item(path=sel.get("path"), item_id=sel.get("id"))
            if item is None:
                return None
            # Prefer stable id lookup if the path changed.
            if sel.get("id"):
                by_id = self._find_item(item_id=sel["id"])
                if by_id is not None:
                    item = by_id
            sel.update(
                {
                    "path": item.get("path"),
                    "id": item.get("id"),
                    "kind": item.get("kind"),
                    "title": item.get("title"),
                    "label": _item_label(item),
                    "metric": item.get("metric"),
                    "markdown": None,
                    "tab": _tab_of_item(self.inspect, str(item.get("path") or "")),
                }
            )
            sel["span"] = self._selection_span(sel)
            if item.get("kind") == "markdown":
                sel["markdown"] = _markdown_source(self.qmd, sel["span"])
            return sel
        if sel.get("type") == "input":
            view = self.inspect.get("dashboard") or {}
            name = sel.get("name")
            params = view.get("params") or {}
            if name not in params:
                return None
            param = params[name]
            sel["label"] = str((param or {}).get("label") or name)
            sel["param"] = param
            sel["span"] = self._selection_span(sel)
            return sel
        if sel.get("type") == "intent":
            sel["label"] = _kind_label(str(sel.get("kind") or ""))
            return sel
        return None

    def _revalidate_selection(self) -> None:
        if not self.selection:
            return
        if self.selection.get("type") == "intent":
            return
        enriched = self._enrich_selection()
        if enriched is None:
            self.selection = None
        else:
            self.selection = {
                key: enriched[key]
                for key in ("type", "path", "id", "kind", "name")
                if key in enriched and enriched[key] is not None
            }

    def _validate_active_tab(self) -> None:
        tabs = _tab_ids(self.inspect)
        if tabs:
            if self.active_tab not in tabs:
                self.active_tab = tabs[0]
        else:
            self.active_tab = "main"

    def select_component(self, *, path: str | None = None, item_id: str | None = None) -> dict[str, Any]:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        item = self._find_item(path=path, item_id=item_id)
        if item is None:
            raise EditorError("Component not found in the current draft.")
        tab = _tab_of_item(self.inspect, str(item.get("path") or ""))
        if tab:
            self.active_tab = tab
        self.selection = {"type": "component", "path": item.get("path"), "id": item.get("id"), "kind": item.get("kind")}
        return self.state()

    def select_input(self, name: str) -> dict[str, Any]:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        if name not in _param_names(self.inspect):
            raise EditorError(f"Input {name!r} was not found in the current draft.")
        self.selection = {"type": "input", "name": name}
        return self.state()

    def select_tab(self, tab_id: str) -> None:
        tabs = _tab_ids(self.inspect)
        if tabs and tab_id not in tabs:
            raise EditorError(f"Unknown tab {tab_id!r}.")
        self.active_tab = tab_id
        if self.selection and self.selection.get("type") == "component":
            sel_tab = _tab_of_item(self.inspect, str(self.selection.get("path") or ""))
            if sel_tab and sel_tab != tab_id:
                self.selection = None

    def clear_selection(self) -> None:
        self.selection = None

    def start_intent(self, kind: str) -> None:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        if kind not in ("plot", "table", "kpi", "input"):
            raise EditorError(f"Unknown component kind {kind!r}.")
        self.selection = {"type": "intent", "kind": kind}

    def cancel_intent(self) -> None:
        if self.selection and self.selection.get("type") == "intent":
            self.selection = None

    def focus_prompt(self) -> str:
        """Build the bounded focused-editing context for the LLM."""
        if not self.selection:
            return ""
        sel = self.selection
        if sel.get("type") == "intent":
            kind = str(sel.get("kind") or "")
            tab_note = (
                f" Add it to the active tab `{self.active_tab}` using the `tab_id` field when the operation supports it."
                if (self.inspect.get("dashboard") or {}).get("explicit_tabs")
                else ""
            )
            if kind in ("plot", "table"):
                detail = (
                    "For a plot/table, reuse an existing model when it fits or create a new one with `upsert_model`, "
                    "then add the component with `add_item` using a query that references `{{models.<name>}}`. "
                    "Name the model you created or reused in your reply."
                )
            elif kind == "kpi":
                detail = (
                    "For a KPI, reuse an existing metric when it fits or create/update a model and metric with "
                    "`upsert_model`/`upsert_metric`, then add a `.kpi` card with `add_item` referring to that metric. "
                    "Name the metric/model you created or reused in your reply."
                )
            else:
                detail = (
                    "For an input, create or update the parameter definition with `upsert_param` (all q2dash parameter "
                    "types are supported; its sidebar placeholder is inserted automatically). Name the input in your reply."
                )
            return (
                f"The user chose **Add {kind}** in the editor and this message is their description of the new {kind}. "
                f"Do not ask for a separate form; create everything in this turn using q2dash studio operations "
                f"(`q2dash_apply_operation`).{tab_note} {detail} Validate with `q2dash_validate` before finishing."
            )
        view = self.inspect.get("dashboard") or {}
        enriched = self._enrich_selection() or {}
        span = enriched.get("span")
        spans = _spans(self.inspect)
        if sel.get("type") == "component" and sel.get("kind") in ("plot", "table"):
            code_span = spans.get(f"{sel.get('path')}.query") or span
        else:
            code_span = span
        fragment = _span_text(self.qmd, code_span)[:FOCUS_FRAGMENT_LIMIT]
        related: dict[str, Any] = {}
        if sel.get("type") == "component":
            item = self._find_item(path=sel.get("path"), item_id=sel.get("id")) or {}
            kind = sel.get("kind")
            target = f"component {kind} id={sel.get('id')!r} title={_item_label(item)!r} path={sel.get('path')!r} tab={_tab_of_item(self.inspect, str(sel.get('path') or ''))!r}"
            models = view.get("models") or {}
            metrics = view.get("metrics") or {}
            params = view.get("params") or {}
            selections = view.get("selections") or {}
            model_names: list[str] = []
            param_names: list[str] = []
            if kind in ("plot", "table"):
                query = str(item.get("query") or "")
                model_names = list(dict.fromkeys(_MODEL_REF.findall(query)))
                param_names = list(dict.fromkeys(_PARAM_REF.findall(query)))
            elif kind == "kpi":
                metric_name = item.get("metric")
                metric = metrics.get(metric_name) if metric_name else None
                if metric is not None:
                    related["metrics"] = {metric_name: metric}
                    model_name = metric.get("model")
                    if model_name and model_name in models:
                        related["models"] = {model_name: models[model_name]}
                        model_names = [model_name]
                if metric_name:
                    related["kpi_metric"] = metric_name
            if model_names:
                related["models"] = {name: models[name] for name in model_names if name in models}
                filters: list[str] = []
                for name in model_names:
                    model = models.get(name) or {}
                    for sel_name in model.get("filter_by") or []:
                        if sel_name in selections and sel_name not in filters:
                            filters.append(sel_name)
                    for sel_name, definition in selections.items():
                        if isinstance(definition, dict) and definition.get("from") == sel.get("id") and sel_name not in filters:
                            filters.append(sel_name)
                if filters:
                    related["selections"] = {name: selections[name] for name in filters}
                related_metrics = {name: metric for name, metric in metrics.items() if isinstance(metric, dict) and metric.get("model") in model_names}
                if related_metrics:
                    related["metrics"] = related_metrics
                param_names = list(dict.fromkeys(param_names + _PARAM_REF.findall(json.dumps(related.get("models") or {}, default=str))))
                if param_names:
                    related["params"] = {name: params[name] for name in param_names if name in params}
            elif kind == "markdown":
                target = f"component markdown card path={sel.get('path')!r}"
        elif sel.get("type") == "input":
            name = sel.get("name")
            params = view.get("params") or {}
            target = f"input parameter params.{name} (name={name!r})"
            related["params"] = {name: params.get(name)} if name in params else {}
            spans_input = spans.get(f"params.{name}") or spans.get("params")
            fragment = _span_text(self.qmd, spans_input)[:FOCUS_FRAGMENT_LIMIT]
        else:
            target = str(sel)
        definitions = json.dumps(related, ensure_ascii=False, indent=2, default=str)
        if len(definitions) > FOCUS_DEFINITIONS_LIMIT:
            definitions = definitions[:FOCUS_DEFINITIONS_LIMIT] + "\n... [truncated]"
        parts = [
            f"The user has focused {target} on the Canvas. Treat ambiguous requests (for example "
            '"change its title", "change its colour", "make it a table") as targeting this focused item.',
            "Use q2dash studio operations addressed to this exact target/path/id (`q2dash_apply_operation`); "
            "prefer `update_item` with the target path. Keep its id and placement stable unless asked. "
            "If satisfying the request requires changing a shared model, metric, input or selection, say so and "
            "use `upsert_model`/`upsert_metric`/`upsert_param`/`upsert_selection` as appropriate. "
            "If the user explicitly asks for a different component or dashboard-wide change, follow that request.",
        ]
        if fragment.strip():
            parts.append("Selected QMD block:\n```qmd\n" + fragment.strip() + "\n```")
        if definitions.strip() not in ("", "{}"):
            parts.append("Related definitions:\n```json\n" + definitions + "\n```")
        parts.append("Validate with `q2dash_validate` after your edits.")
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Undo / redo
    # ------------------------------------------------------------------
    def _restore_text(self, text: str, *, base_revision: str | None) -> None:
        self._check_base(base_revision)
        info = self._inspect(text)
        if not info.get("parse_ok"):
            raise InvalidQMD(str(info.get("parse_error") or "saved undo state no longer parses"), info.get("diagnostics") or [])
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        self.qmd = text
        self.revision = qmd_revision(text)
        self.inspect = dict(info)
        self.last_valid_inspect = self.inspect
        self.dashboard.working_qmd = text
        self._validate_active_tab()
        self._revalidate_selection()
        self._schedule_persist()
        self.last_suggest_fp = _structural_fingerprint(self.inspect)

    def undo(self, base_revision: str | None = None) -> str:
        if not self.undo_stack:
            return "Nothing to undo"
        self._check_base(base_revision)
        entry = self.undo_stack.pop()
        current = self.qmd
        self._restore_text(str(entry["before"]), base_revision=None)
        self.redo_stack.append({"qmd": current, "source": entry.get("source", "undo")})
        return "Undone"

    def redo(self, base_revision: str | None = None) -> str:
        if not self.redo_stack:
            return "Nothing to redo"
        self._check_base(base_revision)
        entry = self.redo_stack.pop()
        current = self.qmd
        self._restore_text(str(entry["qmd"]), base_revision=None)
        self.undo_stack.append(
            {
                "before": current,
                "after": str(entry["qmd"]),
                "source": entry.get("source", "redo"),
                "last_time": self.clock(),
                "open_burst": False,
            }
        )
        if len(self.undo_stack) > UNDO_LIMIT:
            del self.undo_stack[: len(self.undo_stack) - UNDO_LIMIT]
        return "Redone"

    # ------------------------------------------------------------------
    # Suggestions
    # ------------------------------------------------------------------
    def _generate_suggestions(self, *, force: bool = False) -> None:
        if self.dashboard is None:
            self.suggestions = []
            return
        fp = _structural_fingerprint(self.inspect)
        if not force and fp == self.last_suggest_fp and self.suggestions:
            return
        self.last_suggest_fp = fp
        try:
            generated = self.suggestion_generator(
                self.service.bridge,
                self.qmd,
                self.service.work_base(),
                self.inspect,
                base_revision=self.revision,
            )
        except Exception:
            generated = []
        self.suggestions = [s for s in generated if isinstance(s, dict)][:3]

    def apply_suggestion(self, suggestion_id: str, base_revision: str | None = None) -> str:
        item = next((s for s in self.suggestions if s.get("id") == suggestion_id), None)
        if item is None:
            raise EditorError("That interaction suggestion is no longer available.")
        if str(item.get("base_revision") or "") != self.revision or (base_revision is not None and str(base_revision) != self.revision):
            raise EditorError("This interaction suggestion is stale because the draft changed. Ask for new suggestions.")
        self._check_base(base_revision)
        text = self.qmd
        for op in item.get("ops") or []:
            try:
                result = self.service.bridge.apply_operation(text, self.service.work_base(), op)
            except Exception as exc:
                raise EditorError(f"Could not apply suggestion: {exc}") from exc
            if not isinstance(result, dict) or not result.get("ok"):
                raise EditorError(f"Could not apply suggestion: {(result or {}).get('error', 'operation failed')}")
            text = str(result.get("text") or "")
        info = self._inspect(text)
        if not info.get("parse_ok"):
            raise EditorError(f"Could not apply suggestion: {info.get('parse_error') or 'invalid QMD'}")
        self._accept_text(text, info, source="suggestion", coalesce=False, auto_suggest=False)
        # Rebuild the remaining cards against the new draft/revision so the
        # rest of the batch stays applicable with fresh operations (and the
        # applied suggestion is not proposed again because its filter/selection
        # now already exists).
        self._generate_suggestions(force=True)
        self.last_suggest_fp = _structural_fingerprint(self.inspect)
        return "Suggestion applied"

    def dismiss_suggestion(self, suggestion_id: str) -> str:
        self.suggestions = [s for s in self.suggestions if s.get("id") != suggestion_id]
        return "Suggestion dismissed"

    # ------------------------------------------------------------------
    # Component / tab / input operations
    # ------------------------------------------------------------------
    def _unique_component_id(self, base: str | None, fallback: str) -> str:
        existing = {str(item.get("id")) for item in _items(self.inspect) if item.get("id")}
        existing.update(str(x) for x in ((self.inspect.get("dashboard") or {}).get("component_ids") or []))
        root = re.sub(r"[^A-Za-z0-9_-]+", "-", str(base or fallback)).strip("-") or fallback
        candidate = f"{root}-copy"
        index = 2
        while candidate in existing:
            candidate = f"{root}-copy-{index}"
            index += 1
        return candidate

    def _unique_param_name(self, base: str) -> str:
        existing = set(_param_names(self.inspect))
        candidate = f"{base}_copy"
        index = 2
        while candidate in existing:
            candidate = f"{base}_copy_{index}"
            index += 1
        return candidate

    def add_markdown(self, base_revision: str | None = None) -> dict[str, Any]:
        before_paths = {str(item.get("path")) for item in _items(self.inspect)}
        explicit = bool((self.inspect.get("dashboard") or {}).get("explicit_tabs"))
        op: dict[str, Any] = {"op": "add_item", "kind": "markdown", "title": "New text", "markdown": "New text."}
        if explicit:
            op["tab_id"] = self.active_tab
        self.commit_operation(op, base_revision, source="operation")
        for item in _items(self.inspect):
            if item.get("kind") == "markdown" and str(item.get("path")) not in before_paths:
                self.selection = {"type": "component", "path": item.get("path"), "id": item.get("id"), "kind": "markdown"}
                self.last_created_selection = dict(self.selection)
                return self.state()
        # Fallback: pick a markdown item on the active tab.
        for item in _items(self.inspect):
            if item.get("kind") == "markdown":
                self.selection = {"type": "component", "path": item.get("path"), "id": item.get("id"), "kind": "markdown"}
                self.last_created_selection = dict(self.selection)
                return self.state()
        raise EditorError("Markdown component was not found after insertion.")

    def clone_selection(self, base_revision: str | None = None) -> dict[str, Any]:
        if not self.selection or self.selection.get("type") not in ("component", "input"):
            raise EditorError("Select a component or input to clone first.")
        self._check_base(base_revision)
        if self.selection.get("type") == "input":
            name = str(self.selection.get("name"))
            params = (self.inspect.get("dashboard") or {}).get("params") or {}
            if name not in params:
                raise EditorError("Input not found.")
            new_name = self._unique_param_name(name)
            param = copy.deepcopy(params[name])
            if isinstance(param, dict) and isinstance(param.get("label"), str):
                param["label"] = f"{param['label']} copy"
            self.commit_operation({"op": "upsert_param", "name": new_name, "param": param}, None, source="operation")
            self.selection = {"type": "input", "name": new_name}
            return self.state()
        path = self.selection.get("path")
        item = self._find_item(path=str(path), item_id=self.selection.get("id"))
        if item is None:
            raise EditorError("Component not found.")
        kind = str(item.get("kind"))
        new_id = self._unique_component_id(item.get("id"), kind)
        title = f"{_item_label(item)} copy"
        tab_id = _tab_of_item(self.inspect, str(item.get("path") or "")) or self.active_tab
        op: dict[str, Any] = {"op": "add_item", "kind": kind, "id": new_id, "title": title}
        if kind == "markdown":
            op["markdown"] = item.get("markdown") or ""
        elif kind in ("plot", "table"):
            op["query"] = item.get("query") or ""
        elif kind == "kpi":
            op["metric"] = item.get("metric") or ""
        placement = item.get("placement")
        if isinstance(placement, dict):
            w = int(placement.get("w") or 1)
            h = int(placement.get("h") or 1)
            col = int(placement.get("col") or 1) + w
            row = int(placement.get("row") or 1)
            if col + w - 1 > 12:
                col = 1
                row += h
            op.update({"col": col, "row": row, "w": w, "h": h})
        if (self.inspect.get("dashboard") or {}).get("explicit_tabs"):
            op["tab_id"] = tab_id
        before_paths = {str(i.get("path")) for i in _items(self.inspect)}
        self.commit_operation(op, None, source="operation")
        new_item = self._find_item(item_id=new_id)
        if new_item is None:
            candidates = [
                candidate for candidate in _items(self.inspect)
                if str(candidate.get("path")) not in before_paths and candidate.get("kind") == kind
            ]
            new_item = candidates[0] if candidates else None
        if new_item is not None:
            self.selection = {"type": "component", "path": new_item.get("path"), "id": new_item.get("id"), "kind": new_item.get("kind")}
        return self.state()

    def delete_selection(self, base_revision: str | None = None) -> None:
        if not self.selection or self.selection.get("type") not in ("component", "input"):
            raise EditorError("Select a component or input to delete first.")
        self._check_base(base_revision)
        if self.selection.get("type") == "input":
            name = str(self.selection.get("name"))
            self.commit_operation({"op": "delete_param", "name": name}, None, source="operation")
        else:
            path = str(self.selection.get("path"))
            item = self._find_item(path=path, item_id=self.selection.get("id"))
            if item is None:
                raise EditorError("Component not found.")
            self.commit_operation({"op": "delete_item", "path": item.get("path")}, None, source="operation")
        self.selection = None
        self.last_created_selection = None

    def update_markdown(self, path: str, markdown: str, base_revision: str | None = None) -> None:
        item = self._find_item(path=path)
        if item is None or item.get("kind") != "markdown":
            raise EditorError("Markdown component not found.")
        self.commit_operation({"op": "update_item", "path": item.get("path"), "markdown": markdown}, base_revision, source="operation")
        self.selection = {"type": "component", "path": item.get("path"), "id": item.get("id"), "kind": "markdown"}

    def canvas_move(self, path: str, col: int, row: int, w: int, h: int, base_revision: str | None = None) -> None:
        item = self._find_item(path=path)
        if item is None:
            raise EditorError("Component not found.")
        tab = _tab_of_item(self.inspect, path)
        if tab:
            self.active_tab = tab
        self.selection = {"type": "component", "path": item.get("path"), "id": item.get("id"), "kind": item.get("kind")}
        self.commit_operation(
            {"op": "update_item", "path": item.get("path"), "col": int(col), "row": int(row), "w": int(w), "h": int(h)},
            base_revision,
            source="operation",
        )

    def tab_add(self, base_revision: str | None = None) -> None:
        before = set(_tab_ids(self.inspect))
        self.commit_operation({"op": "add_tab"}, base_revision, source="operation")
        new_ids = [tab for tab in _tab_ids(self.inspect) if tab not in before]
        if new_ids:
            self.active_tab = new_ids[-1]
            self.selection = None

    def tab_rename(self, tab_id: str, title: str, base_revision: str | None = None) -> None:
        title = title.strip()
        if not title:
            raise EditorError("Tab title cannot be empty.")
        self.commit_operation({"op": "rename_tab", "id": tab_id, "title": title}, base_revision, source="operation")

    def tab_reorder(self, tab_id: str, *, to_index: int | None = None, direction: str | None = None, base_revision: str | None = None) -> None:
        op: dict[str, Any] = {"op": "reorder_tab", "id": tab_id}
        if to_index is not None:
            op["to_index"] = int(to_index)
        elif direction is not None:
            op["direction"] = direction
        else:
            raise EditorError("Specify a tab destination.")
        self.commit_operation(op, base_revision, source="operation")

    def tab_delete(self, tab_id: str, base_revision: str | None = None) -> None:
        self.commit_operation({"op": "delete_tab", "id": tab_id}, base_revision, source="operation")
        self._validate_active_tab()
        if self.selection and self.selection.get("type") == "component":
            sel_tab = _tab_of_item(self.inspect, str(self.selection.get("path") or ""))
            if sel_tab != self.active_tab:
                self.selection = None

    def move_to_tab(self, tab_id: str, *, path: str | None = None, base_revision: str | None = None) -> None:
        if self.selection and self.selection.get("type") == "component" and path is None:
            path = str(self.selection.get("path") or "")
        if not path:
            raise EditorError("Select a component to move.")
        item = self._find_item(path=path)
        if item is None:
            raise EditorError("Component not found.")
        if tab_id not in _tab_ids(self.inspect):
            raise EditorError(f"Unknown tab {tab_id!r}.")
        self.commit_operation({"op": "move_item", "path": item.get("path"), "tab_id": tab_id}, base_revision, source="operation")
        self.active_tab = tab_id
        self._revalidate_selection()

    # ------------------------------------------------------------------
    # Pending local edits helper
    # ------------------------------------------------------------------
    def _flush_pending(self, payload: Mapping[str, Any], *, action_label: str, allow_discard: bool = False) -> bool:
        """Apply pending QMD text if valid. Returns True when invalid text was discarded."""
        if payload.get("inline_dirty"):
            raise EditorError(f"Save or cancel the Markdown editor before {action_label}.")
        pending = payload.get("pending_qmd")
        if not isinstance(pending, str) or pending == self.qmd:
            return False
        base = payload.get("base_revision")
        try:
            self.commit_text(pending, base, source="qmd_text", coalesce=False, auto_suggest=False)
            return True
        except InvalidQMD as exc:
            if allow_discard and payload.get("discard_local"):
                return True
            if allow_discard:
                raise NeedsDiscard(f"Cannot {action_label}: fix the QMD errors first, or discard your local changes.") from exc
            raise EditorError(f"Cannot {action_label}: {exc}") from exc

    # ------------------------------------------------------------------
    # Chat / suggestions / lifecycle actions
    # ------------------------------------------------------------------
    def _after_chat_selection(self, before_items: set[tuple[str, str | None]], before_params: set[str]) -> None:
        if self.selection and self.selection.get("type") == "intent":
            kind = str(self.selection.get("kind") or "")
            if kind == "input":
                new_params = [name for name in _param_names(self.inspect) if name not in before_params]
                if new_params:
                    self.selection = {"type": "input", "name": new_params[-1]}
                    self.last_created_selection = dict(self.selection)
                return
            new_items = [
                item
                for item in _items(self.inspect)
                if (str(item.get("kind")), str(item.get("id")) if item.get("id") is not None else str(item.get("path")))
                not in before_items
                and item.get("kind") == kind
            ]
            if new_items:
                chosen = new_items[-1]
                self.selection = {"type": "component", "path": chosen.get("path"), "id": chosen.get("id"), "kind": chosen.get("kind")}
                self.last_created_selection = dict(self.selection)
                tab = _tab_of_item(self.inspect, str(chosen.get("path") or ""))
                if tab:
                    self.active_tab = tab
            return
        self._revalidate_selection()

    def _chat_turn(
        self,
        text: str,
        payload: Mapping[str, Any] | None = None,
        *,
        instruction_prompt: str | None = None,
        read_only: bool = False,
        use_focus: bool = True,
        action_label: str = "send a message",
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        payload = payload or {}
        text = (text or "").strip()
        if not text:
            raise EditorError("Type a message first.")
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        self._flush_pending(payload, action_label=action_label)
        self.flush_persist()
        focus_prompt = self.focus_prompt() if use_focus else ""
        before_qmd = self.qmd
        before_items = {
            (str(item.get("kind")), str(item.get("id")) if item.get("id") is not None else str(item.get("path")))
            for item in _items(self.inspect)
        }
        before_params = set(_param_names(self.inspect))
        self.flush_persist()
        result = self.service.run_turn(
            self.dashboard.id,
            self.user,
            text,
            self.headers,
            self.session_token,
            focus_prompt=focus_prompt or None,
            instruction_prompt=instruction_prompt,
            read_only=read_only,
            progress=progress,
        )
        self.dashboard = result.dashboard
        self.qmd = result.dashboard.working_qmd
        self.revision = qmd_revision(self.qmd)
        self._store_revision = self.revision
        self._cancel_persist()
        self.inspect = self._inspect(self.qmd)
        if self.inspect.get("parse_ok"):
            self.last_valid_inspect = self.inspect
        self.messages = list(self.service.messages(self.dashboard.id, self.user))
        if self.qmd != before_qmd:
            self._record_undo(before_qmd, self.qmd, source="chat", coalesce=False)
            self.redo_stack.clear()
        self._validate_active_tab()
        self._after_chat_selection(before_items, before_params)
        new_fp = _structural_fingerprint(self.inspect)
        if self.qmd != before_qmd and new_fp != self.last_suggest_fp:
            self._generate_suggestions()
        self.list_dashboards()

    def chat(
        self,
        text: str,
        payload: Mapping[str, Any] | None = None,
        *,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._chat_turn(text, payload, action_label="send a message", progress=progress)
        self.status = "Draft updated"

    def suggest_ideas(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        """Ask the assistant for open, read-only suggestions about the current dashboard."""
        self._chat_turn(
            SUGGEST_IDEAS_TEXT,
            payload,
            instruction_prompt=SUGGEST_IDEAS_INSTRUCTION,
            read_only=True,
            use_focus=False,
            action_label="ask for suggestions",
            progress=progress,
        )
        self.status = "Suggestions added to chat"

    def save(self, payload: Mapping[str, Any] | None = None) -> str:
        payload = payload or {}
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        self._flush_pending(payload, action_label="save")
        self.flush_persist()
        saved, version = self.service.save_dashboard(self.dashboard.id, self.user)
        self.dashboard = saved
        self._store_revision = qmd_revision(saved.working_qmd)
        self.list_dashboards()
        self.status = f"Saved version {version}"
        return version

    def publish(self, payload: Mapping[str, Any] | None = None) -> None:
        payload = payload or {}
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        self._flush_pending(payload, action_label="publish")
        self.flush_persist()
        published = self.service.publish_dashboard(self.dashboard.id, self.user, self.headers, self.session_token)
        self.dashboard = self.service.get_dashboard(published.id, self.user)
        self._store_revision = qmd_revision(self.dashboard.working_qmd)
        self.list_dashboards()
        self.status = f"Published: {published.connect_content_url}"

    def export_bundle(self, payload: Mapping[str, Any] | None = None) -> str:
        payload = payload or {}
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        self._flush_pending(payload, action_label="export the bundle")
        self.flush_persist()
        exported, path = self.service.export_bundle(self.dashboard.id, self.user)
        self.dashboard = self.service.get_dashboard(exported.id, self.user)
        self._store_revision = qmd_revision(self.dashboard.working_qmd)
        self.list_dashboards()
        self.status = f"Exported bundle: {path}"
        return path

    def switch_dashboard(self, dashboard_id: str | None, payload: Mapping[str, Any] | None = None) -> None:
        payload = payload or {}
        if self.dashboard is not None:
            self._flush_pending(payload, action_label="switch dashboards", allow_discard=True)
            self.flush_persist()
        self.open_dashboard(dashboard_id)

    def create_dashboard(self, name: str, data_source: str | None = None) -> None:
        name = (name or "").strip()
        if not name:
            raise EditorError("Enter a dashboard name first.")
        sources = self.service.config.data_sources
        if not sources:
            raise EditorError("No dashboard data source is configured.")
        source_name = data_source or (next(iter(sources)) if len(sources) == 1 else "")
        if not source_name:
            raise EditorError("Choose a data source.")
        self.flush_persist()
        dash = self.service.create_dashboard(self.user, name, source_name)
        self.open_dashboard(dash.id)
        self.status = f"Created {name}"

    def delete_dashboard(self, payload: Mapping[str, Any] | None = None) -> None:
        payload = payload or {}
        if self.dashboard is None:
            return
        if payload.get("inline_dirty"):
            raise EditorError("Save or cancel the Markdown editor before deleting the dashboard.")
        # Deleting is explicit; do not commit pending QMD text first.
        self._cancel_persist()
        deleted_id = self.dashboard.id
        self.service.delete_dashboard(deleted_id, self.user)
        remaining = [d for d in self.list_dashboards() if d.id != deleted_id]
        if remaining:
            self.open_dashboard(remaining[0].id)
        else:
            self.open_dashboard(None)
        self.status = "Dashboard deleted"

    def clear_chat(self, payload: Mapping[str, Any] | None = None) -> None:
        if self.dashboard is None:
            return
        if (payload or {}).get("inline_dirty"):
            raise EditorError("Save or cancel the Markdown editor first.")
        self.flush_persist()
        self.service.clear_messages(self.dashboard.id, self.user)
        self.messages = []
        self.selection = None
        self.suggestions = []
        self.last_created_selection = None
        self.status = "New conversation started"

    def update_editors(self, editor: str, *, add: bool) -> None:
        if self.dashboard is None:
            raise EditorError("Create or select a dashboard first.")
        editor = (editor or "").strip()
        if not editor:
            raise EditorError("Enter a Connect username.")
        editors = list(self.dashboard.editors)
        if add:
            if editor not in editors and editor != self.dashboard.owner:
                editors.append(editor)
        else:
            editors = [e for e in editors if e != editor]
        updated = self.service.set_editors(self.dashboard.id, self.user, editors)
        self.dashboard = updated
        self.list_dashboards()
        self.status = f"Editors: {', '.join(updated.editors) or 'none'}"

    # ------------------------------------------------------------------
    # Initial assistant welcome
    # ------------------------------------------------------------------
    def _welcome_payload(self) -> dict[str, Any] | None:
        """Initial assistant message for an empty conversation.

        Lists available tables and suggests dashboard topics from the current
        dashboard title/theme (or generic topics when there is none).
        """
        if self.dashboard is None or self.messages:
            return None
        view = self.inspect.get("dashboard") or {}
        title = str(view.get("title") or "").strip()
        subtitle = str(view.get("subtitle") or "").strip()
        key = (self.dashboard.id, self.dashboard.data_source, title, subtitle)
        if self.welcome_cache is not None and self.welcome_key == key:
            return self.welcome_cache
        try:
            source = self.service._source_for(self.dashboard)
            token = self.service._viewer_token(source, self.headers, self.session_token)
            catalog = self.service.catalog_factory(source, token or "")
            payload = build_welcome(
                catalog,
                title=title,
                subtitle=subtitle,
                dialect=source_dialect(source),
            )
        except Exception as exc:
            message = str(exc)[:240]
            payload = {
                "greeting": (
                    f"I couldn't list the available tables right now ({message}). Tell me what domain or data you "
                    "want to explore and I can inspect the source once it is reachable."
                ),
                "title": None,
                "tables": [],
                "related": [],
                "suggestions": ["Describe the domain you want to explore, for example sales, customers or orders."],
                "note": "",
            }
        self.welcome_key = key
        self.welcome_cache = payload
        return payload

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------
    def _preview_mode_label(self) -> str:
        return self.preview_mode

    def preview_payload(self) -> dict[str, Any] | None:
        """Return the cached/rendered preview descriptor and HTML for the Canvas."""
        if self.dashboard is None:
            self.preview_cache = {"key": None, "html": None, "error": None, "id": None}
            return None
        dash = copy.copy(self.dashboard)
        dash.working_qmd = self.qmd
        token_hash = hashlib.sha256((self.session_token or "").encode("utf-8")).hexdigest()[:16]
        qmd_hash = hashlib.sha256(self.qmd.encode("utf-8")).hexdigest()
        # Sample preview embeds referenced/pinned tables, so pinning a table
        # changes the preview even when the QMD text itself did not change.
        pinned_key = ""
        if self.preview_mode != "live":
            pinned_key = hashlib.sha256(
                json.dumps(list(dash.pinned_tables or []), ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()[:16]
        key = (
            dash.id,
            qmd_hash,
            token_hash,
            self.preview_mode,
            self.preview_version if self.preview_mode == "live" else 0,
            pinned_key,
        )
        key_text = "|".join(str(x) for x in key)
        if self.preview_cache.get("key") == key_text:
            cached = self.preview_cache
            return {
                "id": cached["id"],
                "html": cached["html"],
                "error": cached["error"],
                "mode": self.preview_mode,
                "sandbox": "allow-scripts allow-same-origin" if self.preview_mode == "live" else "allow-scripts",
                "title": "Live dashboard preview" if self.preview_mode == "live" else "Interactive dashboard preview",
            }
        html_text: str | None = None
        error: str | None = None
        if self.preview_mode == "live":
            built = self.service.live_preview_document(dash, self.headers, self.session_token)
            if not built.get("ok"):
                error = str(built.get("error") or "live preview unavailable")[:2000]
            else:
                try:
                    document = render_live_preview_document(built, dash.name)
                    html_text = inject_canvas_bridge(document)
                except Exception as exc:
                    error = str(exc)[:2000]
        else:
            built = self.service.preview_document(dash, self.headers, self.session_token)
            if not built.get("ok"):
                error = str(built.get("error") or built.get("text") or "preview unavailable")[:2000]
            else:
                html_text = inject_canvas_bridge(str(built.get("html") or ""))
        preview_id = hashlib.sha256((key_text + "|" + (error or "ok")).encode("utf-8")).hexdigest()[:20]
        self.preview_cache = {"key": key_text, "html": html_text, "error": error, "id": preview_id}
        return {
            "id": preview_id,
            "html": html_text,
            "error": error,
            "mode": self.preview_mode,
            "sandbox": "allow-scripts allow-same-origin" if self.preview_mode == "live" else "allow-scripts",
            "title": "Live dashboard preview" if self.preview_mode == "live" else "Interactive dashboard preview",
        }

    def live_event(self, event: dict[str, Any]) -> dict[str, Any]:
        if self.dashboard is None:
            return {"ok": False, "error": "no dashboard selected"}
        dash = copy.copy(self.dashboard)
        dash.working_qmd = self.qmd
        result = self.service.live_preview_event(dash, event, self.headers, self.session_token)
        if result.get("ok"):
            self.preview_version += 1
        return result

    # ------------------------------------------------------------------
    # State snapshot
    # ------------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        dash = self.dashboard
        view = self.inspect.get("dashboard") or {"tabs": [], "items": [], "params": {}, "models": {}, "metrics": {}, "selections": {}}
        enriched_selection = self._enrich_selection()
        suggestions = []
        for item in self.suggestions:
            entry = dict(item)
            entry["stale"] = str(item.get("base_revision") or "") != self.revision
            suggestions.append(entry)
        dashboards = []
        for d in self.dashboards:
            dashboards.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "slug": d.slug,
                    "owner": d.owner,
                    "editors": list(d.editors),
                    "current_version": d.current_version,
                    "publish_status": d.publish_status,
                    "data_source": d.data_source,
                    "can_edit": d.can_edit(self.user),
                    "is_owner": d.is_owner(self.user),
                }
            )
        messages = []
        for message in self.messages:
            messages.append(
                {
                    "role": message.role,
                    "user": message.user,
                    "content": message.content,
                    "tool_name": message.tool_name,
                    "tool_args": message.tool_args,
                    "tool_result": message.tool_result,
                }
            )
        config = self.service.config
        return {
            "dashboards": dashboards,
            "current": None
            if dash is None
            else {
                "id": dash.id,
                "name": dash.name,
                "slug": dash.slug,
                "owner": dash.owner,
                "editors": list(dash.editors),
                "current_version": dash.current_version,
                "publish_status": dash.publish_status,
                "data_source": dash.data_source,
                "can_edit": dash.can_edit(self.user),
                "is_owner": dash.is_owner(self.user),
            },
            "qmd": self.qmd,
            "revision": self.revision,
            "view": view,
            "spans": _spans(self.inspect),
            "diagnostics": self.inspect.get("diagnostics") or [],
            "parse_ok": bool(self.inspect.get("parse_ok")),
            "selection": enriched_selection,
            "active_tab": self.active_tab,
            "mode": self.mode,
            "preview_mode": self.preview_mode,
            "suggestions": suggestions,
            "messages": messages,
            "welcome": self._welcome_payload(),
            "can_undo": bool(self.undo_stack),
            "can_redo": bool(self.redo_stack),
            "error": self.error,
            "status": self.status,
            "user": self.user,
            "data_sources": list((config.data_sources or {}).keys()),
            "publisher_mode": config.publisher_mode,
            "export_dir_configured": bool(getattr(config, "export_dir", None)),
            "last_created_selection": self.last_created_selection,
        }

    # ------------------------------------------------------------------
    # Action dispatcher
    # ------------------------------------------------------------------
    def handle(
        self,
        payload: Mapping[str, Any],
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            return {"ok": False, "error": "Invalid editor action."}
        action = str(payload.get("action") or "")
        self.error = ""
        base = payload.get("base_revision")
        base = str(base) if base is not None else None
        try:
            if action == "commit_qmd" or action == "qmd_text":
                text = payload.get("text")
                if not isinstance(text, str):
                    raise EditorError("QMD text is required.")
                changed = self.commit_text(
                    text,
                    base,
                    source="qmd_text",
                    coalesce=bool(payload.get("coalesce")),
                    auto_suggest=False,
                )
                if changed:
                    self.status = "Working draft updated"
                return {"ok": True, "action": action, "changed": changed, "status": self.status}
            if action == "select_component":
                self.select_component(path=payload.get("path"), item_id=payload.get("id"))
                return {"ok": True, "action": action}
            if action == "select_input":
                self.select_input(str(payload.get("name") or ""))
                return {"ok": True, "action": action}
            if action == "select_tab":
                self.select_tab(str(payload.get("tab_id") or ""))
                return {"ok": True, "action": action}
            if action == "clear_selection":
                self.clear_selection()
                return {"ok": True, "action": action}
            if action == "start_intent":
                self.start_intent(str(payload.get("kind") or ""))
                return {"ok": True, "action": action}
            if action == "cancel_intent":
                self.cancel_intent()
                return {"ok": True, "action": action}
            if action == "add_markdown":
                if self._flush_pending(payload, action_label="add markdown"):
                    base = self.revision
                self.add_markdown(base)
                return {"ok": True, "action": action, "status": self.status or "Markdown added"}
            if action == "update_markdown":
                if self._flush_pending(payload, action_label="update markdown"):
                    base = self.revision
                self.update_markdown(str(payload.get("path") or ""), str(payload.get("markdown") or ""), base)
                self.status = "Markdown updated"
                return {"ok": True, "action": action, "status": self.status}
            if action == "canvas_move":
                if self._flush_pending(payload, action_label="move the component"):
                    base = self.revision
                self.canvas_move(
                    str(payload.get("path") or ""),
                    int(payload.get("col")),
                    int(payload.get("row")),
                    int(payload.get("w")),
                    int(payload.get("h")),
                    base,
                )
                self.status = "Layout updated"
                return {"ok": True, "action": action, "status": self.status}
            if action == "clone_selection":
                if self._flush_pending(payload, action_label="clone"):
                    base = self.revision
                self.clone_selection(base)
                self.status = "Component cloned"
                return {"ok": True, "action": action, "status": self.status}
            if action == "delete_selection":
                if self._flush_pending(payload, action_label="delete"):
                    base = self.revision
                self.delete_selection(base)
                self.status = "Deleted"
                return {"ok": True, "action": action, "status": self.status}
            if action == "tab_add":
                if self._flush_pending(payload, action_label="add a tab"):
                    base = self.revision
                self.tab_add(base)
                self.status = "Tab added"
                return {"ok": True, "action": action, "status": self.status}
            if action == "tab_rename":
                if self._flush_pending(payload, action_label="rename the tab"):
                    base = self.revision
                self.tab_rename(str(payload.get("tab_id") or ""), str(payload.get("title") or ""), base)
                self.status = "Tab renamed"
                return {"ok": True, "action": action, "status": self.status}
            if action == "tab_reorder":
                if self._flush_pending(payload, action_label="reorder tabs"):
                    base = self.revision
                self.tab_reorder(
                    str(payload.get("tab_id") or ""),
                    to_index=int(payload["to_index"]) if payload.get("to_index") is not None else None,
                    direction=str(payload.get("direction")) if payload.get("direction") is not None else None,
                    base_revision=base,
                )
                self.status = "Tab moved"
                return {"ok": True, "action": action, "status": self.status}
            if action == "tab_delete":
                if self._flush_pending(payload, action_label="delete the tab"):
                    base = self.revision
                self.tab_delete(str(payload.get("tab_id") or ""), base)
                self.status = "Tab deleted"
                return {"ok": True, "action": action, "status": self.status}
            if action == "move_to_tab":
                if self._flush_pending(payload, action_label="move the component"):
                    base = self.revision
                self.move_to_tab(str(payload.get("tab_id") or ""), path=payload.get("path"), base_revision=base)
                self.status = "Moved to tab"
                return {"ok": True, "action": action, "status": self.status}
            if action == "chat":
                self.chat(str(payload.get("text") or ""), payload, progress=progress)
                return {"ok": True, "action": action, "status": self.status}
            if action == "suggest_ideas":
                self.suggest_ideas(payload, progress=progress)
                return {"ok": True, "action": action, "status": self.status}
            if action == "suggest":
                self._flush_pending(payload, action_label="suggest interactions")
                self._generate_suggestions(force=True)
                self.status = "Suggestions updated"
                return {"ok": True, "action": action, "status": self.status}
            if action == "apply_suggestion":
                if self._flush_pending(payload, action_label="apply the suggestion"):
                    base = self.revision
                msg = self.apply_suggestion(str(payload.get("id") or ""), base)
                self.status = msg
                return {"ok": True, "action": action, "status": msg}
            if action == "dismiss_suggestion":
                msg = self.dismiss_suggestion(str(payload.get("id") or ""))
                return {"ok": True, "action": action, "status": msg}
            if action == "undo":
                if self._flush_pending(payload, action_label="undo"):
                    base = self.revision
                msg = self.undo(base if base is not None else self.revision)
                self.status = msg
                return {"ok": True, "action": action, "status": msg}
            if action == "redo":
                if self._flush_pending(payload, action_label="redo"):
                    base = self.revision
                msg = self.redo(base if base is not None else self.revision)
                self.status = msg
                return {"ok": True, "action": action, "status": msg}
            if action == "save":
                version = self.save(payload)
                return {"ok": True, "action": action, "status": f"Saved version {version}", "version": version}
            if action == "publish":
                self.publish(payload)
                return {"ok": True, "action": action, "status": self.status}
            if action == "export_bundle":
                path = self.export_bundle(payload)
                return {"ok": True, "action": action, "status": f"Exported bundle: {path}", "path": path}
            if action == "select_dashboard":
                self.switch_dashboard(str(payload.get("dashboard_id") or "") or None, payload)
                return {"ok": True, "action": action}
            if action == "create_dashboard":
                if self.dashboard is not None:
                    self._flush_pending(payload, action_label="create a dashboard", allow_discard=True)
                self.create_dashboard(str(payload.get("name") or ""), payload.get("data_source"))
                return {"ok": True, "action": action, "status": self.status}
            if action == "delete_dashboard":
                self.delete_dashboard(payload)
                return {"ok": True, "action": action, "status": self.status}
            if action == "clear_chat":
                self.clear_chat(payload)
                return {"ok": True, "action": action, "status": self.status}
            if action in ("add_editor", "remove_editor"):
                self.update_editors(str(payload.get("editor") or ""), add=(action == "add_editor"))
                return {"ok": True, "action": action, "status": self.status}
            if action == "set_mode":
                mode = str(payload.get("mode") or "").lower()
                if mode not in ("edit", "interact"):
                    raise EditorError("Mode must be edit or interact.")
                self.mode = mode
                return {"ok": True, "action": action}
            if action == "set_preview_mode":
                mode = str(payload.get("preview_mode") or "").lower()
                if mode not in ("live", "standalone"):
                    raise EditorError("Preview mode must be live or standalone.")
                self.preview_mode = mode
                return {"ok": True, "action": action}
            raise EditorError(f"Unknown editor action {action!r}.")
        except StaleRevision as exc:
            self.error = str(exc)
            if exc.external:
                try:
                    self._sync_from_store()
                except Exception:
                    pass
            else:
                self._sync_from_store()
            return {
                "ok": False,
                "action": action,
                "error": str(exc),
                "conflict": True,
                "stale": True,
                "external": bool(exc.external),
            }
        except InvalidQMD as exc:
            self.error = str(exc)
            return {
                "ok": False,
                "action": action,
                "error": str(exc),
                "invalid_qmd": True,
                "parse_error": str(exc),
                "diagnostics": exc.diagnostics,
            }
        except EditorError as exc:
            self.error = str(exc)
            result: dict[str, Any] = {"ok": False, "action": action, "error": str(exc)}
            if getattr(exc, "needs_discard", False):
                result["needs_discard"] = True
            return result
        except Exception as exc:
            self.error = str(exc)
            return {"ok": False, "action": action, "error": str(exc)}
