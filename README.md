# q2dash-chat

A Shiny-for-Python chat app for authoring [q2dash](https://github.com/zeehio/q2dash)
dashboards. It is built from independent axes: you can run it locally or on
Posit Connect, store app state in a SQL database + folder or in Databricks, use
Databricks or any OpenAI-compatible LLM, and point each dashboard at a
different SQL data source.

## How it fits together

| Axis | Options | Purpose |
| --- | --- | --- |
| Auth mode | `connect`, `header`, `local` | Who the current user is |
| Publisher | `connect`, `none` | Publish to Posit Connect, or only create/edit/export bundles |
| App backend | `sql`, `databricks` | Where app-owned state lives |
| LLM provider | `openai_compatible`, `databricks` | Where chat completions and tool calls go |
| Dashboard data sources | `Q2DASH_DATA_SOURCES` | Named SQL sources each dashboard can query |

The **app database/files** are always separate from each **dashboard data
source**. Publishing requires Posit Connect; without it the app hides Publish
and can export a Shiny bundle to a folder for another process to publish.

## Features

- Chat per dashboard with tool-call traces; dashboards are owned by the
  current user and can name editors.
- Named dashboard data sources with explicit credentials: `env` (environment
  placeholders such as `${DB_PASSWORD}`) or `connect_databricks_viewer`
  (Databricks OAuth through Connect's Databricks Viewer integration).
- SQLAlchemy Inspector + sqlglot catalog tools for generic SQL databases
  (`list_catalogs`, `list_schemas`, `list_tables`, `describe_table`,
  `load_table_context`, `unpin_table`, `profile_table`); SQLite is first-class
  and normalized to a `main` catalog/schema. Databricks keeps its SDK catalog
  adapter. `profile_table` gives the assistant bounded, read-only column
  profiles (distinct/null counts, low-cardinality/top values, label lengths
  and numeric min/max/mean) so it can choose plot types and label rotation
  without raw SQL access.
- The bundled q2dash authoring Skill is loaded into the system prompt, with
  q2dash inspection/validation/studio tools.
- Interactive preview with a per-edit switch **Live (real data)** / **Sample
  (local)**: live uses q2dash's native session engine against the real source
  and dialect (no row cap); sample uses the standalone browser runtime with
  only referenced/pinned tables (capped at 1000 rows per table, SQLite in the
  browser). `Q2DASH_PREVIEW_MODE=auto|live|standalone` sets the initial choice
  (`auto`: live for Databricks viewer sources, sample otherwise).
- Explicit **Save** creates an immutable QMD version in App Files; **Publish**
  (Connect only) deploys a Shiny bundle as the viewer; **Export bundle** writes
  a Shiny bundle to `Q2DASH_EXPORT_DIR` without publishing.
- Databricks LLM calls carry
  `Databricks-Ai-Gateway-Request-Tags: {"app": "<Q2DASH_APP_NAME>", "user": "<viewer>"}`;
  OpenAI-compatible calls (OpenRouter/OpenAI/Ollama/vLLM) never send that tag.
  No local token/cost ledger is kept.
- Credentials stay in environment variables/Connect integrations; they are
  never persisted in QMDs, app records, chat history or logs.

## Editor design (agreed, implementation in progress)

The editor moves to a right-hand chat sidebar around a central **Canvas** with
an **Edit / Interact** toggle, plus a collapsible source panel showing the
complete QMD with line numbers. The Working Draft stays the single source of
truth: Canvas edits, code edits, chat tool calls and applied suggestions all go
through one revision-checked commit pipeline with unified undo. The Canvas
supports inline markdown editing, drag/resize, clone/delete, full tab editing
and chat-scoped component editing; structural changes trigger validated
interaction suggestions. The full behaviour specification is in
[`docs/editor.md`](docs/editor.md), with
[ADR 0008](docs/adr/0008-qmd-first-canvas-editor.md) and
[ADR 0009](docs/adr/0009-focused-chat-and-interaction-suggestions.md).

## Quick start: local SQLite + folder + OpenRouter (no Connect, no Databricks)

Use the complete example in
[`examples/local-sqlite-openrouter/`](examples/local-sqlite-openrouter/):

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-local.txt

# Edit paths / OpenRouter key, then load the environment:
source examples/local-sqlite-openrouter/env.example

shiny run app.py --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000
```

The minimum local configuration is:

```sh
export Q2DASH_AUTH=local
export Q2DASH_PUBLISHER=none
export Q2DASH_APP_BACKEND=sql
export Q2DASH_APP_DB_URL="sqlite:////absolute/path/app.sqlite"
export Q2DASH_APP_FILES_DIR="/absolute/path/files"
export Q2DASH_LLM_PROVIDER=openai_compatible
export Q2DASH_LLM_BASE_URL="https://openrouter.ai/api/v1"
export Q2DASH_LLM_MODEL="openrouter/auto"   # or any tool-capable model on your endpoint
export Q2DASH_LLM_API_KEY="<your OpenRouter key>"
export Q2DASH_EXAMPLE_DB="/absolute/path/source.sqlite"
export Q2DASH_DATA_SOURCES='{"local":{"ggsql_uri":"sqlite:///${Q2DASH_EXAMPLE_DB}","auth":"env"}}'
export Q2DASH_EXPORT_DIR="/absolute/path/exports"
# optional: export Q2DASH_USER=local
```

See [docs/setup.md](docs/setup.md) for every variable, Connect deployments and
Databricks configuration.

## Screenshots

Local mode with SQLite app database, local files and an interactive q2dash preview:

![q2dash-chat local mode with chat and interactive preview](docs/images/app-local-preview.png)

Exported standalone dashboard (offline interactive HTML produced by q2dash):

![Palmer Penguins exported dashboard](docs/images/penguins-dashboard.png)

## Posit Connect deployments

The repository has **no default `manifest.json`**. Choose and copy the template
that matches your deployment before deploying:

```sh
# Connect without Databricks (SQLite/Postgres app DB + folder + any LLM)
cp manifest.no-databricks.json manifest.json

# Connect + Databricks (viewer OAuth for Databricks backend, LLM and sources)
cp manifest.databricks.json manifest.json
```

Deploy with `posit connect deploy manifest` / `rsconnect-python` or the
Connect UI. `manifest.no-databricks.json` requests only the Connect API Visitor
API Key integration needed by Publish; `manifest.databricks.json` also requests
the Databricks Viewer integration. See [docs/setup.md](docs/setup.md) for
Connect admin, persistence and role notes.

## Repository layout

- `q2dash_chat/` — Shiny app, SQL/Databricks stores, source registry/catalog,
  LLM providers, publisher/exporter, tool runtime and chat loop.
- `app.py` — entrypoint (`shiny run app.py` or Connect).
- `requirements.txt` / `requirements-local.txt` — full Connect dependencies
  versus minimal local dependencies (pinned `q2dash==0.2.0`).
- `manifest.databricks.json` / `manifest.no-databricks.json` — Connect
  manifest templates; copy one to `manifest.json` at deploy time.
- `docs/editor.md` — behaviour specification for the QMD-first Canvas editor and focused chat.
- `docs/setup.md` — configuration, deployment and manifests.
- `docs/architecture.md` — request flow, editor architecture, persistence and extension points.
- `docs/adr/` and [`GLOSSARY.md`](GLOSSARY.md) — design decisions and domain
  vocabulary.
- `examples/local-sqlite-openrouter/` — runnable local example with sample
  SQLite data and environment template.
- `docs/images/` — screenshots of the app and preview.
- `tests/` — unit tests with in-memory/fake adapters (no network).

## Testing

```sh
python3 -m unittest discover -s tests -v
```

The test suite uses fake LLM/catalog/publisher adapters and temporary SQLite
databases; it does not need Databricks, Connect or network access.
