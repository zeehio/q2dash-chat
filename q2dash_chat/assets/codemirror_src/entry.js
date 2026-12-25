import { basicSetup } from "codemirror";
import { EditorState, StateEffect, StateField, Transaction } from "@codemirror/state";
import { Decoration, EditorView } from "@codemirror/view";
import { markdown, markdownLanguage } from "@codemirror/lang-markdown";
import { sql, SQLite } from "@codemirror/lang-sql";

const setHighlightEffect = StateEffect.define();
const highlightField = StateField.define({
  create() { return Decoration.none; },
  update(deco, tr) {
    deco = deco.map(tr.changes);
    for (const effect of tr.effects) {
      if (effect.is(setHighlightEffect)) {
        const range = effect.value;
        deco = range ? Decoration.set([Decoration.mark({ class: "q2dash-qmd-highlight" }).range(range.from, range.to)]) : Decoration.none;
      }
    }
    return deco;
  },
  provide: (field) => EditorView.decorations.from(field),
});

function spanRange(doc, span) {
  if (!span || typeof span !== "object") return null;
  const maxLine = doc.lines;
  const startLine = Math.max(1, Math.min(maxLine, Number(span.start_line) || 1));
  const endLine = Math.max(1, Math.min(maxLine, Number(span.end_line) || startLine));
  const startInfo = doc.line(startLine);
  const endInfo = doc.line(endLine);
  const startCol = Math.max(0, Math.min(startInfo.length, (Number(span.start_column) || 1) - 1));
  const endColRaw = Number.isFinite(Number(span.end_column)) ? Math.max(0, Number(span.end_column) - 1) : endInfo.length;
  const endCol = Math.max(0, Math.min(endInfo.length, endColRaw));
  let from = startInfo.from + startCol;
  let to = endInfo.from + endCol;
  if (endLine === startLine && to < from) to = from;
  if (to < from) { from = endInfo.from; to = endInfo.from; }
  return { from, to };
}

