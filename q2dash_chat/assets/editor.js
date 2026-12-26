(function () {
  "use strict";

  var S = null;
  var cm = null;
  var iframeReady = false;
  var renderedPreviewId = null;
  var pendingPreview = null;
  var selectedPreviewId = null;

  // Local QMD editor synchronization state.
  var qmdLocal = "";
  var qmdDirty = false;
  var qmdSending = false;
  var qmdSentText = "";
  var qmdBaseRevision = "";
  var qmdTimer = null;
  var qmdPendingCoalesce = true;
  var qmdConflict = false;
  var sentPendingForAction = false;
  var lastFlushAction = null;
  var pendingFlushExpected = false;

  // Inline markdown editor state.
  var inlineOpen = false;
  var inlineDirty = false;
  var inlinePath = null;
  var inlineOriginal = "";
  var lastInlineAction = null;

  var busy = false;
  var busyPhase = "starting";
  var busyTool = null;
  var busyAfterTool = null;
  var busyToolIndex = 0;
  var busyToolTotal = 0;
  var busyVerbIndex = 0;
  var busyVerbTimer = null;
  var busyWatchdog = null;
  var BUSY_VERBS = ["Thinking", "Planning", "Reasoning", "Reading the dashboard", "Shaping the response", "Checking details", "Connecting the dots", "Putting it together"];
  var TOOL_LABELS = {
    list_catalogs: "Listing catalogs",
    list_schemas: "Listing schemas",
    list_tables: "Listing tables",
    describe_table: "Describing a table",
    load_table_context: "Loading table context",
    unpin_table: "Unpinning a table",
    profile_table: "Profiling columns",
    q2dash_get_dashboard: "Reading the dashboard",
    q2dash_apply_operation: "Applying a dashboard edit",
    q2dash_set_source: "Updating the dashboard source",
    q2dash_validate: "Validating the dashboard",
  };
  var flashTimer = null;
  var lastTopAction = null;
  var tabMenuPop = null;
  var dragTabId = null;
  var dragHoverTabId = null;
  var parentDragPath = null;

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function show(node, visible) { if (node) node.hidden = !visible; }
  function setText(id, text) { var n = $(id); if (n) n.textContent = text || ""; }

  function toolLabel(tool) {
    if (!tool) return "Running a tool";
    if (TOOL_LABELS[tool]) return TOOL_LABELS[tool];
    return "Running " + String(tool).replace(/_/g, " ");
  }

  function updateBusyText() {
    var title = $("q2-busy-title");
    var sub = $("q2-busy-sub");
    if (!title || !sub) return;
    if (busyPhase === "tool" && busyTool) {
      title.textContent = toolLabel(busyTool) + "…";
      var counter = busyToolTotal > 1 ? (" (" + busyToolIndex + "/" + busyToolTotal + ")") : "";
      sub.textContent = "Tool: " + busyTool + counter;
    } else {
      title.textContent = BUSY_VERBS[busyVerbIndex % BUSY_VERBS.length] + "…";
      if (busyAfterTool) sub.textContent = "After " + busyAfterTool + " · choosing the next step";
      else if (busyPhase === "thinking") sub.textContent = "Deciding what to do next";
      else sub.textContent = "Getting ready";
    }
  }

  function handleProgress(msg) {
    if (!busy || !msg || typeof msg !== "object") return;
    if (msg.phase === "tool") {
      busyPhase = "tool";
      busyTool = msg.tool || "tool";
      busyToolIndex = Number(msg.index) || 0;
      busyToolTotal = Number(msg.total) || 0;
      updateBusyText();
    } else if (msg.phase === "thinking") {
      busyPhase = "thinking";
      busyTool = null;
      busyAfterTool = msg.after_tool || null;
      updateBusyText();
    }
  }

  function shinyIsConnected() {
    try {
      var app = window.Shiny && window.Shiny.shinyapp;
      if (!app) return false;
      if (typeof app.isConnected === "function") return Boolean(app.isConnected());
      var socket = app.$socket;
      return Boolean(socket && socket.readyState === 1);
    } catch (_) {
      return false;
    }
  }

  function connectionLostMessage() {
    setBusy(false);
    flash("Connection to the server was lost. Reload the page and try again.", true);
  }

  function setBusy(value) {
    busy = Boolean(value);
    show($("q2-busy"), busy);
    if (busyVerbTimer) { clearInterval(busyVerbTimer); busyVerbTimer = null; }
    if (busyWatchdog) { clearInterval(busyWatchdog); busyWatchdog = null; }
    if (busy) {
      busyPhase = "starting";
      busyTool = null;
      busyAfterTool = null;
      busyToolIndex = 0;
      busyToolTotal = 0;
      busyVerbIndex = 0;
      updateBusyText();
      busyVerbTimer = setInterval(function () {
        if (!busy || busyPhase === "tool") return;
        busyVerbIndex += 1;
        updateBusyText();
      }, 1500);
      // Never leave the blocking busy overlay up if the server went away.
      busyWatchdog = setInterval(function () {
        if (!busy) return;
        if (!shinyIsConnected()) connectionLostMessage();
      }, 2000);
    }
  }

  function flash(text, isError) {
    var banner = $("q2-notice");
    if (!banner) return;
    if (flashTimer) { clearTimeout(flashTimer); flashTimer = null; }
    if (!text) { show(banner, false); return; }
    banner.textContent = String(text);
    banner.className = "q2-banner " + (isError ? "q2-banner-error" : "q2-banner-notice");
    show(banner, true);
    flashTimer = setTimeout(function () { show(banner, false); }, isError ? 9000 : 4500);
  }

  function stateError(text) {
    var banner = $("q2-error");
    if (!banner) return;
    if (text) { banner.textContent = String(text); show(banner, true); }
    else { banner.textContent = ""; show(banner, false); }
  }

  function sendAction(payload, opts) {
    opts = opts || {};
    if (!shinyIsConnected()) {
      if (busy) setBusy(false);
      flash("Not connected to the server. Reload the page and try again.", true);
      return;
    }
    payload = Object.assign({}, payload);
    payload.nonce = Date.now() + "-" + Math.random().toString(36).slice(2);
    if (payload.action !== "commit_qmd" && payload.action !== "qmd_text") {
      // An explicit action supersedes a queued debounced QMD commit; pending
      // text is attached to the action payload instead.
      if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
    }
    if (payload.pending_qmd !== undefined) pendingFlushExpected = true;
    if (opts.busy !== false) setBusy(true);
    if (opts.top) lastTopAction = Object.assign({}, payload);
    try {
      window.Shiny.setInputValue("editor_action", payload, { priority: "event" });
    } catch (err) {
      setBusy(false);
      flash("Could not send action: " + err, true);
    }
  }

  function inlineGuard(actionLabel) {
    if (!inlineDirty) return true;
    flash("Save or cancel the Markdown editor before " + actionLabel + ".", true);
    return false;
  }

  function pendingFields() {
    var out = {};
    if (qmdDirty) {
      out.pending_qmd = cm ? cm.getValue() : qmdLocal;
      out.base_revision = qmdBaseRevision || (S ? S.revision : "");
    }
    return out;
  }

  function actionWithPending(payload) {
    return Object.assign({}, payload, { inline_dirty: inlineDirty }, pendingFields());
  }

  // ------------------------------------------------------------------
  // Canvas iframe bridge
  // ------------------------------------------------------------------
  function canvasPost(message) {
    var frame = $("q2-canvas");
    if (!frame || !frame.contentWindow) return;
    try { frame.contentWindow.postMessage(Object.assign({ __q2dashParent: true }, message), "*"); } catch (_) {}
  }

  function syncCanvasMode() {
    if (!iframeReady || !S) return;
    var path = null;
    if (S.selection && (S.selection.type === "component") && S.selection.path) path = S.selection.path;
    canvasPost({ cmd: "mode", mode: S.mode || "edit", activeTab: S.active_tab || null, selectedPath: path });
  }

  function renderPreview(msg) {
    if (!msg || !msg.id) return;
    if (selectedPreviewId && msg.id !== selectedPreviewId) return;
    renderedPreviewId = msg.id;
    var frame = $("q2-canvas");
    var errBox = $("q2-canvas-error");
    var emptyBox = $("q2-canvas-empty");
    if (msg.error) {
      show(emptyBox, false);
      show(errBox, true);
      var hint = (msg.mode === "live") ? " Live preview failed; switch Preview data to Sample (local) to use the offline preview." : "";
      errBox.textContent = String(msg.error) + hint;
      try { frame.srcdoc = "<!doctype html><html><body></body></html>"; } catch (_) {}
      return;
    }
    show(errBox, false);
    show(emptyBox, false);
    iframeReady = false;
    frame.setAttribute("sandbox", msg.sandbox || "allow-scripts allow-downloads");
    frame.setAttribute("title", msg.title || "Dashboard Canvas");
    frame.srcdoc = msg.html || "";
  }

  function tabUnderCanvasPoint(clientX, clientY) {
    var frame = $("q2-canvas");
    if (!frame) return null;
    var rect = frame.getBoundingClientRect();
    var x = rect.left + Number(clientX || 0);
    var y = rect.top + Number(clientY || 0);
    if (typeof document.elementFromPoint !== "function") return null;
    var node = document.elementFromPoint(x, y);
    var tab = node && node.closest ? node.closest("#q2-tabbar .q2-tab") : null;
    return tab ? tab.dataset.tabId || null : null;
  }

  function parentTabAtPoint(clientX, clientY) {
    if (typeof document.elementFromPoint !== "function") return null;
    var node = document.elementFromPoint(clientX, clientY);
    var tab = node && node.closest ? node.closest("#q2-tabbar .q2-tab") : null;
    return tab ? tab.dataset.tabId || null : null;
  }

  function clearParentDragHighlight() {
    Array.prototype.forEach.call(document.querySelectorAll("#q2-tabbar .q2-tab"), function (tab) { tab.classList.remove("drag-over"); });
  }

  function onParentDragMove(ev) {
    if (!parentDragPath) return;
    var tabId = parentTabAtPoint(ev.clientX, ev.clientY);
    Array.prototype.forEach.call(document.querySelectorAll("#q2-tabbar .q2-tab"), function (tab) {
      tab.classList.toggle("drag-over", Boolean(tabId) && tab.dataset.tabId === tabId);
    });
  }

  function onParentDragUp(ev) {
    if (!parentDragPath) return;
    var path = parentDragPath;
    parentDragPath = null;
    clearParentDragHighlight();
    var tabId = parentTabAtPoint(ev.clientX, ev.clientY) || dragHoverTabId;
    dragHoverTabId = null;
    canvasPost({ cmd: "cancel_drag" });
    if (!tabId || !S || tabId === S.active_tab || !path) return;
    if (!inlineGuard("move components")) return;
    var movePayload = actionWithPending({ action: "move_to_tab", tab_id: tabId, path: path });
    delete movePayload.inline_dirty;
    sendAction(movePayload, { busy: true });
  }

  function clearCanvasDragHover() {
    dragHoverTabId = null;
    Array.prototype.forEach.call(document.querySelectorAll("#q2-tabbar .q2-tab"), function (tab) { tab.classList.remove("drag-over"); });
  }

  function highlightCanvasDragHover(clientX, clientY) {
    var tabId = tabUnderCanvasPoint(clientX, clientY);
    dragHoverTabId = tabId;
    Array.prototype.forEach.call(document.querySelectorAll("#q2-tabbar .q2-tab"), function (tab) {
      tab.classList.toggle("drag-over", Boolean(tabId) && tab.dataset.tabId === tabId);
    });
  }

  function handleCanvasMessage(data) {
    if (!data || typeof data !== "object" || !data.__q2dashCanvas) return;
    if (data.type === "ready") {
      iframeReady = true;
      syncCanvasMode();
      return;
    }
    if (!S) return;
    if (data.type === "select") {
      if (inlineDirty) { flash("Save or cancel the Markdown editor before selecting another component.", true); return; }
      sendAction({ action: "select_component", path: data.path }, { busy: false });
    } else if (data.type === "select_input") {
      if (inlineDirty) { flash("Save or cancel the Markdown editor before selecting another input.", true); return; }
      sendAction({ action: "select_input", name: data.name }, { busy: false });
    } else if (data.type === "clear_selection") {
      if (inlineDirty) return;
      if (S.selection) sendAction({ action: "clear_selection" }, { busy: false });
    } else if (data.type === "move") {
      if (!inlineGuard("move components")) return;
      var payload = actionWithPending({
        action: "canvas_move", path: data.path, col: data.col, row: data.row, w: data.w, h: data.h,
        base_revision: qmdBaseRevision || S.revision,
      });
      delete payload.inline_dirty;
      sendAction(payload, { busy: true });
    } else if (data.type === "drag_started") {
      parentDragPath = data.path || null;
    } else if (data.type === "drag_hover") {
      if (!parentDragPath) highlightCanvasDragHover(data.clientX, data.clientY);
    } else if (data.type === "drag_end") {
      parentDragPath = null;
      var dropTabId = tabUnderCanvasPoint(data.clientX, data.clientY) || dragHoverTabId;
      clearCanvasDragHover();
      if (!dropTabId || !S || dropTabId === S.active_tab) return;
      if (!inlineGuard("move components")) return;
      var movePayload = actionWithPending({ action: "move_to_tab", tab_id: dropTabId, path: data.path });
      delete movePayload.inline_dirty;
      sendAction(movePayload, { busy: true });
    }
  }

  // ------------------------------------------------------------------
  // QMD editor synchronization
  // ------------------------------------------------------------------
  function setEditorText(text, force) {
    if (!cm) return;
    text = String(text || "");
    if (force || !qmdDirty || qmdLocal === text) {
      cm.setValue(text);
      qmdLocal = text;
      if (qmdLocal === text) qmdDirty = false;
    }
  }

  function onQmdUserChange(value) {
    qmdLocal = value;
    if (!S) return;
    qmdDirty = qmdLocal !== (S.qmd || "");
    if (qmdDirty && !qmdSending) qmdBaseRevision = S.revision;
    if (qmdConflict) return;
    if (qmdDirty) {
      if (!qmdBaseRevision) qmdBaseRevision = S.revision;
      scheduleQmdCommit(500, true);
    }
    updateDirtyIndicator();
  }

  function scheduleQmdCommit(delay, coalesce) {
    if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
    qmdPendingCoalesce = coalesce !== false;
    qmdTimer = setTimeout(function () {
      qmdTimer = null;
      sendQmdCommit(qmdPendingCoalesce);
    }, Math.max(0, delay));
  }

  function sendQmdCommit(coalesce) {
    if (!S || qmdSending || qmdConflict) return;
    if (!cm) return;
    var text = cm.getValue();
    qmdLocal = text;
    if (text === S.qmd) {
      qmdDirty = false;
      updateDirtyIndicator();
      return;
    }
    qmdDirty = true;
    qmdSentText = text;
    qmdSending = true;
    qmdBaseRevision = qmdBaseRevision || S.revision;
    sendAction({ action: "commit_qmd", text: text, base_revision: qmdBaseRevision, coalesce: Boolean(coalesce) }, { busy: false });
  }

  function handleQmdResult(state, result) {
    var action = result && result.action;
    var serverQmd = state.qmd || "";
    var prevServerQmd = S ? (S.qmd || "") : "";
    if (action === "commit_qmd" || action === "qmd_text") {
      qmdSending = false;
      if (result.ok) {
        qmdConflict = false;
        hideConflict();
        if (qmdSentText === serverQmd) {
          if (qmdLocal === serverQmd) qmdDirty = false;
        }
        qmdBaseRevision = state.revision || "";
        renderDiagnostics(state.diagnostics || [], null);
        if (qmdDirty && !qmdConflict) scheduleQmdCommit(120, true);
      } else if (result.invalid_qmd) {
        renderDiagnostics(result.diagnostics || [], result.error || null);
        qmdBaseRevision = state.revision || "";
        qmdDirty = qmdLocal !== serverQmd;
      } else if (result.conflict) {
        qmdConflict = true;
        qmdDirty = true;
        qmdBaseRevision = state.revision || "";
        showConflict();
      } else {
        qmdBaseRevision = state.revision || "";
        renderDiagnostics(state.diagnostics || [], result.error || null);
      }
      updateDirtyIndicator();
      return;
    }
    // Some other action ran. It may have flushed pending text or changed the draft.
    if (pendingFlushExpected) {
      pendingFlushExpected = false;
      if (result && result.ok) {
        qmdSending = false;
        qmdConflict = false;
        hideConflict();
        qmdDirty = false;
        qmdBaseRevision = state.revision || "";
        setEditorText(serverQmd, true);
        renderDiagnostics(state.diagnostics || [], null);
        return;
      }
    }
    if (result && result.ok && qmdDirty && serverQmd === qmdLocal) {
      // Our pending text became the server draft as part of this action.
      qmdDirty = false;
      qmdBaseRevision = state.revision || "";
      qmdSending = false;
    } else if (result && (action === "undo" || action === "redo") && result.ok) {
      qmdConflict = false; hideConflict();
      qmdDirty = false; qmdSending = false; qmdBaseRevision = state.revision || "";
      setEditorText(serverQmd, true);
    } else if (result && result.ok && qmdSending && qmdSentText === serverQmd) {
      qmdSending = false;
      if (qmdLocal === serverQmd) qmdDirty = false;
      qmdBaseRevision = state.revision || "";
    } else if (qmdDirty && qmdLocal !== serverQmd) {
      if (serverQmd !== prevServerQmd) {
        qmdConflict = true;
        qmdBaseRevision = state.revision || "";
        qmdSending = false;
        showConflict();
      }
    } else if (!qmdDirty) {
      setEditorText(serverQmd, false);
      qmdBaseRevision = state.revision || "";
    } else if (qmdLocal === serverQmd) {
      qmdDirty = false;
      qmdBaseRevision = state.revision || "";
      qmdSending = false;
    }
  }

  // ------------------------------------------------------------------
  // Inline markdown editor
  // ------------------------------------------------------------------
  function openInline(path, markdown) {
    inlineOpen = true;
    inlinePath = path;
    inlineOriginal = String(markdown || "");
    inlineDirty = false;
    var area = $("q2-md-text");
    area.value = inlineOriginal;
    setText("q2-md-span", "Editing the QMD markdown block");
    show($("q2-md-editor"), true);
    setTimeout(function () { area.focus(); }, 0);
  }

  function closeInline(force) {
    if (inlineDirty && !force) return;
    inlineOpen = false;
    inlineDirty = false;
    inlinePath = null;
    inlineOriginal = "";
    show($("q2-md-editor"), false);
    $("q2-md-text").value = "";
    updateDirtyIndicator();
  }

  function saveInline() {
    if (!inlineOpen) return;
    var markdown = $("q2-md-text").value;
    if (qmdDirty) {
      flash("Save or discard your QMD edits before saving markdown.", true);
      return;
    }
    inlineDirty = inlineDirty || markdown !== inlineOriginal;
    lastInlineAction = "update_markdown";
    sendAction({ action: "update_markdown", path: inlinePath, markdown: markdown, base_revision: S.revision }, { busy: true });
  }

  function cancelInline() {
    if (!inlineOpen) return;
    if (inlineDirty && !window.confirm("Discard unsaved markdown changes?")) return;
    closeInline(true);
  }

  // ------------------------------------------------------------------
  // Conflict banner
  // ------------------------------------------------------------------
  function showConflict() {
    setText("q2-conflict-text", "The draft changed elsewhere. Your local text was kept. Reload the draft or copy your text.");
    show($("q2-conflict"), true);
    updateDirtyIndicator();
  }
  function hideConflict() { show($("q2-conflict"), false); }

  function reloadDraftFromConflict() {
    if (!S) return;
    if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
    qmdConflict = false;
    qmdSending = false;
    qmdDirty = false;
    qmdBaseRevision = S.revision || "";
    setEditorText(S.qmd || "", true);
    hideConflict();
    renderDiagnostics(S.diagnostics || [], null);
    flash("Reloaded the latest draft.", false);
  }

  function copyLocalText() {
    var text = cm ? cm.getValue() : qmdLocal;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { flash("Copied your local text.", false); }, function () { flash("Could not copy automatically.", true); });
    } else {
      flash("Clipboard is unavailable; select the text manually.", true);
    }
  }

  // ------------------------------------------------------------------
  // Diagnostics
  // ------------------------------------------------------------------
  function renderDiagnostics(diagnostics, parseError) {
    var box = $("q2-diagnostics");
    if (!box) return;
    var lines = [];
    if (parseError) lines.push(String(parseError));
    (diagnostics || []).forEach(function (d) {
      if (!d || typeof d !== "object") return;
      var line = d.line ? ("line " + d.line + (d.character ? ":" + d.character : "") + " ") : "";
      var sev = d.severity ? ("[" + d.severity + "] ") : "";
      lines.push(line + sev + (d.code ? d.code + ": " : "") + (d.message || ""));
    });
    if (!lines.length) { box.textContent = ""; show(box, false); return; }
    box.textContent = lines.join("\n");
    show(box, true);
  }

  // ------------------------------------------------------------------
  // UI rendering from state
  // ------------------------------------------------------------------
  function updateDirtyIndicator() {
    var dirty = Boolean(qmdDirty || inlineDirty);
    show($("q2-dirty"), dirty);
  }

  function renderTopbar() {
    if (!S) return;
    var cur = S.current;
    setText("q2-current-name", cur ? cur.name : "No dashboard selected");
    var statePill = $("q2-current-state");
    if (cur) {
      var version = cur.current_version ? ("v " + cur.current_version.slice(0, 19)) : "unsaved draft";
      statePill.textContent = (cur.publish_status || "draft") + " · " + version;
      show(statePill, true);
    } else {
      show(statePill, false);
    }
    $("q2-save").disabled = !cur;
    var publishBtn = $("q2-publish");
    var exportBtn = $("q2-export");
    if (S.publisher_mode === "connect") {
      show(publishBtn, true); publishBtn.disabled = !cur;
      show(exportBtn, false);
    } else {
      show(publishBtn, false);
      show(exportBtn, true);
      exportBtn.disabled = !cur || !S.export_dir_configured;
      exportBtn.title = S.export_dir_configured ? "" : "Set Q2DASH_EXPORT_DIR to enable bundle export";
    }
    $("q2-preview-mode").value = S.preview_mode || "standalone";
    $("q2-undo").disabled = !S.can_undo && !qmdDirty;
    $("q2-redo").disabled = !S.can_redo;
    var newChat = $("q2-new-chat");
    if (newChat) {
      newChat.disabled = !cur || !((S.messages || []).length);
      newChat.title = (cur && (S.messages || []).length)
        ? "Start a new conversation (keeps the dashboard draft)"
        : "There are no messages to clear";
    }
    $("q2-mode-edit").classList.toggle("active", (S.mode || "edit") === "edit");
    $("q2-mode-interact").classList.toggle("active", S.mode === "interact");
    var menuInfo = $("q2-menu-info");
    if (cur) {
      menuInfo.textContent = "Source: " + cur.data_source + "\nOwner: " + cur.owner + "\nEditors: " + ((cur.editors || []).join(", ") || "none") + "\nVersion: " + (cur.current_version || "unsaved");
    } else {
      menuInfo.textContent = "";
    }
    updateDirtyIndicator();
  }

  function renderRail() {
    if (!S) return;
    var list = $("q2-dash-list");
    list.innerHTML = "";
    (S.dashboards || []).forEach(function (dash) {
      var btn = el("button", "q2-dash-item" + (S.current && S.current.id === dash.id ? " active" : ""));
      btn.type = "button";
      btn.appendChild(el("span", "", dash.name));
      btn.appendChild(el("small", "", (dash.publish_status || "draft") + (dash.current_version ? " · " + dash.current_version.slice(0, 10) : "")));
      btn.addEventListener("click", function () {
        if (!S.current || S.current.id !== dash.id) requestSelectDashboard(dash.id);
      });
      list.appendChild(btn);
    });
    var select = $("q2-new-source");
    if ((S.data_sources || []).length > 1) {
      show(select, true);
      var currentVal = select.value;
      select.innerHTML = "";
      S.data_sources.forEach(function (name) {
        var opt = el("option", "", name); opt.value = name; select.appendChild(opt);
      });
      if (currentVal && S.data_sources.indexOf(currentVal) >= 0) select.value = currentVal;
    } else {
      show(select, false);
      select.innerHTML = "";
    }
  }

  function requestSelectDashboard(dashboardId) {
    if (!inlineGuard("switch dashboards")) return;
    var payload = actionWithPending({ action: "select_dashboard", dashboard_id: dashboardId, discard_local: false });
    sendAction(payload, { busy: true, top: true });
  }

  function createDashboard() {
    if (!inlineGuard("create a dashboard")) return;
    var name = ($("q2-new-name").value || "").trim();
    if (!name) { flash("Enter a dashboard name first.", true); return; }
    var source = (S.data_sources || []).length > 1 ? $("q2-new-source").value : null;
    var payload = actionWithPending({ action: "create_dashboard", name: name, data_source: source, discard_local: false });
    sendAction(payload, { busy: true, top: true });
  }

  function renderTabbar() {
    var bar = $("q2-tabbar");
    if (!bar || !S) return;
    bar.innerHTML = "";
    if ((S.mode || "edit") !== "edit") { show(bar, false); return; }
    var tabs = (S.view && S.view.tabs) || [];
    var explicit = Boolean(S.view && S.view.explicit_tabs);
    show(bar, true);
    tabs.forEach(function (tab, index) {
      var tabId = String(tab.id);
      var wrap = el("div", "q2-tab" + (S.active_tab === tabId ? " active" : ""));
      wrap.dataset.tabId = tabId;
      wrap.draggable = explicit;
      var titleBtn = el("span", "", tab.title || tabId);
      titleBtn.title = explicit ? "Click to select · double-click to rename" : "Implicit page";
      titleBtn.addEventListener("click", function () {
        if (S.active_tab !== tabId) sendAction({ action: "select_tab", tab_id: tabId }, { busy: false });
      });
      if (explicit) {
        titleBtn.addEventListener("dblclick", function (ev) {
          ev.stopPropagation();
          var title = window.prompt("Tab title", tab.title || tabId);
          if (title !== null && title.trim() && title.trim() !== (tab.title || "")) {
            sendAction(Object.assign(actionWithPending({ action: "tab_rename", tab_id: tabId, title: title.trim() }), {}), { busy: true });
          }
        });
      }
      wrap.appendChild(titleBtn);
      if (explicit) {
        var menuBtn = el("button", "q2-tab-menu", "⋯");
        menuBtn.type = "button";
        menuBtn.title = "Tab actions";
        menuBtn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          openTabMenu(ev.currentTarget, tab, index, tabs);
        });
        wrap.appendChild(menuBtn);
        wrap.addEventListener("dragstart", function (ev) {
          dragTabId = tabId;
          try { ev.dataTransfer.setData("text/plain", tabId); ev.dataTransfer.effectAllowed = "move"; } catch (_) {}
        });
        wrap.addEventListener("dragend", function () { dragTabId = null; });
        wrap.addEventListener("dragover", function (ev) {
          if (!dragTabId || dragTabId === tabId) return;
          ev.preventDefault();
          wrap.classList.add("drag-over");
        });
        wrap.addEventListener("dragleave", function () { wrap.classList.remove("drag-over"); });
        wrap.addEventListener("drop", function (ev) {
          ev.preventDefault();
          wrap.classList.remove("drag-over");
          var sourceId = dragTabId;
          if (!sourceId || sourceId === tabId) return;
          dragTabId = null;
          sendAction(actionWithPending({ action: "tab_reorder", tab_id: sourceId, to_index: index }), { busy: true });
        });
      }
      bar.appendChild(wrap);
    });
    var addBtn = el("button", "q2-btn q2-tab-add", "+");
    addBtn.type = "button";
    addBtn.title = "Add tab";
    addBtn.addEventListener("click", function () {
      if (!inlineGuard("add a tab")) return;
      sendAction(actionWithPending({ action: "tab_add" }), { busy: true });
    });
    bar.appendChild(addBtn);
  }

  function closeTabMenu() {
    if (tabMenuPop && tabMenuPop.parentNode) tabMenuPop.parentNode.removeChild(tabMenuPop);
    tabMenuPop = null;
  }

  function openTabMenu(anchor, tab, index, tabs) {
    closeTabMenu();
    var pop = el("div", "q2-tab-menu-pop");
    function add(label, disabled, fn) {
      var b = el("button", "", label);
      b.type = "button";
      b.disabled = Boolean(disabled);
      b.addEventListener("click", function () { closeTabMenu(); fn(); });
      pop.appendChild(b);
    }
    var tabId = String(tab.id);
    add("Rename…", false, function () {
      var title = window.prompt("Tab title", tab.title || tabId);
      if (title !== null && title.trim() && title.trim() !== (tab.title || "")) {
        sendAction(actionWithPending({ action: "tab_rename", tab_id: tabId, title: title.trim() }), { busy: true });
      }
    });
    add("Move left", index <= 0, function () {
      sendAction(actionWithPending({ action: "tab_reorder", tab_id: tabId, direction: "left" }), { busy: true });
    });
    add("Move right", index >= tabs.length - 1, function () {
      sendAction(actionWithPending({ action: "tab_reorder", tab_id: tabId, direction: "right" }), { busy: true });
    });
    add("Delete", tabs.length <= 1, function () {
      var count = ((tab.items || []).length);
      if (count > 0 && !window.confirm("Delete tab \"" + (tab.title || tabId) + "\" and its " + count + " component(s)?")) return;
      sendAction(actionWithPending({ action: "tab_delete", tab_id: tabId }), { busy: true });
    });
    var rect = anchor.getBoundingClientRect();
    pop.style.left = Math.max(8, Math.min(window.innerWidth - 160, rect.left)) + "px";
    pop.style.top = Math.min(window.innerHeight - 150, rect.bottom + 4) + "px";
    document.body.appendChild(pop);
    tabMenuPop = pop;
  }

  function renderSelection() {
    var sel = S && S.selection;
    var bar = $("q2-selection-bar");
    var chip = $("q2-focus-chip");
    var chipText = $("q2-focus-chip-text");
    var label = null;
    if (sel && sel.type === "component") {
      label = "Editing: " + (sel.kind === "kpi" ? "KPI" : sel.kind) + " «" + (sel.label || sel.id || sel.path) + "»";
    } else if (sel && sel.type === "input") {
      label = "Editing: input «" + (sel.label || sel.name) + "»";
    } else if (sel && sel.type === "intent") {
      var intentLabel = "Creating: " + (sel.kind === "kpi" ? "KPI" : sel.kind);
      if (sel.kind === "image" && sel.asset) {
        intentLabel += " — " + String(sel.asset).split("/").pop();
      } else {
        intentLabel += " — describe it in chat";
      }
      label = intentLabel;
    }
    if (label) {
      chipText.textContent = label;
      show(chip, true);
    } else {
      show(chip, false);
    }
    var replaceImage = $("q2-replace-image");
    if (replaceImage) {
      show(replaceImage, Boolean(sel && sel.type === "component" && sel.kind === "image" && !inlineOpen));
    }
    if (sel && (sel.type === "component" || sel.type === "input") && !inlineOpen) {
      setText("q2-sel-label", label.replace(/^Editing: /, ""));
      show(bar, true);
      var moveWrap = bar.querySelector(".q2-sel-move");
      if (sel.type === "component") {
        show(moveWrap, true);
        var select = $("q2-move-tab-select");
        var currentVal = select.value;
        select.innerHTML = "";
        var tabs = (S.view && S.view.tabs) || [];
        var options = 0;
        tabs.forEach(function (tab) {
          var id = String(tab.id);
          if (id === S.active_tab) return;
          var opt = el("option", "", tab.title || id);
          opt.value = id;
          select.appendChild(opt);
          options += 1;
        });
        if (currentVal) select.value = currentVal;
        if (!options) {
          show(moveWrap, false);
        }
      } else {
        show(moveWrap, false);
      }
    } else {
      show(bar, false);
    }
    // Populate tab select when showing selection bar and tabs change.
    if (sel && sel.type === "component" && !inlineOpen) {
      var selTab = $("q2-move-tab-select");
      if (selTab && !selTab.options.length) {
        var tabs2 = (S.view && S.view.tabs) || [];
        tabs2.forEach(function (tab) {
          var id = String(tab.id);
          if (id === S.active_tab) return;
          var opt = el("option", "", tab.title || id);
          opt.value = id;
          selTab.appendChild(opt);
        });
        if (!selTab.options.length) show(selTab.parentElement, false);
      }
    }
    renderImagePanel();
  }

  function renderImagePanel() {
    var panel = $("q2-image-panel");
    if (!panel || !S) return;
    var sel = S.selection;
    var showPanel = Boolean(
      sel && ((sel.type === "intent" && sel.kind === "image") || (sel.type === "component" && sel.kind === "image"))
    );
    if (!showPanel) { show(panel, false); return; }
    show(panel, true);
    var isIntent = sel.type === "intent";
    setText("q2-image-panel-title", isIntent ? "Image for the new image component" : "Replace image");
    setText(
      "q2-image-panel-hint",
      isIntent
        ? "Upload an image or pick an uploaded asset; the assistant will use it as src."
        : "Upload a new image or pick an uploaded asset to update this image's src."
    );
    setText("q2-image-upload", isIntent ? "Upload image…" : "Replace image…");
    setText("q2-image-asset-path", sel.asset ? "Using " + sel.asset : "");
    var list = $("q2-image-assets");
    list.innerHTML = "";
    var assets = Array.isArray(S.assets) ? S.assets : [];
    if (!assets.length) {
      var empty = el("div", "q2-muted", "No uploaded images yet.");
      list.appendChild(empty);
      return;
    }
    assets.forEach(function (asset) {
      var btn = el("button", "q2-image-asset" + (sel.asset === asset.relative_path ? " selected" : ""), "");
      btn.type = "button";
      var name = el("span", "q2-image-asset-name", asset.original_name || asset.relative_path);
      var meta = el("span", "q2-muted", formatAssetSize(asset.size_bytes));
      btn.appendChild(name);
      btn.appendChild(meta);
      btn.title = asset.relative_path;
      btn.addEventListener("click", function () {
        if (!inlineGuard("choose an image")) return;
        sendAction(actionWithPending({ action: "choose_image_asset", relative_path: asset.relative_path }), { busy: false });
      });
      list.appendChild(btn);
    });
  }

  function formatAssetSize(bytes) {
    var value = Number(bytes) || 0;
    if (value >= 1024 * 1024) return (value / (1024 * 1024)).toFixed(1) + " MB";
    if (value >= 1024) return Math.round(value / 1024) + " KB";
    return value + " B";
  }

  function appendCodeList(host, values) {
    (values || []).forEach(function (value, index) {
      if (index) host.appendChild(document.createTextNode(", "));
      host.appendChild(el("code", "", value));
    });
  }

  function renderWelcome(box, welcome) {
    var card = el("div", "msg assistant q2-welcome");
    if (welcome.greeting) card.appendChild(el("div", "q2-welcome-greeting", welcome.greeting));
    if (Array.isArray(welcome.tables) && welcome.tables.length) {
      var tables = el("div", "q2-welcome-tables");
      tables.appendChild(el("strong", "", "Available tables: "));
      appendCodeList(tables, welcome.tables);
      if (welcome.note) tables.appendChild(el("span", "q2-muted", " " + welcome.note));
      card.appendChild(tables);
    }
    if (Array.isArray(welcome.related) && welcome.related.length) {
      var related = el("div", "q2-welcome-related");
      related.appendChild(el("strong", "", "Related to this dashboard: "));
      appendCodeList(related, welcome.related);
      card.appendChild(related);
    }
    if (Array.isArray(welcome.suggestions) && welcome.suggestions.length) {
      card.appendChild(el("div", "q2-welcome-heading", "Suggestions to start:"));
      var list = el("div", "q2-welcome-suggestions");
      welcome.suggestions.forEach(function (text) {
        var btn = el("button", "q2-suggestion-chip", text);
        btn.type = "button";
        btn.title = "Use this suggestion";
        btn.addEventListener("click", function () {
          var input = $("q2-chat-input");
          if (!input) return;
          input.value = text;
          input.focus();
          input.dispatchEvent(new Event("input", { bubbles: true }));
        });
        list.appendChild(btn);
      });
      card.appendChild(list);
    }
    box.appendChild(card);
  }

  function renderMessages() {
    var box = $("q2-chat-messages");
    if (!box || !S) return;
    var nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    box.innerHTML = "";
    var messages = S.messages || [];
    if (!messages.length) {
      if (S.welcome) renderWelcome(box, S.welcome);
      else box.appendChild(el("div", "msg assistant", "Start by describing the dashboard you want, or ask me to inspect a table."));
    }
    messages.forEach(function (m) {
      if (m.role === "tool") {
        var text = (m.tool_name || "tool") + ": " + (m.tool_result || "");
        box.appendChild(el("div", "msg tool", text));
      } else {
        var role = m.role === "user" ? "user" : "assistant";
        var who = role === "user" ? (m.user || "you") : "assistant";
        var row = el("div", "msg " + role + (role === "assistant" ? " markdown" : ""));
        row.appendChild(document.createTextNode(who + ": "));
        if (role === "assistant" && window.Q2DashMarkdown) {
          var body = el("div", "q2-md-body");
          body.innerHTML = window.Q2DashMarkdown.render(m.content || "");
          row.appendChild(body);
        } else {
          row.appendChild(document.createTextNode(m.content || ""));
        }
        box.appendChild(row);
      }
    });
    if (nearBottom || messages.length) box.scrollTop = box.scrollHeight;
  }

  function renderSuggestions() {
    var host = $("q2-suggestions");
    if (!host || !S) return;
    host.innerHTML = "";
    (S.suggestions || []).forEach(function (sug) {
      var card = el("div", "q2-suggestion" + (sug.stale ? " stale" : ""));
      card.appendChild(el("div", "q2-suggestion-title", sug.title || "Suggestion"));
      card.appendChild(el("div", "q2-suggestion-summary", sug.summary || ""));
      if (Array.isArray(sug.details) && sug.details.length) {
        var ul = el("ul");
        sug.details.forEach(function (d) { ul.appendChild(el("li", "", d)); });
        card.appendChild(ul);
      }
      var actions = el("div", "q2-suggestion-actions");
      var apply = el("button", "q2-btn q2-btn-primary", "Apply");
      apply.type = "button";
      apply.disabled = Boolean(sug.stale);
      apply.addEventListener("click", function () {
        if (!inlineGuard("apply a suggestion")) return;
        sendAction(actionWithPending({ action: "apply_suggestion", id: sug.id, base_revision: S.revision }), { busy: true });
      });
      var dismiss = el("button", "q2-btn", "Dismiss");
      dismiss.type = "button";
      dismiss.addEventListener("click", function () {
        sendAction({ action: "dismiss_suggestion", id: sug.id }, { busy: false });
      });
      actions.appendChild(apply);
      actions.appendChild(dismiss);
      if (sug.stale) actions.appendChild(el("span", "q2-muted", "Outdated — ask for new suggestions"));
      card.appendChild(actions);
      host.appendChild(card);
    });
  }

  function openInlineIfNeeded(action) {
    if (!S || !S.selection) return;
    if (S.selection.type !== "component" || S.selection.kind !== "markdown" || S.selection.markdown === null || S.selection.markdown === undefined) return;
    if (action === "select_component" || action === "add_markdown") {
      if (!inlineOpen || inlinePath !== S.selection.path) {
        openInline(S.selection.path, S.selection.markdown);
      } else if (!inlineDirty) {
        $("q2-md-text").value = String(S.selection.markdown || "");
        inlineOriginal = String(S.selection.markdown || "");
      }
    }
  }

  function revealSelectionCode(focus) {
    if (!S || !S.selection || !S.selection.span || !cm) return;
    var panel = $("q2-qmd-panel");
    if (panel) panel.classList.remove("collapsed");
    cm.revealSpan(S.selection.span, { focus: Boolean(focus) });
  }

  function selectionKey(sel) {
    if (!sel) return "";
    return [sel.type || "", sel.kind || "", sel.path || "", sel.id || "", sel.name || ""].join("|");
  }

  // ------------------------------------------------------------------
  // Server messages
  // ------------------------------------------------------------------
  function handleStateMessage(msg) {
    if (!msg || !msg.state) return;
    var prevSelection = S ? S.selection : null;
    var result = msg.result || null;
    S = msg.state;
    setBusy(false);
    stateError(S.error || "");
    renderTopbar();
    renderRail();
    renderTabbar();
    renderSelection();
    renderMessages();
    renderSuggestions();

    // Selecting a component/input jumps and highlights its block in the QMD panel.
    var prevKey = selectionKey(prevSelection);
    var newKey = selectionKey(S.selection);
    if (newKey && newKey !== prevKey && S.selection && (S.selection.type === "component" || S.selection.type === "input") && S.selection.span) {
      revealSelectionCode(false);
    }

    // Handle action result specifics.
    var action = result && result.action;
    if (result && !result.ok) {
      if (result.needs_discard && lastTopAction) {
        var question = "Discard invalid local QMD changes?";
        if (window.confirm(question)) {
          var retry = Object.assign({}, lastTopAction, { discard_local: true, nonce: Date.now() + "-" + Math.random() });
          sendAction(retry, { busy: true, top: true });
        }
      } else if (result.conflict) {
        if (qmdDirty) { qmdConflict = true; showConflict(); }
        else if (S.qmd !== undefined) { setEditorText(S.qmd, true); }
        flash(result.error || "The draft changed elsewhere.", true);
      } else if (result.invalid_qmd) {
        // QMD diagnostics are already rendered by handleQmdResult.
        if (action !== "commit_qmd" && action !== "qmd_text") renderDiagnostics(result.diagnostics || [], result.error || null);
        flash(result.error || "The QMD could not be parsed.", true);
      } else {
        flash(result.error || "The action failed.", true);
      }
      if (action === "update_markdown") lastInlineAction = null;
    } else if (result) {
      if (result.status && ["save", "publish", "export_bundle", "clone_selection", "delete_selection", "tab_add", "tab_rename", "tab_reorder", "tab_delete", "move_to_tab", "canvas_move", "update_markdown", "undo", "redo", "suggest", "suggest_ideas", "apply_suggestion", "dismiss_suggestion", "add_editor", "remove_editor", "create_dashboard", "delete_dashboard", "clear_chat", "image_upload", "choose_image_asset"].indexOf(action) >= 0) {
        flash(result.status, false);
      }
      if (action === "update_markdown") {
        closeInline(true);
        lastInlineAction = null;
        flash("Markdown updated", false);
      }
      if (action === "chat") {
        $("q2-chat-input").value = "";
        setTimeout(function () { var input = $("q2-chat-input"); if (input) input.focus(); }, 0);
      }
    }

    // QMD editor synchronization (after result handling for undo etc.).
    if (cm) {
      if (!(result && result.action === "undo" && result.ok)) {
        handleQmdResult(S, result);
      } else {
        qmdSending = false;
      }
    }
    if (!cm || !result || (result.action !== "commit_qmd" && result.action !== "qmd_text")) {
      renderDiagnostics((result && result.invalid_qmd ? result.diagnostics : S.diagnostics) || [], result && result.invalid_qmd ? result.error : null);
    }
    if (!qmdDirty && S.qmd !== undefined && cm) {
      if (cm.getValue() !== S.qmd && !(result && (result.action === "commit_qmd" || result.action === "qmd_text") && qmdDirty)) {
        setEditorText(S.qmd, true);
      }
      qmdBaseRevision = S.revision || "";
    }

    // Inline markdown reactivity.
    if (result && result.ok) {
      openInlineIfNeeded(result.action);
    } else if (!inlineDirty && inlineOpen && S.selection && S.selection.type === "component" && S.selection.kind === "markdown" && action === "select_component") {
      openInlineIfNeeded("select_component");
    }
    if (inlineOpen && !inlineDirty) {
      var selNow = S.selection;
      if (!selNow || selNow.type !== "component" || selNow.kind !== "markdown" || selNow.path !== inlinePath) {
        closeInline(true);
      } else if (selNow.markdown !== undefined && selNow.markdown !== inlineOriginal) {
        $("q2-md-text").value = String(selNow.markdown || "");
        inlineOriginal = String(selNow.markdown || "");
      }
    }

    // Selection from a creation intent moves keyboard focus to chat composer.
    if (result && result.ok && action === "chat" && prevSelection && prevSelection.type === "intent" && S.selection && S.selection.type !== "intent") {
      setTimeout(function () { var input = $("q2-chat-input"); if (input) input.focus(); }, 0);
    }

    // Preview descriptor: wait for the HTML message when the id changed.
    selectedPreviewId = S.preview && S.preview.id ? S.preview.id : null;
    if (!S.preview || !S.preview.id) {
      show($("q2-canvas"), true);
      show($("q2-canvas-empty"), true);
      $("q2-canvas-empty").textContent = S.current ? "Rendering preview…" : "Create or select a dashboard to start.";
      show($("q2-canvas-error"), false);
    } else if (selectedPreviewId !== renderedPreviewId) {
      if (pendingPreview && pendingPreview.id === selectedPreviewId) {
        var toRender = pendingPreview;
        pendingPreview = null;
        renderPreview(toRender);
      }
    }
    // Canvas mode/selection sync.
    if (iframeReady) syncCanvasMode();
    // Tab activation sync.
    if (iframeReady && S.active_tab && (S.mode || "edit") === "edit") {
      canvasPost({ cmd: "activateTab", tabId: S.active_tab });
    }
    // Selection bar populate moved-tab options after state.
    renderSelection();
    updateDirtyIndicator();
  }

  function handlePreviewMessage(msg) {
    if (!msg || !msg.id) return;
    if (S && S.preview && S.preview.id && msg.id !== S.preview.id) {
      pendingPreview = msg;
      return;
    }
    pendingPreview = null;
    selectedPreviewId = msg.id;
    renderPreview(msg);
  }

  function handleExportMessage(msg) {
    if (!msg) return;
    var frame = $("q2-canvas");
    if (!frame || !frame.contentWindow) return;
    try {
      frame.contentWindow.postMessage(Object.assign({ __q2dashExport: true }, msg), "*");
    } catch (_) {}
  }

  // ------------------------------------------------------------------
  // Selection bar / menu actions
  // ------------------------------------------------------------------
  function goToCode() {
    if (!S || !S.selection) return;
    if (S.selection.type === "intent") return;
    revealSelectionCode(true);
    show($("q2-qmd-panel"), true);
    $("q2-qmd-panel").classList.remove("collapsed");
  }

  function moveToSelectedTab() {
    if (!S || !S.selection || S.selection.type !== "component") return;
    if (!inlineGuard("move the component")) return;
    var select = $("q2-move-tab-select");
    var tabId = select && select.value;
    if (!tabId) { flash("There is no other tab to move to.", true); return; }
    sendAction(actionWithPending({ action: "move_to_tab", tab_id: tabId }), { busy: true });
  }

  function cloneSelection() {
    if (!S || !S.selection) return;
    if (!inlineGuard("clone")) return;
    sendAction(actionWithPending({ action: "clone_selection" }), { busy: true });
  }

  function deleteSelection() {
    if (!S || !S.selection) return;
    if (!inlineGuard("delete")) return;
    var sel = S.selection;
    if (sel.type === "intent") return;
    var label = sel.label || sel.name || sel.id || "this item";
    var kind = sel.type === "input" ? "input" : (sel.kind || "component");
    if (!window.confirm("Delete " + kind + " \"" + label + "\"?")) return;
    sendAction(actionWithPending({ action: "delete_selection" }), { busy: true });
  }

  function clearFocus() {
    if (!S || !S.selection) return;
    if (!inlineGuard("clear the focus")) return;
    if (S.selection.type === "intent") sendAction({ action: "cancel_intent" }, { busy: false });
    else sendAction({ action: "clear_selection" }, { busy: false });
    show($("q2-selection-bar"), false);
  }

  function openImageFilePicker() {
    if (!S || !S.selection) return;
    if (!inlineGuard("upload an image")) return;
    var host = $("q2-image-upload-host");
    var input = host && host.querySelector("input[type=file]");
    if (!input) { flash("Image upload control is unavailable.", true); return; }
    try { input.value = ""; } catch (_) {}
    input.click();
  }

  function addFromMenu(kind) {
    closeMenus();
    if (kind === "markdown") {
      if (!inlineGuard("add markdown")) return;
      sendAction(actionWithPending({ action: "add_markdown" }), { busy: true });
      return;
    }
    if (!inlineGuard("add a component")) return;
    sendAction({ action: "start_intent", kind: kind }, { busy: false });
    setTimeout(function () { var input = $("q2-chat-input"); if (input) input.focus(); }, 0);
  }

  function closeMenus() {
    show($("q2-add-menu"), false);
    show($("q2-menu"), false);
    show($("q2-suggest-menu"), false);
    closeTabMenu();
  }

  function sendChat() {
    if (!S) return;
    if (!inlineGuard("send a message")) return;
    var input = $("q2-chat-input");
    var text = (input.value || "").trim();
    if (!text) { flash("Type a message first.", true); input.focus(); return; }
    if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
    var payload = actionWithPending({ action: "chat", text: text });
    // The chat action flushes pending QMD itself; do not send inline_dirty for a clean editor.
    delete payload.inline_dirty;
    sendAction(payload, { busy: true, top: true });
  }

  function suggestInteractions() {
    if (!S) return;
    if (!inlineGuard("suggest interactions")) return;
    sendAction(actionWithPending({ action: "suggest" }), { busy: true });
  }

  function suggestIdeas() {
    if (!S) return;
    if (!inlineGuard("ask for suggestions")) return;
    sendAction(actionWithPending({ action: "suggest_ideas" }), { busy: true, top: true });
  }

  function startNewConversation() {
    if (!S || !S.current || !(S.messages || []).length) return;
    if (!inlineGuard("start a new conversation")) return;
    if (!window.confirm("Start a new conversation? This clears the chat messages for this dashboard; your draft is not changed.")) return;
    sendAction({ action: "clear_chat" }, { busy: true });
  }

  function topAction(name) {
    if (!S) return;
    if (!inlineGuard(name)) return;
    sendAction(actionWithPending({ action: name }), { busy: true });
  }

  function undoAction() {
    if (!S || (!S.can_undo && !qmdDirty)) return;
    if (!inlineGuard("undo")) return;
    if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
    sendAction(actionWithPending({ action: "undo", base_revision: qmdBaseRevision || S.revision }), { busy: true });
  }

  function redoAction() {
    if (!S || !S.can_redo) return;
    if (!inlineGuard("redo")) return;
    sendAction(actionWithPending({ action: "redo", base_revision: qmdBaseRevision || S.revision }), { busy: true });
  }

  function toggleMode(mode) {
    if (!S || S.mode === mode) return;
    if (!inlineGuard("change modes")) return;
    if (mode === "interact" && qmdDirty) {
      // Keep local edits; server mode change doesn't touch QMD.
    }
    sendAction({ action: "set_mode", mode: mode }, { busy: false });
  }

  // ------------------------------------------------------------------
  // Event wiring
  // ------------------------------------------------------------------
  function bindEvents() {
    $("q2-save").addEventListener("click", function () { topAction("save"); });
    $("q2-publish").addEventListener("click", function () { topAction("publish"); });
    $("q2-export").addEventListener("click", function () { topAction("export_bundle"); });
    $("q2-preview-mode").addEventListener("change", function (ev) {
      if (!inlineGuard("change the preview mode")) { ev.target.value = S.preview_mode; return; }
      sendAction({ action: "set_preview_mode", preview_mode: ev.target.value }, { busy: true });
    });
    $("q2-menu-toggle").addEventListener("click", function (ev) {
      ev.stopPropagation();
      var menu = $("q2-menu");
      var willShow = menu.hidden;
      show(menu, willShow);
      if (willShow) { show($("q2-add-menu"), false); show($("q2-suggest-menu"), false); }
    });
    $("q2-add-toggle").addEventListener("click", function (ev) {
      ev.stopPropagation();
      var menu = $("q2-add-menu");
      var willShow = menu.hidden;
      show(menu, willShow);
      if (willShow) { show($("q2-menu"), false); show($("q2-suggest-menu"), false); }
    });
    Array.prototype.forEach.call(document.querySelectorAll("[data-add-kind]"), function (btn) {
      btn.addEventListener("click", function () { addFromMenu(btn.getAttribute("data-add-kind")); });
    });
    var imageUploadBtn = $("q2-image-upload");
    if (imageUploadBtn) imageUploadBtn.addEventListener("click", openImageFilePicker);
    var replaceImageBtn = $("q2-replace-image");
    if (replaceImageBtn) replaceImageBtn.addEventListener("click", openImageFilePicker);
    document.addEventListener("click", function (ev) {
      var t = ev.target;
      if (!t || !t.closest) return;
      if (!t.closest("#q2-menu") && !t.closest("#q2-menu-toggle")) show($("q2-menu"), false);
      if (!t.closest("#q2-add-menu") && !t.closest("#q2-add-toggle")) show($("q2-add-menu"), false);
      if (!t.closest("#q2-suggest-menu") && !t.closest("#q2-suggest")) show($("q2-suggest-menu"), false);
      if (!t.closest(".q2-tab-menu-pop")) closeTabMenu();
    });
    $("q2-add-editor").addEventListener("click", function () {
      if (!inlineGuard("change editors")) return;
      sendAction({ action: "add_editor", editor: $("q2-editor-user").value || "" }, { busy: true });
    });
    $("q2-remove-editor").addEventListener("click", function () {
      if (!inlineGuard("change editors")) return;
      sendAction({ action: "remove_editor", editor: $("q2-editor-user").value || "" }, { busy: true });
    });
    $("q2-new-chat").addEventListener("click", startNewConversation);
    $("q2-delete-dashboard").addEventListener("click", function () {
      if (!inlineGuard("delete the dashboard")) return;
      if (!S || !S.current) return;
      if (!window.confirm("Delete dashboard \"" + S.current.name + "\"? This cannot be undone.")) return;
      show($("q2-menu"), false);
      sendAction({ action: "delete_dashboard" }, { busy: true });
    });
    $("q2-create").addEventListener("click", createDashboard);
    $("q2-new-name").addEventListener("keydown", function (ev) { if (ev.key === "Enter") createDashboard(); });
    $("q2-mode-edit").addEventListener("click", function () { toggleMode("edit"); });
    $("q2-mode-interact").addEventListener("click", function () { toggleMode("interact"); });
    $("q2-undo").addEventListener("click", undoAction);
    $("q2-redo").addEventListener("click", redoAction);
    $("q2-toggle-qmd").addEventListener("click", function () {
      var panel = $("q2-qmd-panel");
      panel.classList.toggle("collapsed");
    });
    $("q2-go-code").addEventListener("click", goToCode);
    $("q2-move-tab").addEventListener("click", moveToSelectedTab);
    $("q2-clone").addEventListener("click", cloneSelection);
    $("q2-delete").addEventListener("click", deleteSelection);
    $("q2-focus-clear").addEventListener("click", clearFocus);
    $("q2-send").addEventListener("click", sendChat);
    $("q2-suggest").addEventListener("click", function (ev) {
      ev.stopPropagation();
      var menu = $("q2-suggest-menu");
      var willShow = menu.hidden;
      closeMenus();
      show(menu, willShow);
    });
    $("q2-suggest-ideas").addEventListener("click", function () { closeMenus(); suggestIdeas(); });
    $("q2-suggest-interactions").addEventListener("click", function () { closeMenus(); suggestInteractions(); });
    $("q2-chat-input").addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); sendChat(); }
    });
    $("q2-md-text").addEventListener("input", function (ev) {
      inlineDirty = ev.target.value !== inlineOriginal;
      updateDirtyIndicator();
    });
    $("q2-md-text").addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); saveInline(); }
      else if (ev.key === "Escape") { ev.preventDefault(); cancelInline(); }
    });
    $("q2-md-save").addEventListener("click", saveInline);
    $("q2-md-cancel").addEventListener("click", cancelInline);
    $("q2-conflict-reload").addEventListener("click", reloadDraftFromConflict);
    $("q2-conflict-copy").addEventListener("click", copyLocalText);
    $("q2-conflict-close").addEventListener("click", function () {
      if (qmdDirty && !window.confirm("Discard your local text and reload the latest draft?")) return;
      reloadDraftFromConflict();
    });
    $("q2-canvas").addEventListener("load", function () {
      iframeReady = true;
      syncCanvasMode();
    });
    window.addEventListener("message", function (ev) { handleCanvasMessage(ev.data); });
    document.addEventListener("pointermove", onParentDragMove, true);
    document.addEventListener("pointerup", onParentDragUp, true);
    document.addEventListener("pointercancel", function () {
      if (!parentDragPath) return;
      parentDragPath = null;
      clearParentDragHighlight();
      canvasPost({ cmd: "cancel_drag" });
    }, true);

    // App-wide keyboard shortcuts.
    window.addEventListener("keydown", function (ev) {
      var target = ev.target;
      var inChat = target && target.closest && target.closest("#q2-chat-input");
      var inInline = target && target.closest && target.closest("#q2-md-text");
      var mod = ev.metaKey || ev.ctrlKey;
      if (!mod) {
        if (ev.key === "Escape" && !inChat && !inInline) {
          if (S && S.selection) { ev.preventDefault(); clearFocus(); }
        }
        return;
      }
      if (ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        topAction("save");
        return;
      }
      if (ev.key === "Enter") {
        if (inInline) return; // textarea handler
        if (inChat) return;
        if (target && target.closest && target.closest("#q2-qmd-editor")) {
          ev.preventDefault();
          if (qmdTimer) { clearTimeout(qmdTimer); qmdTimer = null; }
          if (S) { qmdBaseRevision = qmdBaseRevision || S.revision; sendQmdCommit(false); }
        }
        return;
      }
      if (ev.key.toLowerCase() === "z" && !inChat && !inInline) {
        ev.preventDefault();
        ev.stopPropagation();
        if (ev.shiftKey) redoAction(); else undoAction();
        return;
      }
      if (ev.key.toLowerCase() === "y" && !inChat && !inInline) {
        ev.preventDefault();
        ev.stopPropagation();
        redoAction();
      }
    }, true);

    // Narrow-screen drawers.
    var overlay = $("q2-overlay");
    function closeDrawers() {
      $("q2-rail").classList.remove("open");
      document.querySelector(".q2-chat-pane").classList.remove("open");
      show(overlay, false);
    }
    $("q2-mobile-rail").addEventListener("click", function () {
      var rail = $("q2-rail");
      var opening = !rail.classList.contains("open");
      closeDrawers();
      if (opening) { rail.classList.add("open"); show(overlay, true); }
    });
    $("q2-mobile-chat").addEventListener("click", function () {
      var chat = document.querySelector(".q2-chat-pane");
      var opening = !chat.classList.contains("open");
      closeDrawers();
      if (opening) { chat.classList.add("open"); show(overlay, true); }
    });
    overlay.addEventListener("click", closeDrawers);
  }

  function init() {
    bindEvents();
    var host = $("q2-qmd-editor");
    if (window.Q2DashCodeMirror && host) {
      cm = window.Q2DashCodeMirror.create(host, {
        value: "",
        onChange: onQmdUserChange,
      });
    }
    var readySent = false;
    function ready() {
      if (readySent) return;
      readySent = true;
      try { window.Shiny.setInputValue("editor_ready", { nonce: Date.now() + "-" + Math.random() }, { priority: "event" }); } catch (_) { readySent = false; }
    }
    if (window.Shiny && window.jQuery) {
      window.jQuery(document).on("shiny:sessioninitialized", ready);
    } else if (window.Shiny) {
      document.addEventListener("shiny:sessioninitialized", ready);
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();

  // Register Shiny custom message handlers as soon as Shiny is available.
  function registerHandlers() {
    if (!window.Shiny || !window.Shiny.addCustomMessageHandler) { setTimeout(registerHandlers, 50); return; }
    window.Shiny.addCustomMessageHandler("q2dash-editor-state", handleStateMessage);
    window.Shiny.addCustomMessageHandler("q2dash-editor-preview", handlePreviewMessage);
    window.Shiny.addCustomMessageHandler("q2dash-editor-progress", handleProgress);
    window.Shiny.addCustomMessageHandler("q2dash-editor-export", handleExportMessage);
    if (window.jQuery) {
      window.jQuery(document).on("shiny:disconnected", function () {
        if (busy || !shinyIsConnected()) connectionLostMessage();
      });
    } else {
      document.addEventListener("shiny:disconnected", function () {
        if (busy || !shinyIsConnected()) connectionLostMessage();
      });
    }
    window.addEventListener("offline", function () {
      if (busy || !shinyIsConnected()) connectionLostMessage();
    });
  }
  registerHandlers();
})();
