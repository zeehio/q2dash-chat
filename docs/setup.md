# Setup and deployment

q2dash-chat is configured by independent axes. Pick one value for each axis;
there are no hidden defaults and no legacy-variable translation.

| Axis | Variable | Values | Notes |
| --- | --- | --- | --- |
| Auth mode | `Q2DASH_AUTH` | `connect`, `header`, `local` | How the current user is identified |
| Publisher | `Q2DASH_PUBLISHER` | `connect`, `none` | `connect` publishes to Posit Connect; `none` hides Publish and enables local bundle export |
| App backend | `Q2DASH_APP_BACKEND` | `sql`, `databricks` | Where dashboards, chat messages and versions are stored |
| LLM provider | `Q2DASH_LLM_PROVIDER` | `openai_compatible`, `databricks` | Where chat completions and tool calls go |
| Dashboard sources | `Q2DASH_DATA_SOURCES` | JSON map | Required; named SQL sources each dashboard can use |

`Q2DASH_PUBLISHER=connect`, `Q2DASH_APP_BACKEND=databricks`,
`Q2DASH_LLM_PROVIDER=databricks` and sources with
`auth=connect_databricks_viewer` require `Q2DASH_AUTH=connect`.

## 1. Local mode: SQLite app database + local folder + OpenRouter

The runnable example is in
[`examples/local-sqlite-openrouter/`](../examples/local-sqlite-openrouter/).

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-local.txt
# Copy and edit the example environment (absolute paths + your OpenRouter key)
cp examples/local-sqlite-openrouter/env.example /tmp/q2dash-chat.env
# edit /tmp/q2dash-chat.env, then:
set -a; . /tmp/q2dash-chat.env; set +a
shiny run app.py --host 127.0.0.1 --port 8000
```

Required variables for this configuration:

- `Q2DASH_AUTH=local`, `Q2DASH_PUBLISHER=none`, `Q2DASH_APP_BACKEND=sql`,
  `Q2DASH_LLM_PROVIDER=openai_compatible`.
- `Q2DASH_APP_DB_URL` — SQLAlchemy URL for the **app database**
  (`sqlite:////absolute/path/app.sqlite`, `postgresql+psycopg://...`,
  `mysql+pymysql://...`). Required; no default. The app creates missing
  `dashboards`, `chat_messages` and `dashboard_assets` tables on startup
  (`create_all`; no automatic migrations). Optional `Q2DASH_TABLE_PREFIX`
  (default empty, e.g. `q2dash_`) is prepended to all three table names.
- `Q2DASH_APP_FILES_DIR` — absolute folder for app-owned files. Required; no
  default. Versions live at
  `Q2DASH_APP_FILES_DIR/dashboards/<owner>/<slug>/versions/<version>/dashboard.qmd`.
- `Q2DASH_LLM_BASE_URL`, `Q2DASH_LLM_MODEL`, `Q2DASH_LLM_API_KEY` — for example
  OpenRouter: `https://openrouter.ai/api/v1`, a tool-capable model, and your
  OpenRouter API key. Optional `Q2DASH_LLM_HEADERS_JSON` adds headers (for
  example `{"HTTP-Referer":"https://myapp.example","X-Title":"q2dash-chat"}`).
- `Q2DASH_DATA_SOURCES` — named dashboard data sources (see section 4).
- Optional: `Q2DASH_USER` (default `local` when `Q2DASH_AUTH=local`),
  `Q2DASH_EXPORT_DIR` (enables “Export bundle”), `Q2DASH_EXPORT_REQUIREMENTS`
  (default `shiny\nq2dash==0.3.1\n`), `Q2DASH_PREVIEW_MODE`
  (`auto|live|standalone`, default `auto`), `Q2DASH_LLM_MAX_TOKENS`,
  `Q2DASH_MAX_TOOL_ROUNDS` (default `24`), `Q2DASH_HISTORY_LIMIT`,
  `Q2DASH_APP_NAME`, `Q2DASH_TABLE_PREFIX`.

## 2. Posit Connect without Databricks

