# Dashboard editor and focused chat

Status: **implemented behaviour specification**. See
[ADR 0008](adr/0008-qmd-first-canvas-editor.md),
[ADR 0009](adr/0009-focused-chat-and-interaction-suggestions.md),
[ADR 0010](adr/0010-first-class-components-chat-editor.md) and
[ADR 0011](adr/0011-component-exports-q2dash-041.md).

This document is the behaviour specification for the q2dash-chat editor: the
layout, the QMD-first Canvas, the QMD source panel, adding and arranging
components and tabs, chat focus, interaction suggestions, draft persistence,
undo and conflict handling. The domain vocabulary is in
[`GLOSSARY.md`](../GLOSSARY.md).

## 1. Principles

- The **Working Draft** is the QMD text of the dashboard and the single editable
  state. There is no separate visual document model.
- The **Canvas**, the QMD source panel and the chat are views over the Working
  Draft. The Canvas renders the real dashboard; it does not own a second copy
  of component state.
- Every change from any surface goes through one server-side commit pipeline:
  Canvas operations, QMD text edits, chat tool calls, suggestion applications,
  clone/delete/move and tab changes. The pipeline validates, checks the Draft
  Revision, updates the Working Draft, records undo, persists the draft and
  invalidates the render cache.
- Visual edits use q2dash studio operations (`qmd_apply_operation`) where one
  exists. Text edits replace the validated Working Draft. Both are committed
  the same way.
- **Save** remains explicit and creates an immutable **Saved Version**. Working
  Draft changes never create versions automatically.
- **Live Preview** and **Sample Preview** remain the two Preview Data Modes of
  the single Canvas.

## 2. Layout

### Desktop

- **Top bar**
  - Current dashboard name and state (draft / saved / published, plus an
    unsaved-changes indicator).
  - **Save**.
  - **Publish** when `Q2DASH_PUBLISHER=connect`, otherwise **Export bundle**
    (disabled when `Q2DASH_EXPORT_DIR` is unset).
  - **Preview data** switch: Live / Sample.
  - Dashboard management menu: editors and delete dashboard.
- **Left rail**
  - Dashboard list and create-dashboard control. The data-source selector is
    shown only at creation and only when more than one source is configured, as
    before.
- **Centre workspace**
  - Canvas toolbar: `+ Add` menu, **Edit / Interact** toggle, and the tab bar
    in Edit Mode.
  - The Canvas: the only dashboard render/preview iframe.
  - Below the Canvas: a collapsible QMD source panel with one editor showing
    the complete Working Draft with visible line numbers.
- **Right sidebar**
  - Chat header with **New conversation**.
  - Chat transcript and tool traces. Assistant messages render Markdown
    (headings, lists, tables, blockquotes, fenced/inline code, emphasis and
    safe http/https/mailto/relative links) after escaping raw HTML; user
    messages and tool traces stay plain text.
  - The active **Component Focus** chip or **Creation Intent** chip, with a
    clear button.
  - Chat composer, **Make suggestions** menu (**Ideas for the dashboard** /
    **Interactions and filters**) and Send.

### Narrow screens

The app is desktop-first. On narrow viewports the chat sidebar becomes a
drawer opened by a button, the left rail becomes a menu, the QMD panel is
collapsible, and the editable Canvas keeps a desktop minimum width with
horizontal scrolling so the 12-column grid and `col`/`row`/`w`/`h` coordinates
stay valid. Viewing and chatting work on mobile; fine visual editing is not a
v1 promise for touch screens.

## 3. State and commit pipeline

Server-side session state for the open dashboard includes:

- the Working Draft and its **Draft Revision** token;
- the last successfully rendered QMD, kept when the draft has render errors;
- Canvas mode, Preview Data Mode, active tab and the selected target
  (Component Focus, Input or Creation Intent);
- local pending buffers for the QMD editor and the inline markdown editor;
- the per-dashboard undo/redo stack.

A commit accepts a proposal plus the base Draft Revision:

1. **Revision check**: reject the proposal if the base revision is not the
   current revision. Nothing is overwritten.
2. **Apply**: run the q2dash studio operation, or take the proposed QMD text.
3. **Parse**: inspect/parse with q2dash. Text that does not parse is not
   committed. Semantic or schema diagnostics are returned while the Canvas
   keeps the last successful render until the draft renders again.
