# q2dash-chat

Chat application for authoring q2dash dashboards against a configurable SQL data source, with optional Posit Connect publishing and optional Databricks infrastructure.

## Language

**Dashboard**:
A q2dash dashboard authored in the app, with one working draft, saved versions and one **Dashboard Data Source**.
_Avoid_: App, report, document

**Working Draft**:
The current editable QMD of a **Dashboard**.
_Avoid_: Current file, draft version

**Saved Version**:
An immutable QMD snapshot of a **Dashboard** stored in **App Files**.
_Avoid_: Commit, revision

**Pinned Table**:
A table whose compact schema is attached to a **Dashboard** for the assistant's context.
_Avoid_: Selected table, schema cache

**Table Profile**:
A bounded, read-only summary of a table's columns (distinct/null counts, low-cardinality or top values, label lengths and numeric ranges) used by the assistant to choose visuals and labels.
_Avoid_: Data dump, sample

### Persistence

**App Backend**:
The persistence configuration for the chat app itself: an **App Database** plus **App Files**, or the Databricks tables and volume backend.
_Avoid_: Deployment mode, local mode

**App Database**:
The SQL database that stores app-owned records: dashboards, chat messages and version metadata.
_Avoid_: Source database, data warehouse

**App Files**:
The folder that stores app-owned files: immutable QMD versions and exported bundles.
_Avoid_: Volume, local storage

**Dashboard Data Source**:
The SQL database queried by a **Dashboard**'s models; it is independent of the **App Database** and may be a different database for each dashboard.
_Avoid_: App database, connection

**Source**:
A named configuration for a **Dashboard Data Source**, with a canonical `ggsql_uri`, an authentication mode, and (only when needed) an explicit `sqlalchemy_uri` override.
_Avoid_: Datasource, endpoint

**Connect Databricks Viewer Source**:
A **Source** whose Databricks credentials are obtained per viewer through the Posit Connect Databricks OAuth integration.
_Avoid_: Databricks source, warehouse source

### Access and services

**Auth Mode**:
How the app identifies the current user: Posit Connect headers, a trusted header, or a configured local user.
_Avoid_: Login, identity backend

**Publisher**:
The component that publishes a saved dashboard bundle to Posit Connect, or none when publication is handled outside the app.
_Avoid_: Deployer, local mode

**Live Preview**:
An interactive preview that queries the **Dashboard Data Source** through q2dash's native session on every interaction, using the real data and SQL dialect.
_Avoid_: Real preview, server preview

**Sample Preview**:
An interactive preview that embeds a bounded sample of referenced tables into q2dash's standalone browser runtime and evaluates SQL in SQLite.
_Avoid_: Offline preview, fake preview

**Exported Bundle**:
A Shiny-for-Python bundle written to **App Files** for another process to publish; it is not a publication itself.
_Avoid_: Publish, deployment

**LLM Provider**:
The chat-completion backend and its credentials: Databricks Model Serving or an OpenAI-compatible endpoint.
_Avoid_: Model, gateway (unless referring to the Databricks AI Gateway)

**Trusted Header**:
An HTTP header whose value is accepted as the current username when the app runs behind an authenticating proxy.
_Avoid_: User header, auth header
