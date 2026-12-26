# Architecture

q2dash-chat is built from five independent configuration axes (see
[ADR 0001](adr/0001-configuration-axes.md)): **auth mode**, **publisher**,
**app backend**, **LLM provider** and **named dashboard data sources**. The
domain vocabulary is in [`GLOSSARY.md`](../GLOSSARY.md).

Editor behaviour — the QMD-first Canvas, the full-QMD source panel, focused
chat, interaction suggestions, tabs, undo and conflict handling — is specified
in [`docs/editor.md`](editor.md), [ADR 0008](adr/0008-qmd-first-canvas-editor.md),
[ADR 0009](adr/0009-focused-chat-and-interaction-suggestions.md) and
[ADR 0010](adr/0010-first-class-components-chat-editor.md). The
editor sections below describe the implemented architecture.

## Configuration axes

- `Q2DASH_AUTH=connect|header|local`: `connect` uses Connect user headers and
  viewer session tokens; `header` trusts an explicit `Q2DASH_USER_HEADER`;
  `local` uses a configured single user (`Q2DASH_USER`, default `local`).
- `Q2DASH_PUBLISHER=connect|none`: Connect publishing or local bundle export.
- `Q2DASH_APP_BACKEND=sql|databricks`: SQLAlchemy **App Database** + local
  **App Files** folder, or Unity Catalog tables + volume.
- `Q2DASH_LLM_PROVIDER=openai_compatible|databricks`: generic OpenAI-compatible
  endpoint or Databricks Model Serving gateway.
- `Q2DASH_DATA_SOURCES`: named **Sources** each dashboard selects from.

Selectors are explicit; there is no legacy translation layer. Databricks
viewer sources, the Databricks app backend and the Databricks LLM provider
require `Q2DASH_AUTH=connect`.

## Request flow

1. `app.py` builds the Shiny app (`q2dash_chat.app.create_app`). On each
   session, `default_service_factory` constructs the configured store, catalog
   factory, LLM provider and publisher.
2. The viewer identity is resolved by `identity.resolve_user` per the auth mode.
3. The left rail lists dashboards; the selected dashboard's chat messages and
   `working_qmd` are loaded from the configured **App Backend**, and the Draft
   Revision is derived from `working_qmd` (a content hash). The centre
   workspace hosts the Canvas and the QMD source panel; chat is in the right
   sidebar.
4. A chat turn resolves the dashboard's named **Source** and in-memory
   credentials (`sources.source_credentials`):
   - `auth=env`: `${VAR}` placeholders in `ggsql_uri` (and any explicit
     `sqlalchemy_uri` override) are expanded from the environment; catalog
     metadata comes from SQLAlchemy Inspector
     (`sqlcatalog.SqlAlchemyCatalogClient`). The SQLAlchemy URL is derived
     from `ggsql_uri` for SQLite/PostgreSQL/MySQL, so one URI is the canonical
     source of truth; an override is only needed for other schemes or drivers.
   - `auth=connect_databricks_viewer`: the viewer's Connect Databricks OAuth
     token is injected as `DATABRICKS_TOKEN`; catalog metadata comes from the
     existing `SdkCatalogClient`.
5. The system prompt contains the q2dash Skill, the source name and SQL dialect
   (resolved with sqlglot), the catalog/schema directory, compact pinned-table
   schemas and dashboard metadata. `Q2DASH_LLM_PROVIDER` selects either
   `OpenAiCompatibleLlmProvider` or `DatabricksLlmGateway`.
6. Tool calls run with the source credentials:
   - metadata: `list_catalogs`, `list_schemas`, `list_tables`,
     `load_table_context`, `describe_table`, `unpin_table`, `profile_table`
     (bounded aggregate profiling of columns: distinct/null counts, values,
     label lengths and numeric summaries; cached on the service);
   - q2dash (installed `q2dash==0.4.1` wheel): inspect,
     `q2dash_apply_operation`, `q2dash_set_source`, live validation.
   `load_table_context` pins a compact schema on the dashboard; detailed
   descriptions/comments are fetched only when requested.
7. Every change from the QMD panel, a Canvas operation, a chat tool call, a
   suggestion application or undo/redo goes through one server-side commit
   pipeline (section below): revision check, q2dash operation or text
   validation, Working Draft update, undo step, debounced Working Draft
   persistence and render-cache invalidation. After a chat turn, the pinned
   tables are updated and user/assistant/compact-tool-trace rows are
   batch-inserted into `chat_messages`. No autosave versions are created.
