# q2dash-chat

A Posit Connect Shiny-for-Python app for building and publishing
[q2dash](https://github.com/zeehio/q2dash) dashboards through a chat interface.
Databricks is the data source, LLM gateway, and durable workspace store.

## Features

- Chat per dashboard with tool-call progress; dashboards are listed per owner
  and editors (`owner`/`editors` in Unity Catalog), and only visible to those
  users.
- On-demand Unity Catalog metadata: a cached catalog/schema directory, compact
  schemas pinned per dashboard, and detailed table/column descriptions fetched
  only for tables requested by the user or assistant.
- The bundled q2dash authoring Skill is loaded into the LLM system prompt, and
  the same q2dash tool core (inspect, validate, render, QMD studio operations,
  Shiny bundle generation) is exposed to the model as tools.
- Databricks Model Serving LLM calls carry
  `Databricks-Ai-Gateway-Request-Tags: {"app": "<Q2DASH_APP_NAME>", "user": "<viewer>"}`
  for gateway billing and audit. No local token/cost ledger is kept.
- **Interactive preview** runs q2dash's standalone browser runtime inside the
  preview iframe: only tables referenced by the dashboard (pinned or fully
  qualified in SQL) are embedded, capped at 1000 rows per table, so filters,
  parameters, tabs and chart-click cross-filtering work in the preview without
  shipping full warehouse tables to the browser.
- Explicit **Save** writes an immutable QMD version under the dashboard's
  Databricks volume folder and updates `current_version`; **Publish** saves
  first, builds a Connect-ready Shiny bundle that imports the `q2dash` wheel,
  publishes as the viewer via the Connect API Visitor API Key integration, and
  mirrors app owner/editors to Connect content roles.
- Chat turns are batch-inserted into a Delta `chat_messages` table; the
  working draft (`working_qmd`) and `pinned_tables` live on the dashboards row.
  Conversation traces store compact tool summaries only; credentials are never
  written.

## Repository layout

- `q2dash_chat/` — Shiny app, storage/publisher/catalog/LLM/auth adapters,
  tool runtime and chat loop.
- `app.py` — Connect entrypoint (`App(ui, server)`).
- `manifest.json` — Shiny for Python manifest requesting the Connect API
  Visitor API Key integration and a Databricks Viewer integration.
- `requirements.txt` — Python dependencies installed by Connect.
- `q2dash_chat/setup_sql.py` — generates workspace DDL for the explicitly configured catalog/schema/volume (`python -m q2dash_chat.setup_sql`); no names are assumed.
- `docs/` — architecture, setup and local development.
- `tests/` — unit tests with in-memory/fake adapters (no network).

## Quick start (local tests)

```sh
python3 -m unittest discover -s tests -v
```

See [docs/setup.md](docs/setup.md) for Connect admin/publisher setup and
[docs/architecture.md](docs/architecture.md) for the design.
