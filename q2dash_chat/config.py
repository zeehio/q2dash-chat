"""Environment configuration for q2dash-chat."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ConfigError(ValueError):
    """Raised when required configuration is missing or malformed."""


def _ident(name: str, value: str) -> str:
    value = value.strip()
    if not _IDENTIFIER.match(value):
        raise ConfigError(f"{name} must be a valid SQL identifier, got {value!r}")
    return value


@dataclass(frozen=True)
class Config:
    catalog: str
    schema: str
    volume: str
    dashboards_table: str
    chat_messages_table: str
    llm_endpoint: str
    app_name: str
    user_header: str
    databricks_host: str
    databricks_warehouse_id: str | None
    databricks_source_uri: str
    connect_audience: str | None = None
    databricks_audience: str | None = None
    connect_server: str | None = None
    local_root: str | None = None
    dev_user: str | None = None
    dev_databricks_token: str | None = None
    dev_connect_api_key: str | None = None
    llm_max_tokens: int = 4096
    max_tool_rounds: int = 8
    history_limit: int = 40

    @property
    def dashboards_full_table(self) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{self.dashboards_table}`"

    @property
    def chat_full_table(self) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{self.chat_messages_table}`"

    @property
    def volume_root(self) -> str:
        return f"/Volumes/{self.catalog}/{self.schema}/{self.volume}/q2dash"

    @property
    def is_connect(self) -> bool:
        return os.environ.get("POSIT_PRODUCT") == "CONNECT"

    @property
    def is_local_dev(self) -> bool:
        return self.local_root is not None


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def load_config(env: dict[str, str] | None = None) -> Config:
    source = os.environ if env is None else env
    get = lambda name, default=None: (source.get(name) or "").strip() or default
    def required(name: str) -> str:
        value = get(name)
        if not value:
            raise ConfigError(f"{name} is required (q2dash-chat does not assume catalog/schema/volume names)")
        return value
    catalog = _ident("Q2DASH_CATALOG", required("Q2DASH_CATALOG"))
    schema = _ident("Q2DASH_SCHEMA", required("Q2DASH_SCHEMA"))
    volume = _ident("Q2DASH_VOLUME", required("Q2DASH_VOLUME"))
    dashboards_table = _ident("Q2DASH_DASHBOARDS_TABLE", get("Q2DASH_DASHBOARDS_TABLE", "dashboards"))
    chat_messages_table = _ident("Q2DASH_CHAT_TABLE", get("Q2DASH_CHAT_TABLE", "chat_messages"))
    llm_endpoint = get("DATABRICKS_LLM_ENDPOINT", "")
    if not llm_endpoint:
        raise ConfigError("DATABRICKS_LLM_ENDPOINT is required (Databricks serving endpoint name)")
    host = get("DATABRICKS_HOST", "").rstrip("/")
    if host and not host.startswith(("http://", "https://")):
        host = "https://" + host
    source_uri = get("Q2DASH_DATABRICKS_SOURCE_URI", "")
    if not source_uri and host and get("Q2DASH_DATABRICKS_HTTP_PATH"):
        path = get("Q2DASH_DATABRICKS_HTTP_PATH", "").lstrip("/")
        source_uri = f"databricks://token:${{DATABRICKS_TOKEN}}@{host.removeprefix('https://').removeprefix('http://')}/{path}"
    if not source_uri:
        source_uri = "sqlite://:memory:"
    try:
        max_tokens = int(get("Q2DASH_LLM_MAX_TOKENS", "4096"))
        max_tool_rounds = int(get("Q2DASH_MAX_TOOL_ROUNDS", "8"))
        history_limit = int(get("Q2DASH_HISTORY_LIMIT", "40"))
    except ValueError as exc:
        raise ConfigError(f"invalid integer setting: {exc}") from exc
    return Config(
        catalog=catalog,
        schema=schema,
        volume=volume,
        dashboards_table=dashboards_table,
        chat_messages_table=chat_messages_table,
        llm_endpoint=llm_endpoint,
        app_name=get("Q2DASH_APP_NAME", "q2dash-chat"),
        user_header=get("Q2DASH_USER_HEADER", "X-Forwarded-User"),
        databricks_host=host or "https://localhost",
        databricks_warehouse_id=get("Q2DASH_DATABRICKS_WAREHOUSE_ID", get("DATABRICKS_WAREHOUSE_ID")),
        databricks_source_uri=source_uri,
        connect_audience=get("Q2DASH_CONNECT_INTEGRATION_GUID"),
        databricks_audience=get("Q2DASH_DATABRICKS_INTEGRATION_GUID"),
        connect_server=(get("CONNECT_SERVER") or "").rstrip("/") or None,
        local_root=get("Q2DASH_LOCAL_ROOT"),
        dev_user=get("Q2DASH_DEV_USER"),
        dev_databricks_token=get("Q2DASH_DEV_DATABRICKS_TOKEN"),
        dev_connect_api_key=get("Q2DASH_DEV_CONNECT_API_KEY"),
        llm_max_tokens=max_tokens,
        max_tool_rounds=max_tool_rounds,
        history_limit=history_limit,
    )