Use this when Connect hosts the app and publishes dashboards, but app state,
dashboard data and LLM calls use non-Databricks services.

1. Copy the manifest template **before** deploying: `cp
   manifest.no-databricks.json manifest.json`. It requests only the Connect API
   integration (`auth_type: Visitor API Key`) needed by Publish. There is no
   default `manifest.json` in the repository on purpose.
2. On Connect, create a **Connect API** OAuth integration with
   `max_role: Publisher` so visitors with Publisher role can publish as
   themselves. Set `Q2DASH_CONNECT_INTEGRATION_GUID` if more than one matches.
3. Configure the app environment:
   `Q2DASH_AUTH=connect`, `Q2DASH_PUBLISHER=connect`, `Q2DASH_APP_BACKEND=sql`,
   `Q2DASH_LLM_PROVIDER=openai_compatible` (or `databricks`), `Q2DASH_APP_DB_URL`,
   `Q2DASH_APP_FILES_DIR`, `Q2DASH_DATA_SOURCES`, LLM variables, and optional
   `Q2DASH_USER_HEADER` (default `X-Forwarded-User`), `CONNECT_SERVER`,
   `Q2DASH_APP_NAME`.
4. Install `requirements.txt` (includes `posit-sdk`, `rsconnect-python`,
   `databricks-sdk`, `sqlalchemy`, `sqlglot` and pinned `q2dash==0.3.1`) and
   deploy with a tool that respects `manifest.json`.

**Persistence warning:** Posit Connect content filesystems can be reset on
redeploy or process restart and are not shared across workers. SQLite and a
local folder work for local development/demos, but production Connect
deployments should use an external app database (PostgreSQL/MySQL via
`Q2DASH_APP_DB_URL`) and a persistent mounted folder for `Q2DASH_APP_FILES_DIR`
(and `Q2DASH_EXPORT_DIR` if used). q2dash-chat does not assume otherwise.

Publishing requires the viewer to have Connect Publisher role; viewers can
chat, edit and preview. Role assignment (`owner`/`editor`) is mirrored to
Connect content permissions and failure fails the publish explicitly.

## 3. Posit Connect with Databricks (viewer-scoped)

Use this for the full Databricks + Connect setup; all Databricks access uses
the viewer's OAuth tokens from Connect integrations.

1. Copy the Databricks manifest template: `cp manifest.databricks.json
   manifest.json`. It requests both `connect` (Visitor API Key) and `databricks`
   (Viewer) integrations. Set `Q2DASH_CONNECT_INTEGRATION_GUID` or
   `Q2DASH_DATABRICKS_INTEGRATION_GUID` if integrations are ambiguous.
2. Create the workspace objects explicitly — there are no default catalog,
   schema or volume names:

```sh
export Q2DASH_CATALOG=my_catalog
export Q2DASH_SCHEMA=my_schema
export Q2DASH_VOLUME=my_volume
python -m q2dash_chat.setup_sql > setup.sql
```

Run `setup.sql` once in Databricks (SQL warehouse or `databricks sql`). It
creates the schema, volume, and `dashboards` / `chat_messages` /
`dashboard_assets` tables (optional `Q2DASH_TABLE_PREFIX`, default empty,
prepended to all three names). Grant the app user `USE CATALOG`, `USE SCHEMA`,
`SELECT`/`MODIFY` on all three tables and `READ VOLUME`/`WRITE VOLUME` on the
volume.
The app also runs `CREATE TABLE IF NOT EXISTS` and requires the volume root
`/Volumes/<catalog>/<schema>/<volume>/q2dash` to exist.

3. Configure the app environment:

- `Q2DASH_AUTH=connect`, `Q2DASH_PUBLISHER=connect`,
  `Q2DASH_APP_BACKEND=databricks`, `Q2DASH_LLM_PROVIDER=databricks`.
- `Q2DASH_CATALOG`, `Q2DASH_SCHEMA`, `Q2DASH_VOLUME`,
  `Q2DASH_DATABRICKS_WAREHOUSE_ID` (or `DATABRICKS_WAREHOUSE_ID`),
  `DATABRICKS_HOST`, `DATABRICKS_LLM_ENDPOINT`.
