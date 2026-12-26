# q2dash-chat

A Shiny-for-Python app for authoring [q2dash](https://github.com/zeehio/q2dash)
dashboards with a QMD-first **Canvas** editor and focused chat. It is built from
independent axes: you can run it locally or on Posit Connect, store app state in
a SQL database + folder or in Databricks, use Databricks or any OpenAI-compatible
LLM, and point each dashboard at a different SQL data source.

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

### Editor

- **Layout**: top bar with dashboard state and global actions, a slim left rail
  for dashboards, a central Canvas, a collapsible QMD source panel below it and
  the chat on the right. On narrow screens the chat and rail become drawers and
  the editable Canvas scrolls horizontally at desktop width.
- **QMD-first Canvas**: the Working Draft (`working_qmd`) is the single source
  of truth. The Canvas is a real q2dash render with an **Edit / Interact**
  toggle: Edit selects components and inputs, shows move/resize handles and the
  tab bar; Interact drives dashboard filters, tabs and selections.
- **Full-QMD source panel**: CodeMirror 6 with line numbers, Markdown/ggsql
  highlighting and schema-aware YAML highlighting inside `.gauge`, `.funnel`,
  `.pivot`, `.image` and `.button` bodies. Selecting a component scrolls and
  highlights its block; selecting an input highlights `params.<name>` in the
  frontmatter.
  Typing commits after a 500 ms debounce (Cmd/Ctrl+Enter applies immediately),
  invalid text keeps the last valid Canvas render and shows diagnostics, and
  external updates preserve cursor/scroll. Conflicts with local pending text
  show a Reload draft / Copy my text banner.
- **Direct manipulation**: drag/resize components on the 12-column grid
  (push-down placement, rollback on failure), drag a component onto another tab
  or use **Move to tab…**, clone/delete with confirmation, and add Markdown
  inline. Add Plot, Table, KPI, Gauge, Funnel, Pivot, Image, Button or Input
  starts a **Creation Intent** in chat so the assistant creates the
  model/metric/input and component together. Image intents and selected images
  support uploading images (stored in the dashboard's `assets/` folder and
  indexed in `dashboard_assets`) or choosing a previously uploaded asset, with
  an `https://` URL or existing relative path still allowed.
- **Tabs**: add, rename title (double-click or menu), reorder by drag or menu,
  delete with confirmation (never the last tab); the first tab added to an
  implicit page materializes the existing page.
- **Focused chat**: selecting a component or input shows a focus chip and sends
  the assistant its path/id, kind, title, QMD fragment and related
  model/metric/input/selection definitions. Ambiguous requests target that
  component; clearing the chip returns to dashboard-wide requests.
- **Initial suggestions**: for an empty conversation, the assistant's first
  message lists the source's available tables, matches tables/columns to the
  dashboard title/subtitle (showing related tables), and proposes starter
  topics from their likely measures, dimensions and dates. If the dashboard has
  no title or theme, it suggests generic dashboard topics from the available
  tables; clicking a suggestion fills the chat composer.
- **Make suggestions**: the composer button opens a menu with two paths:
  **Ideas for the dashboard** asks the assistant for open, read-only suggestions
  in chat (data/models/KPIs, charts, layout/text, interactions, validation) and
  never edits the draft; **Interactions and filters** produces up to three
  validated proposals (input filters and click/row-click cross-filters) as
  Apply/Dismiss cards. Apply is atomic and one undo step; after Apply the
  remaining cards are rebuilt against the new draft, and stale cards cannot be
  applied.
- **Progress feedback**: while a chat turn runs, an animated overlay cycles
  verbs while the assistant is thinking and shows the tool being executed (for
  example `profile_table` or `q2dash_apply_operation`) and the last completed
  tool while it decides the next step.
- **New conversation**: a visible button in the chat header clears the chat
  transcript, focus/intent and suggestion cards (with confirmation) while keeping
  the dashboard draft and undo history; the initial table/theme message then
  reappears.
- **Draft safety**: every committed change updates `working_qmd` with a
  ~1 s debounce without creating versions; Save is explicit. Unified per-session
  undo/redo covers QMD typing bursts, Canvas operations, chat turns and applied
  suggestions. Pending valid QMD edits flush before Save/Publish/Export/chat/
  dashboard switch; invalid QMD or unsaved inline markdown blocks those actions.

The complete behaviour specification is in
[`docs/editor.md`](docs/editor.md), with
[ADR 0008](docs/adr/0008-qmd-first-canvas-editor.md),
[ADR 0009](docs/adr/0009-focused-chat-and-interaction-suggestions.md) and
[ADR 0010](docs/adr/0010-first-class-components-chat-editor.md).

### Data, LLM and publishing

- Named dashboard data sources with explicit credentials: `env` (environment
  placeholders such as `${DB_PASSWORD}`) or `connect_databricks_viewer`
  (Databricks OAuth through Connect's Databricks Viewer integration). Sources
  use one canonical `ggsql_uri`, with `sqlalchemy_uri` only as an override.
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
- **Preview data** switch **Live (real data)** / **Sample (local)**: live uses
  q2dash's native session engine against the real source and dialect (no row
  cap); sample uses the standalone browser runtime with only referenced/pinned
  tables (capped at 1000 rows per table, SQLite in the browser).
  `Q2DASH_PREVIEW_MODE=auto|live|standalone` sets the initial choice (`auto`:
  live for Databricks viewer sources, sample otherwise).
- **Component exports** (q2dash 0.4.1): export menus appear on exportable
  components in Live Preview, Sample Preview and exported/published Shiny
  bundles. Plots export SVG/PDF/PNG; plots, tables, pivots, KPIs, gauges and
  funnels export CSV/XLSX in the current filtered state. Live preview exports
  run through the dashboard session (`dash_export`), Sample Preview uses the
  offline runtime (no PDF), and QMD frontmatter `export` can disable or
  restrict exports.
- Explicit **Save** creates an immutable QMD version in App Files; **Publish**
  (Connect only) deploys a Shiny bundle as the viewer; **Export bundle** writes
  a Shiny bundle to `Q2DASH_EXPORT_DIR` without publishing.
- Databricks LLM calls carry
  `Databricks-Ai-Gateway-Request-Tags: {"app": "<Q2DASH_APP_NAME>", "user": "<viewer>"}`;
  OpenAI-compatible calls (OpenRouter/OpenAI/Ollama/vLLM) never send that tag.
  No local token/cost ledger is kept.
- Credentials stay in environment variables/Connect integrations; they are
  never persisted in QMDs, app records, chat history or logs.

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

Local mode with SQLite app database, local files and the QMD-first editor:
selecting a plot focuses the chat, highlights its block in the QMD panel and
shows the edit toolbar on the Canvas.

![q2dash-chat editor with Canvas, QMD source panel and focused chat](docs/images/app-local-preview.png)

Clicking a markdown card opens the inline markdown editor while the QMD panel
highlights the same block:

![Inline markdown editor over the Canvas](docs/images/editor-markdown.png)

Validated interaction suggestions appear as Apply/Dismiss cards in the chat
sidebar:

![Interaction suggestions in the chat sidebar](docs/images/editor-suggestions.png)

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

- `q2dash_chat/` — Shiny app wiring (`app.py`), editor session and commit
  pipeline (`editor.py`), initial table/theme suggestions (`welcome.py`),
  interaction suggestions (`suggestions.py`), SQL/Databricks stores, source
  registry/catalog, LLM providers, publisher/exporter, tool runtime and chat
  loop.
- `q2dash_chat/assets/` — inlined editor CSS/JS (including the safe Markdown
  renderer for chat replies), Canvas iframe bridge and the
  CodeMirror 6 bundle (no CDN or Node build needed at runtime).
- `app.py` — entrypoint (`shiny run app.py` or Connect).
- `requirements.txt` / `requirements-local.txt` — full Connect dependencies
  versus minimal local dependencies (pinned `q2dash==0.4.1`).
- `manifest.databricks.json` / `manifest.no-databricks.json` — Connect
  manifest templates; copy one to `manifest.json` at deploy time.
- `docs/editor.md` — behaviour specification for the QMD-first Canvas editor and focused chat.
- `docs/setup.md` — configuration, deployment and manifests.
- `docs/architecture.md` — request flow, editor architecture, persistence and extension points.
- `docs/adr/` and [`GLOSSARY.md`](GLOSSARY.md) — design decisions and domain
  vocabulary.
- `examples/local-sqlite-openrouter/` — runnable local example with sample
  SQLite data and environment template.
- `docs/images/` — screenshots of the editor and exported dashboard.
- `tests/` — unit tests with in-memory/fake adapters (no network).

## Testing

```sh
python3 -m unittest discover -s tests -v
```

The test suite uses fake LLM/catalog/publisher adapters and temporary SQLite
databases, plus the real q2dash bridge for editor session tests; it does not
need Databricks, Connect or network access. The q2dash 0.4.1 wheel from
`requirements-local.txt` is required.