4. **Commit**: replace the Working Draft, advance the Draft Revision, record
   the change in undo (grouped as described in section 10), schedule Working
   Draft persistence, and invalidate the render cache.
5. **Project**: refresh `qmd_inspect` data (component metadata and source
   spans) and re-render the Canvas; re-resolve the current selection by
   identity before highlighting or jumping in the QMD panel.

All mutations, including chat tool calls, suggestion applications, undo/redo
and canvas operations, pass through this pipeline and the same serialized
mutation queue.

## 4. Canvas modes, selection and click behaviour

- The Canvas opens in **Edit Mode** by default. The chosen mode is remembered
  for the session; switching dashboards does not reset the default to
  Interact.
- **Edit Mode** intercepts clicks on grid items and sidebar inputs for
  selection and shows move/resize handles. **Interact Mode** disables editing
  overlays so inputs, tabs and component selections drive the dashboard
  normally.
- Component **export controls** (q2dash 0.4.1+) sit on exportable components in
  both modes. `.dash-export` clicks are exempt from Edit Mode interception, so
  the Export menu opens without selecting the component. In Live Preview,
  SVG/PDF/CSV/XLSX are generated by the live q2dash session (`dash_export` on
  the same handle and current state) and PNG is rasterised in the browser from
  the clean SVG; in Sample Preview q2dash's offline runtime generates all
  formats (no PDF offline). The Canvas iframe sandbox includes
  `allow-downloads` in both modes. Dashboard frontmatter `export` (default on)
  disables or restricts the menus.
- At most one target is selected. Selection is tracked by the component `id`
  when one exists (`plot`, `table`, `kpi`), by input name for inputs, and by
  layout path only as a fallback (for example markdown cards without an id).
  Paths and line numbers are always re-resolved after a commit because they
  are positional.

### Single click in Edit Mode

| Target | What happens |
| --- | --- |
| Markdown card | Selects the card, sets Component Focus, opens the inline markdown editor with keyboard focus, and scrolls/highlights the markdown block in the QMD panel. |
| Plot or table | Selects the component, sets Component Focus in the chat and jumps/highlights the ggsql block in the QMD panel. Keyboard focus is not moved. |
| KPI | Selects the KPI, sets Component Focus (including the linked metric definition) and jumps/highlights its `.kpi` block in the QMD panel. Keyboard focus is not moved. |
| Gauge, funnel, pivot, image or button | Selects the component, sets Component Focus (with the linked definitions listed in §7) and jumps/highlights its fenced div in the QMD panel. Keyboard focus is not moved. In Edit Mode clicks anywhere inside nested controls (funnel stage buttons, pivot cells/headers, image active areas, action buttons) select the whole component and never fire its selection/action events; those interactions run only in Interact Mode. |
| Sidebar input | Selects the parameter, sets Component Focus (including the `params.<name>` definition) and jumps/highlights `params.<name>` in the QMD frontmatter. The `.input` placeholder stays part of the context. |
| Component just created from a Creation Intent | After it is committed, it is selected and keyboard focus moves to the chat composer, except for markdown, whose inline editor takes focus. |

- The QMD panel opens automatically when a selection needs to show code.
- `Esc`, or a click on empty canvas space, clears the selection and the chat
  focus chip. When the inline markdown editor is open, `Esc` applies to that
  editor first.
- Switching to a tab that does not contain the selected target clears the
  selection.
- Switching to Interact Mode leaves the Component Focus chip unchanged, but
  edit handles and click interception are off until Edit Mode is restored.

### Selection bar

A compact bar for the selected component or input offers only:

- **Go to code**: focuses the QMD panel at the target's block.
- **Move to tab…**: for components, lists the dashboard's other tabs and moves
  the target to the chosen tab. Inputs are global sidebar parameters, so this
  action is hidden for them.
- **Clone**: duplicates the target in the same tab, placed next to the
  original using q2dash's push-down placement. The clone gets a new unique id
  (or parameter name for inputs), a copy title/label, and keeps the same
  query, model/metric references, markdown or parameter settings. Cloning an
  input creates the new `params.<name>` definition and its sidebar placeholder.
  Clone is one undo step.
- **Delete**: removes the component with `delete_item`, or the input with
  `delete_param` (including its placeholder). It asks for confirmation, names
  the target, and is undoable.

Plot/table/KPI titles and a KPI's metric definition are edited through the chat
or the QMD panel, not through an inline form.