- `Q2DASH_DATA_SOURCES` with a source whose `auth` is
  `connect_databricks_viewer`, for example:

```json
{
  "warehouse": {
    "ggsql_uri": "databricks://token:${DATABRICKS_TOKEN}@host/sql/1.0/warehouses/<id>?catalog=main&schema=retail",
    "auth": "connect_databricks_viewer"
  }
}
```

The viewer's Connect Databricks OAuth token is injected in memory as
`${DATABRICKS_TOKEN}` for q2dash validation/preview and used by the SDK catalog
adapter. No service-account or static-token fallback exists.

**Preview data modes and editor modes:** the single Canvas has a **Preview
data** switch (Live / Sample) and an **Edit / Interact** toggle; the full editor
behaviour is specified in [`docs/editor.md`](editor.md).

- **Live (real data)** keeps a q2dash native session (`dash_create` /
  `dash_render` / `dash_event`) with the dashboard source and viewer
  credentials. Parameters, tabs and chart/table clicks run the dashboard's SQL
  against the real database/dialect (Databricks included) with no 1000-row cap;
  each interaction hits the source, so latency/cost depend on the warehouse.
- **Sample (local)** exports the dashboard with q2dash's standalone browser
  runtime: only referenced/pinned tables, up to 1000 rows per table, SQL in
  SQLite inside the iframe. Good for fast layout/design iteration and offline
  demos; dialect-specific functions may not preview.
- **Edit Mode** (default) intercepts Canvas clicks to select components or
  inputs and shows move/resize handles, the tab bar and the `+ Add` menu.
- **Interact Mode** turns editing overlays off so inputs, tabs and chart/table
  selections drive the dashboard as in the published app.

`Q2DASH_PREVIEW_MODE` sets the initial Preview Data Mode (`auto` = live when any
configured source is `connect_databricks_viewer`, otherwise sample); the switch
overrides it while editing. If live fails, switch to Sample or fix credentials.
In live mode, missing a referenced table is handled by q2dash's normal SQL
errors; pin/describe tables first when needed.

## 4. Dashboard data sources (`Q2DASH_DATA_SOURCES`)

`Q2DASH_DATA_SOURCES` is a required JSON object mapping source names to
`{ "ggsql_uri": "<ggsql URI>", "auth": "env" | "connect_databricks_viewer",
"sqlalchemy_uri": "<optional SQLAlchemy URL override>" }`. Entries with
unknown keys (including the old `reader` or `sqlalchemy_url` names) are rejected
at startup.

- `ggsql_uri` is required and is the single canonical connection URI for the
  source; it is written into new dashboards' QMD `sources` block and used by
  q2dash/ggsql for validation and preview. Use `${VAR}` placeholders for
  secrets or paths; they are expanded from the process environment only when
  needed and passed in memory to the q2dash bridge and SQLAlchemy. Secrets are
  never written to QMDs, app records, chat or logs.
- `auth: "env"` uses environment credentials and SQLAlchemy Inspector for
  metadata. For SQLite, PostgreSQL and MySQL/MariaDB, the SQLAlchemy URL is
  derived automatically from `ggsql_uri` (no second URI, no repeated
  credentials): ggsql-only query parameters (`cache`, `cache_ttl`,
  `cache_max_bytes`, `cache_disabled`, `reader`, `dialect`, `stmt.*`) are
  stripped, `postgres://` becomes `postgresql://`, and the SQLite path is
  mapped with SQLAlchemy's absolute/relative rules. Examples:

