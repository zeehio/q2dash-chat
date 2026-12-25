"""Render the server-backed live preview document (real dashboard data/dialect)."""
from __future__ import annotations

import html
import json
from typing import Any


def _param_control(name: str, param: dict[str, Any], current: Any) -> str:
    label = html.escape(str(param.get("label") or name))
    kind = str(param.get("kind") or "text")
    choices = [str(c) for c in (param.get("choices") or [])]
    if current is None:
        current = param.get("default")
    input_name = html.escape(name, quote=True)
    control_id = "live-control-" + html.escape(name, quote=True)
    if kind == "select":
        selected = "" if current is None else str(current)
        if not selected and choices:
            selected = choices[0]
        opts = "".join(
            f'<option value="{html.escape(c, quote=True)}"{" selected" if c == selected else ""}>{html.escape(c)}</option>'
            for c in choices
        )
        body = f'<label for="{control_id}">{label}</label><select id="{control_id}" data-param="{input_name}">{opts}</select>'
    elif kind == "multi_select":
        selected_values = [str(v) for v in current] if isinstance(current, list) else ([str(current)] if current is not None else [])
        opts = "".join(
            f'<option value="{html.escape(c, quote=True)}"{" selected" if c in selected_values else ""}>{html.escape(c)}</option>'
            for c in choices
        )
        body = f'<label for="{control_id}">{label}</label><select id="{control_id}" data-param="{input_name}" multiple size="{min(max(len(choices), 2), 6)}">{opts}</select>'
    elif kind == "slider":
        value = current if current is not None else (param.get("min") if param.get("min") is not None else 0)
        body = (
            f'<label for="{control_id}">{label}</label><div class="live-range-row">'
            f'<input id="{control_id}" type="range" data-param="{input_name}" min="{param.get("min", 0)}" max="{param.get("max", 100)}" '
            f'step="{param.get("step", 1)}" value="{html.escape(str(value), quote=True)}"><output>{html.escape(str(value))}</output></div>'
        )
    elif kind == "toggle":
        checked = " checked" if (current if current is not None else param.get("default")) else ""
        body = f'<label class="live-toggle"><input id="{control_id}" type="checkbox" data-param="{input_name}"{checked}> <span>{label}</span></label>'
    elif kind == "date_range":
        vals = [str(v) for v in current] if isinstance(current, list) else []
        start = vals[0] if len(vals) > 0 else ""
        end = vals[1] if len(vals) > 1 else ""
        body = (
            f'<label>{label}</label><div class="live-date-range">'
            f'<input id="{control_id}-start" type="date" data-param="{input_name}" data-param-part="start" value="{html.escape(start, quote=True)}">'
            f'<span>to</span>'
            f'<input id="{control_id}-end" type="date" data-param="{input_name}" data-param-part="end" value="{html.escape(end, quote=True)}"></div>'
        )
    else:
        value = "" if current is None else str(current)
        itype = "search" if kind in ("search", "search_select") else "text"
        body = f'<label for="{control_id}">{label}</label><input id="{control_id}" type="{itype}" data-param="{input_name}" value="{html.escape(value, quote=True)}">'
    return f'<div class="live-input" data-param-row="{input_name}">{body}</div>'


def _chips_html(state: dict[str, Any]) -> str:
    chips = []
    for name, selection in (state.get("selections") or {}).items():
        kind = selection.get("kind")
        if not kind or kind == "none":
            continue
        if kind == "tuples":
            rows = ["/".join("" if v is None else str(v) for v in row) for row in (selection.get("rows") or [])]
            text = f"{name}: {', '.join(rows)}"
        elif kind == "range":
            text = f"{name}: {selection.get('min', '…')} – {selection.get('max', '…')}"
        else:
            text = name
        chips.append(f'<span class="live-chip">{html.escape(text)}</span>')
    if not chips:
        return ""
    return "".join(chips) + '<button type="button" class="live-clear" data-clear-selections>Clear selections</button>'