## 5. Adding components and definitions

### Palette

`+ Add` in the Canvas toolbar opens a compact menu with **Markdown**, **Plot**,
**Table**, **KPI**, **Gauge**, **Funnel**, **Pivot**, **Image**, **Button** and
**Input** (in that order). Clicking a menu entry adds or starts creating that
item. Drag-and-drop from the palette is not part of v1.

### Markdown

Choosing Markdown inserts a new markdown card in the active tab and opens the
inline markdown editor immediately.

### Creation Intents

Choosing Plot, Table, KPI, Gauge, Funnel, Pivot, Image, Button or Input opens
a **Creation Intent** in the chat: the composer shows a chip such as “Creating:
plot” and takes keyboard focus. It does not insert a provisional component and
does not send a message by itself.

- Nothing changes in the QMD until the user describes what they want.
- The intent can be cancelled with the chip's clear button or `Esc` before
  sending.
- On the first user message, the assistant creates everything needed in one
  turn, using q2dash studio operations, and adds the component to the active
  tab. After the commit, the component is selected and the chat focus becomes
  that component; the Creation Intent chip is cleared.
- If the user selects another component or clears the chip, the Creation
  Intent is cancelled.

### Models, metrics and inputs created through chat

- **Plot or table**: the assistant may reuse an existing model or create a new
  one with `upsert_model`, then write the component query using
  `{{models.<name>}}`. Its reply says which model it created or reused. There
  is no model wizard or form in v1; the model is visible in the QMD frontmatter
  and editable through chat or the QMD panel.
- **KPI**: the assistant may reuse an existing metric or create a new model
  and/or metric with `upsert_metric`, then add the `.kpi` card. There is no
  bespoke KPI or metric form in v1. Editing an existing KPI goes through its
  Component Focus or the QMD panel.
- **Input**: the assistant creates or updates the parameter definition and its
  `.input` placeholder with `upsert_param`. All q2dash parameter types are
  supported through the chat and QMD panel.
- **Gauge**: the assistant reuses/creates a model and metric (`upsert_model`,
  `upsert_metric`) and adds a `.gauge` via `add_item` (metric, optional
  `min`/`max`/`target`, YAML `thresholds` with the semantic colours).
- **Funnel**: the assistant reuses/creates the model and ordered stage metrics
  and adds a `.funnel` via `add_item` (`stages` in display order, optional
  `selection_dimension` and click selection).
- **Pivot**: the assistant reuses/creates a model, ensures dimensions exist
  and adds a `.pivot` via `add_item` (`model`, `rows`, one `columns`
  dimension, `values` with `sum`/`avg`/`count`/`min`/`max`/`concat`, optional
  `totals`/`subtotals`/`page_size`).
- **Image**: the assistant adds a `.image` via `add_item` with an uploaded
  asset path (`assets/<file>`), an `https://` URL or an existing relative
  path, a required non-empty `alt`, and optional `title`/`caption`/`fit`,
  static `areas` or `areas_model`. It never invents a local file path.
- **Button**: the assistant adds a `.button` via `add_item` with a label,
  optional style and one declarative action (`reset_selections`,
  `reset_params`, `set_param` with valid modes/value, `switch_tab` for an
  existing tab or an allowed `open_url`).

### Image uploads and dashboard assets

- The Image Creation Intent and a selected `.image` component show an image
  panel with **Upload image…** (or **Replace image…** when an image is
  selected), the currently attached asset path, and a picker of previously
  uploaded assets for the current dashboard (original filename and
  human-readable size).
- Uploads use Shiny's native server-side file input/endpoint, not base64 in
  editor actions. The server accepts `png`, `jpg`/`jpeg`, `gif`, `webp` and
  `svg` only, rejects files over 10 MB, verifies extension and file content,
  sanitizes the basename into a unique filename under the dashboard's
  `assets/` folder (volume-backed), and stores metadata in the
  `dashboard_assets` table (`relative_path`, `original_name`, `content_type`,
  `size_bytes`, `sha256`, `created_by`, `created_at`).
- Uploads are deduplicated per dashboard by `sha256`: uploading identical bytes
  reuses the existing asset row/path. The original display name is retained
  even when two different files share it.
