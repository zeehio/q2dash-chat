# Setup and deployment

## 1. Posit Connect admin setup

1. Enable/license Connect integrations (Enhanced or Advanced tier).
2. Create a **Connect API** OAuth integration (`type: connect`) with
   `max_role: Publisher` so visitors with Publisher role can create/update
   content as themselves. The manifest requests this integration using
   `{"type": "connect", "auth_type": "Visitor API Key"}`. If multiple
   integrations match, set `Q2DASH_CONNECT_INTEGRATION_GUID` to the exact GUID.
3. Create a **Databricks** OAuth integration with `auth_type: Viewer`. The
   manifest requests `{"type": "databricks", "auth_type": "Viewer"}`; set
   `Q2DASH_DATABRICKS_INTEGRATION_GUID` if more than one matches.
4. Ensure users can log in to the Databricks integration on Connect. App users
   need Connect Publisher role to publish and Databricks permissions to the
   workspace volume/tables, LLM serving endpoint and data tables they use.

The app uses only these viewer-scoped integrations for production; it refuses
to fall back to service-account or static Databricks credentials.

## 2. Databricks workspace objects

The app has **no default catalog, schema or volume names**. Set
`Q2DASH_CATALOG`, `Q2DASH_SCHEMA` and `Q2DASH_VOLUME` explicitly first, then
generate the DDL for those names and run it once in Databricks (for example
with a SQL warehouse or `databricks sql`):

```sh
export Q2DASH_CATALOG=my_catalog
export Q2DASH_SCHEMA=my_schema
export Q2DASH_VOLUME=my_volume
python -m q2dash_chat.setup_sql > setup.sql
```

`Q2DASH_DASHBOARDS_TABLE` and `Q2DASH_CHAT_TABLE` optionally override the
two table names inside that schema (defaults `dashboards`, `chat_messages`).
The generated script creates the schema, volume and both tables with the
configured names. Grant the app user group:

- `USE CATALOG`, `USE SCHEMA` on the workspace schema;
- `SELECT`, `MODIFY` on the dashboards and chat messages tables;
- `READ VOLUME`, `WRITE VOLUME` on the volume.

The app also runs `CREATE TABLE IF NOT EXISTS` for the two tables and requires
the configured volume root to exist (`/Volumes/<catalog>/<schema>/<volume>/q2dash`).

## 3. App environment variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `Q2DASH_CATALOG`, `Q2DASH_SCHEMA`, `Q2DASH_VOLUME` | yes (required, no defaults) | Workspace storage location |
| `Q2DASH_DASHBOARDS_TABLE`, `Q2DASH_CHAT_TABLE` | optional | Table names (defaults `dashboards`, `chat_messages`) |
| `DATABRICKS_HOST` | yes | Workspace URL |
| `Q2DASH_DATABRICKS_WAREHOUSE_ID` (or `DATABRICKS_WAREHOUSE_ID`) | yes | SQL warehouse for workspace table statements |
| `DATABRICKS_LLM_ENDPOINT` | yes | Serving endpoint name (or full `https://...` URL) used for chat completions |
| `Q2DASH_APP_NAME` | optional | Sent in the AI Gateway request tags (default `q2dash-chat`) |
| `Q2DASH_DATABRICKS_SOURCE_URI` | optional | Source URI template written into new dashboards (uses `${DATABRICKS_TOKEN}`); defaults to host/http path if `Q2DASH_DATABRICKS_HTTP_PATH` is set, otherwise `sqlite://:memory:` |
| `Q2DASH_USER_HEADER` | optional | Header carrying the Connect username (default `X-Forwarded-User`, fallback `REMOTE_USER`) |
| `Q2DASH_CONNECT_INTEGRATION_GUID`, `Q2DASH_DATABRICKS_INTEGRATION_GUID` | optional | Disambiguate integrations when multiple are associated |
| `Q2DASH_LLM_MAX_TOKENS`, `Q2DASH_MAX_TOOL_ROUNDS`, `Q2DASH_HISTORY_LIMIT` | optional | LLM loop limits |
| `Q2DASH_DEV_DATABRICKS_TOKEN`, `Q2DASH_DEV_CONNECT_API_KEY`, `Q2DASH_DEV_USER`, `Q2DASH_LOCAL_ROOT` | local only | Development fallbacks; do not set in production |

Every LLM request sends:

```
Databricks-Ai-Gateway-Request-Tags: {"app": "<Q2DASH_APP_NAME>", "user": "<connect-username>"}
```

The app keeps no local usage/cost ledger; FinOps can use Databricks AI Gateway
usage/audit logs. App users need permission to invoke the configured serving
endpoint.

## 4. Packages and deployment

`requirements.txt` installs `shiny`, the `q2dash` wheel, `posit-sdk`,
`databricks-sdk` and `rsconnect-python`. The `q2dash` wheel must be built for
Connect's Linux x86_64 Python environment (the upstream q2dash repository
provides the maturin packaging and wheel CI workflow) and must include the
standalone exporter (`q2dash.export_dashboard` with credentials/tables/max_rows)
used by the interactive preview.

Deploy the app folder with a deployment tool that respects `manifest.json`
(`posit connect deploy manifest ...` or `rsconnect::deployApp(...,
manifestPath=...)`). The manifest requests the two viewer integrations
automatically. If your Connect version requires integration requests to match
by name, add regex `name`/`guid` entries to `manifest.json`.

Publishing requires the visitor to have Connect Publisher role and the app to
be associated with the Connect API integration. Viewers can chat and preview,
but get a clear permission error when publishing.
