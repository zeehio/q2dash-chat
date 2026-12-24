# Dashboard data sources are named, explicit and can be viewer-scoped Databricks

Each dashboard selects one named source from `Q2DASH_DATA_SOURCES`, a JSON map with no default source. A source entry has a canonical `ggsql_uri` and an explicit `auth` mode: `env` credentials expanded from the environment, or `connect_databricks_viewer` (allowed only with `auth=connect`, injecting the viewer's Connect Databricks token as `DATABRICKS_TOKEN` and using the existing SDK catalog adapter). An optional `sqlalchemy_uri` covers cases where the SQLAlchemy URL cannot be derived from `ggsql_uri`; see [ADR 0007](0007-canonical-source-uri.md). `Q2DASH_DATABRICKS_SOURCE_URI` is removed; all modes use named sources.

## Consequences

- The dashboard row stores its source name; the QMD contains the configured `ggsql_uri`. A missing source at use time is an explicit error, never a fallback.
- The creation form shows a source selector only when more than one source is configured; changing a source later is outside the UI in this version.
- Generic SQL sources use SQLAlchemy Inspector for catalog metadata and sqlglot for dialect/normalization; Databricks viewer sources keep the existing SDK catalog path.
- Catalog tools keep the same contract: SQLite is normalized to catalog/schema `main`; other databases expose real inspector names.
- SQLite is the first-class tested source; PostgreSQL/MySQL are supported through SQLAlchemy drivers and tested where possible; other SQLAlchemy dialects are best-effort.
- Credentials are never persisted in QMDs, app records or chat; env credentials are expanded at call time and passed to the q2dash bridge only in memory.