- In an Image Creation Intent the uploaded/selected asset path is attached to
  the intent context for the assistant; cancelling/clearing the intent before
  commit, or a failed commit that used a newly uploaded asset, removes that
  unreferenced new asset. In **Replace image…** the upload and `update_item`
  `src` update commit as one undo step; a failed commit removes a newly
  created asset. Existing assets stay when image components are deleted. There
  is no asset-delete UI in this version; assets are removed with their
  dashboard.
- Uploaded assets and the Working Draft are staged into a local per-dashboard
  work directory passed as q2dash `base_dir`, so validation/inspect, Live
  preview, Sample preview and Shiny bundle export resolve local image `src`
  paths (and q2dash embeds them in standalone/Shiny output with its 5 MB /
  20 MB warnings).

## 6. Editing surfaces

### 6.1 Inline markdown editor

- Editing is on **markdown source**, not a rich-text `contenteditable`. A
  small floating monospace editor opens over the markdown card and the QMD
  panel scrolls/highlights the matching block.
- It saves only with **Save** or Cmd/Ctrl+Enter, committing with `update_item`
  (`markdown`), updating the Working Draft, the QMD panel and the Canvas.
- **Cancel** or `Esc` cancels; if there are unsaved changes, confirmation is
  asked first.
- Clicking outside the editor neither saves nor closes it.

### 6.2 QMD source panel

- One panel, one tab: the complete QMD, always with visible line numbers,
  using CodeMirror 6 with Markdown highlighting, SQL highlighting inside ggsql
  code fences and schema-aware YAML highlighting inside the bodies of
  `.gauge`, `.funnel`, `.pivot`, `.image` and `.button` fenced divs (known
  keys and enum values use distinct schema colours; strings, numbers, booleans,
  comments, lists and inline flow maps are highlighted; unknown keys/values
  stay plain and diagnostics remain in the diagnostics list).
- It is collapsible; selecting a component opens it when needed and
  scrolls/highlights the component's block. The panel does not replace the
  text selection while the user is typing.
- Text edits are committed after a debounce of about 500 ms. Cmd/Ctrl+Enter
  applies immediately. Text that does not parse is not committed; the Canvas
  keeps the last valid render, diagnostics are shown, and the local text stays
  in the editor.
- When another surface commits a change and the QMD editor has no local pending
  text, the editor reloads the new QMD silently using minimal patches so the
  cursor and scroll position are preserved.
- When another surface commits a change while the QMD editor has local pending
  text, the local text is kept, its commit is rejected, and a conflict banner
  offers **Reload draft** (discards local text) or **Copy my text**. Nothing is
  overwritten or merged automatically.

### 6.3 Tabs

In Edit Mode the Canvas shows a tab bar with the dashboard's tabs and a `+`
control.

- `+` creates a new tab with an automatic id (`tab`, made unique by q2dash)
  and title `Tab N`, and switches to it.
- Adding the first tab to a dashboard with an implicit page converts the
  current page into the first tab and keeps its components, then adds the new
  empty tab.
- Double-clicking a tab title renames the title only; its `id` stays stable.
  Changing a tab `id` is possible only through the QMD panel or chat.
- Tabs reorder by dragging; the tab context menu also offers **Rename**, **Move
  left**, **Move right** and **Delete** for keyboard and non-pointer use.
- Deleting a tab that contains components asks for confirmation; the last
  remaining tab can never be deleted.
- The operations are `add_tab`, `rename_tab`, `reorder_tab` and `delete_tab`.

Moving a component to another tab:

- Drag it onto a tab title (the tab title highlights as the drop target), or
  use **Move to tab…** from the selection bar.
- On drop/selection the target is appended to the end of the destination tab,
  keeping its width and height; it can then be repositioned there.
- This uses `move_item`. Inputs are global sidebar parameters and are not
  moved between tabs.

### 6.4 Moving and resizing

- In Edit Mode each grid item gets a drag handle and a resize handle rendered
  by the Canvas overlay. Pointer events on handles do not trigger dashboard
  selection events.
- While dragging, a snapped placeholder shows the target placement on the
  12-column grid (48 px rows, 16 px gaps). On drop, the new `col`, `row`, `w`
  and `h` are committed with `update_item`; q2dash applies its push-down
  collision rule. A failed commit restores the previous placement and shows
  diagnostics.
- Moves and resizes stay within the active tab's grid. Cross-tab moves use the
  tab drop target or **Move to tab…** rather than a live grid ghost.
