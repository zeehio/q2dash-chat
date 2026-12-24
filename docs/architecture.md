# Architecture

q2dash-chat is built from five independent configuration axes (see
[ADR 0001](adr/0001-configuration-axes.md)): **auth mode**, **publisher**,
**app backend**, **LLM provider** and **named dashboard data sources**. The
domain vocabulary is in [`GLOSSARY.md`](../GLOSSARY.md).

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
3. The dashboards table/list drives the sidebar. The selected dashboard's
   chat messages and `working_qmd` are loaded from the configured
   **App Backend**.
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
   - q2dash (installed `q2dash==0.2.0` wheel): inspect,
     `q2dash_apply_operation`, `q2dash_set_source`, live validation.
   `load_table_context` pins a compact schema on the dashboard; detailed
   descriptions/comments are fetched only when requested.
7. After the turn the working QMD and pinned tables are updated on the
   dashboard and user/assistant/compact-tool-trace rows are batch-inserted into
   `chat_messages`. No autosave versions are created.
8. The preview pane renders in the selected mode: Live keeps a native q2dash
   session (source credentials in memory) and forwards interactions as
   `dash_event` calls; Sample calls `q2dash.export_dashboard` with only the
   referenced/pinned tables and a 1000-row cap. Previews are cached per
   dashboard content hash/session token/mode.

## Persistence

**App Database + App Files (`Q2DASH_APP_BACKEND=sql`)**

- SQLAlchemy tables `dashboards` and `chat_messages` (table names configurable
  with `Q2DASH_DASHBOARDS_TABLE` / `Q2DASH_CHAT_TABLE`), created on startup with
  `create_all`; no automatic migrations.
- `dashboards` columns: `id, name, slug, owner, editors, files_path,
  current_version, working_qmd, pinned_tables, data_source,
  connect_content_guid, connect_content_url, publish_status, created_at,
  updated_at` (`editors`/`pinned_tables` stored as JSON text for portability).
- `chat_messages`: `id, dashboard_id, created_at, user, role, content,
  tool_name, tool_args, tool_result, request_id`.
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
  `shiny\nq2dash==0.2.0\n`). Exporting is not publishing. See
  [ADR 0006](adr/0006-local-bundle-export.md).
- Preview has two modes selected by the **Preview data** switch (initial value
  from `Q2DASH_PREVIEW_MODE=auto|live|standalone`):
  - **Live** keeps a native q2dash session per dashboard/source/credentials
    (`dash_create`/`dash_render`/`dash_event` via `NativeQ2DashBridge`), renders
    the dashboard layout with server-side controls, and forwards iframe
    param/selection/clear events through Shiny to `dash_event`. Queries execute
    against the real source and dialect with no row cap; the session is
    recreated when the draft/source/token changes.
  - **Sample** uses `q2dash.export_dashboard` inside a sandboxed iframe;
    embedded tables are referenced/pinned only (max 1000 rows/table) and browser
    SQL executes in SQLite. It is fast and warehouse-free but may diverge on
    dialect-specific SQL or large tables.

## Extension points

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
