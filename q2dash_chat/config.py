"""Explicit, axis-based configuration for q2dash-chat (no hidden defaults)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
DEFAULT_EXPORT_REQUIREMENTS = "shiny\nq2dash==0.3.1\n"


class ConfigError(ValueError):
    """Raised when required configuration is missing or malformed."""


def _ident(name: str, value: str) -> str:
    value = value.strip()
    if not _IDENTIFIER.match(value):
        raise ConfigError(f"{name} must be a valid SQL identifier, got {value!r}")
    return value


def _choice(name: str, value: str | None, choices: tuple[str, ...]) -> str:
    if not value or value not in choices:
        raise ConfigError(f"{name} is required and must be one of {', '.join(choices)} (got {value!r})")
    return value


@dataclass(frozen=True)
class DataSourceConfig:
    name: str
    ggsql_uri: str  # canonical connection URI handed to q2dash/ggsql
    auth: str  # "env" | "connect_databricks_viewer"
    sqlalchemy_uri: str | None = None  # optional override for catalog/profiling SQLAlchemy access

    @property
    def credentials_need_env(self) -> bool:
        if self.auth == "connect_databricks_viewer":
            return False
        text = f"{self.ggsql_uri}\n{self.sqlalchemy_uri or ''}"
        return bool(_PLACEHOLDER.search(text))

    @property
    def is_databricks_viewer(self) -> bool:
        return self.auth == "connect_databricks_viewer"


@dataclass(frozen=True)
class Config:
    # Independent configuration axes
    auth_mode: str
    publisher_mode: str
    app_backend: str
    llm_provider: str
    data_sources: dict[str, DataSourceConfig] = field(default_factory=dict)

    # App backend (sql: app database + files folder; databricks: UC tables + volume)
    app_db_url: str | None = None
    app_files_dir: str | None = None
    catalog: str | None = None
    schema: str | None = None
    volume: str | None = None
    table_prefix: str = ""

    # Identity / Connect
    user_header: str | None = None
    local_user: str = "local"
    connect_audience: str | None = None
    databricks_audience: str | None = None
    connect_server: str | None = None

    # Databricks (only required by the axes that use it)
    databricks_host: str | None = None
    databricks_warehouse_id: str | None = None
    llm_endpoint: str | None = None

    # LLM
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_headers: dict[str, str] = field(default_factory=dict)

    # Export bundle and preview
    export_dir: str | None = None
    export_requirements: str = DEFAULT_EXPORT_REQUIREMENTS
    preview_mode: str = "auto"  # auto | live | standalone

    app_name: str = "q2dash-chat"
    llm_max_tokens: int = 4096
    max_tool_rounds: int = 24
    history_limit: int = 40

    @property
    def dashboards_table(self) -> str:
        return f"{self.table_prefix}dashboards"

    @property
    def chat_messages_table(self) -> str:
        return f"{self.table_prefix}chat_messages"

    @property
    def dashboard_assets_table(self) -> str:
        return f"{self.table_prefix}dashboard_assets"

    @property
    def dashboards_full_table(self) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{self.dashboards_table}`"

    @property
    def chat_full_table(self) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{self.chat_messages_table}`"

    @property
    def assets_full_table(self) -> str:
        return f"`{self.catalog}`.`{self.schema}`.`{self.dashboard_assets_table}`"

    @property
    def volume_root(self) -> str:
        return f"/Volumes/{self.catalog}/{self.schema}/{self.volume}/q2dash"

    @property
    def needs_databricks(self) -> bool:
        return (
            self.app_backend == "databricks"
            or self.llm_provider == "databricks"
            or any(source.is_databricks_viewer for source in self.data_sources.values())
        )

    def source(self, name: str) -> DataSourceConfig:
        try:
            return self.data_sources[name]
        except KeyError as exc:
            raise ConfigError(
                f"unknown data source {name!r}; configured sources: {', '.join(self.data_sources) or '(none)'}"
            ) from exc


def _parse_data_sources(raw: str | None) -> dict[str, DataSourceConfig]:
    from .sources import derive_sqlalchemy_uri

    if not raw:
        raise ConfigError(
            "Q2DASH_DATA_SOURCES is required (JSON map of name -> {ggsql_uri, auth[, sqlalchemy_uri]})"
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Q2DASH_DATA_SOURCES must be valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ConfigError("Q2DASH_DATA_SOURCES must be a non-empty JSON object")
    sources: dict[str, DataSourceConfig] = {}
    allowed = {"ggsql_uri", "auth", "sqlalchemy_uri"}
    for name, entry in data.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("Q2DASH_DATA_SOURCES names must be non-empty strings")
        if not isinstance(entry, dict):
            raise ConfigError(f"data source {name!r} must be an object with ggsql_uri and auth")
        unknown = sorted(set(entry) - allowed)
        if unknown:
            hints = {"reader": "use 'ggsql_uri'", "sqlalchemy_url": "use 'sqlalchemy_uri'"}
            details = "; ".join(f"{key!r} ({hints[key]})" if key in hints else repr(key) for key in unknown)
            raise ConfigError(
                f"data source {name!r} has unknown keys: {details} (allowed: ggsql_uri, auth, sqlalchemy_uri)"
            )
        ggsql_uri = str(entry.get("ggsql_uri") or "").strip()
        auth = str(entry.get("auth") or "").strip()
        if not ggsql_uri:
            raise ConfigError(f"data source {name!r} requires a non-empty ggsql_uri")
        if auth not in ("env", "connect_databricks_viewer"):
            raise ConfigError(
                f"data source {name!r} auth must be 'env' or 'connect_databricks_viewer' (got {auth!r})"
            )
        sqlalchemy_uri = str(entry.get("sqlalchemy_uri") or "").strip() or None
        if auth == "connect_databricks_viewer":
            if sqlalchemy_uri:
                raise ConfigError(
                    f"data source {name!r} uses auth=connect_databricks_viewer and must not set sqlalchemy_uri"
                )
        elif sqlalchemy_uri is None and derive_sqlalchemy_uri(ggsql_uri) is None:
            scheme = ggsql_uri.split("://", 1)[0] if "://" in ggsql_uri else "(missing scheme)"
            raise ConfigError(
                f"data source {name!r} ggsql_uri scheme {scheme!r} needs an explicit sqlalchemy_uri "
                "(automatic derivation supports sqlite, postgres and mysql)"
            )
        sources[name] = DataSourceConfig(
            name=name, ggsql_uri=ggsql_uri, auth=auth, sqlalchemy_uri=sqlalchemy_uri
        )
    return sources


def load_config(env: dict[str, str] | None = None) -> Config:
    source = os.environ if env is None else env
    get = lambda name: (source.get(name) or "").strip() or None

    auth_mode = _choice("Q2DASH_AUTH", get("Q2DASH_AUTH"), ("connect", "header", "local"))
    publisher_mode = _choice("Q2DASH_PUBLISHER", get("Q2DASH_PUBLISHER"), ("connect", "none"))
    app_backend = _choice("Q2DASH_APP_BACKEND", get("Q2DASH_APP_BACKEND"), ("sql", "databricks"))
    llm_provider = _choice(
        "Q2DASH_LLM_PROVIDER", get("Q2DASH_LLM_PROVIDER"), ("openai_compatible", "databricks")
    )
    data_sources = _parse_data_sources(get("Q2DASH_DATA_SOURCES"))

    if publisher_mode == "connect" and auth_mode != "connect":
        raise ConfigError("Q2DASH_PUBLISHER=connect requires Q2DASH_AUTH=connect")
    if any(s.is_databricks_viewer for s in data_sources.values()) and auth_mode != "connect":
        raise ConfigError("data sources with auth=connect_databricks_viewer require Q2DASH_AUTH=connect")

    # App backend configuration
    app_db_url = get("Q2DASH_APP_DB_URL")
    app_files_dir = get("Q2DASH_APP_FILES_DIR")
    catalog = schema = volume = None
    table_prefix = get("Q2DASH_TABLE_PREFIX") or ""
    if table_prefix and not _IDENTIFIER.match(table_prefix):
        raise ConfigError(
            f"Q2DASH_TABLE_PREFIX must be empty or a valid SQL identifier prefix, got {table_prefix!r}"
        )
    databricks_host = None
    databricks_warehouse_id = get("Q2DASH_DATABRICKS_WAREHOUSE_ID") or get("DATABRICKS_WAREHOUSE_ID")
    if app_backend == "sql":
        if not app_db_url:
            raise ConfigError("Q2DASH_APP_DB_URL is required when Q2DASH_APP_BACKEND=sql")
        if not app_files_dir:
            raise ConfigError("Q2DASH_APP_FILES_DIR is required when Q2DASH_APP_BACKEND=sql")
    else:
        if auth_mode != "connect":
            raise ConfigError("Q2DASH_APP_BACKEND=databricks requires Q2DASH_AUTH=connect (viewer OAuth)")
        catalog = _ident("Q2DASH_CATALOG", get("Q2DASH_CATALOG") or "")
        schema = _ident("Q2DASH_SCHEMA", get("Q2DASH_SCHEMA") or "")
        volume = _ident("Q2DASH_VOLUME", get("Q2DASH_VOLUME") or "")
        if not databricks_warehouse_id:
            raise ConfigError(
                "Q2DASH_DATABRICKS_WAREHOUSE_ID (or DATABRICKS_WAREHOUSE_ID) is required when Q2DASH_APP_BACKEND=databricks"
            )

    # Auth configuration
    user_header = get("Q2DASH_USER_HEADER")
    local_user = get("Q2DASH_USER") or "local"
    if auth_mode == "header" and not user_header:
        raise ConfigError("Q2DASH_USER_HEADER is required when Q2DASH_AUTH=header")
    if auth_mode == "connect" and not user_header:
        user_header = "X-Forwarded-User"

    # LLM configuration
    llm_endpoint = None
    llm_base_url = llm_model = llm_api_key = None
    llm_headers: dict[str, str] = {}
    if llm_provider == "databricks":
        if auth_mode != "connect":
            raise ConfigError("Q2DASH_LLM_PROVIDER=databricks requires Q2DASH_AUTH=connect (viewer OAuth)")
        llm_endpoint = get("DATABRICKS_LLM_ENDPOINT")
        if not llm_endpoint:
            raise ConfigError("DATABRICKS_LLM_ENDPOINT is required when Q2DASH_LLM_PROVIDER=databricks")
        databricks_host = get("DATABRICKS_HOST")
        if databricks_host and not databricks_host.startswith(("http://", "https://")):
            databricks_host = "https://" + databricks_host
        if not databricks_host:
            raise ConfigError("DATABRICKS_HOST is required when Q2DASH_LLM_PROVIDER=databricks")
    else:
        llm_base_url = get("Q2DASH_LLM_BASE_URL")
        llm_model = get("Q2DASH_LLM_MODEL")
        llm_api_key = get("Q2DASH_LLM_API_KEY")
        if not llm_base_url:
            raise ConfigError("Q2DASH_LLM_BASE_URL is required when Q2DASH_LLM_PROVIDER=openai_compatible")
        if not llm_model:
            raise ConfigError("Q2DASH_LLM_MODEL is required when Q2DASH_LLM_PROVIDER=openai_compatible")
        if not llm_api_key:
            raise ConfigError("Q2DASH_LLM_API_KEY is required when Q2DASH_LLM_PROVIDER=openai_compatible")
        raw_headers = get("Q2DASH_LLM_HEADERS_JSON")
        if raw_headers:
            try:
                parsed = json.loads(raw_headers)
            except json.JSONDecodeError as exc:
                raise ConfigError(f"Q2DASH_LLM_HEADERS_JSON must be valid JSON: {exc}") from exc
            if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
                raise ConfigError("Q2DASH_LLM_HEADERS_JSON must be a JSON object mapping header names to strings")
            llm_headers = parsed

    # Any Databricks use needs an explicit host.
    if app_backend == "databricks" or llm_provider == "databricks" or any(s.is_databricks_viewer for s in data_sources.values()):
        if databricks_host is None:
            databricks_host = get("DATABRICKS_HOST")
            if databricks_host and not databricks_host.startswith(("http://", "https://")):
                databricks_host = "https://" + databricks_host
        if not databricks_host:
            raise ConfigError("DATABRICKS_HOST is required for Databricks app backend, LLM provider or viewer sources")

    try:
        max_tokens = int(get("Q2DASH_LLM_MAX_TOKENS") or "4096")
        max_tool_rounds = int(get("Q2DASH_MAX_TOOL_ROUNDS") or "24")
        history_limit = int(get("Q2DASH_HISTORY_LIMIT") or "40")
    except ValueError as exc:
        raise ConfigError(f"invalid integer setting: {exc}") from exc

    export_dir = get("Q2DASH_EXPORT_DIR")
    export_requirements = get("Q2DASH_EXPORT_REQUIREMENTS") or DEFAULT_EXPORT_REQUIREMENTS
    preview_mode = (get("Q2DASH_PREVIEW_MODE") or "auto").strip().lower()
    if preview_mode not in ("auto", "live", "standalone"):
        raise ConfigError("Q2DASH_PREVIEW_MODE must be auto, live or standalone")

    return Config(
        auth_mode=auth_mode,
        publisher_mode=publisher_mode,
        app_backend=app_backend,
        llm_provider=llm_provider,
        data_sources=data_sources,
        app_db_url=app_db_url,
        app_files_dir=app_files_dir,
        catalog=catalog,
        schema=schema,
        volume=volume,
        table_prefix=table_prefix,
        user_header=user_header,
        local_user=local_user,
        connect_audience=get("Q2DASH_CONNECT_INTEGRATION_GUID"),
        databricks_audience=get("Q2DASH_DATABRICKS_INTEGRATION_GUID"),
        connect_server=(get("CONNECT_SERVER") or "").rstrip("/") or None,
        databricks_host=databricks_host,
        databricks_warehouse_id=databricks_warehouse_id,
        llm_endpoint=llm_endpoint,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        llm_api_key=llm_api_key,
        llm_headers=llm_headers,
        export_dir=export_dir,
        export_requirements=export_requirements,
        preview_mode=preview_mode,
        app_name=get("Q2DASH_APP_NAME") or "q2dash-chat",
        llm_max_tokens=max_tokens,
        max_tool_rounds=max_tool_rounds,
        history_limit=history_limit,
    )