8. The single Canvas renders the Working Draft in the selected Preview Data
   Mode and Edit/Interact mode: Live keeps a native q2dash session (source
   credentials in memory) and forwards interactions as `dash_event` calls;
   Sample calls `q2dash.export_dashboard` with only the referenced/pinned
   tables and a 1000-row cap. Renders are cached per dashboard content hash,
   pinned tables (for Sample, since they are embedded), session token and
   Preview Data Mode.

## Editor architecture

The editor is **QMD-first**: `working_qmd` is the only editable state and the
Canvas, the QMD source panel and chat are views over it. Visual edits use
q2dash studio operations (`qmd_apply_operation`); QMD panel and inline markdown
edits propose text; both travel through the same commit pipeline. The server
session is implemented by `EditorSession` in `q2dash_chat/editor.py`, wired to
Shiny custom messages in `app.py`; the browser client lives in
`q2dash_chat/assets/editor.js` and `canvas_bridge.js`.

- **Commit pipeline and revisions**: each dashboard session has one serialized
  mutation queue and a Draft Revision (currently the first 24 hex characters of
  the `working_qmd` SHA-256). A proposal carries the base revision; a stale
  proposal is rejected without overwriting and the session reloads the store
  state. Accepted proposals are validated with q2dash (`qmd_inspect` /
  operations), committed, recorded in undo (50-step limit), persisted to
  `working_qmd` with a 1 s debounce and re-rendered. Unparseable text is not
  committed; the Canvas keeps the last successful render with diagnostics.
  Chat tool calls, suggestion applications, clone, delete, move and tab
  operations all use this same queue.
- **Canvas**: one iframe renders the real dashboard in Live or Sample Preview.
  An **Edit Mode** intercepts clicks to select a Component or Input, shows
  drag/resize handles and a tab bar; **Interact Mode** turns those overlays off
  so inputs, tabs and selections drive the dashboard. Grid items carry
  `data-dash-path` and sidebar inputs carry `data-param`; selection is resolved
  against `qmd_inspect` source spans. The QMD panel shows the selected block
  (plot/table query, KPI `.kpi` block, input `params.<name>`, markdown) with
  line numbers.
- **Add flow**: Markdown inserts a card and opens the inline source editor;
  Plot, Table, KPI, Gauge, Funnel, Pivot, Image, Button and Input start a
  **Creation Intent** in chat with no placeholder QMD. The assistant creates
  the needed model/metric/input and component in one turn using q2dash studio
  operations. Image Creation Intents and selected `.image` components expose an
  upload control (native Shiny file upload) and an asset picker of uploaded
  images; Replace image updates `src` via `update_item` as one undo step, and an
  uploaded asset that is never referenced is removed if its intent is cancelled
  or its commit fails.
- **Initial suggestions**: when a dashboard has no chat messages,
  `EditorSession._welcome_payload` calls `build_welcome` in
  `q2dash_chat/welcome.py` with the dashboard's catalog service. It lists
  available tables, matches table/column/description names against the
  dashboard title/subtitle tokens to find related tables, and generates
  starter topics from likely numeric measures, categorical dimensions and date
  columns; generic titles or missing titles fall back to topics from the first
  available tables. The payload is cached per dashboard/title/subtitle and
  rendered as the initial assistant card (suggestion buttons fill the chat
  composer).
- **Progress feedback**: `ChatService.run_turn(..., progress=...)` emits
  `thinking`/`tool` events (including `after_tool` for the next thinking phase).
  `app.py` runs editor actions in a worker thread, pumps those events to the
  browser as `q2dash-editor-progress` custom messages, and the client updates
  the animated busy overlay with cycling verbs and tool names.
- **Make suggestions / new conversation**: the composer menu splits open
  dashboard ideas from validated interaction cards. *Ideas for the dashboard*
  runs a read-only chat turn (`suggest_ideas`): `ChatService.run_turn` receives
  `instruction_prompt`/`read_only=True`, omits mutating tools from
  `tool_schemas(read_only=True)` and rejects them in `ToolRuntime`, so only the
  reply is added to the transcript with no QMD/undo change. *Interactions and
  filters* runs the deterministic suggestion pass below. The chat header's
  **New conversation** action clears messages, focus/intent and suggestion
  cards via `clear_chat` while keeping the Working Draft, pinned tables and
  undo history; the welcome payload then renders again.
