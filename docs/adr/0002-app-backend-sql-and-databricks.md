# App state is stored in a SQL database plus folder, or Databricks UC plus volume

App-owned state is separate from every dashboard's data source. The default non-Databricks app backend is a SQLAlchemy-backed `SqlAppStore` with an explicit `Q2DASH_APP_DB_URL` plus a `Q2DASH_APP_FILES_DIR` folder; the existing `DatabricksStore` (Unity Catalog tables + volume) remains as the explicit `Q2DASH_APP_BACKEND=databricks` option. `LocalStore` becomes a test helper only, not a production backend.

## Consequences

- Startup creates missing app tables (`create_all`); there are no automatic migrations in this version.
- `dashboards` gains `data_source` and uses `files_path` instead of `volume_path`; `chat_messages` keeps its shape.
- QMD versions live at `Q2DASH_APP_FILES_DIR/dashboards/<owner>/<slug>/versions/<version>/dashboard.qmd`.
- Nothing is defaulted: `Q2DASH_APP_DB_URL` and `Q2DASH_APP_FILES_DIR` are required for the SQL backend; catalog/schema/volume remain required for Databricks.
- SQLite and a local folder are allowed on Connect too, but docs warn that Connect's local filesystem is ephemeral unless the path is persistent; production Connect deployments should use an external app database and persistent folder.
