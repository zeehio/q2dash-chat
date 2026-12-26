# First-class gauge, funnel, pivot, image and button support in q2dash-chat

q2dash 0.3.0 introduced five first-class dashboard components: `.gauge`,
`.funnel`, `.pivot`, `.image` and `.button`. q2dash-chat now supports them in
both focused chat and the QMD-first Canvas editor. The editor adds them to the
`+ Add` palette as Creation Intents (never provisional QMD), exposes their
identity and structured configuration through q2dash 0.3.1's studio view,
clones them with q2dash `clone_item` (including duplication of emitted
selections under suffixed names), and follows the existing editing rules:
only Markdown has an inline editor, while component settings are edited through
chat/QMD; Edit Mode selects the whole component and Interact Mode activates
nested funnel/pivot/image-area selections and button actions.

Images required more than text: q2dash validates local image paths relative to
a `base_dir`, and users need to upload images from chat/editor as well as point
at URLs. Uploaded files are stored under each dashboard's volume-backed
`files_path/assets/` and indexed in a prefixed `dashboard_assets` table
(`id`, `dashboard_id`, `relative_path`, `original_name`, `content_type`,
`size_bytes`, `sha256`, `created_by`, `created_at`). Uploads are validated
server-side (png/jpg/jpeg/gif/webp/svg, max 10 MB), deduplicated per dashboard by
`sha256`, and listed in the Image Creation Intent and Replace image flows.
Working QMD and assets are staged into a local per-dashboard work directory
passed as q2dash `base_dir`; q2dash 0.3.1 also carries `base_dir` into live
rendering and embeds local images in Shiny bundles. Unreferenced newly uploaded
assets are removed when their intent is cancelled or their commit fails; no
asset-delete UI is added.

Interaction suggestions keep their deterministic, validated, Apply/Dismiss
model but now also propose `filter_by` wiring from funnel/pivot/image
selections and valid declarative button actions. The QMD CodeMirror panel adds
schema-aware YAML highlighting inside the five component div bodies, with a
checked-in reproducible build source under `q2dash_chat/assets/codemirror_src/`.
Suggestion and export requirement pins move from `q2dash==0.2.0` to `0.3.1`.

## Considered Options

- **Add bespoke inline inspectors for the new components**: rejected to keep
  the QMD-first editing model and avoid duplicating structured YAML forms that
  focused chat and the QMD panel already edit.
- **Parse raw dashboard JSON in q2dash-chat instead of fixing q2dash studio**:
  rejected; q2dash 0.3.1 exposes ids, titles/labels, attrs and config summaries
  for the new components so q2dash-chat and q2dash Studio share one source of
  truth.
- **Store uploaded image bytes in SQL or as data URIs in QMD**: rejected; QMD
  keeps relative `assets/<file>` paths, bytes stay in the dashboard volume
  folder, and the index table stores only metadata.

## Consequences

- q2dash-chat requires `q2dash==0.4.1` (wheels, requirements, local setup and
  exported Shiny bundle default requirements; initially 0.3.1, see
  [ADR 0011](0011-component-exports-q2dash-041.md)).
- The `dashboard_assets` table is always present; `Q2DASH_TABLE_PREFIX`
  (default empty, e.g. `q2dash_`) now prefixes all three workspace tables and
  the old per-table environment overrides are removed.
- Editor behaviour and acceptance criteria live in `docs/editor.md`; the
  architecture and configuration notes are updated in `docs/architecture.md`
  and `docs/setup.md`.
