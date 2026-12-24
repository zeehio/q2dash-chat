# One canonical URI per source: `ggsql_uri`, with `sqlalchemy_uri` only as an override

A **Source** has one canonical connection string, `ggsql_uri`, named after the ggsql connection URI it is. The earlier `reader` name in q2dash QMD frontmatter was renamed to `ggsql_uri` at the same time, without a compatibility alias because there are no existing dashboards or users yet. q2dash-chat writes `sources.<name>.ggsql_uri` into the QMD and passes the same URI to q2dash for validation and live preview.

Metadata tools and `profile_table` need a SQLAlchemy connection URL. For SQLite, PostgreSQL and MySQL/MariaDB, q2dash-chat derives that URL from `ggsql_uri` after expanding `${VAR}` placeholders: ggsql-only query parameters (`cache`, `cache_ttl`, `cache_max_bytes`, `cache_disabled`, `reader`, `dialect`, `stmt.*`) are stripped, `postgres://` becomes `postgresql://`, and SQLite paths follow SQLAlchemy's absolute/relative URL rules. The optional `sqlalchemy_uri` field exists only for schemes that cannot be derived (Snowflake, DuckDB, BigQuery, `odbc://`, cache-prefixed URIs such as `duckdb+postgres://`) or to select a specific DBAPI driver. It must reuse the same `${VAR}` placeholders rather than duplicating literal credentials. Configuration fails at startup when a non-viewer source has neither a derivable `ggsql_uri` nor an explicit `sqlalchemy_uri`; legacy keys (`reader`, `sqlalchemy_url`) and `sqlalchemy_uri` on viewer sources are rejected.

## Consequences

- Normal sources configure credentials once, in `ggsql_uri`; there is no second URL repeating the same user/password placeholders.
- Automatic derivation is intentionally limited to SQLite, PostgreSQL and MySQL/MariaDB; anything else is an explicit, documented override with the same environment placeholders.
- `connect_databricks_viewer` sources use the viewer-scoped token through the SDK path and never set `sqlalchemy_uri`.
- Environment credentials for `auth: "env"` sources remain process-wide and shared by all users; per-viewer isolation is only provided by `connect_databricks_viewer`.