- A numeric placement inspector and keyboard nudging are deferred beyond v1.

## 7. Focused chat

Selecting a component or input in Edit Mode automatically sets its **Component
Focus** in the chat, shown as a visible chip (for example “Editing: plot «By
region»”) with a clear button.

- The assistant receives the target's layout path, stable id/name, kind and
  title (when present), its QMD source fragment, and the definitions it relates
  to: models, metrics, inputs/params, dimensions and selections. For a KPI the
  linked metric definition is included; for an input its `params.<name>`
  definition and placeholder are included. For a gauge the linked metric/model
  and range/threshold config are included; for a funnel all stage metrics and
  their models; for a pivot its model, used dimensions, emitted selections and
  model params/selections; for an image its `areas_model`, emitted selections
  and area action targets; for a button its action targets (parameter, tab or
  URL). The structural fingerprint includes the component attrs/config so edits
  to thresholds, stages, pivot values, image areas/actions or button actions
  regenerate interaction suggestions. The context is bounded; the full Working
  Draft is available through the existing dashboard inspection tool.
- With a Component Focus chip, ambiguous requests (“change its colour”, “make
  it a table”) apply to that target, and the assistant prefers operations
  addressed to its exact id/path. If satisfying the request requires changing
  a shared model, metric, parameter or selection, the assistant says so.
- Without a chip, the chat works on the dashboard as a whole.
- The focus survives commits and chat edits: the target is re-resolved by
  identity and its chip/context refreshed. It changes when the user selects
  another target and is cleared with the chip's clear button, `Esc` or a click
  on empty canvas space.
- A Creation Intent is shown in the same place as a chip, but it is not yet a
  Component Focus because the component does not exist yet.

### 7.1 Initial assistant message

When a dashboard's conversation is empty, the first assistant message is built
from the dashboard's data source catalog and current title/theme:

- It lists the available tables (bounded, with a note when truncated).
- It derives theme tokens from the dashboard title and subtitle. When there is
  a meaningful title/theme, it scores available tables by matches against table
  names, column names and descriptions and shows the related tables.
- It suggests concrete starter topics from table columns (likely measures,
  dimensions and dates), preferring related tables and columns matching the
  theme. If the dashboard has no title or theme (empty or generic title such
  as "Dashboard"/"Untitled"), it suggests generic topics from the available
  tables instead.
- Clicking a suggestion fills the chat composer without sending it.
- If the catalog cannot be listed (for example missing credentials), the
  message explains that and still asks the user what domain to explore.

### 7.2 New conversation

The chat header has a visible **New conversation** button (disabled when the
conversation is empty). After confirmation it clears the dashboard's chat
transcript, the Component Focus or Creation Intent, and any pending suggestion
cards. It does **not** change the Working Draft, pinned tables, Saved Versions
or the undo/redo stack. With the transcript empty, the initial assistant
message (section 7.1) is shown again.

### 7.3 Make suggestions

The composer has a **Make suggestions** button with a small menu:

- **Ideas for the dashboard** sends a read-only turn to the assistant. The
  visible user message is “Suggest ideas to improve this dashboard.” and the
  system prompt adds an editor request context asking for 3–5 concrete,
  prioritized suggestions (data/models/metrics/KPIs, chart choices, layout and
  text, interactions/filters, validation) without modifying the dashboard. The
  prompt forbids suggesting anything the dashboard already lets viewers do
  directly or any control that duplicates existing navigation, inputs,
  selections or buttons (for example a `switch_tab` button, since tabs are
  already tappable, a clear-selections button, or a toggle repeating a visible
  input).
  Only read-only tools are offered (`q2dash_get_dashboard`, catalog listing,
  `describe_table`, `profile_table`, validation); mutating tools
  (`q2dash_apply_operation`, `q2dash_set_source`, `load_table_context`,
  `unpin_table`) are omitted from the tool list and rejected at runtime if a
  model still calls them. The reply is stored in the chat transcript; the
  Working Draft is unchanged and no undo step is created.
- **Interactions and filters** runs the validated interaction suggestion pass
  described in section 8.

### 7.4 Progress feedback

While a chat or suggestion turn runs, the busy overlay is animated (bouncing
dots and a sliding progress bar) and receives progress events from the server:

