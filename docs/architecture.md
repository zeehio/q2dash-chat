# Architecture

## Request flow

1. A Connect user opens the Shiny app. The app reads the viewer identity from
   `Q2DASH_USER_HEADER` (default `X-Forwarded-User`, fallback `REMOTE_USER`)
   and the viewer session token from `Posit-Connect-User-Session-Token`.
2. The viewer's Databricks OAuth token is obtained through the Connect
   Databricks Viewer integration (`posit-sdk` credential exchange). Missing
   integration/token/permissions raise an explicit error immediately; there
   is no service-account fallback.
3. The dashboards table (filtered by `owner` or `editors`) drives the sidebar.
   The selected dashboard's `chat_messages` and `working_qmd` are loaded.
4. A chat turn builds a system prompt containing the q2dash Skill, the cached
   catalog/schema directory, compact pinned-table schemas and dashboard
   metadata. The Databricks LLM gateway is called with tool definitions and
   request tags `{"app": ..., "user": ...}`.
5. Tool calls run with viewer-scoped credentials:
   - metadata: `list_catalogs`, `list_schemas`, `list_tables`,
     `load_table_context`, `describe_table`, `unpin_table`;
   - q2dash (through the `q2dash` PyPI wheel): inspect, `q2dash_apply_operation`,
     `q2dash_set_source`, live validation.
   `load_table_context` pins a compact schema on the dashboard; detailed
   descriptions/comments are fetched only when explicitly requested.
6. After the turn the working QMD and pinned tables are updated on the
   dashboard row and user/assistant/compact-tool-trace rows are batch-inserted
   into `chat_messages`. No autosave versions are created.
7. The preview pane calls `q2dash.export_dashboard` (the installed q2dash
   wheel) with the viewer's `${DATABRICKS_TOKEN}`, the tables pinned/referenced
   by the dashboard, and a 1000-row cap per table. The resulting self-contained
   HTML (embedded runtime + bounded extracts) is rendered in a
   `sandbox="allow-scripts"` iframe, so parameters, tabs and chart-click
   cross-filtering work client-side. Exports are cached per dashboard content
   hash + credential hash; the published Shiny app still queries live data.

## Persistence

Unity Catalog tables:

- `dashboards`: `id, name, slug, owner, editors, volume_path,
  current_version, working_qmd, pinned_tables, connect_content_guid,
  connect_content_url, publish_status, created_at, updated_at`.
- `chat_messages`: `id, dashboard_id, created_at, user, role, content,
  tool_name, tool_args, tool_result, request_id`.

Unity Catalog volume: immutable Save snapshots at
`/Volumes/<catalog>/<schema>/<volume>/q2dash/dashboards/<owner>/<slug>/versions/<version>/dashboard.qmd`.
The volume API supports upload/download/list/delete (no append), so chat
messages use a Delta table rather than files.

## Publishing

- `Publisher` interface: `LocalBundlePublisher` for development and
  `ConnectPublisher` for Connect.
- `ConnectPublisher` creates or updates one Shiny content item per dashboard
  using the viewer-scoped Connect client (`posit.connect.Client.with_user_session_token`,
  Connect API Visitor API Key integration). It builds a Connect-ready Shiny
  bundle with `q2dash.shiny_bundle_python` (the generated app imports the
  installed `q2dash` wheel and has no bundled `.so`) and deploys with
  `rsconnect-python`.
- After deploy it sets the app owner as Connect content `owner` and editors as
  Connect content `editor`; role assignment failure fails the publish. The
  content GUID/URL and status are stored on the dashboard row. Editors/owners
  can then share through the standard Connect UI.

## Extension points

- `WorkspaceStore` (`storage.py`): `MemoryStore`, `LocalStore`,
  `DatabricksStore`.
- `Publisher` (`publisher.py`): local and Connect.
- `LlmProvider` (`llm.py`): Databricks gateway and scripted test provider.
- `CatalogClient` (`databricks.py`): Databricks SDK and fakes.
- `DatabricksTokenProvider` / `ConnectClientProvider` (`auth.py`): viewer
  integrations and explicit development credentials for tests/local runs.
