-- q2dash-chat Unity Catalog workspace setup.
-- Replace q2dash.dashboards with your chosen catalog/schema and create the
-- volume before starting the app. The app uses viewer-scoped Databricks OAuth,
-- so every app user needs USE CATALOG / USE SCHEMA / SELECT / MODIFY on the
-- tables and READ VOLUME / WRITE VOLUME on the volume (or a group grant).
CREATE SCHEMA IF NOT EXISTS `q2dash`.`dashboards`;

CREATE VOLUME IF NOT EXISTS `q2dash`.`dashboards`.`dashboards`;

CREATE TABLE IF NOT EXISTS `q2dash`.`dashboards`.`dashboards` (
  id STRING NOT NULL,
  name STRING NOT NULL,
  slug STRING NOT NULL,
  owner STRING NOT NULL,
  editors ARRAY<STRING> NOT NULL,
  volume_path STRING NOT NULL,
  current_version STRING,
  working_qmd STRING NOT NULL,
  pinned_tables ARRAY<STRING> NOT NULL,
  connect_content_guid STRING,
  connect_content_url STRING,
  publish_status STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
) USING DELTA;

CREATE TABLE IF NOT EXISTS `q2dash`.`dashboards`.`chat_messages` (
  id STRING NOT NULL,
  dashboard_id STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  user STRING NOT NULL,
  role STRING NOT NULL,
  content STRING NOT NULL,
  tool_name STRING,
  tool_args STRING,
  tool_result STRING,
  request_id STRING
) USING DELTA;
