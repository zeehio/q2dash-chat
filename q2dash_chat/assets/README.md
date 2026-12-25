# Editor browser assets

These files are inlined into the Shiny page by `q2dash_chat/app.py`.

- `editor.css`, `editor.js` — layout, interaction and editor session client.
- `canvas_bridge.js` — injected into the Canvas iframe; selects components and
  inputs in Edit Mode, draws drag/resize handles and reports layout drops.
- `codemirror_bundle.js` — minified CodeMirror 6 IIFE bundle exposing
  `window.Q2DashCodeMirror.create(...)` for the full-QMD source panel. Built
  from `codemirror`, `@codemirror/lang-markdown`, `@codemirror/lang-sql` and
  their `@codemirror/*` dependencies (all MIT licensed), plus a schema-aware
  YAML decoration field for `.gauge`/`.funnel`/`.pivot`/`.image`/`.button`
  bodies. The source, lockfile and build script live in `codemirror_src/`:
  `cd codemirror_src && npm ci && npm run build` (checked-in bundle is inlined
  at runtime; no Node build step is needed to run the app).