// ---------------------------------------------------------------------------
// Schema-aware YAML highlighting for gauge/funnel/pivot/image/button bodies
// ---------------------------------------------------------------------------
const COMPONENT_YAML_KEYS = {
  gauge: new Set(["thresholds", "to", "color"]),
  funnel: new Set(["stages", "metric", "label", "value", "selection_dimension"]),
  pivot: new Set(["model", "rows", "columns", "values", "totals", "subtotals", "page_size", "column", "agg", "label", "format", "separator", "distinct", "order"]),
  image: new Set(["areas", "areas_model", "area_shape", "shape", "x", "y", "w", "h", "cx", "cy", "r", "points", "label", "selection", "values", "action", "type", "name", "value", "mode", "tab", "url"]),
  button: new Set(["action", "type", "name", "value", "mode", "tab", "url", "label", "style"]),
};
const YAML_ENUMS = {
  type: new Set(["reset_selections", "reset_params", "set_param", "switch_tab", "open_url"]),
  mode: new Set(["replace", "add", "remove", "toggle"]),
  agg: new Set(["sum", "avg", "count", "min", "max", "concat"]),
  totals: new Set(["none", "rows", "columns", "both"]),
  order: new Set(["asc", "desc", "none"]),
  color: new Set(["ok", "warning", "danger", "accent", "neutral"]),
  fit: new Set(["contain", "cover"]),
  shape: new Set(["rect", "circle", "poly"]),
  area_shape: new Set(["rect", "circle"]),
  style: new Set(["secondary", "primary", "danger"]),
};
function divComponentClass(line) {
  const match = /^\s*:::\s*\{([^}]*)/.exec(line);
  if (!match) return null;
  const tokens = match[1].split(/\s+/);
  for (const token of tokens) {
    if (!token.startsWith(".")) continue;
    const name = token.slice(1);
    if (Object.prototype.hasOwnProperty.call(COMPONENT_YAML_KEYS, name)) return name;
  }
  return null;
}
function markRange(ranges, Decoration, cls, from, to) {
  if (to > from) ranges.push(Decoration.mark({ class: cls }).range(from, to));
}
function scanYamlLine(line, cls, ranges, Decoration) {
  const text = line.text;
  const offset = line.from;
  const keys = COMPONENT_YAML_KEYS[cls];
  let i = 0;
  let pendingKey = null;
  let bracketDepth = 0;
  while (i < text.length) {
    const ch = text[i];
    if (/\s/.test(ch)) { i++; continue; }
    if (ch === "#") {
      markRange(ranges, Decoration, "cm-q2yaml-comment", offset + i, offset + text.length);
      break;
    }
    if (ch === "-" && (i + 1 >= text.length || /\s/.test(text[i + 1]))) {
      i++;
      continue;
    }
    if ("{}[],".includes(ch)) {
      markRange(ranges, Decoration, "cm-q2yaml-punct", offset + i, offset + i + 1);
      if (ch === "{" || ch === "[") pendingKey = null;
      if (ch === "[") bracketDepth += 1;
      if (ch === "]" && bracketDepth > 0) bracketDepth -= 1;
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") {
      const quote = ch;
      let j = i + 1;
      while (j < text.length) {
        if (quote === '"' && text[j] === "\\") { j += 2; continue; }
        if (text[j] === quote) { j++; break; }
        j++;
      }
      markRange(ranges, Decoration, "cm-q2yaml-string", offset + i, offset + Math.min(j, text.length));
      pendingKey = null;
      i = Math.min(j, text.length);
      continue;
    }
    if (ch === ":" && i + 1 < text.length && text[i + 1] !== ":" && pendingKey !== null) {
      // This can occur after a bare scalar key (handled below); skip it.
      i++;
      continue;
    }
    const wordMatch = /^[A-Za-z_*][A-Za-z0-9_.\-*]*/.exec(text.slice(i));
    if (wordMatch) {
      const word = wordMatch[0];
      const endWord = i + word.length;
      let next = endWord;
      while (next < text.length && text[next] === " ") next++;
      if (pendingKey === null && text[next] === ":") {
        if (keys.has(word)) markRange(ranges, Decoration, "cm-q2yaml-key", offset + i, offset + endWord);
        pendingKey = word;
        i = next + 1;
        continue;
      }
      const lower = word.toLowerCase();
      if (lower === "true" || lower === "false" || lower === "null") {
        markRange(ranges, Decoration, "cm-q2yaml-bool", offset + i, offset + endWord);
        pendingKey = null;
        i = endWord;
        continue;
      }
      if (pendingKey && YAML_ENUMS[pendingKey] && YAML_ENUMS[pendingKey].has(word)) {
        markRange(ranges, Decoration, "cm-q2yaml-enum", offset + i, offset + endWord);
        pendingKey = null;
        i = endWord;
        continue;
      }
      if (pendingKey) {
        // Plain scalar value (may contain URL punctuation): consume to # or flow separator.
        let j = endWord;
        while (j < text.length && !",}#".includes(text[j])) j++;
        let trimmedEnd = j;
        while (trimmedEnd > i && /\s/.test(text[trimmedEnd - 1])) trimmedEnd--;
        markRange(ranges, Decoration, "cm-q2yaml-string", offset + i, offset + trimmedEnd);
        pendingKey = null;
        i = j;
        continue;
      }
      if (bracketDepth > 0) {
        markRange(ranges, Decoration, "cm-q2yaml-string", offset + i, offset + endWord);
      }
      i = endWord;
      continue;
    }
    const numberMatch = /^-?(?:\d+\.?\d*|\.\d+)/.exec(text.slice(i));
    if (numberMatch) {
      markRange(ranges, Decoration, "cm-q2yaml-number", offset + i, offset + i + numberMatch[0].length);
      pendingKey = null;
      i += numberMatch[0].length;
      continue;
    }
    // Plain scalar value with non-word start (symbols/patterns).
    if (pendingKey) {
      let j = i;
      while (j < text.length && !",}#".includes(text[j])) j++;
      let trimmedEnd = j;
      while (trimmedEnd > i && /\s/.test(text[trimmedEnd - 1])) trimmedEnd--;
      markRange(ranges, Decoration, "cm-q2yaml-string", offset + i, offset + trimmedEnd);
      pendingKey = null;
      i = j;
      continue;
    }
    i++;
  }
}
function buildYamlDecorations(doc, Decoration) {
  const ranges = [];
  const stack = [];
  for (let lineNo = 1; lineNo <= doc.lines; lineNo++) {
    const line = doc.line(lineNo);
    const trimmed = line.text.trim();
    if (trimmed.startsWith(":::") && trimmed !== ":::") {
      stack.push(divComponentClass(line.text));
      continue;
    }
    if (trimmed === ":::") {
      stack.pop();
      continue;
    }
    let active = null;
    for (let index = stack.length - 1; index >= 0; index--) {
      if (stack[index]) { active = stack[index]; break; }
    }
    if (!active) continue;
    scanYamlLine(line, active, ranges, Decoration);
  }
  ranges.sort((a, b) => a.from - b.from || a.value.startSide - b.value.startSide);
  return Decoration.set(ranges, true);
}
const yamlSchemaField = StateField.define({
  create(state) { return buildYamlDecorations(state.doc, Decoration); },
  update(deco, tr) { return tr.docChanged ? buildYamlDecorations(tr.state.doc, Decoration) : deco; },
  provide: (field) => EditorView.decorations.from(field),
});