- While the assistant is thinking, the title cycles through verbs (`Thinking…`,
  `Planning…`, `Reasoning…`, `Reading the dashboard…`, ...). After a tool has
  run, the subtitle mentions it while the assistant chooses the next step
  (`After <tool> · choosing the next step`).
- While a tool executes, the title shows a friendly action for known tools
  (for example `Profiling columns…`, `Applying a dashboard edit…`,
  `Validating the dashboard…`) and the subtitle shows the exact tool name
  (`Tool: <name>`, with `(i/n)` when a round runs several tools).
- The overlay disappears when the turn's state update arrives; progress events
  received outside a busy turn are ignored.

## 8. Interaction suggestions

An **Interaction Suggestion** is a validated, optional proposal to connect
existing pieces of the dashboard. It never mutates the Working Draft while
being generated.

### Trigger

- After any committed structural change (creating, deleting or cloning
  components, inputs or models), including the chat turn that ends a Creation
  Intent.
- When the user presses **Make suggestions → Interactions and filters**.
- Never while typing in the QMD or inline markdown editor and never on every
  render or chat message.
- Only when at least two related pieces exist, for example a sidebar input not
  used by any model, or two plots/tables sharing a dimension. Repeated
  suggestions are deduplicated until the structure changes.

The trigger is deterministic; the suggestion pass may use the LLM with the
component/input/dimension summary, model definitions and `profile_table`
results, but it only produces proposals.

### Scope in v1

- Connect an existing input/parameter to models that do not use it yet.
- Add click/brush selections between plots or tables and models (and their
  KPIs) that share a dimension.
- Add filter_by wiring from declared funnel/pivot/image selections to models
  sharing their dimensions (never an image's own selection to its
  `areas_model`).
- Suggest a declarative `reset_params` button when parameters exist and no such
  action exists yet; never auto-suggest buttons that duplicate what the
  dashboard already offers directly (`switch_tab` because tab names are
  tappable, `reset_selections` because Clear selections is built in, or a
  `set_param` toggle for an input the viewer can already edit), nor `open_url`
  or static image areas; dedupe by existing button/area actions.
- Adjust existing `filter_by`, `self` and reset settings.
- At most three suggestions per pass.
- Do not propose new inputs or models unless the user explicitly asks for
  them.

### Presentation and application

- Suggestions appear as a card in the chat with a summary of the exact changes
  (`params`, selections, `filter_by`, affected components/models) and two
  actions: **Apply** and **Dismiss**.
- Each suggestion is validated with q2dash before the card is shown. **Apply**
  runs all its operations atomically as one undo step; **Dismiss** leaves the
  Working Draft unchanged.
- Suggestions are never applied automatically and are never mixed into the
  normal assistant reply text.
- After an **Apply**, the remaining cards from the same batch are rebuilt
  against the new draft and Draft Revision (the applied suggestion is not
  proposed again), so they stay applicable and their regenerated operations
  preserve the change just applied.
- **Apply** carries the Draft Revision from when the card was generated; if an
  unrelated edit, chat turn or undo changes the draft meanwhile, older cards
  become stale and are not applied.

## 9. Draft persistence, Save, Publish and Export

- Every committed change from any surface updates the Working Draft in the App
  Backend with a debounce of about 1 second. It does not create a Saved
  Version. Reloading the app recovers the latest committed Working Draft.
- **Save** is explicit and writes an immutable Saved Version to App Files and
  updates `current_version`.
- **Publish** (Connect only) and **Export bundle** keep their current behaviour:
  they save first (creating a version) and then build/deploy or write the
  bundle.

### Pending local edits before an action

Before **Save**, **Publish**, **Export bundle**, sending a chat message, or
switching dashboards:

- Valid pending QMD editor changes are flushed first (the same commit as
  Cmd/Ctrl+Enter).
- A local QMD buffer that does not parse/commit, or an inline markdown editor
  with unsaved changes, blocks the action with a clear notice. The user must
  fix/cancel the inline editor or discard the invalid text; the app never
  silently operates on an older QMD than the one on screen.
- Leaving a dashboard with invalid local changes asks for confirmation before
  discarding them. A dirty inline markdown editor must be saved or cancelled
  first.

## 10. Undo and redo

- One unified snapshot stack per dashboard session, not shared between users.
  It covers QMD editor edits, Canvas operations, clone/delete/move/tab
  changes, chat tool operations and applied suggestions.
