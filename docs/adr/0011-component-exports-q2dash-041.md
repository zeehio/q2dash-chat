# Component exports with q2dash 0.4.1

q2dash 0.4.1 added per-component export controls (plots: SVG, PDF, PNG; plots,
tables, pivots, KPIs, gauges and funnels: CSV, XLSX) to Shiny apps, `q2dash
export` offline HTML and `dash-serve`/`q2dash preview`. q2dash-chat now pins
`q2dash==0.4.1` everywhere and wires exports through all three dashboard
delivery paths.

- **Live Preview**: `dash_render` fragments include the export menu markup, but
  q2dash-chat's custom live preview wrapper is not the q2dash preview server.
  The live preview script implements the menu behaviour and
  `window.dashExportRequest`. SVG, PDF, CSV and XLSX requests travel through the
  existing `live_preview_event` Shiny input (`type: "export"`) to
  `NativeQ2DashBridge.live_export` → `dash_export` on the same live session, so
  exports honor the current filters, credentials and dashboard `export` policy;
  the bytes return as a custom message. PNG is rasterised in the browser at 2×
  from the clean plot SVG, matching q2dash's Shiny target.
- **Sample Preview**: `q2dash.export_dashboard` already produces q2dash's
  offline HTML with export controls and its embedded runtime. The Canvas iframe
  sandbox adds `allow-downloads` in both preview modes so downloads are not
  blocked.
- **Exported/published Shiny bundles**: `q2dash.shiny_bundle_python` generates
  the native download handlers and `www/dash-export.js`.
  `DEFAULT_EXPORT_REQUIREMENTS` now pins `q2dash==0.4.1` so deployed bundles
  carry the feature.
- Export controls work in both Edit and Interact modes: Canvas click
  interception lets `.dash-export` clicks through instead of selecting the
  component, and preview CSS positions the control relative to each grid item.

## Consequences

- Export menus are on by default; dashboards opt out or restrict formats/rows
  with QMD frontmatter `export: false` or `export: {formats: [...], max_rows: N}`.
- Offline Sample Preview omits PDF (offline target limitation); Live Preview and
  Shiny bundles offer PDF.
- Static `q2dash render` stays export-free; q2dash-chat previews only use the
  live session, q2dash's interactive offline export, or Shiny bundles.
