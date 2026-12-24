# Local example: SQLite + local folder + OpenRouter

This example exercises q2dash-chat without Databricks or Posit Connect:

- **App Database**: `Q2DASH_APP_DB_URL=sqlite:////.../app.sqlite`
  (dashboards, chat messages, version metadata)
- **App Files**: `Q2DASH_APP_FILES_DIR=...` (saved QMD versions and bundles)
- **Dashboard Source**: `source.sqlite` in this folder, declared as the named
  source `local` in `Q2DASH_DATA_SOURCES`
- **LLM**: an OpenAI-compatible endpoint (OpenRouter)

## Files

- `source.sqlite` — sample `sales` table (12 rows). Recreate with
  `python3 seed_source.py`.
- `dashboard.qmd` — an example dashboard for the sample data (the app can also
  generate one through chat).
- `env.example` — shell environment template; edit absolute paths and your
  OpenRouter key.

## Run

From the repository root:

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-local.txt

# Edit a copy with your absolute paths and OpenRouter key (never commit secrets)
cp examples/local-sqlite-openrouter/env.example /tmp/q2dash-chat.env
${EDITOR:-vi} /tmp/q2dash-chat.env

set -a; . /tmp/q2dash-chat.env; set +a
shiny run app.py --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>. Because there is only one source, the creation
form hides the source selector; new dashboards use `local`. Ask the assistant
to explore `sales` and build a dashboard, save it, and click **Export bundle**
to write a Shiny bundle to `Q2DASH_EXPORT_DIR`.

## Notes

- `Q2DASH_LLM_API_KEY` is read from the environment and never written to app
  state, QMDs or logs.
- The example's QMD uses `${Q2DASH_EXAMPLE_DB}` in its `ggsql_uri`; q2dash-chat
  expands it from the environment in memory when validating/previewing.
- `source.sqlite` and `app.sqlite` are different databases. The app database is
  not used as a dashboard data source.
- `shiny run` is a development server; use Connect or an authenticated proxy
  for shared deployments. See [../../docs/setup.md](../../docs/setup.md).