- Each committed change is one step, with these groupings:
  - QMD editor typing is grouped per burst: edits coalesce until about 1.5 s
    of pause, a change of block, blur, or an explicit Cmd/Ctrl+Enter apply.
  - Each Canvas operation, tab operation, clone/delete/move, or applied
    suggestion is one step.
  - A chat turn that changes the QMD is one step (several tool operations in
    the same turn coalesce). A chat turn with no QMD change creates no step.
- **Undo** reverts only the Working Draft; chat messages and tool traces are
  kept as the audit log.
- Redo is cleared by a new commit. The stack is bounded (50 steps), resets when
  switching dashboards, and is not cleared by Save.
- Undo and redo are commits too: they carry a base Draft Revision and go
  through the same queue and conflict checks as any other change.

## 11. Revisions and conflicts

- Each dashboard has one monotonic **Draft Revision** (or equivalent content
  token) for its Working Draft and one serialized mutation queue.
- Every commit includes the base revision it was computed from. If the current
  revision is newer, the commit is rejected without overwriting, and the
  surface reloads/re-syncs or shows the conflict banner.
- This covers queued input events while a chat turn is running, multiple
  browser tabs and multiple editors of the same dashboard. There is no
  automatic merge and no CRDT in v1.
- Chat tool operations, suggestion applications and undo/redo all run through
  the same queue, so a chat turn and a user edit cannot interleave silently.

## 12. Keyboard shortcuts

| Action | Shortcut | Context |
| --- | --- | --- |
| Apply QMD text now / save inline markdown | Cmd/Ctrl+Enter | QMD panel or inline markdown editor |
| Cancel inline markdown editor (confirm if dirty) | Esc | Inline markdown editor |
| Clear selection and chat focus, or cancel Creation Intent | Esc | Canvas/chat when no inline editor is open |
| Undo / redo last unified step | Cmd/Ctrl+Z / Shift+Cmd/Ctrl+Z (Ctrl+Y) | App-wide |
| Save | Cmd/Ctrl+S | App-wide (intercepts the browser save dialog) |

## 13. Out of scope for v1

- Rich-text (`contenteditable`) markdown editing; markdown source is edited.
- Dragging components from the palette (the `+ Add` menu adds by click).
- A second code-panel tab or a separate component-only code view; there is one
  full-QMD editor.
- Inline forms or wizards for KPIs, metrics, models, inputs, titles, or
  numeric placement fields.
- Multi-select, cross-tab live grid ghosts, changing a tab `id` from the UI,
  and keyboard nudging.
- Real-time co-editing, CRDTs or automatic merge of concurrent edits.
- Automatic version creation; only explicit Save creates versions.
- Touch-first fine editing on narrow screens.
- Interaction suggestions that invent new inputs or models without an explicit
  request.

## 14. Acceptance criteria

1. **Single source of truth**: editing the QMD panel and editing via the Canvas
   both update `Working Draft`, the other view and the rendered Canvas through
   the same commit path; there is no separate visual state to drift.
2. **Line jump**: clicking a plot/table in Edit Mode opens/highlights its ggsql
   block in the QMD panel; clicking a KPI highlights its `.kpi` block; clicking
   a gauge/funnel/pivot/image/button highlights its fenced div; clicking a
   sidebar input highlights `params.<name>` in frontmatter; clicking markdown
   highlights its markdown block and opens the inline editor.
3. **Markdown inline editing**: Save/Cmd+Enter updates QMD and Canvas; Cancel/Esc
   leaves them unchanged (confirming if dirty); clicking outside does nothing.
4. **QMD debounce and errors**: valid QMD edits apply after the debounce and
   Cmd+Enter applies immediately; unparseable text is not committed, the Canvas
   keeps the last valid render, and diagnostics are visible.
5. **Add Markdown**: choosing Markdown inserts a card and opens the inline
   editor with keyboard focus.
6. **Creation Intents**: choosing Plot, Table, KPI, Gauge, Funnel, Pivot,
   Image, Button or Input sets a visible intent chip, changes no QMD, and
   sends nothing; the first user message creates the required
   model/metric/input/selection and component in one turn, selects the
   component and replaces the intent with Component Focus.
7. **Models and KPIs**: creating a plot/table reuses or creates a model with
   `upsert_model` and references `{{models.<name>}}`, and the reply names the
   model; creating/editing a KPI goes through its metric definition with no
   bespoke form.
