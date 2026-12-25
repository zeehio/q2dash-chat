# q2dash-chat

Chat application for authoring q2dash dashboards against a configurable SQL data source, with optional Posit Connect publishing and optional Databricks infrastructure.

## Language

**Dashboard**:
A q2dash dashboard authored in the app, with one working draft, saved versions and one **Dashboard Data Source**.
_Avoid_: App, report, document

**Working Draft**:
The current editable QMD of a **Dashboard**, and the single source of truth for all editor surfaces.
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

### Editor

**Canvas**:
The interactive rendering of a **Working Draft** in the centre workspace, shown in **Edit Mode** or **Interact Mode** under the active **Preview Data Mode**.
_Avoid_: Preview pane, iframe, WYSIWYG canvas

**Edit Mode**:
The **Canvas** mode in which a click selects a **Component** or **Input** for editing and shows move/resize controls instead of driving dashboard interactions.
_Avoid_: Design mode, WYSIWYG mode

**Interact Mode**:
The **Canvas** mode in which **Inputs**, tabs and component selections behave as in the published **Dashboard**.
_Avoid_: Preview mode, live mode

**Preview Data Mode**:
Whether the **Canvas** obtains its data through **Live Preview** or **Sample Preview**.
_Avoid_: Preview mode (ambiguous with **Edit Mode** and **Interact Mode**)

**Component**:
A layout item of a **Dashboard** rendered on the **Canvas**: a plot, table, KPI, gauge, funnel, pivot, image, button or markdown card.
_Avoid_: Widget, visual, card (except markdown card)

**Input**:
A named dashboard parameter that renders as a sidebar control and supplies values to models and components.
_Avoid_: Filter, filter control, param

**Component Focus**:
The single **Component** or **Input** currently selected on the **Canvas**, which scopes chat requests and supplies its QMD fragment and related definitions to the assistant.
_Avoid_: Selection, chat context, active item

**Creation Intent**:
A temporary chat focus for a requested new plot, table, KPI, gauge, funnel, pivot, image, button or input that has no QMD representation until the assistant applies it.
_Avoid_: Placeholder, new-component mode

**Dashboard Asset**:
An uploaded image file stored under a **Dashboard**'s `assets/` folder in **App Files** (or the Databricks volume) and indexed in the `dashboard_assets` table with its relative path, original name, content type, size and sha256.
_Avoid_: Attachment, file upload

**Interaction Suggestion**:
A validated, optional proposal to connect existing **Inputs**, **Components** and models through parameters, selections, filters or interaction settings.
_Avoid_: Recommendation, auto-filter

**Draft Revision**:
A token identifying one committed state of a **Working Draft**, used to reject edits based on an older state.
_Avoid_: Version, commit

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
A **Preview Data Mode** in which the **Canvas** queries the **Dashboard Data Source** through q2dash's native session on every interaction, using the real data and SQL dialect.
_Avoid_: Real preview, server preview

**Sample Preview**:
A **Preview Data Mode** in which the **Canvas** embeds a bounded sample of referenced tables into q2dash's standalone browser runtime and evaluates SQL in SQLite.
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