- **Focused chat**: selecting a component or input sets a visible Component
  Focus chip and adds its identity, source fragment and linked model, metric,
  input, dimension and selection definitions to the LLM context. The prompt is
  passed as `focus_prompt` to `ChatService.run_turn` and appended to the system
  prompt under `## Focused editing context`; Creation Intents add the
  instructions for creating the requested component and its definitions.
  Without a chip the chat works on the whole dashboard.
- **Interaction suggestions**: structural commits and an explicit action
  trigger `suggest_interactions` in `q2dash_chat/suggestions.py` (at most three
  suggestions). It deterministically proposes simple input-to-model filters
  (wrapping the model SQL with a `{{params.<name>}}` predicate) and
  click/row-click cross-filter selections between plots/tables sharing a
  dimension; each candidate is validated on a throwaway copy through
  `qmd_apply_operation` and `qmd_inspect`. Suggestions are shown as
  Apply/Dismiss cards and only mutate the draft when applied atomically as one
  undo step; after an Apply the remaining cards are regenerated against the
  new revision (preserving the applied change), while cards made stale by an
  unrelated edit carry an old revision and cannot be applied.
- **Undo/redo**: one per-session snapshot stack covers all surfaces; QMD
  typing bursts group into one step, each Canvas/tab/clone/delete/suggestion
  operation is one step, and a chat turn with QMD changes is one step. Undo
  reverts only the Working Draft and keeps chat messages.
- **Tabs**: the Canvas tab bar supports add, rename title, reorder and delete
  (never the last tab, confirmation when non-empty) and moving components
  across tabs via tab drop or the selection bar; inputs are global sidebar
  parameters and are not moved between tabs.

The full interaction rules, shortcuts, conflict behaviour and acceptance
criteria live in [`docs/editor.md`](editor.md).

## Persistence

**App Database + App Files (`Q2DASH_APP_BACKEND=sql`)**

- SQLAlchemy tables `dashboards`, `chat_messages` and `dashboard_assets`
  (optional `Q2DASH_TABLE_PREFIX`, default empty, prepended to all three table
  names), created on startup with `create_all`; no automatic migrations.
- `dashboards` columns: `id, name, slug, owner, editors, files_path,
  current_version, working_qmd, pinned_tables, data_source,
  connect_content_guid, connect_content_url, publish_status, created_at,
  updated_at` (`editors`/`pinned_tables` stored as JSON text for portability).
- `chat_messages`: `id, dashboard_id, created_at, user, role, content,
  tool_name, tool_args, tool_result, request_id`.
- `dashboard_assets`: `id, dashboard_id, relative_path, original_name,
  content_type, size_bytes, sha256, created_by, created_at`; file bytes live
  under the dashboard’s `files_path/assets/` (volume-backed). Uploaded images
  are validated server-side (png/jpg/jpeg/gif/webp/svg, max 10 MB), deduplicated
  per dashboard by `sha256`, staged into a local per-dashboard work directory
  used as q2dash `base_dir`, and listed in the Image Creation Intent / Replace
  image UI.
- Immutable QMD versions:
  `Q2DASH_APP_FILES_DIR/dashboards/<owner>/<slug>/versions/<version>/dashboard.qmd`.
- `SqlAppStore` (`storage.py`) implements the same `WorkspaceStore` contract as
  the Databricks adapter. `LocalStore` is a JSON file test helper only.

**Databricks UC + volume (`Q2DASH_APP_BACKEND=databricks`)**

- The same logical tables in the configured catalog/schema; explicit
  `Q2DASH_CATALOG`, `Q2DASH_SCHEMA`, `Q2DASH_VOLUME` and warehouse id are
  required. `setup_sql` renders the DDL. `files_path` points into the volume.
- All access uses viewer-scoped Databricks tokens from Connect OAuth.

The app database/files are independent of every dashboard's data source.

## Dashboard data sources

`Q2DASH_DATA_SOURCES` is a JSON map with no default. Each entry has
`ggsql_uri` (canonical ggsql URI written into the QMD), `auth` (`env` or
`connect_databricks_viewer`) and optional `sqlalchemy_uri` (override only;
SQLite/PostgreSQL/MySQL URLs are derived from `ggsql_uri`). Each dashboard
stores its source name in `data_source`; the creation UI shows a selector only
when more than one source exists, and a missing source is an explicit error.
See [ADR 0003](adr/0003-named-dashboard-sources.md) and
[ADR 0007](adr/0007-canonical-source-uri.md).