8. **Chat focus**: selecting a component/input shows the focus chip with the
   right target and context, updates QMD, and survives chat edits; clearing
   the chip returns the chat to dashboard-wide requests; a newly created
   intent component moves keyboard focus to chat.
9. **Modes**: Edit Mode intercepts clicks and shows handles; Interact Mode
   drives dashboard inputs, tabs and selections; Edit Mode is the default and
   the session remembers the chosen mode.
10. **Move/resize**: dragging handles updates `col`/`row`/`w`/`h` in the QMD
    with q2dash push-down; a failed commit rolls back; the edit Canvas keeps a
    desktop-width grid with horizontal scrolling on narrow screens.
11. **Clone and delete**: Clone duplicates the selected target with a unique
    id/name and keeps its full configuration (including new-component YAML
    bodies and companion selections) in one undo step; Delete confirms and is
    undoable; titles/config are edited via chat or QMD.
12. **Tabs**: adding, renaming (title only), reordering, deleting (with
    confirmation, never the last tab, implicit page materialized) and moving
    components across tabs (tab drop or **Move to tab…**) work and update the
    QMD accordingly; inputs are global sidebar parameters.
13. **Suggestions**: after a structural change, and on **Make suggestions → Interactions and filters**,
    at most three validated suggestions (including funnel/pivot/image selection
    wiring and valid button actions) appear as Apply/Dismiss cards; Apply is
    atomic and one undo step, Dismiss changes nothing, applying one rebuilds the
    remaining cards against the new revision so they stay applicable and keep
    the earlier change, and a card made stale by an unrelated edit cannot be
    applied.
14. **Draft persistence**: committed changes persist to `working_qmd` with a
    debounce and reload restores them; only Save creates a Saved Version;
    Publish/Export continue to save first.
15. **Pending local edits**: Save/Publish/Export/chat-send/dashboard-switch
    flush valid pending QMD edits; an unparseable QMD buffer or dirty inline
    markdown editor blocks the action with a notice; leaving invalid local
    changes asks before discarding.
16. **Undo/redo**: typing bursts coalesce into one step; each Canvas operation,
    applied suggestion and chat turn with QMD changes is one step; undo reverts
    only QMD and keeps chat messages; redo is cleared by a new edit;
    dashboard switch resets the stack; Save does not clear it.
17. **Conflicts**: an external commit with local pending QMD text keeps the
    local text, rejects its commit and shows Reload draft / Copy my text; with
    no local pending text the reload is silent; a commit with a stale Draft
    Revision is rejected without overwriting.
18. **Responsive**: on narrow screens chat becomes a drawer, the left rail a
    menu, the QMD panel stays collapsible and the canvas scrolls horizontally
    at desktop width.
19. **New conversation**: the chat header button is disabled for an empty
    conversation; after confirmation it clears messages, focus/intent and
    suggestion cards, keeps the Working Draft, pinned tables and undo history,
    and the initial assistant message is shown again.
20. **Ideas for the dashboard**: **Make suggestions → Ideas for the dashboard**
    appends a read-only assistant turn to the chat with 3–5 suggestions, changes
    no QMD/pinned tables and creates no undo step; mutating tools are neither
    offered nor executable in that turn.
21. **Image upload & asset picker**: Image Creation Intent and selected
    `.image` show Upload/Replace image and the uploaded asset list; uploads are
    validated server-side (format, content, 10 MB), stored under dashboard
    `assets/`, deduplicated by sha256, listed with filename and size, attached
    to the Image intent or applied via `update_item` as one undo step; cancelling
    an intent or a failed commit removes a newly uploaded unreferenced asset and
    previously committed assets stay.
22. **Edit vs Interact nested controls**: in Edit Mode clicking a funnel stage,
    pivot cell/header, image active area or action button selects the component
    and fires no selection/action; in Interact Mode those controls work as in
    q2dash.
23. **YAML schema highlighting**: QMD bodies of `.gauge`, `.funnel`, `.pivot`,
    `.image` and `.button` highlight known keys and enum values plus generic
    YAML tokens; frontmatter, Markdown and ggsql fences are unchanged;
    diagnostics remain in the diagnostics list.
24. **Table prefix**: workspace tables are `{prefix}dashboards`,
    `{prefix}chat_messages` and `{prefix}dashboard_assets`, where prefix comes
    only from optional `Q2DASH_TABLE_PREFIX` (default empty).
