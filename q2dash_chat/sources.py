"""Dashboard data-source credential expansion and catalog construction."""
from __future__ import annotations

import os
import re
from typing import Any, Mapping

from sqlalchemy.engine import make_url
import sqlglot

from .auth import AuthError
from .catalog import CatalogService
from .config import Config, ConfigError, DataSourceConfig
from .databricks import SdkCatalogClient
from .sqlcatalog import SqlAlchemyCatalogClient

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_BACKEND_TO_DIALECT = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "sqlite": "sqlite",
    "mssql": "tsql",
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "duckdb": "duckdb",
    "oracle": "oracle",
    "redshift": "redshift",
}


def expand_env_placeholders(text: str, environ: Mapping[str, str] | None = None) -> tuple[str, dict[str, str]]:
    env = os.environ if environ is None else environ
    values: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in env or env[name] == "":
            raise ConfigError(f"environment variable {name!r} referenced by a data source is not set")
        value = str(env[name])
        values.setdefault(name, value)
        return value

    return _PLACEHOLDER.sub(replace, text), values


def source_credentials(
    source: DataSourceConfig,
    viewer_token: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve the in-memory credential map for a source (never persisted)."""
    if source.is_databricks_viewer:
        if not viewer_token:
            raise AuthError(
                f"data source {source.name!r} uses auth=connect_databricks_viewer and needs a Connect Databricks viewer token"
            )
        return {"DATABRICKS_TOKEN": viewer_token}
    credentials: dict[str, str] = {}
    for text in (source.reader, source.sqlalchemy_url or ""):
        if text:
            _, values = expand_env_placeholders(text, environ)
            credentials.update(values)
    return credentials


def expanded_sqlalchemy_url(source: DataSourceConfig, environ: Mapping[str, str] | None = None) -> str:
    if source.is_databricks_viewer:
        raise ConfigError(f"data source {source.name!r} is a Connect Databricks viewer source, not a SQLAlchemy source")
    template = source.sqlalchemy_url or source.reader
    expanded, _ = expand_env_placeholders(template, environ)
    return expanded


def source_dialect(source: DataSourceConfig) -> str:
    """Best-effort SQL dialect name used in the assistant context."""
    template = source.sqlalchemy_url or source.reader
    try:
        url = make_url(_PLACEHOLDER.sub("x", template))
        backend = url.get_backend_name().lower()
    except Exception:
        scheme = template.split("://", 1)[0].split("+", 1)[0].lower()
        backend = scheme
    dialect = _BACKEND_TO_DIALECT.get(backend, backend)
    try:
        sqlglot.Dialect.get_or_raise(dialect)
    except Exception:
        return backend
    return dialect


def make_catalog_service(
    config: Config,
    source: DataSourceConfig,
    viewer_token: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> CatalogService:
    if source.is_databricks_viewer:
        if not viewer_token:
            raise AuthError(
                f"data source {source.name!r} needs a Databricks viewer token; ensure Q2DASH_AUTH=connect"
            )
        return CatalogService(SdkCatalogClient(config, viewer_token))
    url = expanded_sqlalchemy_url(source, environ)
    return CatalogService(SqlAlchemyCatalogClient(url))