function createEditor(parent, opts = {}) {
  let applying = false;
  const highlight = EditorView.theme({
    "&": { height: "100%", fontSize: "12.5px", backgroundColor: "#fbfcfe" },
    ".cm-scroller": { fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace", overflow: "auto" },
    ".cm-gutters": { backgroundColor: "#f2f5f8", borderRight: "1px solid #dbe2ea", color: "#647587" },
    ".cm-content": { caretColor: "#17212b" },
    "&.cm-focused": { outline: "none" },
    ".q2dash-qmd-highlight": { backgroundColor: "#fff1c2" },
    ".cm-q2yaml-key": { color: "#1d4ed8", fontWeight: "600" },
    ".cm-q2yaml-enum": { color: "#047857", fontWeight: "600" },
    ".cm-q2yaml-string": { color: "#b45309" },
    ".cm-q2yaml-number": { color: "#7c3aed" },
    ".cm-q2yaml-bool": { color: "#be123c", fontWeight: "600" },
    ".cm-q2yaml-comment": { color: "#7b8794", fontStyle: "italic" },
    ".cm-q2yaml-punct": { color: "#94a3b8" },
  });
  const state = EditorState.create({
    doc: opts.value || "",
    extensions: [
      basicSetup,
      highlightField,
      yamlSchemaField,
      highlight,
      EditorView.lineWrapping,
      markdown({
        base: markdownLanguage,
        codeLanguages: (info) => (String(info).toLowerCase() === "ggsql" || String(info).toLowerCase() === "sql" ? sql({ dialect: SQLite }) : null),
      }),
      EditorView.updateListener.of((update) => {
        if (!update.docChanged || applying) return;
        const fromUser = update.transactions.some((tr) => Boolean(tr.annotation(Transaction.userEvent)));
        if (fromUser && typeof opts.onChange === "function") opts.onChange(update.state.doc.toString());
      }),
    ],
  });
  const view = new EditorView({ state, parent });
  function applyChange(value, user) {
    const current = view.state.doc.toString();
    if (current === value) return;
    let start = 0;
    const max = Math.min(current.length, value.length);
    while (start < max && current.charCodeAt(start) === value.charCodeAt(start)) start++;
    let endOld = current.length;
    let endNew = value.length;
    while (endOld > start && endNew > start && current.charCodeAt(endOld - 1) === value.charCodeAt(endNew - 1)) { endOld--; endNew--; }
    applying = true;
    try {
      view.dispatch({ changes: { from: start, to: endOld, insert: value.slice(start, endNew) } });
    } finally { applying = false; }
  }
  return {
    view,
    getValue() { return view.state.doc.toString(); },
    setValue(value) { applyChange(String(value ?? ""), false); },
    revealSpan(span, options = {}) {
      const range = spanRange(view.state.doc, span);
      if (!range) return;
      const selection = EditorState.selection;
      view.dispatch({
        selection: { anchor: range.from, head: range.to },
        effects: [EditorView.scrollIntoView(range.from, { y: "center" }), setHighlightEffect.of(range)],
      });
      if (options.focus) view.focus();
    },
    clearHighlight() { view.dispatch({ effects: setHighlightEffect.of(null) }); },
    focus() { view.focus(); },
    destroy() { view.destroy(); },
  };
}

window.Q2DashCodeMirror = { create: createEditor };