SQLite catalog metadata is normalized to catalog/schema `main`; `describe_table`
accepts `main.<table>` or `main.main.<table>`. Other SQL databases expose real
Inspector names. SQLite is first-class; PostgreSQL/MySQL are supported through
SQLAlchemy drivers; other dialects are best-effort. SQLAlchemy + sqlglot provide
dialect detection/normalization; q2dash/ggsql remains the SQL validation and
rendering engine.

## LLM providers

- `OpenAiCompatibleLlmProvider` (`llm.py`) posts to
  `<Q2DASH_LLM_BASE_URL>/chat/completions` (or the full URL if it already ends
  with `/chat/completions`) with `Q2DASH_LLM_MODEL`, bearer
  `Q2DASH_LLM_API_KEY` and optional `Q2DASH_LLM_HEADERS_JSON`.
- `DatabricksLlmGateway` keeps the viewer-scoped Model Serving flow and the
  `Databricks-Ai-Gateway-Request-Tags` header. No local cost ledger exists.
- See [ADR 0004](adr/0004-llm-providers.md).

## Publishing and preview

- `Q2DASH_PUBLISHER=connect`: `ConnectPublisher` creates/updates Connect content
  as the viewer through `posit-sdk` and deploys with `rsconnect-python`,
  mirroring owner/editors to Connect content roles.
- `Q2DASH_PUBLISHER=none`: Publish is hidden; `ChatService.export_bundle` saves
  and writes a Shiny bundle to `Q2DASH_EXPORT_DIR/<slug>-<version>/` using
  `q2dash.shiny_bundle_python` and `Q2DASH_EXPORT_REQUIREMENTS` (default
  `shiny\nq2dash==0.4.1\n`). Exporting is not publishing. See
  [ADR 0006](adr/0006-local-bundle-export.md). Bundles include q2dash 0.4.1's
  per-component export controls and native download handlers.
- Before Save, Publish, Export bundle, sending a chat message or switching
  dashboards, valid pending QMD text is flushed; an unparseable QMD buffer or a
  dirty inline markdown editor blocks the action with a notice, so the app
  never saves or sends a QMD different from the one on screen.
- The single Canvas has two **Preview Data Modes** selected by the **Preview
  data** switch (initial value from `Q2DASH_PREVIEW_MODE=auto|live|standalone`),
  independent of the Edit/Interact toggle:
  - **Live** keeps a native q2dash session per dashboard/source/credentials
    (`dash_create`/`dash_render`/`dash_event`/`dash_export` via
    `NativeQ2DashBridge`), renders the dashboard layout with server-side
    controls, and forwards iframe param/selection/clear events through Shiny to
    `dash_event`. Queries execute against the real source and dialect with no
    row cap; the session is recreated when the draft/source/token changes.
    Component exports (q2dash 0.4.1+) request SVG/PDF/CSV/XLSX through the same
    `live_preview_event` input (`type: "export"`) and return the file bytes as a
    custom message; PNG is rasterised in the browser from the clean plot SVG.
  - **Sample** uses `q2dash.export_dashboard` inside a sandboxed iframe
    (`allow-scripts allow-downloads`); embedded tables are referenced/pinned
    only (max 1000 rows/table), browser SQL executes in SQLite, and the offline
    runtime's component export menus (SVG/PNG/CSV/XLSX; no offline PDF) work
    without a server. It is fast and warehouse-free but may diverge on
    dialect-specific SQL or large tables.

## Extension points

- `EditorSession` (`editor.py`), `build_welcome` (`welcome.py`),
  `suggest_interactions` (`suggestions.py`) and the inlined browser assets in
  `q2dash_chat/assets/`: editor state/commit pipeline, initial table/theme
  suggestions, interaction suggestions and the code/QMD UI (CodeMirror bundle
  and Canvas iframe bridge).
- `WorkspaceStore` (`storage.py`): `SqlAppStore`, `DatabricksStore`; `MemoryStore`
  and `LocalStore` are test helpers.
- `CatalogClient` (`sqlcatalog.py` / `databricks.py`): SQLAlchemy Inspector and
  Databricks SDK adapters.
- `LlmProvider` (`llm.py`): OpenAI-compatible, Databricks gateway, scripted test
  provider.
- `Publisher` (`publisher.py`): Connect publisher, no-op publisher, local bundle
  publisher (test helper).
- `DatabricksTokenProvider` / `ConnectClientProvider` (`auth.py`): viewer
  integrations; test doubles live in tests.
