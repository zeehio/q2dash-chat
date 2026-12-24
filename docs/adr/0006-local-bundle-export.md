# Publishing stays Connect-only; local mode exports bundles instead

Publishing a dashboard as a running Connect app remains a Posit Connect concern. When `Q2DASH_PUBLISHER=none`, the Publish action is hidden and a separate non-publishing "Export Shiny bundle" action writes a Connect-ready bundle to `Q2DASH_EXPORT_DIR`; the button is disabled with an explanation when that variable is unset. The exported bundle uses `q2dash.shiny_bundle_python` with base requirements `shiny` and `q2dash==0.2.0` (overridable with `Q2DASH_EXPORT_REQUIREMENTS`).

## Consequences

- No local mode attempts to deploy to Connect; an out-of-process publisher can pick up the exported bundle.
- Exporting does not change publish status or Connect content.