```sh
export Q2DASH_DATA_SOURCES='{"local":{"ggsql_uri":"sqlite:///${Q2DASH_EXAMPLE_DB}","auth":"env"}}'
export Q2DASH_DATA_SOURCES='{"warehouse":{"ggsql_uri":"postgres://analyst:${PGPASSWORD}@db.example.com:5432/retail?sslmode=require","auth":"env"}}'
export Q2DASH_DATA_SOURCES='{"warehouse":{"ggsql_uri":"mysql://analyst:${MYSQL_PASSWORD}@db.example.com:3306/retail","auth":"env"}}'
```

  Install the SQLAlchemy driver for your database. For other schemes (for
  example Snowflake, DuckDB, BigQuery or `odbc://` / cache-prefixed
  `duckdb+postgres://` URIs), or when you need a specific DBAPI driver such as
  `postgresql+psycopg://` or `mysql+pymysql://`, set `sqlalchemy_uri` as an
  explicit override. The configuration fails at startup if no URL can be
  derived and no override is given. Reuse the same `${VAR}` placeholders in the
  override; never copy literal secrets into it.

```json
{
  "warehouse": {
    "ggsql_uri": "snowflake://analyst:${SNOWFLAKE_PASSWORD}@account/retail",
    "auth": "env",
    "sqlalchemy_uri": "snowflake://analyst:${SNOWFLAKE_PASSWORD}@account/retail"
  }
}
```

- `auth: "connect_databricks_viewer"` requires `Q2DASH_AUTH=connect`; it uses
  the viewer-scoped Databricks token and the existing SDK catalog adapter, so
  it must not set `sqlalchemy_uri`.
- Every dashboard stores its selected source name (`data_source` column). The
  creation form shows a source selector only when more than one source is
  configured; with one source the selector is hidden. Changing a source later
  is outside the UI in this version. A missing source at use time is an
  explicit error, never a fallback.

`profile_table(full_name, columns?, top_n?)` returns bounded read-only column
profiles for a table: `row_count`, per-column `distinct_count`, `null_count`,
`cardinality` (`all_null`, `constant`, `boolean`, `low_cardinality`,
`high_cardinality`), values (all values with counts up to 30 distinct; top-N
otherwise, max 50), `min_value_length`/`max_value_length` for string-like
columns, and `numeric_summary` min/max/mean for numeric columns. It only runs
validated aggregate/group-by queries (no raw SQL tool) and results are cached
per session/dashboard/source/table/columns/top_n. Databricks viewer sources
need `Q2DASH_DATABRICKS_WAREHOUSE_ID` for profiling.

Catalog tools keep the same contract: SQLite reports catalog/schema `main` and
`describe_table` accepts `main.<table>` or `main.main.<table>` (SQL should
reference tables as bare names or `main.<table>`); other databases use the
real SQLAlchemy Inspector names. SQLite is first-class and tested; PostgreSQL
and MySQL are supported through SQLAlchemy drivers (tested where possible);
other SQLAlchemy dialects are best-effort.

## 5. LLM providers

**`Q2DASH_LLM_PROVIDER=openai_compatible`** requires
`Q2DASH_LLM_BASE_URL`, `Q2DASH_LLM_MODEL`, `Q2DASH_LLM_API_KEY` and optional
`Q2DASH_LLM_HEADERS_JSON` (JSON object of header names to strings). The request
goes to `<base>/chat/completions` (or `base` if it already ends with
`/chat/completions`) with bearer auth, `model`, `max_tokens`, and tools when
present. It works with OpenRouter, OpenAI, Ollama, vLLM, etc. No Connect OAuth
integration is needed for the LLM; on Connect the API key comes from the app
environment. No Databricks AI Gateway tag is sent by this provider.

**`Q2DASH_LLM_PROVIDER=databricks`** requires `Q2DASH_AUTH=connect`,
`DATABRICKS_HOST` and `DATABRICKS_LLM_ENDPOINT`, and sends the viewer token.
Requests include
`Databricks-Ai-Gateway-Request-Tags: {"app": "<Q2DASH_APP_NAME>", "user": "<username>"}`.
The app keeps no local usage/cost ledger; use Databricks AI Gateway logs.

## 6. Auth modes and identity

- `Q2DASH_AUTH=connect`: uses the Connect user headers (`Q2DASH_USER_HEADER`,
  default `X-Forwarded-User`, with `REMOTE_USER` fallback) and Connect session
  tokens for Databricks OAuth / publishing.
- `Q2DASH_AUTH=header`: trusts `Q2DASH_USER_HEADER` (required, no default);
  run only behind an authenticating proxy that sets it.