_CSS = """
html,body{margin:0;padding:0;background:#f4f6f8;color:#1f2933;font-family:system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}
.live-preview{padding:14px}
.live-banner{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;font-size:.85rem;color:#31506a}
.live-badge{background:#e3f2ea;color:#115c3d;border:1px solid #b5dcc8;border-radius:999px;padding:2px 9px;font-weight:600}
.live-chip{display:inline-flex;align-items:center;background:#e8f0f7;border:1px solid #b9d3e6;border-radius:999px;padding:2px 8px}
.live-clear{border:1px solid #b9d3e6;background:#fff;border-radius:8px;padding:3px 9px;cursor:pointer}
.live-wrap{display:flex;gap:14px;align-items:flex-start}
.live-sidebar{flex:0 0 230px;background:#fff;border:1px solid #dbe2ea;border-radius:10px;padding:12px}
.live-sidebar-toggle{display:none;margin-bottom:8px}
.live-input{margin-bottom:9px;font-size:13px}
.live-input label{display:block;font-weight:600;margin-bottom:3px}
.live-input select,.live-input input[type=text],.live-input input[type=search],.live-input input[type=date]{width:100%;box-sizing:border-box;padding:5px 7px;border:1px solid #c9d3dd;border-radius:6px;background:#fff}
.live-range-row,.live-date-range{display:flex;align-items:center;gap:4px}
.live-content{flex:1;min-width:0}
.content{min-width:0}
.card,.bslib-card{background:#fff;border:1px solid #dbe2ea;border-radius:10px;padding:12px;margin-bottom:0;overflow:auto}
.card h3{margin:0 0 8px;font-size:1rem}
.button-card{padding:4px;overflow:hidden}
.dash-button{display:inline-flex;align-items:center;justify-content:center;min-width:0;font:inherit;font-weight:600;line-height:1.2;text-align:center;border-radius:6px;padding:4px 12px;cursor:pointer;border:1px solid #c9d3dd;background:#fff;color:#1f2933}
.dash-button-primary{background:#0067a5;border-color:#0067a5;color:#fff}
.dash-button-danger{background:#b42318;border-color:#b42318;color:#fff}
.dash-button:hover,.dash-button:focus-visible{filter:brightness(.97)}
.kpi-value{font-size:1.8rem;font-weight:700}
.dash-tabs .dash-tablist{display:flex;gap:4px;border-bottom:1px solid #dbe2ea;margin-bottom:12px}
.dash-tab-button{border:1px solid transparent;background:transparent;padding:7px 12px;border-radius:8px 8px 0 0;cursor:pointer;font-weight:600;color:#445566}
.dash-tab-button.active{background:#fff;border-color:#dbe2ea;border-bottom-color:#fff;color:#17212b}
.dash-grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:12px;align-items:start}
.grid-item{min-width:0}
[data-dash-mark]{cursor:pointer}
svg{max-width:100%;height:auto}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #dbe2ea;padding:5px 8px;text-align:left}
"""

