(function () {
  if (window.__q2dashCanvasBridge) return;
  window.__q2dashCanvasBridge = true;
  var editMode = false;
  var activeTab = null;
  var selectedPath = null;
  var dragState = null;
  var STYLE_ID = "q2dash-canvas-bridge-style";
  var BRIDGE_CSS = [
    ".q2dash-edit-item{position:relative !important;}",
    ".q2dash-edit-item.q2dash-selected{outline:2px solid #2563eb !important;outline-offset:2px;box-shadow:0 0 0 4px rgba(37,99,235,.14);}",
    ".q2dash-edit-handle{position:absolute;z-index:2147483000;width:24px;height:24px;border-radius:6px;border:1px solid #1d4ed8;background:#2563eb;color:#fff;font:13px/22px system-ui,sans-serif;text-align:center;padding:0;cursor:grab;box-shadow:0 2px 6px rgba(15,39,64,.28);touch-action:none;user-select:none;}",
    ".q2dash-edit-handle.q2dash-drag{top:-11px;left:-11px;}",
    ".q2dash-edit-handle.q2dash-resize{right:-11px;bottom:-11px;cursor:nwse-resize;background:#0f766e;border-color:#115e59;}",
    ".q2dash-edit-mode .dash-tablist{display:none !important;}",
    ".q2dash-edit-mode .dash-tabs{border-bottom:0 !important;padding-bottom:0 !important;}",
    ".q2dash-edit-ghost{border:2px dashed #2563eb !important;background:rgba(37,99,235,.08) !important;border-radius:10px;pointer-events:none;z-index:10;min-height:48px;}",
    ".q2dash-edit-mode [data-param]{cursor:pointer !important;}",
    ".q2dash-edit-mode [data-dash-grid-item]{cursor:grab;}",
    ".dash-grid > .grid-item > .button-card{padding:4px;overflow:hidden;}",
    ".dash-button{display:inline-flex;align-items:center;justify-content:center;min-width:0;line-height:1.2;text-align:center;padding:4px 12px;}",
    ".dash-grid > .grid-item{position:relative;}",
  ].join("\n");

  function post(payload) {
    try {
      var message = Object.assign({ __q2dashCanvas: true }, payload || {});
      window.parent.postMessage(message, "*");
    } catch (_) {}
  }

  function items() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-dash-grid-item][data-dash-path]"));
  }

  function itemByPath(path) {
    var list = items();
    for (var i = 0; i < list.length; i++) {
      if (list[i].dataset.dashPath === path) return list[i];
    }
    return null;
  }

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = BRIDGE_CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function clearHandles() {
    document.querySelectorAll(".q2dash-edit-handle").forEach(function (el) { el.remove(); });
    document.querySelectorAll(".q2dash-edit-ghost").forEach(function (el) { el.remove(); });
    document.querySelectorAll(".q2dash-edit-item").forEach(function (el) {
      el.classList.remove("q2dash-edit-item");
      el.classList.remove("q2dash-selected");
    });
    dragState = null;
  }

  function syncSelection() {
    document.querySelectorAll(".q2dash-edit-item.q2dash-selected").forEach(function (el) {
      el.classList.remove("q2dash-selected");
    });
    if (!selectedPath) return;
    var item = itemByPath(selectedPath);
    if (item) item.classList.add("q2dash-selected");
  }

  function startDrag(event, item, mode) {
    if (event.button !== undefined && event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    var path = item.dataset.dashPath;
    selectedPath = path;
    syncSelection();
    post({ type: "select", path: path });
    var grid = item.closest(".dash-grid") || item.closest("[data-dash-panel]") || item.parentElement;
    if (!grid) return;
    var cs = window.getComputedStyle(grid);
    var gap = parseFloat(cs.columnGap || cs.gap || "16");
    if (!isFinite(gap)) gap = 16;
    var rowGap = parseFloat(cs.rowGap || cs.gap || "16");
    if (!isFinite(rowGap)) rowGap = gap;
    var rect = grid.getBoundingClientRect();
    var colWidth = (rect.width - gap * 11) / 12;
    if (!(colWidth > 0)) return;
    var colPitch = colWidth + gap;
    var rowHeight = 48;
    var autoRows = parseFloat(cs.gridAutoRows || "");
    if (isFinite(autoRows) && autoRows > 8) rowHeight = autoRows;
    var rowPitch = rowHeight + rowGap;
    var startCol = parseInt(item.dataset.col || "1", 10) || 1;
    var startRow = parseInt(item.dataset.row || "1", 10) || 1;
    var startW = parseInt(item.dataset.w || "6", 10) || 6;
    var startH = parseInt(item.dataset.h || "4", 10) || 4;
    var ghost = document.createElement("div");
    ghost.className = "q2dash-edit-ghost";
    ghost.style.gridColumn = startCol + " / span " + startW;
    ghost.style.gridRow = startRow + " / span " + startH;
    grid.appendChild(ghost);
    dragState = {
      path: path, mode: mode, startX: event.clientX, startY: event.clientY,
      col: startCol, row: startRow, w: startW, h: startH,
      startCol: startCol, startRow: startRow, startW: startW, startH: startH,
      colPitch: colPitch, rowPitch: rowPitch, ghost: ghost, pointerId: event.pointerId,
      changed: false,
    };
    // Do not capture the pointer: when the pointer leaves the iframe the parent
    // document receives pointermove/pointerup and highlights tab drop targets.
    window.addEventListener("pointermove", onPointerMove, true);
    window.addEventListener("pointerup", onPointerUp, true);
    window.addEventListener("pointercancel", onPointerCancel, true);
    post({ type: "drag_started", path: path });
  }

  function clamp(value, min, max) { return Math.max(min, Math.min(max, value)); }

  function isOutside(event) {
    if (!event) return false;
    return event.clientX < 2 || event.clientY < 2 || event.clientX > (window.innerWidth - 2) || event.clientY > (window.innerHeight - 2);
  }

  function onPointerMove(event) {
    var state = dragState;
    if (!state || (state.pointerId !== undefined && event.pointerId !== state.pointerId)) return;
    event.preventDefault();
    event.stopPropagation();
    var dx = event.clientX - state.startX;
    var dy = event.clientY - state.startY;
    var dCol = Math.round(dx / state.colPitch);
    var dRow = Math.round(dy / state.rowPitch);
    if (state.mode === "move") {
      state.w = state.startW;
      state.h = state.startH;
      state.col = clamp(state.startCol + dCol, 1, Math.max(1, 12 - state.w + 1));
      state.row = Math.max(1, state.startRow + dRow);
    } else {
      state.col = state.startCol;
      state.row = state.startRow;
      state.w = clamp(state.startW + dCol, 1, Math.max(1, 12 - state.col + 1));
      state.h = Math.max(1, state.startH + dRow);
    }
    state.changed = state.col !== state.startCol || state.row !== state.startRow || state.w !== state.startW || state.h !== state.startH;
    state.ghost.style.gridColumn = state.col + " / span " + state.w;
    state.ghost.style.gridRow = state.row + " / span " + state.h;
    post({ type: "drag_hover", path: state.path, clientX: event.clientX, clientY: event.clientY, outside: isOutside(event) });
  }

  function finishDrag(commit, event) {
    var state = dragState;
    if (!state) return;
    dragState = null;
    window.removeEventListener("pointermove", onPointerMove, true);
    window.removeEventListener("pointerup", onPointerUp, true);
    window.removeEventListener("pointercancel", onPointerCancel, true);
    if (state.ghost && state.ghost.parentNode) state.ghost.parentNode.removeChild(state.ghost);
    var outside = event && isOutside(event);
    if (commit && state.changed) {
      if (outside) {
        post({ type: "drag_end", path: state.path, clientX: event.clientX, clientY: event.clientY });
      } else {
        post({ type: "move", path: state.path, col: state.col, row: state.row, w: state.w, h: state.h, mode: state.mode });
      }
    } else if (outside) {
      post({ type: "drag_end", path: state.path, clientX: event.clientX, clientY: event.clientY });
    }
  }

  function onPointerUp(event) {
    var state = dragState;
    if (!state || (state.pointerId !== undefined && event.pointerId !== state.pointerId)) return;
    event.preventDefault();
    event.stopPropagation();
    finishDrag(true, event);
  }

  function onPointerCancel(event) { finishDrag(false, event); }

  function installHandles() {
    items().forEach(function (item) {
      item.classList.add("q2dash-edit-item");
      if (item.querySelector(":scope > .q2dash-edit-handle")) return;
      var drag = document.createElement("button");
      drag.type = "button";
      drag.className = "q2dash-edit-handle q2dash-drag";
      drag.title = "Drag to move";
      drag.setAttribute("aria-label", "Move component");
      drag.textContent = "⋮⋮";
      drag.addEventListener("pointerdown", function (ev) { startDrag(ev, item, "move"); });
      drag.addEventListener("click", function (ev) { ev.preventDefault(); ev.stopPropagation(); });
      var resize = document.createElement("button");
      resize.type = "button";
      resize.className = "q2dash-edit-handle q2dash-resize";
      resize.title = "Drag to resize";
      resize.setAttribute("aria-label", "Resize component");
      resize.textContent = "⤡";
      resize.addEventListener("pointerdown", function (ev) { startDrag(ev, item, "resize"); });
      resize.addEventListener("click", function (ev) { ev.preventDefault(); ev.stopPropagation(); });
      item.appendChild(drag);
      item.appendChild(resize);
    });
  }

  function activateTab(tabId) {
    if (!tabId) return;
    var buttons = Array.prototype.slice.call(document.querySelectorAll("[data-dash-tab-target]"));
    for (var i = 0; i < buttons.length; i++) {
      if (buttons[i].getAttribute("data-dash-tab-target") === tabId) {
        try { buttons[i].click(); } catch (_) {}
        return;
      }
    }
  }

  function applyMode() {
    ensureStyle();
    document.documentElement.classList.toggle("q2dash-edit-mode", editMode);
    if (editMode) {
      installHandles();
      syncSelection();
      if (activeTab) activateTab(activeTab);
    } else {
      clearHandles();
    }
  }

  document.addEventListener("click", function (event) {
    if (!editMode) return;
    var target = event.target;
    if (!target || !target.closest) return;
    if (target.closest("[data-dash-tab-target]")) return;
    if (target.closest(".q2dash-edit-handle")) return;
    if (target.closest(".dash-export")) return;
    var item = target.closest("[data-dash-path]");
    if (item) {
      event.preventDefault();
      event.stopPropagation();
      event.stopImmediatePropagation();
      selectedPath = item.dataset.dashPath;
      syncSelection();
      post({ type: "select", path: selectedPath });
      return;
    }
    var input = target.closest("[data-param]") || target.closest(".input-placeholder[data-param]");
    if (input) {
      event.preventDefault();
      event.stopPropagation();
      event.stopImmediatePropagation();
      var name = input.getAttribute("data-param");
      if (name) post({ type: "select_input", name: name });
      return;
    }
    if (target === document.body || target === document.documentElement || (target.classList && (target.classList.contains("dash-grid") || target.classList.contains("live-content") || target.classList.contains("content")))) {
      post({ type: "clear_selection" });
    }
  }, true);

  window.addEventListener("message", function (event) {
    var data = event.data;
    if (!data || typeof data !== "object" || !data.__q2dashParent) return;
    if (data.cmd === "mode") {
      editMode = data.mode !== "interact";
      if (data.activeTab) activeTab = data.activeTab;
      if (data.selectedPath !== undefined) selectedPath = data.selectedPath || null;
      applyMode();
    } else if (data.cmd === "select") {
      selectedPath = data.path || null;
      syncSelection();
    } else if (data.cmd === "activateTab") {
      activeTab = data.tabId || null;
      activateTab(activeTab);
    } else if (data.cmd === "cancel_drag") {
      finishDrag(false, null);
    }
  });

  function ready() {
    ensureStyle();
    post({ type: "ready" });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ready);
  } else {
    setTimeout(ready, 0);
  }
})();