- `Q2DASH_AUTH=local`: single-user local mode using `Q2DASH_USER` (optional,
  default `local`); no login.

## 7. Save, Publish, Export bundle and the Working Draft

The editor is QMD-first: the **Working Draft** (`working_qmd`) is the single
editable state behind the Canvas, the full-QMD source panel and chat. See
[`docs/editor.md`](editor.md) for the complete behaviour specification.

- Every committed change (QMD panel, Canvas operation, inline markdown, clone,
  delete, move, tabs, chat tool call, applied suggestion or undo/redo) updates
  `working_qmd` in the App Backend with a debounce of about 1 second. It does
  **not** create a version; reloading recovers the latest committed Working
  Draft.
- **Save** writes an immutable Saved Version to App Files and updates
  `current_version`. Save is explicit.
- **Publish** exists only when `Q2DASH_PUBLISHER=connect`. It saves first,
  builds a Shiny bundle importing the installed `q2dash` wheel, deploys via the
  viewer's Connect API Visitor API Key integration and mirrors owner/editors to
  Connect roles.
- With `Q2DASH_PUBLISHER=none`, Publish is hidden and **Export bundle** saves
  first and writes a Shiny bundle to
  `Q2DASH_EXPORT_DIR/<slug>-<version>/`. The button is disabled with an
  explanation when `Q2DASH_EXPORT_DIR` is unset. Exporting does not publish or
  touch Connect; another process can deploy the bundle. Bundle requirements
  default to `shiny\nq2dash==0.3.1\n` and can be overridden with
  `Q2DASH_EXPORT_REQUIREMENTS`.
- Before Save, Publish, Export bundle, sending a chat message or switching
  dashboards, valid pending QMD edits are flushed first. An unparseable local
  QMD buffer or an inline markdown editor with unsaved changes blocks the action
  with a notice; the app never saves or sends a QMD different from the one on
  screen. Leaving a dashboard with invalid local changes asks before discarding
  them.
- Undo/redo is unified across the QMD panel, Canvas, chat operations and
  applied suggestions (per session, bounded); Save does not clear it.
- The editor UI ships inside the package (`q2dash_chat/assets/`): `app.py`
  inlines `editor.css`, `editor.js`, `canvas_bridge.js` and the CodeMirror 6
  bundle into the page, so there is no CDN or Node build step at runtime (and
  works offline/behind a firewall). The CodeMirror bundle is built from
  `q2dash_chat/assets/codemirror_src/` (`npm ci && npm run build`); it highlights
  Markdown, SQL in ggsql fences and schema-aware YAML inside the gauge, funnel,
  pivot, image and button fenced divs. `pyproject.toml` includes `assets/*` as
  package data. The extracted Canvas iframe document also embeds
  `canvas_bridge.js` for Edit Mode selection and drag/resize handles.

## 8. Packages, manifests and deployment tools

- Local install: `pip install -r requirements-local.txt` (core only:
  `shiny`, `q2dash==0.3.1`, `sqlalchemy`, `sqlglot`).
- Connect install: `pip install -r requirements.txt` (adds `posit-sdk`,
  `databricks-sdk`, `rsconnect-python`).
- `pyproject.toml` exposes extras `databricks`, `connect` and `all`.
- `manifest.databricks.json` and `manifest.no-databricks.json` are templates;
  copy the applicable one to `manifest.json` before deploying. The repository
  intentionally has no default `manifest.json`. If Connect matches integration
  requests by name/guid, add `name`/`guid` entries to your copied `manifest.json`.

## 9. Legacy variables removed

`Q2DASH_LOCAL_ROOT`, `Q2DASH_DEV_DATABRICKS_TOKEN`,
`Q2DASH_DEV_CONNECT_API_KEY`, `Q2DASH_DEV_USER` and
`Q2DASH_DATABRICKS_SOURCE_URI` are no longer read. They are replaced by the
explicit axes, `Q2DASH_APP_DB_URL` + `Q2DASH_APP_FILES_DIR` and
`Q2DASH_DATA_SOURCES`.