_JS = r"""
(function () {
  const selections = __SELECTIONS_JSON__;
  function send(event) {
    if (window.parent && window.parent !== window && window.parent.Shiny) {
      window.parent.Shiny.setInputValue("live_preview_event", { event: event, nonce: Date.now() + Math.random() }, { priority: "event" });
    }
  }
  function tuplesFromValues(valuesMap, dims) {
    if (!valuesMap || !Array.isArray(dims) || dims.length === 0) return null;
    const lists = [];
    for (const dim of dims) {
      if (!Object.prototype.hasOwnProperty.call(valuesMap, dim)) return null;
      const raw = valuesMap[dim];
      const items = Array.isArray(raw) ? raw.slice() : [raw];
      if (items.length === 0 || items.some(function (item) { return item === null || item === undefined; })) return null;
      lists.push(items);
    }
    let rows = [[]];
    for (const items of lists) {
      const next = [];
      for (const row of rows) {
        for (const item of items) next.push(row.concat([item]));
      }
      rows = next;
    }
    return rows;
  }
  function dispatchAction(action) {
    if (!action || typeof action !== "object") return;
    if (action.type === "switch_tab") {
      const button = document.querySelector('[data-dash-tab-target="' + String(action.tab || "").replace(/"/g, '\\"') + '"]');
      if (button) button.click();
      return;
    }
    if (action.type === "open_url") {
      if (typeof action.url === "string" && /^(https?:\/\/|mailto:)/i.test(action.url.trim())) {
        window.open(action.url, "_blank", "noopener,noreferrer");
      }
      return;
    }
    send({ type: "action", action: action });
  }
  function paramValue(el) {
    if (el.matches("select[multiple]")) return Array.from(el.selectedOptions).map(function (o) { return o.value; });
    if (el.matches('input[type="checkbox"]')) return el.checked;
    if (el.matches('input[type="number"], input[type="range"]')) return Number(el.value);
    if (el.matches('input[type="date"][data-param-part]')) {
      const box = el.closest(".live-input");
      return Array.from(box.querySelectorAll('input[type="date"][data-param]')).map(function (i) { return i.value; });
    }
    return el.value;
  }
  function plotData() {
    const out = {};
    const el = document.getElementById("dash-plot-data");
    if (el) { try { Object.assign(out, JSON.parse(el.textContent || "{}")); } catch (_) {} }
    return out;
  }
  function activateMark(mark) {
    const container = mark.closest('[data-kind="plot"]');
    if (!container) return;
    const componentId = container.dataset.component;
    const data = plotData()[componentId];
    const row = data && data.rows[Number(mark.dataset.dashMark)];
    if (!data || !row) return;
    for (const entry of Object.entries(selections)) {
      const name = entry[0], def = entry[1];
      if (def.from !== componentId) continue;
      if (def.on !== "click" && def.on !== "brush") continue;
      const dims = Array.isArray(def.dimensions) ? def.dimensions : [];
      const indices = dims.map(function (d) { return data.columns.indexOf(d); });
      if (indices.length === 0 || indices.some(function (i) { return i < 0; })) continue;
      const rows = [indices.map(function (i) { return row[i]; })];
      send({ type: "set_selection", name: name, columns: dims, rows: rows });
      return;
    }
  }
  document.addEventListener("change", function (event) {
    const t = event.target;
    if (t && t.matches && t.matches("[data-param]")) {
      const out = t.parentElement && t.parentElement.querySelector("output");
      if (out && t.type === "range") out.textContent = t.value;
      send({ type: "set_param", name: t.dataset.param, value: paramValue(t) });
    }
  });
  document.addEventListener("click", function (event) {
    const t = event.target;
    if (!t || !t.closest) return;
    if (t.closest("[data-clear-selections]")) { send({ type: "clear_selections" }); return; }
    const selectionEl = t.closest("[data-selection][data-values]");
    if (selectionEl) {
      const name = selectionEl.getAttribute("data-selection");
      const def = selections[name];
      let values = {};
      try { values = JSON.parse(selectionEl.getAttribute("data-values") || "{}"); } catch (_) { return; }
      const dims = def && Array.isArray(def.dimensions) && def.dimensions.length ? def.dimensions : Object.keys(values);
      const rows = tuplesFromValues(values, dims);
      if (rows) send({ type: "set_selection", name: name, columns: dims, rows: rows });
      return;
    }
    const actionEl = t.closest("[data-action]");
    if (actionEl) {
      try { dispatchAction(JSON.parse(actionEl.getAttribute("data-action") || "{}")); } catch (_) {}
      return;
    }
    const tab = t.closest("[data-dash-tab-target]");
    if (tab) {
      const target = tab.dataset.dashTabTarget;
      document.querySelectorAll("[data-dash-tab-target]").forEach(function (b) {
        const active = b === tab;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      document.querySelectorAll("[data-dash-panel]").forEach(function (p) {
        p.hidden = p.dataset.dashPanel !== target;
      });
      return;
    }
    const toggle = t.closest("[data-dash-sidebar-toggle]");
    if (toggle) {
      const side = document.querySelector(".live-sidebar");
      if (side) side.classList.toggle("collapsed");
      return;
    }
    const mark = t.closest("[data-dash-mark]");
    if (mark) { activateMark(mark); return; }
    const cell = t.closest("td");
    const table = cell && cell.closest("table");
    if (!cell || !table) return;
    const headers = Array.from(table.querySelectorAll("thead th")).map(function (th) { return th.textContent.trim(); });
    const column = headers[cell.cellIndex];
    if (!column) return;
    const value = cell.textContent.trim();
    for (const entry of Object.entries(selections)) {
      const name = entry[0], def = entry[1];
      if (def.on === "brush" || def.on === "hover") continue;
      if (Array.isArray(def.dimensions) && def.dimensions.includes(column)) {
        send({ type: "set_selection", name: name, columns: [column], rows: [[value]] });
        return;
      }
    }
  });
  document.addEventListener("keydown", function (event) {
    const t = event.target;
    if (!t || !t.matches || !t.matches("[data-dash-mark]")) return;
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); activateMark(t); }
  });
  if (window.ResizeObserver) {
    // nothing: tables render server-side
  }
})();
"""


def render_live_preview_document(built: dict[str, Any], dashboard_name: str = "Dashboard") -> str:
    """Wrap a q2dash `dash_render` fragment + controls + event bridge in HTML."""
    metadata = built.get("metadata") or {}
    state = built.get("state") or {}
    params = metadata.get("params") or {}
    current_params = state.get("params") or {}
    controls = "".join(_param_control(name, param, current_params.get(name)) for name, param in params.items())
    controls_html = controls or '<div class="live-input" style="color:#5c6b7a">This dashboard has no inputs.</div>'
    chips = _chips_html(state)
    selections_json = json.dumps(metadata.get("selections") or {}).replace("<", "\\u003c")
    script = _JS.replace("__SELECTIONS_JSON__", selections_json)
    body = str(built.get("html") or "")
    title = html.escape(dashboard_name)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>{_CSS}</style></head>
<body>
<div class="live-preview" id="q2dash-live-preview">
  <div class="live-banner"><span class="live-badge">Live preview · real data</span><span class="live-chips">{chips}</span></div>
  <button type="button" class="live-sidebar-toggle" data-dash-sidebar-toggle>Filters</button>
  <div class="live-wrap">
    <aside class="live-sidebar" aria-label="Dashboard filters">{controls_html}</aside>
    <main class="live-content" aria-label="{title}">{body}</main>
  </div>
</div>
<script>{script}</script>
</body></html>"""
