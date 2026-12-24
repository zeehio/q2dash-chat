# Connect integration manifests are templates without a default

A single `manifest.json` used to request both the Connect API and Databricks Viewer integrations. To avoid forcing Databricks on Connect deployments that do not use it, the repository carries `manifest.databricks.json` and `manifest.no-databricks.json` templates and no default `manifest.json`; deployers copy the applicable template to `manifest.json` before deploying.

## Consequences

- `manifest.databricks.json` requests `connect` (Visitor API Key) and `databricks` (Viewer) integrations.
- `manifest.no-databricks.json` requests only the `connect` integration; publishing still requires Connect API permissions and a Publisher role.
- Setup docs explain the required copy step and that Connect content role/API integration behavior is unchanged.
